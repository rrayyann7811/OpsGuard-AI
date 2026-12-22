"""Count default fan-out on test_b. No endpoints, real credentials or HTTP."""

import json, sys
from datetime import datetime
from collections import Counter
from sqlalchemy import select
from app.models import Channel, Delivery, Notification
from app.notify import defaults, route
from app.observations import load
from scripts.slo_replay import replay, config
from training.anomaly.data import cases


def count(db):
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
    route(db, datetime.now(), config)
    return Counter(
        db.execute(
            select(Channel.kind, Notification.action)
            .select_from(Delivery)
            .join(Channel)
            .join(Notification, Notification.id == Delivery.notification_id)
        ).all()
    )


if __name__ == "__main__":
    with open(sys.argv[1]) as fh:
        ranks = dict(json.loads(line) for line in fh)
    totals = {"fault": Counter(), "baseline": Counter()}
    for path, label in cases("test_b"):
        stats = totals["baseline" if label["scenario"] == "baseline" else "fault"]
        stats["runs"] += 1

        def observe(db):
            result = count(db)
            stats.update(result)
            stats["paged"] += bool(result["pagerduty", "open"])
            stats["chat"] += bool(result["slack", "open"])

        replay(*load(path), ranks.get(path.name), observe)
    print(totals)
