import json, runpy, os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.hosted import create_app
from app.metrics import cleanup
from app.models import RequestMetric
from app.observations import detect
from test_incidents import api, HEADERS, post, event
from test_feedback import resolve


def window(at, errors=0):
    return dict(
        service_name="payment-service",
        timestamp=at.isoformat(),
        seconds=10,
        requests=10,
        request_rate=1,
        count_4xx=1,
        count_5xx=errors,
        error_rate=(1 + errors) / 10,
        p50_ms=3,
        p95_ms=6,
    )


def test_metric_contract(api):
    client, factory, settings = api
    now = datetime.now(timezone.utc)
    old, new = window(now - timedelta(days=8)), window(now)
    assert client.post("/api/metrics", json=[new]).status_code == 401
    assert (
        client.post(
            "/api/metrics", json=[new], headers={"Authorization": "Bearer invalid"}
        ).status_code
        == 401
    )
    for update in (
        {"requests": -1},
        {"count_4xx": 11},
        {"error_rate": 0},
        {"p95_ms": 1},
        {"seconds": 5},
        {"timestamp": "2026-01-01"},
    ):
        assert (
            client.post(
                "/api/metrics", json=[new, old | update], headers=HEADERS
            ).status_code
            == 422
        )
    with factory() as db:
        assert not db.scalars(select(RequestMetric)).all()
    for _ in range(2):
        assert client.post("/api/metrics", headers=HEADERS, json=[old, new]).json() == {
            "results": [{"status": 202}] * 2
        }
    with factory() as db:
        assert len(db.scalars(select(RequestMetric)).all()) == 2
    assert settings.metrics_retention_days == 7
    cleanup(factory, 7)
    with factory() as db:
        assert db.scalars(select(RequestMetric)).one().timestamp == now.replace(
            tzinfo=None
        )
    with TestClient(create_app()) as hosted:
        assert (
            hosted.post("/api/metrics", json=[new], headers=HEADERS).status_code == 403
        )


def test_metric_prediction_and_export(api, tmp_path):
    client, _, settings = api
    settings.feedback_path = tmp_path / "feedback"
    payload = event()
    uid = post(client, payload)["incident"]["id"]
    url = "/api/incidents/" + uid
    at = datetime.fromisoformat(payload["timestamp"])
    rows = [window(at - timedelta(seconds=i), int(i == 10)) for i in (30, 20, 10)]
    assert detect([], rows) == (at - timedelta(seconds=10)).timestamp()
    client.post(
        "/api/metrics",
        headers=HEADERS,
        json=rows
        + [window(at - timedelta(hours=1)), window(at + timedelta(seconds=20))],
    ).raise_for_status()
    settings.root_cause_ranker_enabled = True
    result = dict(
        services=[dict(service_name="payment-service", confidence=0.8)],
        category="config",
        confidence=0.8,
    )
    with patch("app.root_cause.load_bundle", return_value={"kinds": []}), patch(
        "app.root_cause.neighbors",
        return_value=[{"root_cause_service": "payment-service"}],
    ), patch(
        "app.observations.library",
        return_value=(["payment-service"], {"payment-service": 4}),
    ), patch(
        "app.root_cause.predict", return_value=result
    ) as model:
        assert (
            client.get(url).json()["incident"]["root_cause_prediction"]["evidence"]
            == "events_and_metrics"
        )
        row = model.call_args.args[1]["payment-service"]
        assert (
            row["vote"] == 1
            and row["baro_score"] == 4
            and row["error_rate"] == pytest.approx(0.1)
        )
    settings.root_cause_ranker_enabled = False
    with patch("app.knowledge_store.KnowledgeStore.index"):
        resolve(client, url).raise_for_status()
    exported = (settings.feedback_path / uid / "metrics.jsonl").read_text()
    assert [json.loads(line) for line in exported.splitlines()] == rows


@pytest.mark.skipif(
    os.getenv("RUN_RCA_PARITY") != "1", reason="Requires local frozen cases and models"
)
def test_frozen_live_parity():
    script = Path(__file__).resolve().parents[2] / "scripts/check-live-parity.py"
    assert runpy.run_path(str(script))["main"]() == 0


def test_metric_order_for_baro_ties():
    from app.observations import series
    from app.service_catalog import DEMO_NAMES

    at = datetime.now(timezone.utc)
    rows = [window(at) | {"service_name": name} for name in sorted(DEMO_NAMES)]
    columns = series(rows, at.timestamp())
    assert [name for name, key in columns if key == "error_rate"] == list(DEMO_NAMES)
