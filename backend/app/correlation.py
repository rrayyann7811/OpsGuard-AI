"""Correlate by event time, including changes delivered out of order."""

import logging
from datetime import datetime, timedelta, timezone
from sqlalchemy import select, and_, or_
from app.models import Change, Service, Incident, IncidentEvent


def serialize(change):
    data = {
        k: getattr(change, k)
        for k in (
            "id",
            "service",
            "kind",
            "version",
            "commit_sha",
            "author",
            "description",
            "url",
            "source",
            "delivery_id",
        )
    }
    data["timestamp"] = change.timestamp.replace(tzinfo=timezone.utc).isoformat()
    if change.authored_at:
        data["authored_at"] = change.authored_at.replace(
            tzinfo=timezone.utc
        ).isoformat()
    return data


def window(services, at, minutes):
    start = at - min(at - datetime.min, timedelta(minutes=minutes))
    return and_(Change.service.in_(services), Change.timestamp.between(start, at))


def recent(services, at, minutes):
    return (
        select(Change)
        .where(window(services, at, minutes))
        .order_by(Change.timestamp.desc(), Change.id.desc())
    )


def error_counts(db, changes):
    """Count server failures in [change - 60s, change), including coalesced events."""
    counts = {}
    if not changes:
        return counts
    minute = timedelta(minutes=1)
    # Use concrete UTC bounds for both PostgreSQL and SQLite.
    for change in changes:
        start = max(datetime.min + minute, change.timestamp) - minute
        query = (
            select(
                IncidentEvent.evidence["count"].as_integer(),
                IncidentEvent.evidence["severity"].as_string(),
            )
            .join(Incident, Incident.id == IncidentEvent.incident_id)
            .where(
                Incident.service_name == change.service,
                IncidentEvent.timestamp >= start,
                IncidentEvent.timestamp < change.timestamp,
                or_(
                    IncidentEvent.http_status >= 500,
                    IncidentEvent.http_status.is_(None),
                ),
            )
        )
        counts[change.id] = sum(
            count or 1 for count, severity in db.execute(query) if severity != "warning"
        )
    return counts


def suspect_label(points, prediction):
    if (
        prediction
        and prediction.get("category") in {"network", "hardware", "capacity"}
        and prediction.get("confidence", 0) >= 0.6
    ):
        return "possible"
    return "likely" if points >= 70 else "possible"


def score_change(incident, change, ranked, errors, prediction=None):
    age = (incident.first_seen - change.timestamp).total_seconds() / 60
    points = 50 if age <= 15 else 25 if age <= 30 else 10
    if incident.service_name == change.service:
        points += 20
    rank = ranked.index(change.service) + 1 if change.service in ranked else None
    points += 30 if rank == 1 else 10 if rank in (2, 3) else 0
    if errors >= 3:
        points -= 50
    return dict(
        serialize(change),
        score=max(0, points),
        label=suspect_label(points, prediction),
        service_rank=rank,
        prior_errors=errors,
    )


def prediction(db, incident, enabled):
    if not enabled:
        return None
    from app.root_cause import incident_prediction

    try:
        return incident_prediction(db, incident)
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "Root cause prediction unavailable (%s)", type(exc).__name__
        )
        return None


def suspect_map(db, incidents, minutes, *, enabled=False, predictions=None):
    result = {i.id: [] for i in incidents}
    if not result:
        return result
    services = {i.service_name for i in incidents}
    scopes = {s: {s} for s in services}
    for row in db.scalars(select(Service).where(Service.name.in_(services))):
        scopes[row.name].update(row.depends_on or [])
    predicates = [
        window(scopes[i.service_name], i.first_seen, minutes) for i in incidents
    ]
    changes = db.scalars(
        select(Change)
        .where(or_(*predicates))
        .order_by(Change.timestamp.desc(), Change.id.desc())
    ).all()
    counts = error_counts(db, changes)
    for i in incidents:
        candidates = [
            c
            for c in changes
            if c.service in scopes[i.service_name]
            and timedelta(0) <= i.first_seen - c.timestamp <= timedelta(minutes=minutes)
        ]
        if not candidates:
            continue
        pred = (
            predictions[i.id] if predictions is not None else prediction(db, i, enabled)
        )
        ranked = [r["service_name"] for r in (pred or {}).get("services", [])[:3]]
        items = [
            score_change(i, c, ranked, counts.get(c.id, 0), pred) for c in candidates
        ]
        result[i.id] = sorted(items, key=lambda item: -item["score"])
    return result


def suspects(db, incident, minutes, **kwargs):
    return suspect_map(db, [incident], minutes, **kwargs)[incident.id]
