"""Convert complete Collector delta flushes into immutable UTC request windows."""

from collections import defaultdict
from datetime import datetime, timezone
import json
import math

from fastapi import HTTPException
from google.protobuf.json_format import ParseDict
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
)
from opentelemetry.proto.metrics.v1.metrics_pb2 import AGGREGATION_TEMPORALITY_DELTA

from app.metrics import Window, store


def attrs(items):
    return {
        a.key: getattr(a.value, a.value.WhichOneof("value") or "string_value")
        for a in items
    }


def window(service, end, points):
    calls = errors = 0
    bounds = counts = None
    for metric, point, status in points:
        kind = metric.WhichOneof("data")
        if (
            getattr(metric, kind).aggregation_temporality
            != AGGREGATION_TEMPORALITY_DELTA
            or point.flags & 1
        ):
            raise ValueError
        if kind == "sum":
            field = point.WhichOneof("value")
            value = getattr(point, field) if field else None
            if value is None or value < 0 or int(value) != value:
                raise ValueError
            calls += int(value)
            if str(status).upper() in ("STATUS_CODE_ERROR", "ERROR", "2"):
                errors += int(value)
        else:
            factor = {"ms": 1, "s": 1000, "us": 0.001, "ns": 0.000001}.get(metric.unit)
            if not factor or not point.explicit_bounds:
                raise ValueError
            edges = [x * factor for x in point.explicit_bounds]
            if (
                len(point.bucket_counts) != len(edges) + 1
                or sum(point.bucket_counts) != point.count
                or any(not math.isfinite(x) or x < 0 for x in edges)
                or any(a >= b for a, b in zip(edges, edges[1:]))
            ):
                raise ValueError
            if bounds is None:
                bounds, counts = edges, list(point.bucket_counts)
            elif edges != bounds:
                raise ValueError
            else:
                for i, n in enumerate(point.bucket_counts):
                    counts[i] += n
    if not end or not counts or sum(counts) != calls:
        raise ValueError

    def percentile(q):
        if not calls:
            return None
        remaining = math.ceil(q * calls)
        for limit, count in zip(bounds, counts):
            remaining -= count
            if remaining <= 0:
                return limit
        return bounds[-1]  # Open-ended overflow bucket.

    return Window(
        service_name=service,
        timestamp=datetime.fromtimestamp(end - 10, timezone.utc),
        seconds=10,
        requests=calls,
        request_rate=calls / 10,
        count_4xx=0,
        count_5xx=errors,
        error_rate=errors / calls if calls else 0,
        p50_ms=percentile(0.5),
        p95_ms=percentile(0.95),
    )


def convert(body, binary):
    req = ExportMetricsServiceRequest()
    if binary:
        req.ParseFromString(body)
    else:
        data = json.loads(body)
        if not isinstance(data, dict) or not isinstance(
            data.get("resourceMetrics"), list
        ):
            raise ValueError
        ParseDict(data, req, ignore_unknown_fields=True, max_recursion_depth=32)
    groups = defaultdict(list)
    total = skipped = 0
    for resource in req.resource_metrics:
        default = attrs(resource.resource.attributes).get("service.name")
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                kind = metric.WhichOneof("data")
                if not kind:
                    continue
                supported = (metric.name.split(".")[-1], kind) in {
                    ("calls", "sum"),
                    ("duration", "histogram"),
                    ("latency", "histogram"),
                }
                for point in getattr(metric, kind).data_points:
                    total += 1
                    if total > 1000:
                        raise HTTPException(413, "Too many data points")
                    tags = attrs(point.attributes)
                    service = tags.get("service.name", default)
                    if (
                        not supported
                        or not isinstance(service, str)
                        or not point.time_unix_nano
                    ):
                        skipped += 1
                        continue
                    # Client and internal spans duplicate downstream server requests.
                    if str(tags.get("span.kind", "server")).lower() not in (
                        "span_kind_server",
                        "server",
                        "2",
                        "span_kind_consumer",
                        "consumer",
                        "5",
                    ):
                        continue
                    end = point.time_unix_nano // 10_000_000_000 * 10
                    groups[service, end].append(
                        (metric, point, tags.get("status.code"))
                    )
    windows = []
    for (service, end), points in groups.items():
        try:
            windows.append((window(service, end, points), len(points)))
        except (ValueError, OverflowError, OSError):
            skipped += len(points)
    return windows, skipped


def persist(factory, windows, allowed):
    rows = [w.model_dump() for w, _ in windows if w.service_name in allowed]
    if rows:
        with factory.begin() as db:
            store(db, rows)
    return sum(n for w, n in windows if w.service_name not in allowed)
