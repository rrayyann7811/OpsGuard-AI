import hmac
import json
import socket
from datetime import timedelta
from unittest.mock import MagicMock, Mock
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
from app import notify, notify_http
from app.config import Settings
from app.database import initialize_database
from app.models import Channel, Delivery, Notification, Audit, now
from test_accounts import secure, signin
from test_incidents import api

url = "https://hooks.example.org/private-token-9999"
secret = "synthetic-signing-value-8888"


def config():
    return Settings(
        _env_file=None,
        notify_secret_key=Fernet.generate_key().decode(),
        public_url="https://ops.example.org",
    )


def channel(cfg, kind="webhook"):
    creds = {"endpoint": url, "secret": secret}
    return Channel(
        name=kind,
        kind=kind,
        enabled=True,
        created=now() - timedelta(days=1),
        credentials=notify.cipher(cfg).encrypt(notify.encode(creds)).decode(),
        rules=[r.model_dump() for r in notify.defaults(kind)],
    )


def note(at, action="open", kind="alert", objective="availability", id=1):
    member = dict(service="orders", objective=objective, rates=[20, 25, 7, 8])
    return Notification(
        created=at,
        kind=kind,
        action=action,
        entity_id=id,
        payload=member if kind == "alert" else dict(origin="orders", members=[member]),
    )


@pytest.fixture
def delivery(isolated_database):
    initialize_database(isolated_database)
    factory = sessionmaker(isolated_database)
    cfg = config()
    at = now()
    with factory.begin() as db:
        db.add_all([channel(cfg), note(at)])
    return factory, cfg, at


def test_signature_restart_retry(delivery):
    factory, cfg, at = delivery
    calls = []

    def transport(endpoint, body, headers, config):
        assert endpoint == url
        calls.append((body, headers))
        return (429, "120") if len(calls) == 1 else (200, None)

    notify.cycle(factory, cfg, at, transport)
    with factory() as db:
        d = db.scalars(select(Delivery)).one()
        assert d.attempts == 1 and d.next_at == at + timedelta(seconds=120)
    for offset in (119, 120, 121):
        notify.cycle(
            sessionmaker(factory.kw["bind"]),
            cfg,
            at + timedelta(seconds=offset),
            transport,
        )
    assert len(calls) == 2
    assert calls[0][1]["Idempotency-Key"] == calls[1][1]["Idempotency-Key"]
    body, headers = calls[1]
    assert (
        headers["X-OpsGuard-Signature"]
        == "sha256="
        + hmac.digest(
            secret.encode(), headers["X-OpsGuard-Timestamp"].encode() + body, "sha256"
        ).hex()
    )
    assert json.loads(body)["url"] == "https://ops.example.org/#slos"
    with factory() as db:
        assert db.scalars(select(Delivery)).one().status == "sent"
        assert db.scalars(select(Notification)).one().sent_at


def test_backoff_dead(delivery, caplog):
    factory, cfg, at = delivery
    cfg.notify_max_attempts = 3

    def fail(*args):
        raise OSError(url + secret)

    for attempt in range(1, 4):
        notify.cycle(factory, cfg, at, fail)
        with factory() as db:
            d = db.scalars(select(Delivery)).one()
            assert d.attempts == attempt and d.error == "Delivery failed"
            if attempt < 3:
                assert (
                    2 ** (attempt - 1) <= (d.next_at - at).total_seconds() <= 2**attempt
                )
                at = d.next_at
            else:
                assert d.status == "dead"
    assert secret not in caplog.text and url not in caplog.text


def test_routing_order_and_throttle(delivery):
    factory, cfg, at = delivery
    with factory.begin() as db:
        db.add_all(channel(cfg, k) for k in ("slack", "teams", "pagerduty"))
        db.add_all(
            [
                note(at, "update"),
                note(at, "update"),
                note(at, "resolve"),
                note(at, kind="outage"),
                note(at, "resolve", "outage"),
                note(at, objective="latency", id=2),
            ]
        )
    bodies = []

    def send(_, body, headers, config):
        bodies.append(json.loads(body))
        return 202, None

    notify.cycle(factory, cfg, at, send)
    assert len(bodies) == 23
    pages = [b for b in bodies if "dedup_key" in b]
    assert len(pages) == 5
    for key in ("alert:1", "outage:1"):
        actions = [p["event_action"] for p in pages if p["dedup_key"] == key]
        assert actions[0] == "trigger" and actions[-1] == "resolve"
    assert any("blocks" in b for b in bodies)
    assert any(
        b.get("attachments", [{"content": {}}])[0]["content"].get("type")
        == "AdaptiveCard"
        for b in bodies
    )
    assert notify.matches(
        [notify.Rule(services=["orders"], objectives=["availability"]).model_dump()],
        note(at),
    )
    assert not notify.matches(
        [notify.Rule(services=["orders"], objectives=["availability"]).model_dump()],
        note(at, objective="latency"),
    )


def test_admin_secrets(secure, caplog):
    client, factory, cfg = secure
    headers = signin(client)
    data = dict(name="hook", kind="webhook", endpoint=url, secret=secret)
    path = "/api/admin/channels"
    cfg.notify_secret_key = SecretStr("")
    assert client.post(path, headers=headers, json=data).status_code == 422
    cfg.notify_secret_key = config().notify_secret_key
    created = client.post(path, headers=headers, json=data)
    assert created.status_code == 200, created.text
    cid = created.json()["id"]
    endpoint = path + "/" + str(cid)
    update = client.patch(
        endpoint, headers=headers, json={"rules": [{"services": ["order-service"]}]}
    )
    assert update.status_code == 200
    assert client.post(endpoint + "/test", headers=headers).is_success
    response = client.get("/api/admin/notifications")
    assert response.json()["channels"][0]["hints"] == {
        "endpoint": "9999",
        "secret": "8888",
    }
    with factory() as db:
        stored = db.get(Channel, cid).credentials
        assert set(db.scalars(select(Audit.action))) >= {
            "channel.create",
            "channel.test",
            "channel.edit",
        }
    for value in (url, secret):
        assert (
            value
            not in created.text + update.text + response.text + stored + caplog.text
        )
    with pytest.raises(RuntimeError):
        notify.validate(factory, config())


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "::1",
        "::ffff:127.0.0.1",
        "fd00:ec2::254",
        "168.63.129.16",
        "100.100.100.200",
        "fe80::1",
        "64:ff9b::7f00:1",
    ],
)
def test_blocked(ip):
    with pytest.raises(notify_http.Blocked):
        notify_http.checked(ip, config())


def test_rebinding(monkeypatch):
    cfg = config()
    cfg.environment = "production"
    with pytest.raises(notify_http.Blocked):
        notify_http.target("http://example.org", cfg)
    cfg.notify_allow_cidrs = ["10.1.0.0/16"]
    assert str(notify_http.checked("10.1.0.8", cfg)) == "10.1.0.8"
    sock = Mock()
    sock.getpeername.return_value = ("127.0.0.1", 443)
    resolver = Mock(
        return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
    )
    monkeypatch.setattr(socket, "getaddrinfo", resolver)
    monkeypatch.setattr(socket, "socket", Mock(return_value=sock))
    with pytest.raises(notify_http.Blocked):
        notify_http.post(url, b"test", {}, cfg)
    resolver.assert_called_once()
    sock.connect.assert_called_once_with(("8.8.8.8", 443))
    sock.sendall.assert_not_called()
    sock.close.assert_called_once()


def test_redirect_and_response_are_ignored(monkeypatch):
    connection = MagicMock()
    response = connection.getresponse.return_value.__enter__.return_value
    response.status = 302
    response.getheader.return_value = None
    client = Mock(return_value=connection)
    monkeypatch.setattr(notify_http.http.client, "HTTPConnection", client)
    monkeypatch.setattr(notify_http, "connect", lambda *_: Mock())
    assert notify_http.post(url, b"test", {}, config()) == (302, None)
    connection.request.assert_called_once()
    response.read.assert_not_called()
    connection.close.assert_called_once()


def test_pause_and_rule_change_do_not_orphan_resolve(delivery):
    factory, cfg, at = delivery
    sent = []

    def send(_, body, headers, config):
        sent.append(json.loads(body)["action"])
        return 200, None

    notify.cycle(factory, cfg, at, send)
    with factory.begin() as db:
        c = db.scalar(select(Channel))
        c.rules = []
        c.enabled = False
        db.add(note(at, "resolve"))
        db.add(note(at, id=2))
    notify.cycle(factory, cfg, at, send)
    assert sent == ["open"]
    with factory.begin() as db:
        db.scalar(select(Channel)).enabled = True
    notify.cycle(factory, cfg, at, send)
    assert sent == ["open", "resolve"]


def test_update_after_interval_and_order(delivery):
    factory, cfg, at = delivery
    calls = []

    def send(_, body, headers, config):
        calls.append(json.loads(body)["action"])
        return (503, None) if len(calls) == 1 else (202, None)

    with factory.begin() as db:
        db.add(note(at, "update"))
    notify.cycle(factory, cfg, at, send)
    assert calls == ["open"]
    notify.cycle(factory, cfg, at + timedelta(seconds=5), send)
    assert calls == ["open", "open", "update"]
    later = at + timedelta(minutes=16)
    with factory.begin() as db:
        db.add(note(later, "update"))
    notify.cycle(factory, cfg, later, send)
    assert calls[-2:] == ["update", "update"]


def test_https_and_metadata_never_overridden():
    cfg = config()
    cfg.notify_allow_cidrs = ["0.0.0.0/0", "::/0"]
    for ip in ("169.254.169.254", "fd00:ec2::254", "100.100.100.200"):
        with pytest.raises(notify_http.Blocked):
            notify_http.checked(ip, cfg)
    for address in (
        "ftp://example.org",
        "https://user@example.org",
        "https://example.org/#token",
        "https://example.org/\n",
    ):
        with pytest.raises(notify_http.Blocked):
            notify_http.target(address, cfg)


def test_retry_after_covers_new_work(delivery):
    factory, cfg, at = delivery
    calls = []

    def limited(*args):
        calls.append(1)
        return 429, "90"

    notify.cycle(factory, cfg, at, limited)
    with factory.begin() as db:
        db.add(note(at, id=3))
    notify.cycle(factory, cfg, at + timedelta(seconds=60), limited)
    assert len(calls) == 1


@pytest.mark.parametrize("late_join", [False, True])
def test_page_transfers_to_outage_and_resolves_only_with_group(
    isolated_database, late_join
):
    from app.models import Alert, Outage, Service, Incident
    from app.slo import emit, reconcile

    initialize_database(isolated_database)
    factory = sessionmaker(isolated_database)
    cfg = config()
    t = now()
    requests = []

    def receiver(_, body, headers, config):
        requests.append(json.loads(body))
        return 202, None

    def drain(at):
        notify.cycle(sessionmaker(isolated_database), cfg, at, receiver)

    with factory.begin() as db:
        db.add_all(
            [
                channel(cfg, "pagerduty"),
                channel(cfg, "slack"),
                Service(name="orders", display_name="orders", depends_on=["db"]),
                Service(name="db", display_name="db"),
            ]
        )
        first = Alert(
            service="orders", objective="availability", started=t, rates=[20] * 4
        )
        db.add(first)
        emit(db, first, "open", t)
        first_id = first.id
    if late_join:
        drain(t)
    at = t + timedelta(seconds=20)
    with factory.begin() as db:
        second = Alert(
            service="db", objective="availability", started=at, rates=[18] * 4
        )
        incident = Incident(
            service_name="db",
            first_seen=at,
            last_seen=at,
            title="slow",
            error_signature="slow",
            error_type="timeout",
            error_message="slow",
            severity="high",
        )
        db.add_all([second, incident])
        emit(db, second, "open", at)
        reconcile(db, cfg, at, lambda _: None)
        outage = db.scalars(select(Outage)).one()
        key = f"alert:{first_id}" if late_join else f"outage:{outage.id}"
    drain(at)
    at += timedelta(seconds=30)
    with factory.begin() as db:
        for a in db.scalars(select(Alert)):
            a.resolved = at
            emit(db, a, "resolve", at)
        reconcile(db, cfg, at, lambda _: None)
    drain(at)
    assert not any(r.get("event_action") == "resolve" for r in requests)
    assert len([r for r in requests if "blocks" in r and "alert" in r["text"]]) == 4
    at += timedelta(seconds=30)
    with factory.begin() as db:
        db.scalar(select(Incident)).status = "RESOLVED"
        db.flush()
        reconcile(db, cfg, at, lambda _: None)
    drain(at)
    drain(at + timedelta(minutes=1))
    pages = [r for r in requests if "dedup_key" in r]
    assert {r["dedup_key"] for r in pages} == {key}
    assert [p["event_action"] for p in pages].count("resolve") == 1
    assert pages[-1]["event_action"] == "resolve"
    assert any("outage" in p.get("payload", {}).get("summary", "") for p in pages)


def test_replay_counts_flaps_per_service_objective(isolated_database):
    import runpy
    from pathlib import Path
    from app.models import Alert

    count = runpy.run_path(
        str(Path(__file__).resolve().parents[2] / "scripts/notify_replay.py")
    )["count"]
    initialize_database(isolated_database)
    factory = sessionmaker(isolated_database)
    t = now()
    with factory.begin() as db:
        for service, objective, minute in [
            ("a", "availability", 0),
            ("a", "latency", 2),
            ("b", "availability", 3),
            ("a", "availability", 16),
            ("a", "availability", 33),
        ]:
            start = t + timedelta(minutes=minute)
            db.add(
                Alert(
                    service=service,
                    objective=objective,
                    started=start,
                    resolved=start + timedelta(minutes=1),
                    rates=[10] * 4,
                )
            )
        db.flush()
        assert count(db)["flaps"] == 1


def test_two_preexisting_pages_join_via_late_bridge(isolated_database):
    from app.models import Alert, Incident, Service
    from app.slo import emit, reconcile

    initialize_database(isolated_database)
    factory = sessionmaker(isolated_database)
    cfg = config()
    t = now()
    calls = []

    def receiver(_, body, headers, cfg):
        data = json.loads(body)
        calls.append((data["dedup_key"], data["event_action"]))
        return 202, None

    def tick(delta):
        stamp = t + timedelta(seconds=delta)
        with factory.begin() as db:
            reconcile(db, cfg, stamp, lambda _: None)
        notify.cycle(factory, cfg, stamp, receiver)

    with factory.begin() as db:
        db.add(channel(cfg, "pagerduty"))
        db.add(Service(name="bridge", display_name="bridge", depends_on=["a", "b"]))
        for service in ["a", "b"]:
            alert = Alert(
                service=service, objective="availability", rates=[20] * 4, started=t
            )
            db.add(alert)
            emit(db, alert, "open", t)
    tick(0)
    keys = {key for key, action in calls}
    assert len(keys) == 2
    with factory.begin() as db:
        db.add(
            Incident(
                service_name="bridge",
                first_seen=t,
                last_seen=t,
                title="error",
                severity="high",
                error_signature="x",
                error_type="Error",
                error_message="error",
            )
        )
    tick(30)
    assert calls[-1] == calls[0]
    with factory.begin() as db:
        for a in db.scalars(select(Alert)):
            a.resolved = t + timedelta(seconds=60)
            emit(db, a, "resolve", a.resolved)
    tick(60)
    assert all(action == "trigger" for _, action in calls)
    with factory.begin() as db:
        assert db.scalar(select(Delivery).where(Delivery.status == "held"))
        db.scalar(select(Incident)).status = "RESOLVED"
    tick(90)
    assert sorted(k for k, action in calls if action == "resolve") == sorted(keys)


def test_failed_trigger_blocks_handoff_and_resolve(isolated_database):
    from app.models import Alert, Outage
    from app.slo import emit

    initialize_database(isolated_database)
    factory = sessionmaker(isolated_database)
    cfg = config()
    t = now()
    calls = []

    def receiver(_, body, headers, cfg):
        calls.append(json.loads(body))
        return (503, None) if len(calls) == 1 else (202, None)

    with factory.begin() as db:
        db.add(channel(cfg, "pagerduty"))
        a = Alert(service="orders", objective="availability", rates=[20] * 4, started=t)
        db.add(a)
        emit(db, a, "open", t)
    notify.cycle(factory, cfg, t, receiver)
    with factory.begin() as db:
        a = db.scalar(select(Alert))
        g = Outage(
            started=t,
            origin="orders",
            ranked=False,
            members=[
                dict(key=f"alert:{a.id}", service="orders", objective="availability"),
                dict(key="incident:1", service="other"),
            ],
        )
        db.add(g)
        emit(db, g, "open", t)
        a.outage_id = g.id
        a.resolved = t
        emit(db, a, "resolve", t)
        g.resolved = t
        emit(db, g, "resolve", t)
    notify.cycle(factory, cfg, t, receiver)
    assert len(calls) == 1
    notify.cycle(
        sessionmaker(isolated_database), cfg, t + timedelta(seconds=5), receiver
    )
    assert len({p["dedup_key"] for p in calls}) == 1
    assert [p["event_action"] for p in calls] == [
        "trigger",
        "trigger",
        "trigger",
        "resolve",
    ]


def test_idle_poll_never_commits(isolated_database):
    from sqlalchemy import event

    initialize_database(isolated_database)
    factory = sessionmaker(isolated_database)
    cfg = config()
    commits = []
    event.listen(isolated_database, "commit", lambda _: commits.append(True))
    notify.cycle(factory, cfg)
    assert not commits
    with factory.begin() as db:
        db.add(channel(cfg))
    commits.clear()
    notify.cycle(factory, cfg)
    assert not commits


def test_pause_limit(delivery, monkeypatch):
    from email.utils import format_datetime
    from datetime import timezone

    factory, cfg, at = delivery
    assert (
        notify.retry_after(
            format_datetime((at + timedelta(days=1)).replace(tzinfo=timezone.utc)), at
        )
        == 900
    )
    notify.cycle(factory, cfg, at, lambda *_: (429, "31536000"))
    until = at + timedelta(minutes=15)
    with factory() as db:
        c = db.scalar(select(Channel))
        assert c.retry_at == db.scalar(select(Delivery.next_at)) == until
        assert notify.public(c, cfg)["paused_until"] == until.replace(
            tzinfo=timezone.utc
        )
        monkeypatch.setattr(notify, "now", lambda: until)
        assert notify.public(c, cfg)["paused_until"] is None


def test_rotate(delivery, monkeypatch):
    from app import notify_cli
    from cryptography.fernet import InvalidToken

    factory, old, _ = delivery
    cfg = config()
    cfg.notify_secret_key_previous = old.notify_secret_key
    with factory.begin() as db:
        disabled = channel(cfg, "slack")
        disabled.enabled = False
        db.add(disabled)
        Fernet(cfg.notify_secret_key.get_secret_value().encode()).decrypt(
            disabled.credentials.encode()
        )
    with pytest.raises(InvalidToken):
        notify_cli.rotate(factory, config(), "test")
    monkeypatch.setattr(notify_cli, "SessionLocal", factory)
    monkeypatch.setattr(notify_cli, "get_settings", lambda: cfg)
    monkeypatch.setattr("sys.argv", ["notify_cli", "rotate-key"])
    notify_cli.main()
    cfg.notify_secret_key_previous = SecretStr("")
    with factory() as db:
        assert (
            len(
                db.scalars(
                    select(Audit).where(Audit.action == "channel.rotate-key")
                ).all()
            )
            == 2
        )
        for c in db.scalars(select(Channel)):
            assert notify.decrypt(c, cfg)["endpoint"] == url
            with pytest.raises(InvalidToken):
                notify.decrypt(c, old)
