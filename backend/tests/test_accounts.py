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
    accounts.attempts.clear()
    with factory.begin() as db:
        accounts.create_user(
            db,
            accounts.NewUser(
                email="admin@example.org", password=PASSWORD, role="admin"
            ),
            "cli:test",
        )
    yield api
    accounts.attempts.clear()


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


def test_lockout_and_rate_limit(secure):
    client, factory, _ = secure
    for _ in range(5):
        assert login(client, password="wrong").status_code == 401
    assert login(client).status_code == 401
    with factory.begin() as db:
        u = db.get(User, "admin@example.org")
        assert u.locked_until > now()
        u.locked_until = now() - timedelta(seconds=1)
    signin(client)
    accounts.attempts.extend([accounts.monotonic()] * 30)
    assert login(client).status_code == 429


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
            "integrations/github",
        ]
    }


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
