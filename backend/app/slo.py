from datetime import datetime, timedelta
from decimal import Decimal
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field
from sqlalchemy import select, func, case
from app.accounts import audit
from app.config import get_settings
from app.database import get_db, lock_write
from app.models import (
    Alert,
    Incident,
    InvestigationFeedback,
    Notification,
    Outage,
    RequestMetric,
    Service,
    SLO,
    now,
)
from app.correlation import prediction
from app.service_catalog import ServiceName

router = APIRouter(prefix="/api")


class Targets(BaseModel):
    min_requests: int | None = Field(None, ge=1, le=2147483647)
    availability: float = Field(gt=0, lt=100)
    latency_ms: float = Field(gt=0, allow_inf_nan=False)
    latency_target: float = Field(gt=0, lt=100)


def configure(db, name, body, actor):
    lock_write(db)
    return save_targets(db, name, body, actor)


def save_targets(db, name, body, actor):
    """Apply an edit inside a transaction already holding the writer lock."""
    if not db.get(Service, name):
        raise ValueError("Unknown service")
    saved = db.merge(SLO(service=name, **body.model_dump(exclude_unset=True)))
    audit(db, actor, "slo.set", name)
    return dict(body.model_dump(), min_requests=saved.min_requests)


@router.put("/slos/{name}")
def edit(name: ServiceName, body: Targets, request: Request, db=Depends(get_db)):
    try:
        result = configure(db, name, body, request.state.actor)
    except ValueError as exc:
        raise HTTPException(404, "Unknown service") from exc
    db.commit()
    return result


def burn(rows, target, threshold=None):
    requests = bad = total = 0
    for r in rows:
        if not r.requests or r.seconds != 10:
            continue
        if threshold is None:
            if r.count_5xx is None:
                continue
            bad += r.count_5xx
            total += r.requests
        else:
            if r.p95_ms is None:
                continue
            bad += r.p95_ms >= threshold
            total += 1
        requests += r.requests
    return requests, rate(bad, total, target)


def rate(bad, total, target):
    # Avoid cancellation at exact paging thresholds such as 0.6% / 0.1%.
    if not total:
        return None
    return float(Decimal(bad) * 100 / (total * (100 - Decimal(str(target)))))


def weekly(db, slo, at):
    m = RequestMetric
    failures, requests, slow, windows = db.execute(
        select(
            func.sum(m.count_5xx),
            func.sum(case((m.count_5xx.is_not(None), m.requests), else_=0)),
            func.sum(case((m.p95_ms >= slo.latency_ms, 1), else_=0)),
            func.count(m.p95_ms),
        ).where(
            m.service_name == slo.service,
            m.seconds == 10,
            m.requests > 0,
            m.timestamp >= at - timedelta(days=7),
            m.timestamp <= at - timedelta(seconds=10),
        )
    ).one()
    return dict(
        availability=rate(failures, requests, slo.availability),
        latency=rate(slow, windows, slo.latency_target),
    )


def signals(rows, slo, at, config):
    for key, target, threshold in (
        ("availability", slo.availability, None),
        ("latency", slo.latency_target, slo.latency_ms),
    ):
        rates = []
        for seconds in config.slo_windows:
            first = at - timedelta(seconds=seconds)
            n, rate = burn(
                (r for r in rows if first <= r.timestamp <= at - timedelta(seconds=10)),
                target,
                threshold,
            )
            rates.append(
                rate if n >= (slo.min_requests or config.slo_min_requests) else None
            )
        yield key, rates


def paging(rates, factor=1):
    return any(
        all(x is not None and x > limit * factor for x in pair)
        for pair, limit in ((rates[:2], 14.4), (rates[2:], 6))
    )


def recovered(alert, rates, at, hold_seconds):
    """Any renewed burn cancels the current recovery interval."""
    if paging(rates, 0.8):
        alert.recovering_since = None
        return False
    if alert.recovering_since is None:
        alert.recovering_since = at
    return (at - alert.recovering_since).total_seconds() >= hold_seconds


def samples(db, slo, at, seconds):
    return db.scalars(
        select(RequestMetric).where(
            RequestMetric.service_name == slo.service,
            RequestMetric.timestamp >= at - timedelta(seconds=seconds),
            RequestMetric.timestamp <= at - timedelta(seconds=10),
        )
    ).all()


@router.get("/slos")
def dashboard(db=Depends(get_db)):
    config = get_settings()
    at = now()
    items = []
    for name in db.scalars(select(Service.name).order_by(Service.name)):
        slo = db.get(SLO, name)
        item = dict(service=name, targets=slo)
        if slo:
            rows = samples(db, slo, at, max(config.slo_windows))
            week = weekly(db, slo, at)
            for key, rates in signals(rows, slo, at, config):
                used = week[key]
                item[key] = dict(
                    remaining=None if used is None else 100 * (1 - used), rates=rates
                )
        items.append(item)
    return dict(items=items, windows=config.slo_windows)


@router.get("/slos/status")
def open_counts(db=Depends(get_db)):
    alerts, outages = db.execute(
        select(
            select(func.count())
            .select_from(Alert)
            .where(Alert.resolved.is_(None))
            .scalar_subquery(),
            select(func.count())
            .select_from(Outage)
            .where(Outage.resolved.is_(None))
            .scalar_subquery(),
        )
    ).one()
    return dict(open_alerts=alerts, open_outages=outages)


@router.get("/outages")
def outages(db=Depends(get_db)):
    return dict(items=db.scalars(select(Outage).order_by(Outage.started.desc())).all())


def emit(db, row, action, at=None):
    db.flush()
    payload = jsonable_encoder(row)
    if isinstance(row, Outage):
        for member in payload["members"]:
            if member["key"].startswith("alert:"):
                alert = db.get(Alert, int(member["key"].split(":")[1]))
                if alert:
                    member["rates"] = alert.rates
    payload["state"] = (
        "resolved" if row.resolved else "firing" if isinstance(row, Alert) else "open"
    )
    db.add(
        Notification(
            kind="alert" if isinstance(row, Alert) else "outage",
            created=at or now(),
            entity_id=row.id,
            action=action,
            payload=payload,
        )
    )


def recent_unassigned(model, start, at, span):
    return model.outage_id.is_(None) & start.between(at - span, at)


def evaluate(factory, config, at=None):
    at = at or now()
    # Model loading and inference can be slow. Never hold the writer lock for them.
    predictions = {}
    with factory() as db:
        query = (
            select(Incident, InvestigationFeedback.prediction)
            .outerjoin(
                InvestigationFeedback, InvestigationFeedback.incident_id == Incident.id
            )
            .where(
                recent_unassigned(
                    Incident,
                    Incident.first_seen,
                    at,
                    timedelta(seconds=config.outage_window_seconds),
                )
            )
        )
        if not config.root_cause_ranker_enabled:
            query = query.where(InvestigationFeedback.incident_id.is_not(None))
        for row, saved in db.execute(query):
            predictions[row.id] = saved or prediction(
                db, row, config.root_cause_ranker_enabled
            )
    with factory.begin() as db:
        lock_write(db)
        active = {
            (r.service, r.objective): r
            for r in db.scalars(select(Alert).where(Alert.resolved.is_(None)))
        }
        for slo in db.scalars(select(SLO)):
            rows = samples(db, slo, at, max(config.slo_windows))
            for key, rates in signals(rows, slo, at, config):
                alert = active.get((slo.service, key))
                if alert is None:
                    if paging(rates):
                        alert = Alert(
                            service=slo.service, objective=key, started=at, rates=rates
                        )
                        db.add(alert)
                        emit(db, alert, "open", at)
                elif recovered(alert, rates, at, config.slo_resolve_hold_seconds):
                    alert.resolved = at
                    alert.rates = rates
                    emit(db, alert, "resolve", at)
                elif rates != alert.rates:
                    alert.rates = rates
                    emit(db, alert, "update", at)
        reconcile(db, config, at, lambda row: predictions.get(row.id))


def neighbors(graph):
    edges = {name: set() for name in graph}
    for name, deps in graph.items():
        for dep in deps:
            if dep != name:
                edges[name].add(dep)
                edges.setdefault(dep, set()).add(name)
    return edges


def origin(graph, services, rank):
    dependencies = {s for name in services for s in graph.get(name, ())}
    return rank or next((s for s in services if s in dependencies), services[0])


def reconcile(db, config, at, predictor):
    graph = {s.name: s.depends_on or [] for s in db.scalars(select(Service))}
    span = timedelta(seconds=config.outage_window_seconds)
    edges = neighbors(graph)
    active = select(Outage.id).where(Outage.resolved.is_(None))

    # Assigned rows still need status propagation after their joining window.
    def candidates(model, start):
        yield from db.scalars(
            select(model).where(recent_unassigned(model, start, at, span))
        )
        yield from db.scalars(select(model).where(model.outage_id.in_(active)))

    pending = {}
    assigned = {}

    def collect(row, key, start, name, status):
        member = dict(key=key, service=name, time=start.isoformat(), status=status)
        if isinstance(row, Alert):
            member["objective"] = row.objective
        if row.outage_id is None:
            pending.setdefault(name, []).append((member, row))
        else:
            assigned.setdefault(row.outage_id, []).append((member, row))

    for i in candidates(Incident, Incident.first_seen):
        collect(i, "incident:" + i.id, i.first_seen, i.service_name, i.status)
    for a in candidates(Alert, Alert.started):
        # Offline replay loads whole episodes, including future resolution times.
        firing = a.resolved is None or a.resolved > at
        if not firing and a.outage_id is None:
            continue
        collect(
            a,
            f"alert:{a.id}",
            a.started,
            a.service,
            "FIRING" if firing else "RESOLVED",
        )
    if not pending and not assigned:
        return

    def persist(group, additions):
        fresh = group is None
        if fresh:
            group = Outage(members=[], ranked=False)
        members = {m["key"]: m for m in group.members}
        rank = group.origin if group.ranked else None
        for member, row in additions:
            members[member["key"]] = member
            if not rank and isinstance(row, Incident) and row.outage_id is None:
                result = predictor(row)
                if result and result.get("services"):
                    rank = result["services"][0]["service_name"]
        timeline = sorted(members.values(), key=lambda m: (m["time"], m["key"]))
        if timeline == group.members:
            return
        group.members = timeline
        group.started = datetime.fromisoformat(timeline[0]["time"])
        group.ranked = bool(rank)
        group.origin = origin(graph, [m["service"] for m in timeline], rank)
        group.resolved = None
        if fresh:
            db.add(group)
        emit(db, group, "open" if fresh else "update", at)
        for _, row in additions:
            row.outage_id = group.id
        required = timeline
        if getattr(config, "slo_outage_alerts_only", False):
            required = [m for m in timeline if m["key"].startswith("alert:")]
        if required and all(m["status"] == "RESOLVED" for m in required):
            group.resolved = at
            emit(db, group, "resolve", at)

    # Expand through affected services only. Revisit earlier candidates when
    # a later bridge joins, without traversing any unaffected intermediate.
    def expand(services, earliest=datetime.min, latest=datetime.max):
        todo = list(services)
        visited = set()
        batch = []
        while todo:
            for name in edges.get(todo.pop(), ()):
                if name in visited or name not in pending:
                    continue
                visited.add(name)
                for member, row in pending.pop(name):
                    if earliest <= datetime.fromisoformat(member["time"]) <= latest:
                        batch.append((member, row))
                        todo.append(name)
                    else:
                        pending.setdefault(name, []).append((member, row))
        return sorted(batch, key=lambda pair: (pair[0]["time"], pair[0]["key"]))

    # Only open outages can acquire neighbours. A closed outage must not
    # reopen on background noise after its alert has cleared.
    groups = db.scalars(
        select(Outage)
        .where(Outage.resolved.is_(None))
        .order_by(Outage.started, Outage.id)
    )
    for group in groups:
        updates = assigned.get(group.id, [])
        if pending:
            updates.extend(
                expand(
                    {m["service"] for m in group.members},
                    datetime.fromisoformat(group.members[-1]["time"]) - span,
                    group.started + span,
                )
            )
        persist(group, updates)

    # expand reaches the seed again only through a distinct affected neighbour.
    seeds = [
        name
        for name, rows in pending.items()
        if any(isinstance(row, Alert) for _, row in rows)
    ]
    for seed in seeds:
        if seed in pending:
            batch = expand([seed])
            if batch:
                persist(None, batch)
