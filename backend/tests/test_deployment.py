from datetime import timedelta
import sys
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
from app.database import initialize_database
from app.models import Change, Incident, IncidentEvent, InvestigationFeedback, now
from app.writer import check_workers, writer_owner
from app.retention import cleanup_history
from test_incidents import api, HEADERS
from test_feedback import case, resolve, BODY


@pytest.mark.parametrize("env", ["WEB_CONCURRENCY", "UVICORN_WORKERS", "WORKERS"])
def test_reject_worker_count(monkeypatch, env):
    monkeypatch.setenv(env, "2")
    with pytest.raises(RuntimeError, match="one API worker"):
        check_workers()


def test_cli_workers(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["uvicorn", "app.main:app", "--workers", "3"])
    with pytest.raises(RuntimeError, match="one API worker"):
        check_workers()


def test_owner_is_exclusive_and_released(isolated_database):
    with writer_owner(isolated_database):
        with pytest.raises(RuntimeError, match="Another OpsGuard"):
            with writer_owner(isolated_database):
                pytest.fail("two owners")
    with writer_owner(isolated_database):
        pass


def test_migration_matches_models(isolated_database):
    from alembic.migration import MigrationContext
    from alembic.autogenerate import compare_metadata
    from app.database import Base

    initialize_database(isolated_database)
    initialize_database(isolated_database)
    with isolated_database.connect() as conn:
        assert not compare_metadata(MigrationContext.configure(conn), Base.metadata)


def test_retention_preserves_feedback(case):
    client, url, settings, _, factory = case
    uid = url.split("/")[-1]
    assert (settings.event_retention_days, settings.change_retention_days) == (30, 90)
    with factory() as db:
        at = db.get(Incident, uid).first_seen
    change = client.post(
        "/api/changes",
        headers=HEADERS,
        json=dict(
            service="payment-service",
            kind="deploy",
            version="old",
            timestamp=(at - timedelta(seconds=1)).isoformat() + "Z",
        ),
    ).json()["change"]
    resolve(
        client, url, dict(BODY, change_cause="yes", change_id=change["id"])
    ).raise_for_status()
    cleanup_history(factory, settings)
    with factory.begin() as db:
        db.get(Change, change["id"]).timestamp = now() - timedelta(days=91)
        db.scalars(select(IncidentEvent)).one().timestamp = now() - timedelta(days=31)
    cleanup_history(factory, settings)
    with factory() as db:
        assert db.get(Change, change["id"]) is None
        assert not db.scalars(select(IncidentEvent)).all()
        assert db.get(Incident, uid).occurrence_count == 1
        feedback = db.get(InvestigationFeedback, uid)
        assert feedback.change_id == change["id"] == feedback.suspects[0]["id"]
    replacement = client.post(
        "/api/changes",
        headers=HEADERS,
        json=dict(
            service="payment-service",
            kind="deploy",
            version="new",
            timestamp=now().isoformat() + "Z",
        ),
    ).json()["change"]
    assert replacement["id"] > change["id"]
