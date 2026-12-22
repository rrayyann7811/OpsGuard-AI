import hmac
import json
from datetime import datetime, timedelta, timezone
import pytest
from pydantic import SecretStr
from sqlalchemy import select
from app.config import get_settings
from app.main import app
from app.models import Change
from test_incidents import api, HEADERS, event, post

SECRET = "disposable-github-test-secret"
AT = datetime.now(timezone.utc)
REPO = {"full_name": "Owner/Shop", "default_branch": "main"}
PUSH = dict(
    repository=REPO,
    ref="refs/heads/main",
    head_commit=dict(
        timestamp=AT.isoformat(),
        id="a" * 40,
        author={"name": "developer@example.org"},
        message="token=private-value",
        url="https://github.com/owner/shop/commit/abc",
    ),
)


@pytest.fixture
def configured(api):
    client, factory, settings = api
    settings.github_webhook_secret = SecretStr(SECRET)
    settings.github_repository_services = {"owner/shop": "payment-service"}
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        yield api
    finally:
        del app.dependency_overrides[get_settings]


def send(client, payload=PUSH, kind="push", delivery="d1", signature=None):
    body = json.dumps(payload, indent=2).encode()
    return client.post(
        "/api/integrations/github",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Delivery": delivery,
            "X-GitHub-Event": kind,
            "X-Hub-Signature-256": (
                signature
                if signature is not None
                else "sha256=" + hmac.digest(SECRET.encode(), body, "sha256").hex()
            ),
        },
    )


def test_signed_replay_and_storage(configured):
    client, factory, settings = configured
    assert send(client, signature="sha256=" + "0" * 64).status_code == 401
    assert send(client, signature="").status_code == 401
    assert (
        send(client, dict(PUSH, ref="refs/heads/topic")).json()["status"] == "ignored"
    )
    assert (
        send(client, dict(PUSH, repository=dict(REPO, full_name="other/shop"))).json()[
            "status"
        ]
        == "ignored"
    )
    assert send(client).json()["status"] == "recorded"
    assert send(client).json()["status"] == "duplicate"
    assert send(client, signature="bad").status_code == 401
    with factory() as db:
        row = db.scalars(select(Change)).one()
        assert row.commit_sha == "a" * 40 and row.service == "payment-service"
        assert (
            "private-value" not in row.description and "@example.org" not in row.author
        )
    settings.github_webhook_secret = SecretStr(" ")
    assert send(client).status_code == 503


def test_body_limit_and_events(configured):
    client, _, _ = configured
    assert send(client, dict(PUSH, pad="a" * 1048576)).status_code == 413
    assert send(client, dict(PUSH, pad="a" * 50000)).status_code == 200
    deployment = dict(
        repository=REPO,
        deployment=dict(sha="b" * 40, ref="v3", created_at=AT.isoformat()),
    )
    assert send(client, deployment, "deployment", "d2").json()["status"] == "ignored"
    deployment["deployment_status"] = {"state": "failure"}
    assert (
        send(client, deployment, "deployment_status", "d3").json()["status"]
        == "ignored"
    )
    deployment["deployment_status"]["state"] = "success"
    assert (
        send(client, deployment, "deployment_status", "d4").json()["change"]["version"]
        == "v3"
    )
    release = dict(
        repository=REPO,
        action="published",
        release=dict(tag_name="v4", published_at=AT.isoformat()),
    )
    assert send(client, release, "release", "d5").json()["change"]["version"] == "v4"
    assert client.get("/api/changes?page_size=1").json()["total"] == 3


def test_correlation_in_both_orders(configured):
    client, _, settings = configured
    settings.change_lookback_minutes = 10

    def change(service, minutes, **kwargs):
        return client.post(
            "/api/changes",
            headers=HEADERS,
            json=dict(
                service=service,
                kind="config",
                version="v1",
                timestamp=(AT - timedelta(minutes=minutes)).isoformat(),
                **kwargs
            ),
        )

    assert change("payment-service", 10).status_code == 200
    assert change("payment-service", 11).status_code == 200
    assert change("payment-service", -1).status_code == 200
    assert change("user-service", 1).status_code == 200
    assert change("payment-service", 2, url="javascript:alert(1)").status_code == 422
    assert change("unregistered", 3).status_code == 422
    url = "/api/services/payment-service"
    assert (
        client.patch(
            url, json={"depends_on": ["order-service"]}, headers=HEADERS
        ).status_code
        == 200
    )
    incident = post(client, dict(event(), timestamp=AT.isoformat()))["incident"]
    assert len(incident["suspect_changes"]) == 1
    assert change("order-service", 2).status_code == 200
    result = client.get("/api/incidents/" + incident["id"]).json()["incident"]
    assert [r["service"] for r in result["suspect_changes"]] == [
        "payment-service",
        "order-service",
    ]
    assert (
        client.post(
            "/api/changes",
            json=dict(
                service="payment-service",
                kind="infra",
                version="x",
                timestamp=AT.isoformat(),
            ),
        ).status_code
        == 401
    )
    assert (
        client.get("/api/incidents").json()["items"][0]["suspect_changes"]
        == result["suspect_changes"]
    )


def test_registry_upgrade(tmp_path):
    from app.database import build_engine, initialize_database
    from app.models import Service
    from sqlalchemy.orm import Session

    engine = build_engine("sqlite:///" + str(tmp_path / "legacy.db"))
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE services (name TEXT PRIMARY KEY, display_name TEXT, source_root TEXT, base_url TEXT, created_at DATETIME)"
        )
        conn.exec_driver_sql(
            "INSERT INTO services (name,display_name) VALUES ('legacy','Legacy')"
        )
    initialize_database(engine)
    initialize_database(engine)
    with Session(engine) as db:
        old = db.get(Service, "legacy")
        assert old.display_name == "Legacy" and old.depends_on is None
    engine.dispose()


def test_duplicate_manual_and_redaction(configured):
    client, _, _ = configured
    data = dict(
        service="order-service",
        timestamp=AT.isoformat(),
        kind="feature_flag",
        version="v3",
        author="test@example.org",
        description="password=private-value",
        delivery_id="flag-3",
    )
    first = client.post("/api/changes", headers=HEADERS, json=data)
    assert first.json()["status"] == "recorded"
    assert "private-value" not in first.text and "test@example.org" not in first.text
    assert (
        client.post("/api/changes", headers=HEADERS, json=data).json()["status"]
        == "duplicate"
    )
    assert client.get("/api/changes").json()["total"] == 1


def test_signed_deployment_and_tamper(configured):
    client, _, _ = configured
    payload = dict(
        repository=REPO,
        deployment=dict(sha="c" * 40, created_at=AT.isoformat(), state="success"),
    )
    signature = (
        "sha256="
        + hmac.digest(
            SECRET.encode(), json.dumps(payload, indent=2).encode(), "sha256"
        ).hex()
    )
    assert (
        send(
            client, dict(payload, extra=0), "deployment", signature=signature
        ).status_code
        == 401
    )
    assert (
        send(client, payload, "deployment", signature=signature).json()["status"]
        == "recorded"
    )


@pytest.mark.parametrize("unix", [True, False])
def test_push_uses_push_time_and_retains_authored_time(configured, unix):
    client, _, _ = configured
    pushed = AT.replace(microsecond=0) - timedelta(minutes=1)
    authored = pushed - timedelta(days=1)
    payload = dict(
        PUSH,
        repository=dict(
            REPO, pushed_at=int(pushed.timestamp()) if unix else pushed.isoformat()
        ),
        head_commit=dict(PUSH["head_commit"], timestamp=authored.isoformat()),
    )
    row = send(client, payload).json()["change"]
    assert datetime.fromisoformat(row["timestamp"]) == pushed
    assert datetime.fromisoformat(row["authored_at"]) == authored
    opened = post(client, dict(event(), timestamp=AT.isoformat()))["incident"]
    assert opened["suspect_changes"][0]["id"] == row["id"]
    assert send(client, payload, delivery="new-header").json() == {
        "status": "duplicate"
    }
    assert client.get("/api/changes").json()["total"] == 1


def test_receive_time_fallback_and_release_replay(configured):
    client, _, _ = configured
    before = datetime.now(timezone.utc)
    row = send(client).json()["change"]
    assert (
        before <= datetime.fromisoformat(row["timestamp"]) <= datetime.now(timezone.utc)
    )
    release = dict(
        repository=REPO,
        action="published",
        release=dict(tag_name="v7", published_at=AT.isoformat()),
    )
    assert send(client, release, "release", "first").json()["status"] == "recorded"
    assert send(client, release, "release", "again").json()["status"] == "duplicate"
    assert client.get("/api/changes").json()["total"] == 2


def test_ranked_suspects_use_prior_errors_and_rank(configured, monkeypatch):
    from test_incidents import log_event

    client, _, settings = configured
    settings.root_cause_ranker_enabled = True
    ranked = ["order-service", "user-service", "payment-service"]
    monkeypatch.setattr(
        "app.root_cause.incident_prediction",
        lambda *_: {"services": [{"service_name": s} for s in ranked]},
    )
    client.patch(
        "/api/services/payment-service",
        headers=HEADERS,
        json={"depends_on": ranked[:2]},
    ).raise_for_status()

    def deploy(service, age):
        client.post(
            "/api/changes",
            headers=HEADERS,
            json=dict(
                service=service,
                kind="deploy",
                version=str(age),
                timestamp=(AT - timedelta(minutes=age)).isoformat(),
            ),
        ).raise_for_status()

    deploy("order-service", 15)
    deploy("user-service", 2)
    deploy("payment-service", 1)
    deploy("order-service", 31)
    post(
        client,
        log_event(
            level="ERROR",
            count=3,
            service_name="payment-service",
            timestamp=(AT - timedelta(seconds=70)).isoformat(),
        ),
    )
    post(
        client,
        log_event(
            level="ERROR",
            count=4,
            service_name="order-service",
            timestamp=(AT - timedelta(minutes=15)).isoformat(),
        ),
    )
    before = post(client, dict(event(), timestamp=AT.isoformat()))["incident"]
    suspects = before["suspect_changes"]
    assert [(c["score"], c["label"]) for c in suspects] == [
        (80, "likely"),
        (60, "possible"),
        (40, "possible"),
        (30, "possible"),
    ]
    assert [c["prior_errors"] for c in suspects] == [0, 0, 0, 3]
    assert (
        client.get("/api/incidents/" + before["id"]).json()["incident"][
            "suspect_changes"
        ]
        == suspects
    )


def test_existing_github_records_backfilled(tmp_path):
    from app.database import build_engine, initialize_database
    from app.models import github_identity
    from sqlalchemy.orm import Session

    engine = build_engine("sqlite:///" + str(tmp_path / "changes.db"))
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE changes (id INTEGER PRIMARY KEY, service TEXT, kind TEXT, commit_sha TEXT, version TEXT, source TEXT)"
        )
        for _ in range(2):
            conn.exec_driver_sql(
                "INSERT INTO changes (service,kind,commit_sha,version,source) VALUES ('shop','deploy','ABCD123','old','github')"
            )
    initialize_database(engine)
    initialize_database(engine)
    with Session(engine) as db:
        assert db.scalars(select(Change.github_identity).order_by(Change.id)).all() == [
            github_identity("shop", "deploy", "abcd123", "old"),
            None,
        ]
    engine.dispose()


@pytest.mark.parametrize("category", ["network", "capacity", "hardware"])
def test_category_guard(category):
    from app.correlation import suspect_label
    assert suspect_label(100, dict(category=category, confidence=.6)) == "possible"
    assert suspect_label(70, dict(category=category, confidence=.59)) == "likely"
    assert suspect_label(100, dict(category="config", confidence=.9)) == "likely"
    assert suspect_label(70, None) == "likely"
