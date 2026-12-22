"""Shared candidate features and inference. Offline training supplies optional metrics."""

from collections import Counter
from statistics import mean
from pathlib import Path
from functools import lru_cache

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
    services = set(db.scalars(select(Service.name).where(Service.name.not_in(DEMO_NAMES))))
    services.add(incident.service_name)
    return services


def incident_prediction(db, incident):
    """Use only available incident events. No complete request telemetry in this API."""
    from datetime import timedelta
    from sqlalchemy import select
    from app.models import IncidentEvent, Incident
    from app.correlation import recent
    from app.config import get_settings

    bundle = load_bundle()
    services = candidate_services(db, incident)
    query = (
        select(IncidentEvent, Incident.service_name)
        .join(Incident, Incident.id == IncidentEvent.incident_id)
        .where(
            Incident.service_name.in_(services),
            IncidentEvent.timestamp > incident.last_seen - timedelta(seconds=120),
            IncidentEvent.timestamp <= incident.last_seen,
        )
        .order_by(IncidentEvent.timestamp.desc(), IncidentEvent.id.desc())
        .limit(2000)
    )
    events = [
        dict(
            service_name=s,
            error_type=e.error_type,
            http_status=e.http_status,
            timestamp=e.timestamp,
            metadata=e.evidence,
        )
        for e, s in db.execute(query)
    ]
    if not events:
        return None
    minutes = {}
    for change in db.scalars(
        recent(services, incident.first_seen, get_settings().change_lookback_minutes)
    ):
        minutes.setdefault(
            change.service,
            (incident.first_seen - change.timestamp).total_seconds() / 60,
        )
    rows = service_rows(services, events, {}, [], {}, {}, bundle["kinds"], minutes)
    return {"label": "predicted", "evidence": "events_only", **predict(bundle, rows)}
