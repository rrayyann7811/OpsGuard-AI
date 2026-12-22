import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from unittest.mock import patch
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.database import build_engine
from sqlalchemy.orm import sessionmaker
from app.main import app
from app.database import Base, get_db
from app.config import Settings
from app.models import Incident, IncidentEvent, now
from app.monitor import ServiceMonitor
from app.incidents import EventInput, signature

TOKEN = "disposable-webhook-test-key"
HEADERS = {"Authorization": "Bearer " + TOKEN}


def event(**kwargs):
    return dict(event_id=str(uuid4()), service_name="payment-service", timestamp=datetime.now(timezone.utc).isoformat(),
        severity="error", error_type="PaymentFailure", error_message="Processor rejected payment", stack_trace="Processor rejected payment\n at process (/app/shared/app.js:20:3)", http_status=502,
        request_id=str(uuid4()), endpoint="/simulate/:scenario", duration_ms=1.2, **kwargs)


@pytest.fixture
def api(tmp_path, isolated_database):
    engine = isolated_database
    factory = sessionmaker(bind=engine)
    settings = Settings(auth_required=False, monitor_enabled=False, incident_webhook_token=TOKEN, incident_management_token=TOKEN,
                        enable_incident_management=True, environment="development")
    def session():
        with factory() as db: yield db
    app.dependency_overrides[get_db] = session
    with patch("app.main.engine", engine), patch("app.main.settings", settings), patch("app.incidents.get_settings", return_value=settings):
        with TestClient(app, client=("127.0.0.1", 50000)) as client:
            yield client, factory, settings
    app.dependency_overrides.clear()
    engine.dispose()


def post(client, payload=None):
    response = client.post("/api/incidents/events?wait=true", headers=HEADERS, json=payload or event())
    assert response.status_code == 200, response.text
    return response.json()


def test_ingestion_contract_and_preserved_evidence(api):
    client, factory, _ = api
    payload = EventInput.model_validate(event()).model_dump(mode="json")
    data = post(client, payload)
    row = data["incident"]
    assert row["status"] == "OPEN" and row["occurrence_count"] == 1
    assert row["severity"] == "high" and len(row["error_signature"]) == 64
    events = client.get(f"/api/incidents/{row['id']}/events").json()["items"]
    assert all(events[0][key] == value for key, value in payload.items())
    with factory() as db:
        assert db.scalar(select(IncidentEvent)).evidence == payload
    assert client.get(f"/api/incidents/{row['id']}").json()["incident"]["id"] == row["id"]


@pytest.mark.parametrize("updates", [{"event_id":"bad"}, {"timestamp":"2026-01-01"}, {"service_name":"other"}, {"duration_ms":-1}, {"severity":"critical"}, {"http_status":200}, {"extra":"secret"}, {"error_type":" "}])
def test_invalid_payload(api, updates):
    client, _, _ = api
    assert client.post("/api/incidents/events", headers=HEADERS, json={**event(), **updates}).status_code == 422


def test_auth_size_and_safe_validation(api):
    client, _, settings = api
    assert client.post("/api/incidents/events", json=event()).status_code == 401
    assert client.post("/api/incidents/events", headers={"Authorization":"Bearer wrong"}, json=event()).status_code == 401
    assert client.post("/api/incidents/events", headers=[(b"authorization", b"Bearer \xff")], json=event()).status_code == 401
    settings.incident_webhook_token = ""
    assert client.post("/api/incidents/events", headers=HEADERS, json=event()).status_code == 503
    settings.incident_webhook_token = TOKEN
    assert client.post("/api/incidents/events", headers=HEADERS, content='x'*33000).status_code == 413
    response = client.post("/api/incidents/events", headers=HEADERS, json={**event(), "service_name":"secret-password"})
    assert "secret-password" not in response.text


def test_idempotency_and_deduplication(api):
    client, _, _ = api
    payload = event()
    first = post(client, payload)["incident"]
    assert post(client, payload)["duplicate"] is True
    related = {**event(), "error_message":"  Processor   rejected payment  ", "stack_trace":"Processor rejected payment\n at process (/different/checkout/shared/app.js:300:99)"}
    repeated = post(client, related)["incident"]
    assert repeated["id"] == first["id"] and repeated["occurrence_count"] == 2
    assert client.get(f"/api/incidents/{first['id']}/events").json()["total"] == 2
    for update in [{"service_name":"order-service"}, {"error_type":"OtherFailure"}, {"error_message":"Processor rejected refund"}, {"endpoint":"/different"}, {"stack_trace":"error\n at refund (/app/refund.js:2:2)"}]:
        assert post(client, {**event(), **update})["incident"]["id"] != first["id"]


def test_window_resolution_and_reopening(api):
    client, factory, settings = api
    first = post(client)["incident"]
    with factory() as db:
        row = db.get(Incident, first["id"])
        row.last_received_at = now() - timedelta(seconds=settings.dedup_window_seconds + 1)
        db.commit()
    second = post(client)["incident"]
    assert first["id"] != second["id"]
    assert second["recurrence_of"] == first["id"]
    url = f"/api/incidents/{second['id']}/status"
    assert client.patch(url, headers=HEADERS, json={"status":"RESOLVED"}).status_code == 409
    for status in ["INVESTIGATING", "RESOLVED"]:
        assert client.patch(url, headers=HEADERS, json={"status":status}).status_code == 200
    assert post(client)["incident"]["recurrence_of"] == second["id"]
    assert client.patch(url, headers=HEADERS, json={"status":"OPEN"}).json()["incident"]["status"] == "OPEN"
    assert client.patch(url, headers=HEADERS, json={"status":"BAD"}).status_code == 422
    settings.enable_incident_management = False
    assert client.patch(url, headers=HEADERS, json={"status":"OPEN"}).status_code == 403


def test_management_auth_and_missing_records(api):
    client, _, _ = api
    row = post(client)["incident"]
    assert client.patch(f"/api/incidents/{row['id']}/status", json={"status":"INVESTIGATING"}).status_code == 401
    missing = str(uuid4())
    for suffix in ["", "/events"]:
        assert client.get(f"/api/incidents/{missing}{suffix}").status_code == 404
    assert client.patch(f"/api/incidents/{missing}/status", headers=HEADERS, json={"status":"OPEN"}).status_code == 404
    assert client.get('/api/incidents/not-a-uuid').status_code == 422


def test_filters_pagination_summary_and_timestamp_order(api):
    client, _, _ = api
    post(client)
    post(client, {**event(), "service_name":"user-service", "severity":"warning", "http_status":401, "error_type":"AuthenticationError"})
    result = client.get('/api/incidents?page_size=1').json()
    assert result["total"] == 2 and len(result["items"]) == 1
    assert client.get('/api/incidents?page=2&page_size=1').json()["items"][0]["id"] != result["items"][0]["id"]
    for query in ["service=user-service", "severity=medium", "search=AuthenticationError"]:
        assert client.get('/api/incidents?' + query).json()["total"] == 1
    assert client.get('/api/incidents?status=RESOLVED').json()["total"] == 0
    assert client.get('/api/incidents?search=%25').json()["total"] == 0
    assert client.get('/api/incidents?page_size=1000').status_code == 422
    summary = client.get('/api/incidents/summary').json()
    assert summary["active"] == 2 and sum(x["events"] for x in summary["history"]) == 2
    assert len(client.get('/api/services').json()["items"]) == 3


def test_redaction_before_persistence(api):
    client, factory, _ = api
    payload = {**event(), "error_message":"token=secret-token password=secret-password Bearer secret-bearer ada@example.test https://user:secret-userinfo@example.test", "endpoint":"/payments?token=secret-query"}
    result = post(client, payload)
    assert "secret-" not in str(result)
    with factory() as db:
        assert "secret-" not in str(db.scalar(select(IncidentEvent)).evidence)


def test_concurrent_duplicate_delivery(api):
    client, _, _ = api
    payload = event()
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: client.post('/api/incidents/events?wait=true', headers=HEADERS, json=payload), range(4)))
    assert all(response.status_code == 200 for response in responses)
    assert sum(not response.json()["duplicate"] for response in responses) == 1
    assert client.get('/api/incidents').json()["items"][0]["occurrence_count"] == 1


def test_sqlite_restart_persistence(api):
    client, factory, _ = api
    row = post(client)["incident"]
    engine = factory.kw["bind"]
    engine.dispose()
    with factory() as fresh:
        assert fresh.get(Incident, row["id"]).occurrence_count == 1
        assert fresh.scalar(select(IncidentEvent)).incident_id == row["id"]


def test_health_monitor_failure_recovery_and_stop():
    async def run():
        settings = Settings(monitor_interval_seconds=.1)
        broken = False
        async def handler(request):
            if broken: return httpx.Response(503)
            name = request.url.host.split('.')[0] + '-service'
            return httpx.Response(200, json={"success":True,"data":{"service":name,"status":"healthy"}})
        settings.user_service_url = 'http://user.test'
        settings.order_service_url = 'http://order.test'
        settings.payment_service_url = 'http://payment.test'
        monitor = ServiceMonitor(settings, httpx.MockTransport(handler))
        assert monitor.states['payment-service']['status'] == 'Unknown'
        async with httpx.AsyncClient(transport=monitor.transport) as http:
            await monitor.tick(http)
            assert all(s['status']=='Healthy' for s in monitor.states.values())
            broken = True
            await monitor.tick(http)
            assert monitor.states['payment-service']['status'] == 'Degraded'
            await monitor.tick(http); await monitor.tick(http)
            assert monitor.states['payment-service']['status'] == 'Unavailable'
            broken = False
            await monitor.tick(http)
            assert monitor.states['payment-service']['consecutive_failures'] == 0
        task = asyncio.create_task(monitor.run())
        await asyncio.sleep(0)
        monitor.stop()
        await asyncio.wait_for(task, 1)
    asyncio.run(run())


def test_source_timestamp_bounds_and_numeric_evidence(api):
    client, _, _ = api
    original = event()
    first = post(client, original)["incident"]
    older = {**event(), "timestamp": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()}
    second = post(client, older)["incident"]
    assert second["id"] == first["id"]
    assert second["first_seen"] < first["first_seen"] and second["last_seen"] == first["last_seen"]
    a = post(client, {**event(), "error_message":"Account 123 rejected"})["incident"]
    b = post(client, {**event(), "error_message":"Account 456 rejected"})["incident"]
    assert a["id"] == b["id"]
    history = client.get(f"/api/incidents/{a['id']}/events").json()["items"]
    assert {e["error_message"] for e in history} == {"Account 123 rejected", "Account 456 rejected"}


@pytest.mark.parametrize("mode", ["timeout", "malformed", "wrong-service"])
def test_monitor_rejects_invalid_health(mode):
    async def run():
        async def handler(request):
            if mode == "timeout": raise httpx.ReadTimeout("private-network-details")
            if mode == "malformed": return httpx.Response(200, text="not-json")
            return httpx.Response(200, json={"success":True,"data":{"service":"wrong","status":"healthy"}})
        monitor = ServiceMonitor(Settings(), httpx.MockTransport(handler))
        async with httpx.AsyncClient(transport=monitor.transport) as client:
            await monitor.tick(client)
        assert all(state["available"] is False for state in monitor.states.values())
        assert all("private-network-details" not in str(state) for state in monitor.states.values())
    asyncio.run(run())


def test_management_remote_client_and_cors(api):
    client, _, settings = api
    row = post(client)["incident"]
    from starlette.requests import Request
    from fastapi import HTTPException
    from app.incidents import management_auth
    request = Request({"type":"http", "client":("203.0.113.10", 1234), "headers":[]})
    with pytest.raises(HTTPException) as exc:
        management_auth(request, "Bearer " + TOKEN)
    assert exc.value.status_code == 403
    response = client.options('/api/incidents/events', headers={"Origin":"https://untrusted.example", "Access-Control-Request-Method":"POST"})
    assert response.status_code == 400
    assert 'access-control-allow-origin' not in response.headers
    assert client.patch(f"/api/incidents/{row['id']}/status", headers=HEADERS, json={"status":"INVESTIGATING"}).status_code == 200


@pytest.mark.parametrize("left,right", [
    ("Failed to renew lease for [DFSClient_NONMAPREDUCE_123] for 30 seconds",
     "Failed to renew lease for [DFSClient_NONMAPREDUCE_999] for 15 seconds"),
    ("HDFS blk_-12 from 10.2.3.4:8080", "HDFS blk_99 from 192.168.1.1:80"),
    ("read /var/foo/a.txt at [2001:db8::1]:80", "read /opt/bar/b.txt at ::1"),
    ("trace 0xabc fedcba987654", "trace 0xdef 0123456789ab"),
])
def test_variable_templates(api, left, right):
    client, _, _ = api
    first = post(client, {**event(), "error_message": left, "endpoint": "/foo/123"})["incident"]
    second = post(client, {**event(), "error_message": right, "endpoint": f"/foo/{uuid4()}"})["incident"]
    assert first["template"] and first["id"] == second["id"]
    assert post(client, {**event(), "error_message": "Out of memory"})["incident"]["id"] != first["id"]


def test_legacy_signatures(api):
    client, _, settings = api
    settings.grouping_mode = "legacy"
    payload = {**event(), "error_message": "request 123"}
    first = post(client, payload)["incident"]
    assert first["template"] is None and first["error_signature"] == signature(payload)
    assert post(client, {**event(), "error_message": "request 456"})["incident"]["id"] != first["id"]


def test_restart_preserves_clusters(tmp_path):
    from app.grouping import Grouping
    group = Grouping(tmp_path)
    group.group(event())
    payload = {**event(), "error_message": "read failed at 123"}
    expected = group.group(payload)
    assert Grouping(tmp_path).group(payload) == expected


def test_upgrade_old_incidents_twice(tmp_path):
    from app.database import initialize_database
    engine = build_engine(f"sqlite:///{tmp_path}/old.db")
    with engine.begin() as db:
        db.exec_driver_sql("CREATE TABLE incidents (id TEXT PRIMARY KEY)")
        db.exec_driver_sql("INSERT INTO incidents VALUES ('old')")
    initialize_database(engine)
    initialize_database(engine)
    with engine.connect() as db:
        assert db.exec_driver_sql("SELECT id,template,recurrence_of FROM incidents").one() == ("old", None, None)


def log_event(**changes):
    return {"schema_version": "2", "event_id": str(uuid4()), "service_name": "hdfs.worker_2",
            "timestamp": now().isoformat() + "Z", "error_type": "DataNode",
            "error_message": "Block lost", "source": "syslog", "level": "WARN", **changes}


def test_registry_and_non_http_evidence(api):
    from app.models import Service
    client, factory, settings = api
    settings.auto_register_services = False
    payload = log_event(count=12, attributes={"token": "private", "port": 9, "busy": True, "ratio": 0.5})
    assert client.post("/api/incidents/events", headers=HEADERS, json=payload).status_code == 422
    settings.auto_register_services = True
    first = post(client, payload)["incident"]
    settings.auto_register_services = False
    assert first["occurrence_count"] == 12 and first["severity"] == "medium"
    assert first["endpoint"] is None and first["http_status"] is None
    assert post(client, payload)["duplicate"]
    second = post(client, log_event(level="FATAL", count=3))["incident"]
    assert second["id"] == first["id"] and second["occurrence_count"] == 15
    assert post(client, log_event())["incident"]["severity"] == "critical"
    name = payload["service_name"]
    assert client.get("/api/incidents", params={"service": name}).json()["total"] == 1
    history = client.get(f"/api/incidents/{first['id']}/events").json()["items"]
    assert len(history) == 3 and all(e["duration_ms"] is None and e["request_id"] is None for e in history)
    attrs = next(e["attributes"] for e in history if e["event_id"] == payload["event_id"])
    assert attrs == {**payload["attributes"], "token": "[REDACTED]"}
    registry = {s["service_name"]: s for s in client.get("/api/services").json()["items"]}
    assert registry[name]["monitored"] is False
    with factory.begin() as db:
        row = db.get(Service, name)
        assert row.base_url is None and row.source_root is None
        monitor = ServiceMonitor(settings, factory=factory)
        assert name not in monitor.urls
        row.base_url = "http://127.0.0.1:3333"
    monitor.refresh()
    assert monitor.urls[name] == "http://127.0.0.1:3333"


@pytest.mark.parametrize("level,expected", [
    ("fatal", "critical"), ("CRITICAL", "critical"), ("EMERG", "critical"),
    ("ALERT", "critical"), ("ERROR", "high"), ("SEVERE", "high"),
    ("WARN", "medium"), ("WARNING", "medium"),
])
def test_level_mapping(api, level, expected):
    client, _, _ = api
    assert post(client, log_event(level=level))["incident"]["severity"] == expected
    assert post(client, log_event(http_status=504))["incident"]["severity"] == "critical"


@pytest.mark.parametrize("changes", [
    {"service_name": "Bad"}, {"service_name": "../a"}, {"service_name": "a"*64},
    {"count": True}, {"count": 0}, {"count": 1000001}, {"attributes": {"a": []}},
    {"attributes": {"a": "v"*513}}, {"attributes": {"a"*65: 1}},
    {"attributes": {str(i): i for i in range(33)}}, {"source": "invalid"},
    {"level": "DEBUG"}, {"schema_version": 2}, {"severity": "error"},
])
def test_v2_invalid(api, changes):
    response = api[0].post("/api/incidents/events", headers=HEADERS, json=log_event(**changes))
    assert response.status_code == 422


def test_v2_explicit_severity_and_limits(api):
    payload = log_event(severity="critical", count=1_000_000, attributes={"x"*64: "y"*512})
    del payload["level"]
    result = post(api[0], payload)["incident"]
    assert result["severity"] == "critical" and result["occurrence_count"] == 1_000_000


def test_v1_sqlite_migration_preserves_events(tmp_path):
    from sqlalchemy.schema import CreateTable
    from sqlalchemy import inspect
    from app.database import initialize_database
    engine = build_engine(f"sqlite:///{tmp_path}/previous.db")
    with engine.begin() as conn:
        for model in (Incident, IncidentEvent):
            ddl = str(CreateTable(model.__table__).compile(engine))
            ddl = ddl.replace("http_status INTEGER,", "http_status INTEGER NOT NULL,")
            conn.exec_driver_sql(ddl)
    factory = sessionmaker(bind=engine)
    with factory.begin() as db:
        row = Incident(service_name="a", title="a", severity="high", error_signature="abc",
                       error_type="a", error_message="a", endpoint="/", http_status=500,
                       first_seen=now(), last_seen=now())
        db.add(row)
        db.flush()
        db.add(IncidentEvent(event_id="old", incident_id=row.id, timestamp=now(), request_id="r",
                             error_type="a", message="a", http_status=500, duration_ms=1, evidence={"kept": True}))
    initialize_database(engine)
    initialize_database(engine)
    with factory() as db:
        assert db.scalar(select(IncidentEvent).join(Incident)).evidence == {"kept": True}
        assert len(inspect(engine).get_check_constraints("incidents")) == 2
        for table in ("incidents", "incident_events"):
            assert next(c for c in inspect(engine).get_columns(table) if c["name"] == "http_status")["nullable"]


def test_registered_source_scope(tmp_path):
    from app.agent_evidence import RepositoryReader
    from app.evidence_export import source_path
    from app.service_catalog import source_roots
    folder = tmp_path / "services" / "custom"
    folder.mkdir(parents=True)
    (folder / "test.js").write_text("hello")
    reader = RepositoryReader(tmp_path)
    token = source_roots.set({"worker": "services/custom", "empty": None, "bad": "services/../outside"})
    try:
        assert reader.read("services/custom/test.js", "worker")[0] == "hello"
        source_path("services/custom/test.js", "worker")
        for service in ("empty", "bad", "unknown"):
            with pytest.raises(ValueError):
                reader.read("services/custom/test.js", service)
            with pytest.raises(ValueError):
                source_path("services/custom/test.js", service)
    finally:
        source_roots.reset(token)


def test_queue_acceptance_and_duplicate_in_one_transaction(api):
    client, factory, _ = api
    payload = log_event(count=3)
    second = log_event(level="FATAL", count=5)
    response = client.post("/api/incidents/events/batch", headers=HEADERS, json=[
        payload, payload, {"bad": "private"}, second,
    ])
    assert response.status_code == 202
    assert [r["status"] for r in response.json()["results"]] == [202, 202, 422, 202]
    assert "private" not in response.text
    acknowledged = client.post("/api/incidents/events", headers=HEADERS, json=second)
    assert acknowledged.status_code == 202
    assert acknowledged.json() == {"status": "accepted", "event_id": second["event_id"]}
    barrier = post(client, second)
    assert barrier["duplicate"] and barrier["incident"]["occurrence_count"] == 8
    assert barrier["incident"]["severity"] == "critical"
    with factory() as db:
        assert len(db.scalars(select(IncidentEvent)).all()) == 2
    metrics = client.get("/api/health").json()["ingest"]
    assert metrics["queue_depth"] == metrics["dropped"] == 0
    assert metrics["accepted"] == 5 and metrics["written"] == 2
    assert metrics["duplicates"] == 3 and metrics["last_batch_ms"] > 0


def test_batch_limits_and_registration(api):
    client, _, settings = api
    url = "/api/incidents/events/batch"
    assert client.post(url, json=[event()]).status_code == 401
    for payload in ([], [event()] * 501, {"events": "bad"}):
        assert client.post(url, headers=HEADERS, json=payload).status_code == 422
    settings.auto_register_services = False
    response = client.post(url, headers=HEADERS, json={"events": [
        event(), log_event(), {"x": "x" * 33000},
    ]})
    assert [r["status"] for r in response.json()["results"]] == [202, 422, 413]
    payload = event()
    response = client.post(url, headers=HEADERS, json=[payload] * 500)
    assert response.status_code == 202 and len(response.json()["results"]) == 500
    assert post(client, payload)["duplicate"]


def test_backpressure_and_partial_batch(api):
    client, _, _ = api
    with patch.object(app.state.ingest.queue, "full", return_value=True):
        for path, data in [("", event()), ("/batch", [event()])]:
            response = client.post("/api/incidents/events" + path, headers=HEADERS, json=data)
            assert response.status_code == 429 and response.headers["retry-after"] == "1"
    assert client.get("/api/health").json()["ingest"]["dropped"] == 2


def test_admission_times_bound_grouping_and_one_commit(api):
    from sqlalchemy import event as sql_event
    from app.grouping import Grouping
    from app.incidents import write_batch
    _, factory, settings = api
    commits = []
    engine = factory.kw["bind"]
    sql_event.listen(engine, "commit", lambda _: commits.append(True))
    start = now()
    events = [(EventInput.model_validate(event()), start + timedelta(seconds=t))
              for t in [0, 10, 10 + settings.dedup_window_seconds + 1]]
    results = write_batch(factory, Grouping(), settings, events)
    assert len(commits) == 1
    assert results[1]["incident"]["occurrence_count"] == 2
    assert results[2]["incident"]["recurrence_of"] == results[0]["incident"]["id"]


def test_batch_partial_backpressure(api):
    client, _, _ = api
    ingest = app.state.ingest
    original = ingest.submit

    def limited(item):
        if item[0].error_type == "Busy":
            raise asyncio.QueueFull
        return original(item)

    with patch.object(ingest, "submit", side_effect=limited):
        response = client.post("/api/incidents/events/batch", headers=HEADERS,
                               json=[event(), {**event(), "error_type": "Busy"}])
    assert response.status_code == 202 and response.headers["retry-after"] == "1"
    assert [item["status"] for item in response.json()["results"]] == [202, 429]


def test_duplicate_delivery_does_not_register_another_service(api):
    client, _, _ = api
    first = log_event()
    second = {**first, "service_name": "discarded"}
    response = client.post("/api/incidents/events/batch", headers=HEADERS, json=[first, second])
    assert response.status_code == 202
    assert post(client, second)["duplicate"]
    assert "discarded" not in {item["service_name"] for item in client.get("/api/services").json()["items"]}


def test_batch_recovers_good_events_after_rollback(api, caplog):
    client, factory, _ = api
    events = [event() for _ in range(50)]
    bad = events[24]
    bad["error_message"] = "private-payload"
    with factory.begin() as db:
        if db.get_bind().dialect.name == "postgresql":
            db.connection().exec_driver_sql(f"ALTER TABLE incident_events ADD CONSTRAINT reject_one CHECK (event_id <> '{bad['event_id']}')")
        else:
            db.connection().exec_driver_sql(f"""
            CREATE TRIGGER reject_one BEFORE INSERT ON incident_events
            WHEN NEW.event_id = '{bad["event_id"]}'
            BEGIN SELECT RAISE(ABORT, 'private-error'); END
        """)
    ingest = app.state.ingest
    with patch.object(ingest, "write", wraps=ingest.write) as write:
        response = client.post("/api/incidents/events/batch", headers=HEADERS, json=events)
        assert response.status_code == 202
        client.portal.call(asyncio.wait_for, ingest.queue.join(), 5)
        assert [len(call.args[0]) for call in write.call_args_list] == [50] + [1] * 50
    with factory() as db:
        assert set(db.scalars(select(IncidentEvent.event_id))) == {
            item["event_id"] for item in events if item is not bad
        }
        assert db.scalar(select(Incident.occurrence_count)) == 49
    assert (ingest.written, ingest.dropped) == (49, 1)
    assert bad["event_id"] in caplog.text
    assert "private-" not in caplog.text and events[0]["event_id"] not in caplog.text


def test_batch_byte_boundary(api):
    import json
    client, _, settings = api
    assert settings.ingest_batch_max_bytes == 2 * 1024 * 1024
    body = json.dumps([event()]).encode().ljust(settings.ingest_batch_max_bytes)
    url = "/api/incidents/events/batch"
    headers = {**HEADERS, "Content-Type": "application/json"}
    assert client.post(url, headers=headers, content=body).status_code == 202
    assert client.post(url, headers=headers, content=body + b" ").status_code == 413
    assert app.state.ingest.accepted == 1


def test_correlated_evidence_before_template_grouping(api):
    client, factory, _ = api
    ids = []
    for ip in ("192.0.2.10", "192.0.2.11"):
        payload = log_event(error_message=f"failure at {ip}", stack_trace=f"at connect {ip}:80",
                            endpoint=f"/nodes/{ip}?peer={ip}&token=private",
                            attributes={"peer": ip, "number": 4111111111111111, "port": 80})
        row = post(client, payload)["incident"]
        ids.append(row["id"])
        assert ip not in str(row) and "private" not in str(row)
        with factory() as db:
            data = db.scalar(select(IncidentEvent).where(IncidentEvent.event_id == payload["event_id"])).evidence
        token = data["attributes"]["peer"]
        assert ip not in str(data) and "private" not in str(data)
        assert token.startswith("<ip:") and token in data["error_message"] and token in data["stack_trace"]
        assert data["endpoint"] == f"/nodes/{token}"
        assert data["attributes"]["number"].startswith("<card:") and data["attributes"]["port"] == 80
    assert ids[0] == ids[1]


def test_backfill_batches(api, capsys):
    from app.redaction_backfill import backfill

    client, factory, _ = api
    post(client)
    raw = "alice@example.org"
    with factory.begin() as db:
        incident = db.scalar(select(Incident))
        incident.error_message = incident.stack_trace = raw
        incident.endpoint = "/" + raw + "?private=yes"
        for _ in range(500):
            db.add(IncidentEvent(incident_id=incident.id, event_id=str(uuid4()), timestamp=now(),
                                 error_type="Test", message=raw,
                                 evidence={"nested": [raw], "attributes": {"password": "hidden"}}))
    capsys.readouterr()
    for apply, count in [(False, 500), (True, 500), (True, 0)]:
        backfill(factory, b"test", apply)
        assert capsys.readouterr().out.splitlines() == [
            f"incidents scanned=1 changed={int(bool(count))}",
            f"incident_events scanned=501 changed={count}",
        ]
        with factory() as db:
            incident = db.scalar(select(Incident))
            last = db.scalar(select(IncidentEvent).order_by(IncidentEvent.id.desc()))
            if apply:
                assert incident.error_message.startswith("<email:")
                assert incident.stack_trace == last.message == incident.error_message
                assert incident.endpoint == "/" + last.message
                assert last.evidence == {"nested": [last.message], "attributes": {"password": "[REDACTED]"}}
            else:
                assert incident.error_message == last.message == last.evidence["nested"][0] == raw


def test_optional_ranker(api):
    client, _, settings = api
    url = "/api/incidents/" + post(client)["incident"]["id"]
    assert "root_cause_prediction" not in client.get(url).json()["incident"]
    settings.root_cause_ranker_enabled = True
    with patch("app.root_cause.load_bundle", side_effect=FileNotFoundError):
        assert client.get(url).json()["incident"]["root_cause_prediction"] is None
    result = {"services": [{"service_name": "payment-service", "confidence": .8}],
              "category": "dependency", "confidence": .6}
    with patch("app.root_cause.load_bundle", return_value={"kinds": ["PaymentFailure"]}), \
         patch("app.root_cause.predict", return_value=result) as predict:
        prediction = client.get(url).json()["incident"]["root_cause_prediction"]
        assert prediction == dict(result, label="predicted", evidence="events_only")
        rows = predict.call_args.args[1]
        assert len(rows) == 3
        assert rows["payment-service"]["type:PaymentFailure"] == 1
