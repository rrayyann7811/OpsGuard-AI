"""Run the normal ASGI app, capturing every completed monitor check."""

import json
import sys

import uvicorn
from app import main
from app.models import Incident, Service
from app.correlation import suspects
from contextlib import asynccontextmanager
from sqlalchemy import select


class RecordingMonitor(main.ServiceMonitor):
    async def check(self, client, name, url):
        await super().check(client, name, url)
        with open("checks", "a") as stream:
            print(json.dumps(self.states[name]), file=stream)


@asynccontextmanager
async def recording_lifespan(app):
    async with main.lifespan(app):
        with app.state.factory.begin() as db:
            db.get(Service, "order-service").depends_on = [
                "user-service",
                "payment-service",
            ]
            db.get(Service, "payment-service").depends_on = ["order-service"]
        yield
    # The event queue has drained, including late deliveries.
    with app.state.factory() as db, open("correlations", "w") as stream:
        json.dump(
            {
                row.id: suspects(db, row, main.settings.change_lookback_minutes)
                for row in db.scalars(select(Incident))
            },
            stream,
        )


main.app.router.lifespan_context = recording_lifespan
main.ServiceMonitor = RecordingMonitor
uvicorn.run(
    main.app,
    host="127.0.0.1",
    port=int(sys.argv[1]),
    log_level="warning",
    access_log=False,
)
