"""Collector contrib 0.167.0 output for 20, 40 and 350 ms payment spans."""

import gzip
import json
from pathlib import Path
import pytest
from google.protobuf.json_format import ParseDict
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
    ExportMetricsServiceResponse,
)
from sqlalchemy import select
from app.models import RequestMetric
from test_incidents import api, HEADERS

FIXTURE = Path(__file__).parent / "fixtures/spanmetrics.json"


@pytest.mark.parametrize("binary", [True, False])
@pytest.mark.parametrize("compressed", [True, False])
def test_capture(api, binary, compressed):
    client, factory, cfg = api
    cfg.auto_register_services = True
    data = json.loads(FIXTURE.read_text())
    headers = dict(HEADERS)
    if binary:
        headers["Content-Type"] = "application/x-protobuf"
        body = ParseDict(data, ExportMetricsServiceRequest()).SerializeToString()
    else:
        headers["Content-Type"] = "application/json"
        body = json.dumps(data).encode()
    if compressed:
        headers["Content-Encoding"] = "gzip"
        body = gzip.compress(body)
    for _ in range(2):
        r = client.post("/v1/metrics", headers=headers, content=body)
        assert r.status_code == 200, r.text
        assert r.headers["content-type"] == headers["Content-Type"]
        if binary:
            assert not ExportMetricsServiceResponse.FromString(r.content).HasField(
                "partial_success"
            )
        else:
            assert r.json() == {}
    with factory() as db:
        row = db.scalars(select(RequestMetric)).one()
        assert row.service_name == "payment"
        assert row.seconds == 10 and row.timestamp.second % 10 == 0
        assert (row.requests, row.count_5xx, row.count_4xx) == (3, 1, 0)
        assert (row.request_rate, row.error_rate) == (0.3, 1 / 3)
        assert (row.p50_ms, row.p95_ms) == (50, 500)


def test_partial_and_seconds(api):
    client, factory, cfg = api
    cfg.auto_register_services = False
    data = json.loads(FIXTURE.read_text())
    known = json.loads(FIXTURE.read_text().replace('"payment"', '"payment-service"'))
    hist = known["resourceMetrics"][0]["scopeMetrics"][0]["metrics"][1]
    hist["unit"] = "s"
    for p in hist["histogram"]["dataPoints"]:
        p["explicitBounds"] = [x / 1000 for x in p["explicitBounds"]]
    data["resourceMetrics"].extend(known["resourceMetrics"])
    reply = client.post("/v1/metrics", json=data, headers=HEADERS)
    assert int(reply.json()["partialSuccess"]["rejectedDataPoints"]) == 4
    with factory() as db:
        assert db.scalars(select(RequestMetric)).one().p95_ms == 500


def test_bad_window_and_limits(api):
    client, factory, _ = api
    path = "/v1/metrics"
    assert client.post(path, json={}).status_code == 401
    assert client.post(path, content=b"x", headers=HEADERS).status_code == 415
    h = {**HEADERS, "Content-Type": "application/json"}
    assert client.post(path, content=b"{", headers=h).status_code == 400
    assert client.post(path, content=b"x" * 1048577, headers=h).status_code == 413
    h["Content-Encoding"] = "gzip"
    assert client.post(path, content=b"x", headers=h).status_code == 400
    assert (
        client.post(path, content=gzip.compress(b"x" * 8388609), headers=h).status_code
        == 413
    )
    data = json.loads(FIXTURE.read_text())
    metrics = data["resourceMetrics"][0]["scopeMetrics"][0]["metrics"]
    metrics[0]["sum"]["aggregationTemporality"] = 2
    r = client.post(path, json=data, headers=HEADERS)
    assert int(r.json()["partialSuccess"]["rejectedDataPoints"]) == 4
    with factory() as db:
        assert not db.scalar(select(RequestMetric))


def test_multiple_windows_and_binary_rejection(api):
    client, factory, cfg = api
    cfg.auto_register_services = True
    req = ParseDict(json.loads(FIXTURE.read_text()), ExportMetricsServiceRequest())
    resource = req.resource_metrics[0]
    later = req.resource_metrics.add()
    later.CopyFrom(resource)
    for metric in later.scope_metrics[0].metrics:
        for point in getattr(metric, metric.WhichOneof("data")).data_points:
            point.time_unix_nano += 10_000_000_000
            point.start_time_unix_nano += 10_000_000_000
    unsupported = later.scope_metrics[0].metrics.add()
    unsupported.name = "unrelated"
    unsupported.gauge.data_points.add(as_int=3)
    response = client.post(
        "/v1/metrics",
        content=req.SerializeToString(),
        headers={**HEADERS, "Content-Type": "application/x-protobuf"},
    )
    reply = ExportMetricsServiceResponse.FromString(response.content)
    assert reply.partial_success.rejected_data_points == 1
    with factory() as db:
        rows = list(db.scalars(select(RequestMetric).order_by(RequestMetric.timestamp)))
        assert (
            len(rows) == 2
            and (rows[1].timestamp - rows[0].timestamp).total_seconds() == 10
        )
        from app.slo import burn

        assert burn(rows, 99)[0] == 6


def test_incomplete_histogram_and_point_limit(api):
    client, _, _ = api
    data = json.loads(FIXTURE.read_text())
    metrics = data["resourceMetrics"][0]["scopeMetrics"][0]["metrics"]
    metrics[1]["histogram"]["dataPoints"][0]["count"] = "20"
    reply = client.post("/v1/metrics", headers=HEADERS, json=data)
    assert int(reply.json()["partialSuccess"]["rejectedDataPoints"]) == 4
    metrics[0]["sum"]["dataPoints"] = [{}] * 1001
    assert client.post("/v1/metrics", headers=HEADERS, json=data).status_code == 413
