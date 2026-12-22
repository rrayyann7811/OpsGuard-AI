from datetime import timedelta
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
import pytest
from app.models import (
    Alert,
    Audit,
    Incident,
    Notification,
    Outage,
    RequestMetric,
    Service,
    User,
    now,
)
from app.slo import burn, paging, evaluate, configure, Targets
from test_incidents import api, post, event
from test_accounts import secure, signin

targets = Targets(availability=99.9, latency_ms=500, latency_target=99)
name = "payment-service"


def window(t, n=100, bad=2, p95=500):
    return RequestMetric(
        service_name=name,
        timestamp=t,
        seconds=10,
        requests=n,
        count_5xx=bad,
        p95_ms=p95,
        request_rate=n / 10,
        error_rate=bad / n,
    )


def test_burn():
    rows = [window(now()), window(now(), 900, 0, 50)]
    assert burn(rows, 99.9)[1] == pytest.approx(2)
    assert burn(rows, 99, 500) == (1000, 50)
    assert burn([window(now(), 1000, 6)], 99.9)[1] == 6
    assert not paging([14.4, 15, 6, 7])
    assert not paging([20, 1, 1, 20])
    assert paging([15, 15, None, None])
    assert paging([None, None, 7, 7])
    assert paging([None, None, 5, 5], 0.8)


def test_restart(api):
    client, factory, settings = api
    t = now()
    settings.slo_windows = (30, 10, 60, 20)
    with factory.begin() as db:
        configure(db, name, targets, "test")
        db.add(window(t, 99))
    evaluate(factory, settings, t + timedelta(seconds=10))
    with factory() as db:
        assert not db.scalar(select(Alert))
    with factory.begin() as db:
        db.add(window(t + timedelta(seconds=10)))
    for delta in (20, 20, 80, 80, 380, 380):
        evaluate(
            sessionmaker(bind=factory.kw["bind"]),
            settings,
            t + timedelta(seconds=delta),
        )
    with factory() as db:
        alerts = db.scalars(select(Alert)).all()
        assert len(alerts) == 2 and all(a.resolved for a in alerts)
        assert not db.scalar(select(Outage))
        assert (
            len(
                db.scalars(
                    select(Notification).where(Notification.kind == "alert")
                ).all()
            )
            == 6
        )
        assert (
            db.scalars(
                select(Notification.action)
                .where(Notification.kind == "outage")
                .order_by(Notification.id)
            ).all()
            == []
        )


def test_connected_noise_needs_firing_alert(api):
    client, factory, settings = api
    with factory.begin() as db:
        db.get(Service, "order-service").depends_on = [name]
    for s in ("order-service", name, "user-service"):
        post(client, dict(event(), service_name=s))
    t = now()
    evaluate(factory, settings, t)
    with factory.begin() as db:
        assert not db.scalar(select(Outage))
        assert not db.scalar(select(Notification))
        assert all(i.outage_id is None for i in db.scalars(select(Incident)))
        configure(db, name, targets, "test")
        db.add(window(t, p95=100))
    for delta in (30, 60):
        evaluate(factory, settings, t + timedelta(seconds=delta))
    items = client.get("/api/outages").json()["items"]
    assert len(items) == 1
    group = items[0]
    assert group["origin"] == name
    assert {m["service"] for m in group["members"]} == {name, "order-service"}
    with factory() as db:
        assert (
            db.scalar(
                select(Incident).where(Incident.service_name == "user-service")
            ).outage_id
            is None
        )
        notice = db.scalars(
            select(Notification).where(Notification.kind == "outage")
        ).one()
        assert notice.action == "open"
        assert len(notice.payload["members"]) == 3
        assert any(m["status"] == "FIRING" for m in notice.payload["members"])


def test_resolved_alert_cannot_seed_late_neighbour(api):
    client, factory, settings = api
    settings.slo_windows = (30, 10, 60, 20)
    settings.slo_resolve_hold_seconds = 0
    post(client)
    t = now()
    with factory.begin() as db:
        configure(db, name, targets, "test")
        db.get(Service, "order-service").depends_on = [name]
        db.add(window(t, p95=100))
    evaluate(factory, settings, t + timedelta(seconds=10))
    evaluate(factory, settings, t + timedelta(seconds=40))
    with factory() as db:
        assert db.scalars(select(Alert)).one().resolved == t + timedelta(seconds=40)
    post(
        client,
        dict(
            event(),
            service_name="order-service",
            timestamp=(t + timedelta(seconds=45)).isoformat() + "Z",
        ),
    )
    evaluate(factory, settings, t + timedelta(seconds=60))
    with factory() as db:
        assert not db.scalar(select(Outage))
        assert all(i.outage_id is None for i in db.scalars(select(Incident)))
        assert db.execute(
            select(Notification.kind, Notification.action).order_by(Notification.id)
        ).all() == [("alert", "open"), ("alert", "resolve")]


def test_admin(secure):
    client, factory, _ = secure

    def edit():
        return client.put(
            "/api/slos/" + name, headers=signin(client), json=targets.model_dump()
        )

    assert edit().is_success
    with factory.begin() as db:
        assert db.scalar(select(Audit).where(Audit.action == "slo.set")).target == name
        db.get(User, "admin@example.org").role = "viewer"
    assert edit().status_code == 403
    assert client.get("/api/slos").is_success
    assert client.get("/api/outages").is_success


def test_cli_budget(api, monkeypatch):
    from app import services_cli

    client, factory, _ = api
    monkeypatch.setattr(services_cli, "SessionLocal", factory)
    monkeypatch.setattr(
        "sys.argv",
        [
            "services_cli",
            "slo",
            "set",
            name,
            "--availability",
            "99.9",
            "--latency-ms",
            "500",
            "--latency-target",
            "99",
        ],
    )
    services_cli.main()
    with factory.begin() as db:
        db.add(window(now() - timedelta(seconds=20), 1000, 1, 499))
    item = next(
        x for x in client.get("/api/slos").json()["items"] if x["service"] == name
    )
    assert item["availability"]["remaining"] == pytest.approx(0)
    assert item["latency"]["remaining"] == 100


def test_outage_link_and_boundary(api, monkeypatch):
    client, factory, settings = api
    settings.root_cause_ranker_enabled = True
    monkeypatch.setattr(
        "app.slo.prediction",
        lambda *_: {"services": [{"service_name": "order-service"}]},
    )
    with factory.begin() as db:
        db.get(Service, "order-service").depends_on = [name]
    uid = post(client)["incident"]["id"]
    evaluate(factory, settings)
    with factory() as db:
        t = db.get(Incident, uid).first_seen
        assert not db.scalar(select(Outage))
        assert not db.scalar(select(Notification))
    with factory.begin() as db:
        db.add(
            Alert(
                service="order-service",
                started=t + timedelta(seconds=120),
                rates=[20] * 4,
                objective="latency",
            )
        )
    evaluate(factory, settings, t + timedelta(seconds=120))
    g = client.get("/api/outages").json()["items"][0]
    assert g["origin"] == "order-service" and g["ranked"]
    settings.root_cause_ranker_enabled = False
    assert (
        client.get("/api/incidents/" + uid).json()["incident"]["outage_id"] == g["id"]
    )
    with factory.begin() as db:
        notice = db.scalars(select(Notification)).one()
        assert notice.action == "open" and len(notice.payload["members"]) == 2
        db.get(Incident, uid).status = "RESOLVED"
        db.scalar(select(Alert)).resolved = t + timedelta(seconds=150)
    for delta in (150, 180):
        evaluate(factory, settings, t + timedelta(seconds=delta))
    with factory() as db:
        assert db.scalars(
            select(Notification.action).order_by(Notification.id)
        ).all() == ["open", "update", "resolve"]


def test_expired_unassigned_never_scored_or_linked(api, monkeypatch):
    client, factory, settings = api
    settings.root_cause_ranker_enabled = True
    seen = []
    monkeypatch.setattr(
        "app.slo.prediction", lambda db, row, enabled: seen.append(row.id)
    )
    uid = post(client)["incident"]["id"]
    other = post(client, dict(event(), service_name="order-service"))["incident"]["id"]
    t = now()
    with factory.begin() as db:
        db.get(Service, "order-service").depends_on = [name]
        db.get(Incident, uid).first_seen = t - timedelta(seconds=121)
    evaluate(factory, settings, t)
    evaluate(factory, settings, t + timedelta(seconds=150))
    assert seen == [other]
    with factory() as db:
        assert not db.scalar(select(Outage))
        assert not db.scalar(select(Notification))


def test_chain_requires_affected_intermediates(api):
    _, factory, settings = api
    t = now()
    with factory.begin() as db:
        db.add(Alert(service="a", started=t, rates=[20] * 4, objective="availability"))
        for name, deps in zip("abcd", [["b"], ["c"], ["d"], []]):
            db.add(Service(name=name, display_name=name, depends_on=deps))

    def add(names):
        with factory.begin() as db:
            for s in names:
                db.add(
                    Incident(
                        service_name=s,
                        first_seen=t,
                        last_seen=t,
                        title=s,
                        severity="high",
                        error_signature=s,
                        error_type=s,
                        error_message=s,
                    )
                )
        evaluate(factory, settings, t)

    add("ad")
    with factory() as db:
        assert not db.scalar(select(Outage))
        assert not db.scalar(select(Notification))
    add("b")
    with factory() as db:
        assert {m["service"] for m in db.scalars(select(Outage)).one().members} == {
            "a",
            "b",
        }
        assert (
            db.scalar(select(Incident).where(Incident.service_name == "d")).outage_id
            is None
        )
    add("c")
    with factory() as db:
        assert {m["service"] for m in db.scalars(select(Outage)).one().members} == set(
            "abcd"
        )
        assert db.scalars(
            select(Notification.action).order_by(Notification.id)
        ).all() == ["open", "update"]


def test_replay_counts_distinct_services_in_run_time():
    import runpy
    from pathlib import Path

    replay = runpy.run_path(
        str(Path(__file__).resolve().parents[2] / "scripts/slo_replay.py")
    )["replay"]
    row = dict(
        service_name=name,
        timestamp="2020-01-01T00:00:00Z",
        message="failed",
        error_type="Error",
    )
    events = [row, dict(row, message="timeout")]
    assert replay(events, [], name) == ([], 0, 1, None)
    events.append(
        dict(row, service_name="order-service", timestamp="2020-01-01T00:02:00Z")
    )
    assert replay(events, [], name) == ([], 0, 2, None)
    metrics = [
        dict(
            service_name=name,
            timestamp="2020-01-01T00:01:50Z",
            seconds=10,
            requests=100,
            count_5xx=2,
            p95_ms=100,
        )
    ]
    # The alert resolves at 00:02:10, after the 00:02:00 grouping tick.
    metrics.append(
        dict(metrics[0], timestamp="2020-01-01T00:02:00Z", count_5xx=0, requests=1000)
    )
    assert replay(events, metrics, name)[1:] == (1, 2, name)
    events[-1]["timestamp"] = "2020-01-01T00:02:15Z"
    assert replay(events, metrics, name, hold_seconds=0)[1:] == (0, 2, None)


def test_recovery_interrupted_across_restarts(api):
    _, factory, cfg = api
    cfg.slo_windows = (10, 10, 10, 10)
    t = now()
    with factory.begin() as db:
        configure(db, name, targets, "test")
        for offset, bad in [(0, 2), (10, 0), (20, 2), (30, 0)]:
            db.add(window(t + timedelta(seconds=offset), bad=bad, p95=100))
    for delta, start in [
        (10, None),
        (20, 20),
        (30, None),
        (40, 40),
        (339, 40),
        (340, 40),
    ]:
        evaluate(
            sessionmaker(bind=factory.kw["bind"]), cfg, t + timedelta(seconds=delta)
        )
        with factory() as db:
            a = db.scalars(select(Alert)).one()
            assert a.recovering_since == (
                t + timedelta(seconds=start) if start else None
            )
            assert bool(a.resolved) == (delta == 340)


def test_service_minimum_and_clear_status(api):
    client, factory, settings = api
    t = now()
    settings.slo_windows = (120, 60, 240, 120)
    settings.slo_resolve_hold_seconds = 0
    with factory.begin() as db:
        configure(db, name, targets, "test")
        db.add(window(t, 15, 6, 50))
    evaluate(factory, settings, t + timedelta(seconds=15))
    status = "/api/slos/status"
    assert client.get(status).json() == dict(open_alerts=0, open_outages=0)
    with factory.begin() as db:
        configure(db, name, targets.model_copy(update={"min_requests": 10}), "test")
    with factory.begin() as db:
        assert configure(db, name, targets, "test")["min_requests"] == 10
    evaluate(factory, settings, t + timedelta(seconds=15))
    assert client.get(status).json() == dict(open_alerts=1, open_outages=0)
    with factory.begin() as db:
        assert (
            configure(db, name, Targets(**targets.model_dump()), "test")["min_requests"]
            is None
        )
    evaluate(factory, settings, t + timedelta(seconds=30))
    assert client.get(status).json()["open_alerts"] == 0
    with pytest.raises(ValueError):
        Targets(**dict(targets.model_dump(), min_requests=0))


@pytest.mark.parametrize("trial", [True, False])
def test_trial_recovery_leaves_incident_open(api, trial):
    client, factory, settings = api
    settings.slo_windows = (120, 60, 240, 120)
    settings.slo_outage_alerts_only = trial
    settings.slo_resolve_hold_seconds = 0
    post(client, dict(event(), service_name="order-service"))
    t = now()
    with factory.begin() as db:
        configure(db, name, targets, "test")
        db.get(Service, "order-service").depends_on = [name]
        db.add(window(t, 100, 10, 50))
    evaluate(factory, settings, t + timedelta(seconds=20))
    assert client.get("/api/slos/status").json() == dict(open_alerts=1, open_outages=1)
    evaluate(factory, settings, t + timedelta(seconds=270))
    assert client.get("/api/slos/status").json() == dict(
        open_alerts=0, open_outages=int(not trial)
    )
    with factory() as db:
        assert db.scalar(select(Incident)).status == "OPEN"


def test_alert_only_recovery_requires_opt_in(monkeypatch):
    from app.config import Settings

    monkeypatch.delenv("SLO_OUTAGE_ALERTS_ONLY", raising=False)
    assert Settings(_env_file=None).slo_outage_alerts_only is False
