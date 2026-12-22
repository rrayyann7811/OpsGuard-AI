"""Shared candidate features and inference. Live and offline inference share observation features."""

from collections import Counter
from statistics import mean
from pathlib import Path
from functools import lru_cache
from threading import Lock

# Longest path from entry after collapsing the order/payment cycle.
# Sock Shop shipping publishes through RabbitMQ to queue-master.
DEPTH = {
    "rabbitmq": 3,
    "queue-master": 4,
    "order-service": 0,
    "payment-service": 0,
    "user-service": 1,
    "front-end": 0,
    "orders": 1,
    "user": 2,
    "carts": 2,
    "catalogue": 1,
    "shipping": 2,
    "payment": 2,
    "orders-db": 2,
    "user-db": 3,
    "carts-db": 3,
    "catalogue-db": 2,
}


def service_rows(
    services, events, series, baro, scores, shares, kinds, change_minutes=None
):
    """One row per observed service, using −1 for missing change age and zero for other missing measurements."""
    counts = Counter()
    statuses = Counter()
    totals = Counter()
    first = None
    for e in events:
        s = e["service_name"]
        n = e["metadata"].get("count", 1)
        counts[s, e["error_type"]] += n
        statuses[s, (e.get("http_status") or 0) // 100] += n
        totals[s] += n
        first = min(first or (e["timestamp"], s), (e["timestamp"], s))
    rows = {}
    for s in sorted(services):
        row = {
            "minutes_since_last_change": (change_minutes or {}).get(s, -1),
            "depth": DEPTH.get(s, 0),
            "first": int(first is not None and s == first[1]),
            "baro_rank": baro.index(s) + 1 if s in baro else 0,
            "baro_score": scores.get(s, 0),
            "vote": shares.get(s, 0),
            "errors": totals[s],
            "4xx": statuses[s, 4],
            "5xx": statuses[s, 5],
        }
        row.update({"type:" + kind: counts[s, kind] for kind in kinds})
        for field in ("error_rate", "p95_ms"):
            samples = series.get((s, field), {})
            before = [v for t, v in samples.items() if t < 0]
            after = [v for t, v in samples.items() if t >= 0]
            row[field] = mean(after) - mean(before) if before and after else 0
            row[field + "_peak"] = max(after) - mean(before) if before and after else 0
        rows[s] = row
    return rows


def category_row(rows):
    result = {}
    for key in next(iter(rows.values())):
        values = [row[key] for row in rows.values()]
        result[key + "_max"] = max(values)
        result[key + "_mean"] = mean(values)
    return result


def predict(bundle, rows):
    probabilities = bundle["ranker"].predict_proba(list(rows.values()))[:, 1]
    services = sorted(zip(rows, probabilities), key=lambda item: -item[1])
    classifier = bundle["category"]
    probs = classifier.predict_proba([category_row(rows)])[0]
    i = probs.argmax()
    return {
        "services": [
            {"service_name": s, "confidence": float(p)} for s, p in services[:3]
        ],
        "category": str(classifier.classes_[i]),
        "confidence": float(probs[i]),
    }


@lru_cache(maxsize=1)
def load_bundle():
    import joblib

    return joblib.load(Path(__file__).resolve().parents[2] / "models/root-cause.joblib")


def candidate_services(db, incident):
    from sqlalchemy import select
    from app.models import Service
    from app.service_catalog import DEMO_NAMES

    if incident.service_name in DEMO_NAMES:
        return set(DEMO_NAMES)
    services = set(
        db.scalars(select(Service.name).where(Service.name.not_in(DEMO_NAMES)))
    )
    services.add(incident.service_name)
    return services


@lru_cache(maxsize=1)
def neighbor_index():
    from app.observations import index, training_corpus

    train = list(training_corpus())
    search, store = index(train)
    return search, store, [label for _, label in train]


_index_lock = Lock()


def neighbors(events, metrics):
    # Prevent concurrent first requests from loading multiple embedding models.
    with _index_lock:
        search, _, labels = neighbor_index()
    return [labels[i] for i in search(events, metrics, neighbors=True)]


def observation_start(incident):
    from datetime import timedelta

    return incident.first_seen - timedelta(seconds=120)


def incident_prediction(db, incident, *, event_only=False):
    """Include pre-incident windows for label-free detection and the incident itself."""
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import select
    from app.models import IncidentEvent, Incident
    from app.correlation import recent
    from app.config import get_settings
    from app.metrics import read
    from app.observations import detect, observations

    bundle = load_bundle()
    services = candidate_services(db, incident)
    first = observation_start(incident)
    metrics = [] if event_only else list(read(db, services, first, incident.last_seen))
    query = (
        select(IncidentEvent, Incident.service_name)
        .join(Incident, Incident.id == IncidentEvent.incident_id)
        .where(
            Incident.service_name.in_(services),
            IncidentEvent.timestamp <= incident.last_seen,
        )
    )
    if metrics:
        query = query.where(IncidentEvent.timestamp >= first).order_by(
            IncidentEvent.timestamp, IncidentEvent.id
        )
    else:
        # Preserve the existing bounded event-only fallback and change benchmark.
        query = (
            query.where(
                IncidentEvent.timestamp > incident.last_seen - timedelta(seconds=120)
            )
            .order_by(IncidentEvent.timestamp.desc(), IncidentEvent.id.desc())
            .limit(2000)
        )
    events = [
        dict(
            service_name=s,
            error_type=e.error_type,
            http_status=e.http_status,
            timestamp=e.timestamp.isoformat(),
            message=e.message,
            metadata=e.evidence,
        )
        for e, s in db.execute(query)
    ]
    if not events:
        return None
    start = detect(events, metrics)
    if metrics and start is None:
        return None
    at = (
        datetime.fromtimestamp(start, timezone.utc).replace(tzinfo=None)
        if start is not None
        else incident.first_seen
    )
    minutes = {}
    for change in db.scalars(
        recent(services, at, get_settings().change_lookback_minutes)
    ):
        minutes.setdefault(change.service, (at - change.timestamp).total_seconds() / 60)
    labels = neighbors(events, metrics) if metrics else []
    rows = observations(
        events,
        metrics,
        start,
        labels,
        bundle["kinds"],
        candidates=services,
        minutes=minutes,
    )
    return {
        "label": "predicted",
        "evidence": "events_and_metrics" if metrics else "events_only",
        **predict(bundle, rows),
    }
