from datetime import datetime, timedelta
from decimal import Decimal
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field
from sqlalchemy import select, func, case, or_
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
    availability: float = Field(gt=0, lt=100)
    latency_ms: float = Field(gt=0, allow_inf_nan=False)
    latency_target: float = Field(gt=0, lt=100)


def configure(db, name, body, actor):
    lock_write(db)
    if not db.get(Service, name):
        raise ValueError("Unknown service")
    db.merge(SLO(service=name, **body.model_dump()))
    audit(db, actor, "slo.set", name)
    return body.model_dump()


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
            rates.append(rate if n >= config.slo_min_requests else None)
        yield key, rates


def paging(rates, factor=1):
    return any(
        all(x is not None and x > limit * factor for x in pair)
        for pair, limit in ((rates[:2], 14.4), (rates[2:], 6))
    )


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


@router.get("/outages")
def outages(db=Depends(get_db)):
    return dict(items=db.scalars(select(Outage).order_by(Outage.started.desc())).all())


def emit(db, row, action):
    db.flush()
    payload = jsonable_encoder(row)
    payload["state"] = (
        "resolved" if row.resolved else "firing" if isinstance(row, Alert) else "open"
    )
    db.add(
        Notification(
            kind="alert" if isinstance(row, Alert) else "outage",
            entity_id=row.id,
            action=action,
            payload=payload,
        )
    )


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
            .where(Incident.outage_id.is_(None))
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
                        emit(db, alert, "open")
                elif not paging(rates, 0.8):
                    alert.resolved = at
                    alert.rates = rates
                    emit(db, alert, "resolve")
                elif rates != alert.rates:
                    alert.rates = rates
                    emit(db, alert, "update")
        reconcile(db, config, at, lambda row: predictions.get(row.id))


def component(graph, name):
    seen = {name}
    todo = [name]
    while todo:
        node = todo.pop()
        for other in set(graph.get(node, ())) | {
            s for s, deps in graph.items() if node in deps
        }:
            if other not in seen:
                seen.add(other)
                todo.append(other)
    return seen


def origin(graph, services, rank):
    dependencies = {s for name in services for s in graph.get(name, ())}
    return rank or next((s for s in services if s in dependencies), services[0])


def reconcile(db, config, at, predictor):
    graph = {s.name: s.depends_on or [] for s in db.scalars(select(Service))}
    # Closed members need one final pass while their outage is open.
    active = select(Outage.id).where(Outage.resolved.is_(None))
    pending = {}
    for i in db.scalars(
        select(Incident).where(
            or_(
                Incident.outage_id.is_(None),
                Incident.status != "RESOLVED",
                Incident.outage_id.in_(active),
            )
        )
    ):
        pending["incident:" + i.id] = (i.first_seen, i.service_name, i.status, i)
    for a in db.scalars(
        select(Alert).where(
            or_(
                Alert.outage_id.is_(None),
                Alert.resolved.is_(None),
                Alert.outage_id.in_(active),
            )
        )
    ):
        pending[f"alert:{a.id}"] = (
            a.started,
            a.service,
            "RESOLVED" if a.resolved else "FIRING",
            a,
        )
    if not pending:
        return
    ids = {row.outage_id for _, _, _, row in pending.values() if row.outage_id}
    fresh_starts = [t for t, _, _, row in pending.values() if not row.outage_id]
    filters = [Outage.resolved.is_(None)]
    if fresh_starts:
        span = timedelta(seconds=config.outage_window_seconds)
        filters.append(
            Outage.started.between(min(fresh_starts) - span, max(fresh_starts) + span)
        )
    groups = list(
        db.scalars(select(Outage).where(or_(*filters)).order_by(Outage.started))
    )
    assigned = {g.id: g for g in groups}
    for missing in ids - assigned.keys():
        assigned[missing] = db.get(Outage, missing)
        groups.append(assigned[missing])
    for key, (start, name, status, row) in sorted(
        pending.items(), key=lambda x: x[1][0]
    ):
        g = assigned.get(row.outage_id)
        if g:
            if any(m["key"] == key and m["status"] == status for m in g.members):
                continue
        else:
            connected = component(graph, name)
            g = next(
                (
                    x
                    for x in groups
                    if x.members[0]["service"] in connected
                    and max(start, datetime.fromisoformat(x.members[-1]["time"]))
                    - min(start, x.started)
                    <= timedelta(seconds=config.outage_window_seconds)
                ),
                None,
            )
        fresh = g is None
        if fresh:
            g = Outage(started=start, members=[], ranked=False)
            groups.append(g)
        member = dict(key=key, service=name, time=start.isoformat(), status=status)
        if isinstance(row, Alert):
            member["objective"] = row.objective
        g.members = sorted(
            [m for m in g.members if m["key"] != key] + [member],
            key=lambda m: m["time"],
        )
        g.started = min(start, g.started)
        rank = g.origin if g.ranked else None
        if not rank and isinstance(row, Incident):
            result = predictor(row)
            if result and result.get("services"):
                rank = result["services"][0]["service_name"]
                g.ranked = True
        g.origin = origin(graph, [m["service"] for m in g.members], rank)
        g.resolved = None
        if fresh:
            db.add(g)
        emit(db, g, "open" if fresh else "update")
        row.outage_id = g.id
    for g in groups:
        if not g.resolved and all(m["status"] == "RESOLVED" for m in g.members):
            g.resolved = at
            emit(db, g, "resolve")
