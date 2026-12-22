import hmac
import json
from datetime import timedelta
import pytest
from sqlalchemy import select
from pydantic import SecretStr
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
)
from app.models import Incident, IncidentEvent
from test_incidents import api, HEADERS


def test_alertmanager(api):
    client, factory, cfg = api
    path = "/api/integrations/alertmanager"
    cfg.alertmanager_service_label = "application"
    a = {
        "fingerprint": "71b1243a009d1ffc",
        "labels": {
            "alertname": "TargetDown",
            "application": "payment-service",
            "job": "order-service",
        },
        "annotations": {"summary": "Down at 10.2.3.4"},
        "startsAt": "2026-01-01T12:00:00Z",
        "endsAt": "0001-01-01T00:00:00Z",
        "generatorURL": "https://prom.example.org/graph",
    }
    for status in ("firing", "resolved"):
        a["status"] = status
        if status == "resolved":
            a["endsAt"] = "2026-01-01T12:45:00Z"
            a["annotations"]["summary"] = "Recovered"
            with factory.begin() as db:
                db.scalar(select(Incident)).last_received_at -= timedelta(days=2)
        body = {
            "version": "4",
            "groupKey": "{}:{alertname=TargetDown}",
            "status": status,
            "receiver": "opsguard",
            "alerts": [a],
        }
        for _ in range(2):
            r = client.post(path, json=body, headers=HEADERS)
            assert r.status_code == 200, r.text
    with factory() as db:
        i = db.scalars(select(Incident)).one()
        assert (i.status, i.service_name, i.error_type) == (
            "OPEN",
            "payment-service",
            "TargetDown",
        )
        events = db.scalars(
            select(IncidentEvent).order_by(IncidentEvent.timestamp)
        ).all()
        assert [e.evidence["attributes"]["status"] for e in events] == [
            "firing",
            "resolved",
        ]
        assert "10.2.3.4" not in events[0].message and events[1].incident_id == i.id
    assert client.post(path, headers=HEADERS, content=b"x" * 1048577).status_code == 413


@pytest.mark.parametrize("issue", [False, True])
def test_sentry(api, issue):
    client, factory, cfg = api
    path = "/api/integrations/sentry"
    cfg.sentry_client_secret = SecretStr("test-only-client")
    cfg.sentry_project_services = {"478": "order-service"}
    if issue:
        data = {
            "issue": {
                "id": "135",
                "project": {"slug": "order-service"},
                "metadata": {
                    "type": "ValueError",
                    "value": "bad address user@example.com",
                },
                "title": "ValueError",
            }
        }
    else:
        data = {
            "event": {
                "event_id": "3f1ae8f01c044158b58c47db7149829a",
                "project": 478,
                "exception": {
                    "values": [
                        {
                            "type": "ValueError",
                            "value": "bad address user@example.com",
                            "stacktrace": {
                                "frames": [
                                    {
                                        "function": "pay",
                                        "filename": "cart.py",
                                        "lineno": 42,
                                    }
                                ]
                            },
                        }
                    ]
                },
            }
        }
    raw = json.dumps(
        {"action": "created" if issue else "triggered", "data": data}, indent=2
    ).encode()
    headers = {
        "Sentry-Hook-Signature": hmac.digest(b"test-only-client", raw, "sha256").hex()
    }
    assert client.post(path, headers=headers, content=raw + b" ").status_code == 401
    assert client.post(path, headers=headers, content=raw).status_code == 200
    with factory() as db:
        e = db.scalars(select(IncidentEvent)).one()
        assert e.error_type == "ValueError" and "user@example.com" not in e.message
        if not issue:
            assert "cart.py:42" in e.evidence["stack_trace"]


@pytest.mark.parametrize("binary", [False, True])
def test_otlp(api, binary):
    client, factory, _ = api
    trace = "5b8efff798038103d269b633813fc60c"
    span = "eee19b7ec3c1b174"
    fields = {
        "exception.type": "OSError",
        "exception.stacktrace": "trace 192.168.0.1",
        "exception.message": "bad IO",
    }
    if binary:
        req = ExportLogsServiceRequest()
        logs = req.resource_logs.add()
        logs.resource.attributes.add(key="service.name").value.string_value = (
            "order-service"
        )
        records = logs.scope_logs.add().log_records
        records.add(severity_number=13)
        record = records.add(
            severity_number=17,
            trace_id=bytes.fromhex(trace),
            span_id=bytes.fromhex(span),
        )
        for k, v in fields.items():
            record.attributes.add(key=k).value.string_value = v
        response = client.post(
            "/v1/logs",
            content=req.SerializeToString(),
            headers={**HEADERS, "content-type": "application/x-protobuf"},
        )
    else:
        record = {
            "severityNumber": 21,
            "severityText": "FATAL",
            "timeUnixNano": "1710000000000000000",
            "traceId": trace,
            "spanId": span,
            "attributes": [
                {"key": k, "value": {"stringValue": v}} for k, v in fields.items()
            ],
        }
        response = client.post(
            "/v1/logs",
            headers=HEADERS,
            json={
                "resourceLogs": [
                    {
                        "resource": {
                            "attributes": [
                                {
                                    "key": "service.name",
                                    "value": {"stringValue": "order-service"},
                                }
                            ]
                        },
                        "scopeLogs": [{"logRecords": [{"severityNumber": 9}, record]}],
                    }
                ]
            },
        )
    assert response.status_code == 200, response.text
    assert response.content == (b"" if binary else b"{}")
    with factory() as db:
        e = db.scalars(select(IncidentEvent)).one()
        assert e.error_type == "OSError" and e.message == "bad IO"
        assert e.evidence["attributes"] == dict(
            integration="otlp", trace_id=trace, span_id=span
        )
        assert "192.168" not in e.evidence["stack_trace"]


def test_unmatched_recovery_is_not_a_new_incident(api):
    client, factory, cfg = api
    body = {
        "version": "4",
        "alerts": [
            {
                "fingerprint": "caaabcd1",
                "status": "resolved",
                "labels": {"job": "payment-service", "alertname": "Lag"},
            }
        ],
    }
    response = client.post("/api/integrations/alertmanager", headers=HEADERS, json=body)
    assert response.json() == {"accepted": 0, "skipped": 0}
    with factory() as db:
        assert not db.scalar(select(Incident))


def test_mixed_alertmanager(api, caplog):
    client, factory, cfg = api
    cfg.auto_register_services = False
    alerts = [
        dict(
            labels=dict(service=name, alertname="Down"),
            fingerprint=name,
            status="firing",
        )
        for name in ["unknown-service", "payment-service"]
    ]
    result = client.post(
        "/api/integrations/alertmanager",
        headers=HEADERS,
        json=dict(version="4", alerts=alerts),
    )
    assert result.json() == dict(accepted=1, skipped=1)
    assert "unknown-service" in caplog.text
    with factory() as db:
        assert db.scalars(select(Incident.service_name)).all() == ["payment-service"]


@pytest.mark.parametrize("binary", [True, False])
def test_mixed_gzip_logs(api, caplog, binary):
    import gzip
    from google.protobuf.json_format import MessageToJson, Parse
    from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
        ExportLogsServiceResponse,
    )

    client, factory, cfg = api
    cfg.auto_register_services = False
    req = ExportLogsServiceRequest()
    for name, count in [("unknown-service", 2), ("payment-service", 1)]:
        resource = req.resource_logs.add()
        resource.resource.attributes.add(key="service.name").value.string_value = name
        scope = resource.scope_logs.add()
        for _ in range(count):
            scope.log_records.add(severity_number=17).body.string_value = "bad"
    body = (
        req.SerializeToString()
        if binary
        else b" " * 1048576 + MessageToJson(req).encode()
    )
    media = "application/x-protobuf" if binary else "application/json"
    r = client.post(
        "/v1/logs",
        headers={**HEADERS, "Content-Type": media, "Content-Encoding": "gzip"},
        content=gzip.compress(body),
    )
    assert r.status_code == 200, r.text
    reply = (
        ExportLogsServiceResponse.FromString(r.content)
        if binary
        else Parse(r.text, ExportLogsServiceResponse())
    )
    assert reply.partial_success.rejected_log_records == 2
    assert reply.partial_success.error_message and "unknown-service" in caplog.text
    with factory() as db:
        assert db.scalars(select(Incident.service_name)).all() == ["payment-service"]


def test_log_encoding_limits(api):
    import gzip

    client, _, _ = api
    member = gzip.compress(b" " * 4194304)
    for encoding, body, status in [
        ("br", b"x", 415),
        ("gzip", b"bad", 400),
        ("gzip", member * 2 + gzip.compress(b"x"), 413),
    ]:
        assert (
            client.post(
                "/v1/logs",
                headers={
                    **HEADERS,
                    "Content-Type": "application/json",
                    "Content-Encoding": encoding,
                },
                content=body,
            ).status_code
            == status
        )
