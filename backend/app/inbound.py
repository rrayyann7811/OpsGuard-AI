"""Authenticated vendor adapters. All accepted events use the v2 writer."""

import asyncio
import base64
import gzip
import io
import logging
import zlib
import hashlib
import hmac
import json
from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from google.protobuf.json_format import MessageToJson, ParseDict, ParseError
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
    ExportLogsServiceResponse,
)
from pydantic import PrivateAttr

from app.incidents import EventV2, allowed_services, authenticate
from app.models import now

router = APIRouter()


class PromEvent(EventV2):
    _firing_id: str | None = PrivateAttr(None)
    _alertmanager: bool = PrivateAttr(True)


def stable_id(*fields):
    raw = json.dumps(fields, separators=(",", ":")).encode()
    return UUID(bytes=hashlib.sha256(raw).digest()[:16], version=4)


def event(
    service, kind, message, attrs, *, at=None, stack=None, uid=None, model=EventV2
):
    return model(
        schema_version="2",
        service_name=service,
        event_id=uid or uuid4(),
        severity="error",
        timestamp=at or datetime.now(timezone.utc),
        error_type=kind,
        error_message=message,
        stack_trace=stack,
        attributes=attrs,
    )


def prometheus(body, config):
    data = json.loads(body)
    if str(data["version"]) != "4":
        raise ValueError
    for a in data["alerts"]:
        labels = a["labels"]
        service = labels.get(config.alertmanager_service_label) or labels["job"]
        status = a["status"]
        if status not in ("firing", "resolved") or not a["fingerprint"]:
            raise ValueError
        # startsAt distinguishes recurrences with the same label fingerprint.
        episode = ("alertmanager", service, a["fingerprint"], a.get("startsAt"))
        title = labels["alertname"]
        summary = a.get("annotations", {}).get("summary") or title
        resolved = status == "resolved"
        item = event(
            service,
            title,
            ("Resolved: " if resolved else "") + summary,
            {
                "integration": "alertmanager",
                "fingerprint": a["fingerprint"],
                "status": status,
            },
            at=a.get("endsAt" if resolved else "startsAt"),
            uid=stable_id(*episode, status),
            model=PromEvent,
        )
        if resolved:
            item._firing_id = str(stable_id(*episode, "firing"))
        yield item


def sentry(body, config):
    data = json.loads(body)
    payload = data.get("data", data)
    issue = payload.get("issue") or {}
    e = payload.get("event") or issue
    project = (
        issue.get("project")
        or payload.get("project")
        or e.get("project")
        or data.get("project")
    )
    if isinstance(project, dict):
        project = project.get("slug") or project.get("id")
    if not project or not e:
        raise ValueError
    service = config.sentry_project_services.get(str(project), str(project))
    meta = e.get("metadata") or {}
    values = (e.get("exception") or {}).get("values") or []
    for entry in e.get("entries", []):
        if entry.get("type") == "exception":
            values = entry["data"]["values"]
    exc = values[-1] if values else {}
    frames = (exc.get("stacktrace") or e.get("stacktrace") or {}).get("frames", [])
    stack = "\n".join(
        f"{f.get('function') or '?'} ({f.get('filename') or f.get('abs_path') or '?'}:{f.get('lineno') or f.get('lineNo') or '?'})"
        for f in frames
    )
    kind = exc.get("type") or meta.get("type") or "SentryIssue"
    message = (
        exc.get("value")
        or meta.get("value")
        or e.get("message")
        or e.get("title")
        or issue.get("title")
    )
    identity = e.get("event_id") or e.get("eventID") or e.get("id")
    yield event(
        service,
        kind,
        message,
        {"integration": "sentry"},
        stack=stack[:16384] or None,
        uid=(
            stable_id("sentry", service, identity, data.get("action"))
            if identity
            else None
        ),
    )


def logs(body, binary):
    req = ExportLogsServiceRequest()
    if binary:
        req.ParseFromString(body)
    else:
        data = json.loads(body)
        # OTLP JSON encodes trace and span IDs as hex, unlike protobuf JSON.
        for resource in data["resourceLogs"]:
            for scope in resource.get("scopeLogs", []):
                for row in scope.get("logRecords", []):
                    for key in ("traceId", "spanId"):
                        if key in row:
                            row[key] = base64.b64encode(
                                bytes.fromhex(row[key])
                            ).decode()
        ParseDict(data, req, ignore_unknown_fields=True, max_recursion_depth=32)
    for resource in req.resource_logs:
        attrs = {x.key: x.value.string_value for x in resource.resource.attributes}
        for scope in resource.scope_logs:
            for row in scope.log_records:
                if row.severity_number < 17:
                    continue
                if len(row.trace_id) not in (0, 16) or len(row.span_id) not in (0, 8):
                    raise ValueError
                fields = {x.key: x.value.string_value for x in row.attributes}
                stamp = row.time_unix_nano or row.observed_time_unix_nano
                yield event(
                    attrs["service.name"],
                    fields.get("exception.type") or "OTLPError",
                    fields.get("exception.message")
                    or row.body.string_value
                    or row.severity_text
                    or "ERROR",
                    {
                        "integration": "otlp",
                        "trace_id": row.trace_id.hex(),
                        "span_id": row.span_id.hex(),
                    },
                    at=(
                        datetime.fromtimestamp(stamp / 1e9, timezone.utc)
                        if stamp
                        else None
                    ),
                    stack=fields.get("exception.stacktrace") or None,
                )


async def accept(request, events, *, partial=False):
    try:
        batch = []
        for item in events:
            if len(batch) >= 1000:
                raise HTTPException(413, "Too many records")
            batch.append(item)
    except (
        KeyError,
        ValueError,
        TypeError,
        AttributeError,
        OverflowError,
        OSError,
        RecursionError,
        DecodeError,
        ParseError,
    ):
        raise HTTPException(400, "Invalid integration payload") from None
    allowed = await allowed_services(request, batch)
    unknown = {e.service_name for e in batch if e.service_name not in allowed}
    skipped = 0
    if unknown:
        if not partial:
            raise HTTPException(422, "Unregistered service")
        registered = [e for e in batch if e.service_name in allowed]
        skipped = len(batch) - len(registered)
        logging.getLogger(__name__).warning(
            "%s skipped %d records from unregistered services %s",
            request.url.path,
            skipped,
            ", ".join(sorted(unknown)),
        )
        batch = registered
    queue = request.app.state.ingest
    if queue.closing or queue.queue.qsize() + len(batch) > queue.queue.maxsize:
        raise HTTPException(429, "Queue full", headers={"Retry-After": "1"})
    replies = [queue.submit((e, now()), wait=True) for e in batch]
    results = await asyncio.gather(*replies)
    if not all(results):
        raise HTTPException(503, "Persistence failed")
    result = {"accepted": sum(not item.get("ignored") for item in results)}
    if partial:
        result["skipped"] = skipped
    return result


def bearer(request):
    authenticate(
        request.headers.get("authorization"),
        request.app.state.config.incident_webhook_token,
    )


@router.post("/api/integrations/alertmanager")
async def alertmanager(request: Request):
    bearer(request)
    return await accept(
        request,
        prometheus(await request.body(), request.app.state.config),
        partial=True,
    )


@router.post("/api/integrations/sentry")
async def sentry_hook(request: Request):
    config = request.app.state.config
    secret = config.sentry_client_secret.get_secret_value()
    if not secret.strip():
        raise HTTPException(503, "Sentry is disabled")
    body = await request.body()
    expected = hmac.digest(secret.encode(), body, "sha256").hex().encode()
    if not hmac.compare_digest(
        request.headers.get("sentry-hook-signature", "").encode(), expected
    ):
        raise HTTPException(401, "Invalid signature")
    return await accept(request, sentry(body, config))


MAX_LOG_BYTES = 8 * 1024 * 1024


def uncompress(body):
    try:
        # Limit output across all gzip members, including concatenated streams.
        with gzip.GzipFile(fileobj=io.BytesIO(body), mode="rb") as stream:
            data = stream.read(MAX_LOG_BYTES + 1)
    except (OSError, EOFError, zlib.error):
        raise HTTPException(400, "Invalid gzip stream") from None
    if len(data) > MAX_LOG_BYTES:
        raise HTTPException(413, "Decompressed payload exceeds 8 MiB")
    if not body:
        raise HTTPException(400, "Invalid gzip stream")
    return data


async def otlp_body(request: Request):
    bearer(request)
    media = request.headers.get("content-type", "").split(";")[0].lower()
    if media not in ("application/json", "application/x-protobuf"):
        raise HTTPException(415, "Unsupported encoding")
    binary = media == "application/x-protobuf"
    encoding = ",".join(request.headers.getlist("content-encoding")).strip().lower()
    if encoding not in ("", "identity", "gzip"):
        raise HTTPException(415, "Unsupported content encoding")
    body = await request.body()
    if encoding == "gzip":
        body = await asyncio.to_thread(uncompress, body)
    return body, binary, media


@router.post("/v1/logs")
async def otlp(request: Request):
    body, binary, media = await otlp_body(request)
    result = await accept(request, logs(body, binary), partial=True)
    reply = ExportLogsServiceResponse()
    if result["skipped"]:
        reply.partial_success.rejected_log_records = result["skipped"]
        reply.partial_success.error_message = (
            "Records from unregistered services were skipped"
        )
    return Response(
        reply.SerializeToString() if binary else MessageToJson(reply), media_type=media
    )


@router.post("/v1/metrics")
async def otlp_metrics(request: Request):
    from app.spanmetrics import convert, persist
    from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
        ExportMetricsServiceResponse,
    )

    body, binary, media = await otlp_body(request)
    try:
        windows, skipped = await asyncio.to_thread(convert, body, binary)
    except (ValueError, DecodeError, ParseError, TypeError, RecursionError, OverflowError):
        raise HTTPException(400, "Invalid OTLP metrics") from None
    allowed = await allowed_services(request, [window for window, _ in windows])
    skipped += await asyncio.to_thread(persist, request.app.state.factory, windows, allowed)
    reply = ExportMetricsServiceResponse()
    if skipped:
        reply.partial_success.rejected_data_points = skipped
        reply.partial_success.error_message = "Unregistered, unsupported or incomplete span metrics"
    return Response(reply.SerializeToString() if binary else MessageToJson(reply), media_type=media)
