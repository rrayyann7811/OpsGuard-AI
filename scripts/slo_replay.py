"""Replay completed metric windows. Labels used only to score results."""

import json, sys
from collections import defaultdict, Counter
from datetime import datetime, timedelta, timezone
from statistics import median
from types import SimpleNamespace
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.config import Settings
from app.incidents import signature
from app.database import Base, build_engine
from app.models import Incident, Alert, Outage, Service
from app.observations import load, detect, request_windows
from app.slo import recovered, Targets, signals, paging, reconcile, emit

config = Settings(
    _env_file=None,
    slo_windows=(30, 10, 60, 20),
    slo_min_requests=100,
    slo_resolve_hold_seconds=30,
    outage_window_seconds=120,
)
targets = Targets(availability=99.9, latency_ms=500, latency_target=99)
graph = {
    "order-service": ["payment-service", "user-service"],
    "payment-service": ["order-service"],
}


def utc(t):
    return datetime.fromtimestamp(t, timezone.utc).replace(tzinfo=None)


def stamp(value):
    t = datetime.fromisoformat(value)
    return utc(t.timestamp()) if t.tzinfo else t


def replay(events, metrics, rank, observe=None, on_tick=None, *, hold_seconds=None):
    if hold_seconds is None:
        hold_seconds = config.slo_resolve_hold_seconds
    rows = defaultdict(list)
    pages = []
    changes = []
    for row, t in request_windows(events, metrics):
        service = row["service_name"]
        row["timestamp"] = utc(t)
        rows[service].append(SimpleNamespace(**row))
    for service, windows in rows.items():
        active = {}
        for w in windows:
            at = w.timestamp + timedelta(seconds=10)
            for key, rates in signals(windows, targets, at, config):
                if key in active:
                    if recovered(active[key], rates, at, hold_seconds):
                        changes.append((at, active.pop(key), "resolve", rates))
                    elif rates != active[key].rates:
                        changes.append((at, active[key], "update", rates))
                        active[key].rates = rates
                elif paging(rates):
                    pages.append(
                        Alert(started=at, service=service, objective=key, rates=rates)
                    )
                    active[key] = pages[-1]
                    changes.append((at, pages[-1], "open", rates))
    engine = build_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for s, deps in graph.items():
            db.add(Service(name=s, display_name=s, depends_on=deps))
        incidents = {}
        for e in events:
            s = e["service_name"]
            t = stamp(e["timestamp"])
            sig = signature(
                dict(
                    service_name=s,
                    error_type=e["error_type"],
                    error_message=e["message"],
                    stack_trace=e.get("stack_trace"),
                    endpoint=e.get("endpoint"),
                    http_status=e.get("http_status"),
                )
            )
            k = (s, e["error_type"], sig)
            incidents[k] = min(t, incidents.get(k, t))
        for (s, kind, sig), t in incidents.items():
            db.add(
                Incident(
                    service_name=s,
                    first_seen=t,
                    last_seen=t,
                    title=kind,
                    error_type=kind,
                    error_message=kind,
                    error_signature=sig,
                    severity="high",
                )
            )
        db.flush()
        starts = list(incidents.values()) + [a.started for a in pages]
        services = {s for s, _, _ in incidents} | {a.service for a in pages}
        if starts:
            # Only route transitions visible at this recording tick. A future
            # outage must not suppress an earlier standalone page retroactively.
            first = min(starts)
            interval = timedelta(seconds=30)

            def tick_for(t):
                return max(1, -((first - t) // interval))

            batches = defaultdict(list)
            for change in sorted(changes, key=lambda x: x[0]):
                batches[tick_for(change[0])].append(change)
            ticks = {tick_for(t) for t in starts} | set(batches)
            for tick in sorted(ticks):
                for at, page, action, rates in batches[tick]:
                    if action == "open":
                        db.add(page)
                    if action == "resolve":
                        page.resolved = at
                    page.rates = rates
                    emit(db, page, action, at)
                when = first + interval * tick
                db.flush()
                reconcile(
                    db,
                    config,
                    when,
                    lambda *_: {"services": [{"service_name": rank}]} if rank else None,
                )
                db.flush()
                if on_tick:
                    on_tick(db, when)
        if observe:
            observe(db)
        groups = list(db.scalars(select(Outage).order_by(Outage.started)))
        return (
            sorted(a.started for a in pages),
            len(groups),
            len(services),
            groups[0].origin if groups else None,
        )


if __name__ == "__main__":
    from training.anomaly.data import cases

    ranks = dict(json.loads(line) for line in open(sys.argv[1]))
    for part in ("test", "test_b"):
        stats = Counter()
        delay = defaultdict(list)
        for path, label in cases(part):
            events, metrics = load(path)
            rank = ranks.get(path.name)
            pages, n, count, origin = replay(events, metrics, rank)
            detected = detect(events, metrics)
            alerts = {
                "burn": pages,
                "detector": [] if detected is None else [utc(detected + 10)],
            }
            if label["scenario"] == "baseline":
                stats["baseline"] += 1
                stats["outage"] += bool(n)
                stats["episodes"] += len(pages)
                for key, times in alerts.items():
                    stats[key + " false"] += bool(times)
                continue
            stats["fault"] += 1
            stats["exactly_one"] += n == 1
            stats["no_alert"] += not n and not pages
            stats["alert_without_outage"] += bool(pages) and not n
            stats["multiple"] += n > 1
            assert not n or pages
            stats["one_service"] += count == 1
            stats["no_services"] += count == 0
            if count < 2:
                assert n == 0
            else:
                stats["multi"] += 1
                stats["multi_with_outage"] += bool(n)
                stats["rank_without_outage"] += (
                    not n and rank == label["root_cause_service"]
                )
                stats["origin"] += origin == label["root_cause_service"]
                stats["rank"] += rank == label["root_cause_service"]
            start = stamp(label["fault_start"])
            for key, times in alerts.items():
                stats[key + " any"] += bool(times)
                stats[key + " post"] += any(t >= start for t in times)
                stats[key + " early"] += bool(times and times[0] < start)
                if times and times[0] >= start:
                    delay[key].append((times[0] - start).total_seconds())
        print(part, stats, {k: (len(v), median(v)) for k, v in delay.items()})
