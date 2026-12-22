import json
import runpy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest
from app.main import app
from app.models import InvestigationFeedback, Incident
from app.investigation_models import Investigation, InvestigationEvent
from test_incidents import api, post, HEADERS, event

ROOT = Path(__file__).resolve().parents[2]
BODY = dict(
    root_cause_service="order-service",
    category="config",
    resolution="Reset password=hunter22",
    prediction_rating="partly",
    change_cause="none",
    notes="Contact qa@example.org",
    action_items=["Page team@example.org", "Review thresholds"],
)


@pytest.fixture
def case(api, tmp_path, monkeypatch):
    client, factory, settings = api
    settings.feedback_path = tmp_path / "feedback"
    store = Mock()
    monkeypatch.setattr(app.state.knowledge, "index", store.index)
    uid = post(client)["incident"]["id"]
    url = f"/api/incidents/{uid}"
    return client, url, settings, store, factory


def resolve(client, url, body=BODY):
    client.patch(
        url + "/status", headers=HEADERS, json=dict(status="INVESTIGATING")
    ).raise_for_status()
    return client.patch(
        url + "/status", headers=HEADERS, json=dict(status="RESOLVED", feedback=body)
    )


def test_feedback_auth_and_candidates(case):
    client, url, settings, store, factory = case
    assert client.post(url + "/feedback", json=BODY).status_code == 401
    assert client.post(url + "/feedback", headers=HEADERS, json=BODY).status_code == 409
    settings.enable_incident_management = False
    assert client.post(url + "/feedback", headers=HEADERS, json=BODY).status_code == 403
    settings.enable_incident_management = True
    assert (
        resolve(client, url, dict(BODY, root_cause_service="invalid")).status_code
        == 422
    )
    assert resolve(client, url, dict(BODY, change_cause="yes")).status_code == 422
    assert client.get(url).json()["incident"]["status"] == "INVESTIGATING"
    assert not store.index.called


def test_resolve_export_and_postmortem(case):
    client, url, settings, store, factory = case
    uid = url.split("/")[-1]
    with factory.begin() as db:
        job = Investigation(
            incident_id=uid, service_name="payment-service", status="COMPLETED"
        )
        db.add(job)
        db.flush()
        db.add(
            InvestigationEvent(
                investigation_id=job.id,
                status="COMPLETED",
                message="Checked order logs",
            )
        )
    assert "Awaiting confirmation" in client.get(url + "/postmortem.md").text
    result = resolve(client, url)
    assert result.status_code == 200, result.text
    saved = result.json()["incident"]["feedback"]
    assert saved["indexed"] and saved["exported"]
    doc = store.index.call_args.args[0][0]
    assert (
        doc.source == "resolved_incident" and doc.root_cause == "order-service (config)"
    )
    assert client.post(url + "/feedback", json=BODY, headers=HEADERS).status_code == 409
    assert store.index.call_count == 1
    with factory() as db:
        assert "hunter22" not in db.get(InvestigationFeedback, uid).resolution
    folder = settings.feedback_path / uid
    labels = json.loads((folder / "labels.json").read_text())
    assert (
        labels["source"] == "feedback"
        and labels["run_id"] == uid
        and labels["root_cause_service"] == "order-service"
    )
    assert datetime.fromisoformat(labels["fault_start"]) < datetime.fromisoformat(
        labels["fault_end"]
    )
    assert json.loads((folder / "events.jsonl").read_text())["incident_id"] == uid
    assert (folder / "metrics.jsonl").read_text() == ""
    draft = client.get(url + "/postmortem.md")
    assert draft.headers["content-type"].startswith("text/markdown")
    assert draft.text == client.get(url + "/postmortem.md").text
    for text in (
        "## Timeline",
        "## Impact",
        "## Confirmed root cause",
        "## Resolution",
        "## Action items",
        "Checked order logs",
        "order-service",
        "/simulate/:scenario",
        "Review thresholds",
    ):
        assert text in draft.text
    out = draft.text + result.text + doc.model_dump_json() + str(labels)
    assert "hunter22" not in out and "@example.org" not in out
    assert client.get("/api/feedback/summary").json()["total"]["accuracy"] is None


def test_schema(case):
    jsonschema = pytest.importorskip("jsonschema")
    client, url, settings, *_ = case
    resolve(client, url).raise_for_status()
    labels = json.loads(
        (settings.feedback_path / url.split("/")[-1] / "labels.json").read_text()
    )
    jsonschema.validate(
        labels,
        json.loads((ROOT / "datasets/labels.schema.json").read_text()),
        format_checker=jsonschema.FormatChecker(),
    )


def test_snapshot_accuracy_and_change_confirmation(case, monkeypatch):
    client, url, settings, _, factory = case
    settings.root_cause_ranker_enabled = True
    monkeypatch.setattr(
        "app.root_cause.incident_prediction",
        lambda *_: dict(
            services=[dict(service_name="payment-service", confidence=0.9)],
            category="config",
            confidence=0.9,
        ),
    )
    with factory() as db:
        first = db.get(Incident, url.split("/")[-1]).first_seen.replace(
            tzinfo=timezone.utc
        )
    change = client.post(
        "/api/changes",
        headers=HEADERS,
        json=dict(
            service="payment-service",
            kind="deploy",
            version="release-22",
            timestamp=(first - timedelta(seconds=1)).isoformat(),
        ),
    ).json()["change"]
    result = resolve(
        client, url, dict(BODY, change_cause="yes", change_id=change["id"])
    )
    assert result.status_code == 200, result.text
    settings.root_cause_ranker_enabled = False
    summary = client.get("/api/feedback/summary").json()
    assert len(summary["days"]) == 1
    totals = summary["total"]
    assert (
        totals["accuracy"] == 0 and totals["partly"] == 1 and totals["predictions"] == 1
    )
    assert totals["likely"] == totals["confirmed"] == 1
    assert totals["confirmation_rate"] == 1
    assert "likely (confirmed)" in client.get(url + "/postmortem.md").text


def test_retry_indexing(case):
    client, url, _, store, _ = case
    store.index.side_effect = RuntimeError("offline")
    client.patch(
        url + "/status", headers=HEADERS, json={"status": "INVESTIGATING"}
    ).raise_for_status()
    client.patch(
        url + "/status", headers=HEADERS, json={"status": "RESOLVED"}
    ).raise_for_status()
    saved = client.post(url + "/feedback", headers=HEADERS, json=BODY).json()[
        "feedback"
    ]
    assert saved["exported"] and not saved["indexed"]
    store.index.side_effect = None
    assert client.post(url + "/feedback/retry", headers=HEADERS).json()["feedback"][
        "indexed"
    ]


def test_training_only(case):
    client, url, settings, *_ = case
    resolve(client, url).raise_for_status()
    uid = url.split("/")[-1]
    data = settings.feedback_path.parent
    original = dict(
        seed=42, train=["training"], validation=["val"], test=["a"], test_b=["b"]
    )
    base = data / "splits-v3.json"
    base.write_text(json.dumps(original))
    build = runpy.run_path(str(ROOT / "scripts/add-feedback-to-training.py"))[
        "add_feedback"
    ]
    assert build(data) == build(data) == 1
    expected = dict(original, train=["training", uid])
    assert json.loads((data / "splits-feedback.json").read_text()) == expected
    assert json.loads(base.read_text()) == original
    for split in ("validation", "test", "test_b"):
        base.write_text(json.dumps(original | {split: [uid]}))
        with pytest.raises(ValueError):
            build(data)


def test_stored_resolution_searchable(api, tmp_path, monkeypatch):
    pytest.importorskip("qdrant_client")
    from test_knowledge import TestEmbedder
    from app.knowledge_store import KnowledgeStore
    from qdrant_client import QdrantClient

    client, _, settings = api
    settings.feedback_path = tmp_path / "feedback"
    store = KnowledgeStore(
        settings.model_copy(update={"embedding_dimension": 4}),
        client=QdrantClient(":memory:"),
        embedder=TestEmbedder(),
    )
    monkeypatch.setattr(app.state, "knowledge", store)
    try:
        uid = post(client)["incident"]["id"]
        result = resolve(client, "/api/incidents/" + uid)
        assert result.json()["incident"]["feedback"]["indexed"]
        assert store.search("payment", min_score=0)
        assert not store.search("payment", min_score=0, exclude_id="resolved-" + uid)
    finally:
        store.close()
