from datetime import timedelta
from unittest.mock import patch
import pytest
from sqlalchemy import select
from app import accounts, users_cli
from app.config import Settings
from app.main import app
from app.models import User, LoginSession, now
from test_incidents import api, post, HEADERS

PASSWORD = "temporary test password"
LOGIN = {"X-CSRF-Token": "login"}


@pytest.fixture
def secure(api):
    client, factory, settings = api
    settings.auth_required = True
    with factory.begin() as db:
        accounts.create_user(
            db,
            accounts.NewUser(
                email="admin@example.org", password=PASSWORD, role="admin"
            ),
            "cli:test",
        )
    yield api


def login(client, email="admin@example.org", password=PASSWORD):
    return client.post(
        "/api/auth/login", headers=LOGIN, json=dict(email=email, password=password)
    )


def signin(client, email="admin@example.org"):
    response = login(client, email)
    assert response.status_code == 200, response.text
    return {"X-CSRF-Token": response.json()["csrf"]}


def test_login_logout_expiry_and_flags(secure, monkeypatch):
    client, factory, settings = secure
    monkeypatch.delenv("AUTH_REQUIRED", raising=False)
    assert Settings(_env_file=None).auth_required
    settings.environment = "production"
    client.base_url = "https://testserver"
    assert (
        client.post(
            "/api/auth/login", json=dict(email="admin@example.org", password=PASSWORD)
        ).status_code
        == 403
    )
    response = login(client, "ADMIN@example.org")
    cookie = response.headers["set-cookie"].lower()
    for flag in (
        "__host-opsguard",
        "httponly",
        "secure",
        "samesite=lax",
        "max-age=28800",
        "path=/",
    ):
        assert flag in cookie
    assert client.get("/api/auth/me").json() == response.json()
    token = response.json()["csrf"]
    old = dict(client.cookies)
    assert client.post("/api/auth/logout").status_code == 403
    assert client.post("/api/auth/logout", headers={"X-CSRF-Token": token}).is_success
    client.cookies.update(old)
    assert client.get("/api/health").status_code == 401
    client.cookies.clear()
    signin(client)
    with factory.begin() as db:
        assert db.get(User, "admin@example.org").password_hash.startswith("$argon2id$")
        db.scalar(select(LoginSession)).expires = now() - timedelta(seconds=1)
    assert client.get("/api/health").status_code == 401


def test_backoff_is_per_pair_and_expires(secure, monkeypatch):
    from fastapi.testclient import TestClient

    client, _, _ = secure
    clock = now()
    monkeypatch.setattr(accounts, "now", lambda: clock)
    for delay in [1, 2, 4, 8, 16, 32, 60, 60]:
        assert login(client, password="wrong").status_code == 401
        limited = login(client, email="ADMIN@example.org")
        assert limited.status_code == 429
        assert int(limited.headers["Retry-After"]) == delay
        clock += timedelta(seconds=delay)
    assert login(client, password="wrong").status_code == 401
    assert login(client, "another@example.org", "wrong").status_code == 401
    other = TestClient(app, client=("192.0.2.2", 443))
    signin(other)
    assert login(client).status_code == 429
    clock += timedelta(minutes=16)
    signin(client)
    assert login(client, password="wrong").status_code == 401
    assert login(client).headers["Retry-After"] == "1"
    clock += timedelta(seconds=1)
    signin(client)
    assert login(client, password="wrong").status_code == 401
    assert login(client).headers["Retry-After"] == "1"


def test_ip_and_account_windows(secure, monkeypatch):
    from fastapi.testclient import TestClient

    client, _, _ = secure
    clock = now()
    monkeypatch.setattr(accounts, "now", lambda: clock)
    monkeypatch.setattr(accounts, "IP_LIMIT", 2)
    monkeypatch.setattr(accounts, "ACCOUNT_LIMIT", 3)
    signin(client)
    assert login(client, "other@example.org").status_code == 401
    assert login(client).status_code == 429
    other = TestClient(app, client=("192.0.2.2", 443))
    signin(other)
    signin(other)
    third = TestClient(app, client=("192.0.2.3", 443))
    assert login(third, "ADMIN@example.org").status_code == 429
    assert login(third, "other@example.org").status_code == 401
    clock += timedelta(minutes=1)
    signin(third)
    signin(client)


def test_only_caddy_can_supply_client_address(secure, monkeypatch):
    from fastapi.testclient import TestClient
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    clock = now()
    monkeypatch.setattr(accounts, "now", lambda: clock)
    proxy = "172.29.231.2"
    wrapped = ProxyHeadersMiddleware(app, trusted_hosts=proxy)
    trusted = TestClient(wrapped, client=(proxy, 1234))
    trusted.headers["X-Forwarded-For"] = "192.0.2.5"
    assert login(trusted, password="wrong").status_code == 401
    trusted.headers["X-Forwarded-For"] = "192.0.2.6"
    signin(trusted)
    direct = TestClient(wrapped, client=("192.0.2.5", 4567))
    direct.headers["X-Forwarded-For"] = "192.0.2.7"
    assert login(direct).status_code == 429


def test_recovery_cli_and_audit(secure, monkeypatch):
    from app.models import Audit
    from fastapi.testclient import TestClient

    client, factory, _ = secure
    monkeypatch.setattr(users_cli, "SessionLocal", factory)
    monkeypatch.setattr(users_cli, "engine", factory.kw["bind"])
    monkeypatch.setattr(users_cli.getpass, "getuser", lambda: "operator")
    clock = now()
    monkeypatch.setattr(accounts, "now", lambda: clock)
    other = TestClient(app, client=("192.0.2.2", 443))
    signin(client)
    signin(other)
    for browser in (client, other):
        assert login(browser, password="bad").status_code == 401
        assert login(browser).status_code == 429
    monkeypatch.setattr("sys.argv", ["users_cli", "unlock", "ADMIN@example.org"])
    with patch("getpass.getpass", side_effect=AssertionError):
        users_cli.main()
    for browser in (client, other):
        assert browser.get("/api/auth/me").is_success
        signin(browser)
    new = "a different test password"
    monkeypatch.setattr(
        "sys.argv", ["users_cli", "reset-password", "admin@example.org"]
    )
    with patch("getpass.getpass", side_effect=[new, "mismatch"]), pytest.raises(
        SystemExit
    ):
        users_cli.main()
    assert client.get("/api/auth/me").is_success
    with patch("getpass.getpass", side_effect=[new, new]):
        users_cli.main()
    for browser in (client, other):
        assert browser.get("/api/auth/me").status_code == 401
    assert login(client).status_code == 401
    assert login(other, password=new).is_success
    with factory() as db:
        rows = db.scalars(
            select(Audit).where(Audit.actor == "cli:operator").order_by(Audit.id)
        ).all()
        assert [(r.action, r.target) for r in rows] == [
            ("user.unlock", "admin@example.org"),
            ("user.reset-password", "admin@example.org"),
        ]


@pytest.mark.parametrize(
    "environment,required,warn",
    [
        ("production", False, True),
        ("production", True, False),
        ("development", False, False),
    ],
)
def test_production_warning(
    isolated_database, tmp_path, caplog, environment, required, warn
):
    from fastapi.testclient import TestClient

    settings = Settings(
        environment=environment,
        auth_required=required,
        monitor_enabled=False,
        redaction_salt="test-only",
        template_state_path=tmp_path / "templates",
    )
    with patch("app.main.settings", settings), TestClient(app):
        pass
    assert ("AUTH_REQUIRED=false in production" in caplog.text) is warn


def test_all_routes_have_explicit_policy():
    from fastapi.routing import APIRoute

    def routes(router):
        for r in router.routes:
            if isinstance(r, APIRoute):
                for method in r.methods:
                    yield method, r.path
            else:
                yield from routes(r.original_router)

    actual = list(routes(app))
    assert len(actual) == len(set(actual))
    assert set(actual) == set(accounts.ACCESS)
    assert {k for k, v in accounts.ACCESS.items() if v == "machine"} == {
        ("POST", "/api/" + p)
        for p in [
            "metrics",
            "changes",
            "incidents/events",
            "incidents/events/batch",
            "integrations/alertmanager",
            "integrations/sentry",
            "integrations/github",
        ]
    } | {("POST", "/v1/logs"), ("POST", "/v1/metrics")}


@pytest.mark.parametrize("role", [None, *accounts.ROLES])
def test_route_matrix(secure, role):
    client, factory, _ = secure
    headers = {}
    if role:
        with factory.begin() as db:
            db.get(User, "admin@example.org").role = role
        headers = signin(client)
    for (method, path), required in accounts.ACCESS.items():
        if required == "login":
            continue
        url = (
            path.replace("{incident_id}", "missing")
            .replace("{id}", "missing")
            .replace("{name}", "missing")
            .replace("{document_id}", "missing")
        )
        if url == "/api/auth/logout":
            continue
        response = client.request(method, url, headers=headers)
        if required == "machine":
            assert response.status_code in (401, 503), path
        elif not role:
            assert response.status_code == 401, path
        elif accounts.ROLES.index(role) < accounts.ROLES.index(required):
            assert response.status_code == 403, path
        else:
            assert response.status_code not in (401, 403), path
            if method != "GET":
                assert (
                    client.request(
                        method, url, headers={"X-CSRF-Token": "bad"}
                    ).status_code
                    == 403
                ), path
    assert client.post("/api/auth/logout", headers=headers).status_code == (
        200 if role else 401
    )


def test_admin_audit_and_health(secure):
    client, factory, _ = secure
    incident = post(client)["incident"]["id"]
    path = f"/api/incidents/{incident}/status"
    assert (
        client.patch(
            path, json=dict(status="INVESTIGATING"), headers=HEADERS
        ).status_code
        == 401
    )
    headers = signin(client)
    for status in ["INVESTIGATING", "RESOLVED"]:
        client.patch(path, json=dict(status=status), headers=headers).raise_for_status()
    health = client.get("/api/ops-health").json()
    assert health["resolve_seconds"] >= health["acknowledge_seconds"] >= 0
    assert (
        health["events_per_incident"] == sum(health["incidents_per_day"].values()) == 1
    )
    client.patch(
        "/api/services/payment-service", json={"depends_on": []}, headers=headers
    ).raise_for_status()
    settings = dict(event_retention_days=7, change_retention_days=45)
    client.patch(
        "/api/admin/settings", json=settings, headers=headers
    ).raise_for_status()
    assert client.get("/api/admin/settings").json() == settings
    data = dict(email="viewer@example.org", role="viewer")
    client.post(
        "/api/admin/users", json=dict(data, password=PASSWORD), headers=headers
    ).raise_for_status()
    admin = dict(client.cookies)
    client.cookies.clear()
    signin(client, data["email"])
    viewer = dict(client.cookies)
    client.cookies.clear()
    client.cookies.update(admin)
    client.patch(
        "/api/admin/users", json=dict(data, enabled=False), headers=headers
    ).raise_for_status()
    rows = client.get("/api/admin/audit").json()
    assert [row["action"] for row in rows[:-1]] == [
        "user.disable.viewer",
        "user.create.viewer",
        "settings.retention",
        "service.edit",
        "status.RESOLVED",
        "status.INVESTIGATING",
    ]
    assert all(row["actor"] == "admin@example.org" and row["at"] for row in rows[:-1])
    assert PASSWORD not in str(rows)
    client.cookies.clear()
    client.cookies.update(viewer)
    assert client.get("/api/health").status_code == 401


def test_cli(api, monkeypatch):
    client, factory, settings = api
    settings.auth_required = True
    monkeypatch.setattr(users_cli, "SessionLocal", factory)
    monkeypatch.setattr(users_cli, "engine", factory.kw["bind"])
    monkeypatch.setattr(
        "sys.argv", ["users_cli", "create", "admin@example.org", "--role", "admin"]
    )
    with patch("getpass.getpass", return_value=PASSWORD):
        users_cli.main()
    signin(client)


def test_feedback_audited_only_after_success(secure, tmp_path, monkeypatch):
    from test_feedback import BODY

    client, _, settings = secure
    settings.feedback_path = tmp_path / "feedback"
    monkeypatch.setattr(app.state.knowledge, "index", lambda documents: None)
    uid = post(client)["incident"]["id"]
    path = f"/api/incidents/{uid}/status"
    headers = signin(client)
    client.patch(
        path, json={"status": "INVESTIGATING"}, headers=headers
    ).raise_for_status()
    assert (
        client.patch(
            path,
            json=dict(
                status="RESOLVED", feedback=dict(BODY, root_cause_service="unknown")
            ),
            headers=headers,
        ).status_code
        == 422
    )
    client.patch(
        path, json=dict(status="RESOLVED", feedback=BODY), headers=headers
    ).raise_for_status()
    rows = client.get("/api/admin/audit").json()
    assert sorted(r["action"] for r in rows if r["target"] == uid) == [
        "feedback.submit",
        "status.INVESTIGATING",
        "status.RESOLVED",
    ]
    assert all(r["actor"] == "admin@example.org" for r in rows if r["target"] == uid)


def test_upgrade_discards_legacy_lock_but_preserves_account_and_session(
    isolated_database,
):
    from pathlib import Path
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text
    from sqlalchemy.orm import Session
    from app.database import initialize_database

    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.attributes["engine"] = isolated_database
    command.upgrade(config, "0003")
    with isolated_database.begin() as conn:
        conn.execute(
            text(
                """INSERT INTO users(email,password_hash,role,enabled,failures,locked_until)
            VALUES ('owner@example.org','existing-hash','admin',true,5,:until)"""
            ).bindparams(until=now() + timedelta(minutes=10)),
        )
        conn.execute(
            text("""INSERT INTO login_sessions(digest,email,expires)
            VALUES ('existing-session','owner@example.org',:until)""").bindparams(
                until=now() + timedelta(hours=1)
            ),
        )
    initialize_database(isolated_database)
    with Session(isolated_database) as db:
        owner = db.get(User, "owner@example.org")
        assert (
            owner.enabled
            and owner.role == "admin"
            and owner.password_hash == "existing-hash"
        )
        assert db.get(LoginSession, "existing-session").email == owner.email
        assert db.scalar(select(accounts.LoginLimit)) is None


def test_cli_password_stdin(api, monkeypatch):
    from io import StringIO

    client, factory, settings = api
    settings.auth_required = True
    monkeypatch.setattr(users_cli, "SessionLocal", factory)
    monkeypatch.setattr(users_cli, "engine", factory.kw["bind"])
    for command, options, password in [
        ("create", ["--role", "admin"], "first password"),
        ("reset-password", [], PASSWORD),
    ]:
        args = ["users_cli", command, "admin@example.org", *options, "--password-stdin"]
        monkeypatch.setattr("sys.argv", args)
        monkeypatch.setattr("sys.stdin", StringIO(password + "\n"))
        with patch("getpass.getpass", side_effect=AssertionError):
            users_cli.main()
    signin(client)


@pytest.mark.parametrize(
    "tty,line,extra",
    [
        (True, PASSWORD, []),
        (False, "", []),
        (False, "x" * 257, []),
        (False, PASSWORD, ["value"]),
    ],
)
def test_cli_rejects_invalid_stdin(monkeypatch, tty, line, extra):
    from io import StringIO

    stream = StringIO(line)
    monkeypatch.setattr(stream, "isatty", lambda: tty)
    monkeypatch.setattr("sys.stdin", stream)
    monkeypatch.setattr(
        "sys.argv",
        [
            "users_cli",
            "reset-password",
            "admin@example.org",
            "--password-stdin",
            *extra,
        ],
    )
    with pytest.raises(SystemExit) as error:
        users_cli.main()
    assert error.value.code == 2
    if tty:
        assert stream.tell() == 0
