"""Correlate by event time, including changes delivered out of order."""

from datetime import datetime, timedelta, timezone
from sqlalchemy import select, and_, or_
from app.models import Change, Service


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


def suspect_map(db, incidents, minutes):
    """Batch a page into two reads, even for repeated services."""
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
    query = (
        select(Change)
        .where(or_(*predicates))
        .order_by(Change.timestamp.desc(), Change.id.desc())
    )
    span = timedelta(minutes=minutes)
    for change in db.scalars(query):
        item = serialize(change)
        for i in incidents:
            if (
                change.service in scopes[i.service_name]
                and timedelta(0) <= i.first_seen - change.timestamp <= span
            ):
                result[i.id].append(item)
    return result


def suspects(db, incident, minutes):
    return suspect_map(db, [incident], minutes)[incident.id]
