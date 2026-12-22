"""Local-only outage drill. Reserve a port without listening for five minutes."""

import json
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
from app.config import Settings
from app.database import build_engine, initialize_database
from app.models import Delivery, Notification, Channel, now
from app.notify import cycle, defaults, encode, cipher
from app.notify_http import post


def run(seconds=300):
    received = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["content-length"])))
            assert time.monotonic() - start >= seconds
            received.append((self.headers["Idempotency-Key"], data))
            self.send_response(202)
            self.end_headers()

        def log_message(self, *args):
            pass

    with HTTPServer(
        ("127.0.0.1", 0), Receiver, bind_and_activate=False
    ) as server, TemporaryDirectory() as folder:
        server.server_bind()
        url = "http://127.0.0.1:" + str(server.server_port) + "/test"

        def local(_, body, headers, config):
            return post(url, body, headers, config)

        cfg = Settings(
            _env_file=None,
            environment="development",
            notify_secret_key=Fernet.generate_key().decode(),
            notify_allow_cidrs=["127.0.0.1/32"],
            notify_max_attempts=12,
        )
        engine = build_engine("sqlite:///" + str(Path(folder) / "drill.db"))
        initialize_database(engine)
        factory = sessionmaker(engine)
        with factory.begin() as db:
            for kind in ("slack", "teams", "pagerduty", "webhook"):
                db.add(
                    Channel(
                        name=kind,
                        kind=kind,
                        created=now(),
                        enabled=True,
                        rules=[r.model_dump() for r in defaults(kind)],
                        credentials=cipher(cfg)
                        .encrypt(encode({"secret": "test-only", "endpoint": url}))
                        .decode(),
                    )
                )
            for kind in ("alert", "outage"):
                for action in ("open", "update", "resolve"):
                    member = dict(
                        service="orders", objective="availability", rates=[15] * 4
                    )
                    db.add(
                        Notification(
                            kind=kind,
                            entity_id=1,
                            action=action,
                            payload=(
                                member
                                if kind == "alert"
                                else dict(origin="orders", members=[member])
                            ),
                        )
                    )
        start = time.monotonic()

        def recover():
            time.sleep(seconds)
            print(
                "Listener down for",
                round(time.monotonic() - start, 1),
                "seconds",
                flush=True,
            )
            server.server_activate()
            server.serve_forever()

        threading.Thread(target=recover, daemon=True).start()
        cycle(factory, cfg, transport=local)
        with factory() as db:
            rows = db.scalars(select(Delivery)).all()
            print(
                "Initial",
                Counter((r.status, r.attempts, r.error) for r in rows),
                flush=True,
            )
            assert len(rows) == 24
            assert sum(r.attempts for r in rows) >= 8
        while len(received) < 24 and time.monotonic() - start < seconds + 900:
            cycle(factory, cfg, transport=local)
            time.sleep(1)
        engine.dispose()
        cycle(sessionmaker(engine), cfg, transport=local)
        server.shutdown()
        with factory() as db:
            assert all(d.status == "sent" for d in db.scalars(select(Delivery)))
        assert len(set(k for k, _ in received)) == len(received) == 24
        active = set()
        for _, body in received:
            if body.get("event_action") == "trigger":
                active.add(body["dedup_key"])
            elif body.get("event_action") == "resolve":
                active.remove(body["dedup_key"])
        assert not active
        print(
            round(time.monotonic() - start, 1),
            "seconds total",
            len(received),
            "unique",
            Counter(b.get("event_action") for _, b in received),
        )
        engine.dispose()


if __name__ == "__main__":
    run()
