"""Count default fan-out on test_b. No endpoints, real credentials or HTTP."""

import argparse, json
from datetime import datetime, timedelta
from collections import Counter
from sqlalchemy import select
from app.models import Alert, Channel, Delivery, Notification
from app.notify import defaults, route
from app.observations import load
from scripts.slo_replay import replay, config


def dispatch(db, at):
    if db.scalar(select(Channel.id).limit(1)) is None:
        install(db)
    route(db, at, config)


def install(db):
    for kind in ("pagerduty", "slack", "teams"):
        db.add(
            Channel(
                name=kind,
                kind=kind,
                created=datetime(1970, 1, 1),
                enabled=True,
                credentials="",
                rules=[r.model_dump() for r in defaults(kind)],
            )
        )
    db.flush()


def count(db):
    stats = Counter()
    keys = set()
    for kind, action, key in db.execute(
        select(Channel.kind, Notification.action, Delivery.page_key)
        .select_from(Delivery)
        .join(Channel)
        .join(Notification, Notification.id == Delivery.notification_id)
    ):
        stats[kind, action] += 1
        if kind == "pagerduty" and action == "open":
            keys.add(key)
    stats["pages"] = len(keys)
    stats["paged"] = bool(keys)
    stats["before"] = sum(
        n.kind == "outage" or n.payload.get("objective") == "availability"
        for n in db.scalars(select(Notification).where(Notification.action == "open"))
    )
    previous = {}
    for row in db.scalars(select(Alert).order_by(Alert.started, Alert.id)):
        identity = row.service, row.objective
        resolved = previous.get(identity)
        if resolved and timedelta(0) <= row.started - resolved <= timedelta(minutes=15):
            stats["flaps"] += 1
            stats["flapping_runs"] = 1
            stats["flaps", row.objective] += 1
        previous[identity] = row.resolved
        if row.objective == "availability":
            stats["linked" if row.outage_id else "standalone"] += 1
    return stats


if __name__ == "__main__":
    from training.anomaly.data import cases

    parser = argparse.ArgumentParser()
    parser.add_argument("ranks")
    parser.add_argument(
        "--hold-seconds", type=int, default=config.slo_resolve_hold_seconds
    )
    args = parser.parse_args()
    if args.hold_seconds < 0:
        parser.error("hold must be nonnegative")
    with open(args.ranks) as fh:
        ranks = dict(json.loads(line) for line in fh)
    totals = {"fault": Counter(), "baseline": Counter()}
    for path, label in cases("test_b"):
        stats = totals["baseline" if label["scenario"] == "baseline" else "fault"]
        stats["runs"] += 1

        def observe(db):
            result = count(db)
            stats.update(result)
            stats["chat"] += bool(result["slack", "open"])

        replay(
            *load(path),
            ranks.get(path.name),
            observe,
            dispatch,
            hold_seconds=args.hold_seconds
        )
    print(totals)
