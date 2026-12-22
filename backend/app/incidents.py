import asyncio
import hashlib
import hmac
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Literal, Annotated
from uuid import UUID
from fastapi import Body, APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import TypeAdapter, BaseModel, ConfigDict, Field, AwareDatetime, UUID4, field_validator, model_validator
from sqlalchemy import select, func, or_
from sqlalchemy.orm import Session
from app.config import get_settings
from app.accounts import audit
from app.database import get_db, lock_write
from app.correlation import suspects, suspect_map
from app import feedback as learning
from app.postmortem import draft
from fastapi.responses import PlainTextResponse
from app.models import Incident, IncidentEvent, Service as RegisteredService, now
from app.service_catalog import ServiceName, V1Service
from app.service_registry import ServiceUpdate, service_config
from app.monitor import unknown
from app.redaction import redact, redaction_key

router = APIRouter(prefix="/api", tags=["Incidents"])

Status = Literal["OPEN", "INVESTIGATING", "RESOLVED"]
Severity = Literal["critical", "high", "medium", "low"]


class EventInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: UUID4
    service_name: V1Service
    timestamp: AwareDatetime
    severity: Literal["warning", "error"]
    error_type: str = Field(min_length=1, max_length=128)
    error_message: str = Field(min_length=1, max_length=4096)
    stack_trace: str | None = Field(max_length=16384)
    http_status: int = Field(ge=400, le=599, strict=True)
    request_id: UUID4
    endpoint: str = Field(min_length=1, max_length=512, pattern=r"^/")
    duration_ms: float = Field(strict=True, ge=0, le=86400000, allow_inf_nan=False)

    @field_validator("error_type", "error_message")
    @classmethod
    def not_blank(cls, value):
        if not value.strip():
            raise ValueError("Nonempty text required")
        return value


LEVELS = {
    "FATAL": "critical", "CRITICAL": "critical", "EMERG": "critical", "ALERT": "critical",
    "ERROR": "error", "SEVERE": "error", "WARN": "warning", "WARNING": "warning",
}
AttributeKey = Annotated[str, Field(max_length=64)]
AttributeValue = Annotated[str, Field(max_length=512)] | int | float | bool


class EventV2(EventInput):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    schema_version: Literal["2"]
    service_name: ServiceName
    severity: Literal["warning", "error", "critical"] | None = None
    level: str | None = Field(None, min_length=1, max_length=64)
    stack_trace: str | None = Field(None, max_length=16384)
    http_status: int | None = Field(None, ge=400, le=599, strict=True)
    endpoint: str | None = Field(None, max_length=512, pattern=r"^/")
    request_id: UUID4 | None = None
    duration_ms: float | None = Field(None, ge=0, le=86400000, strict=True)
    attributes: dict[AttributeKey, AttributeValue] = Field(default_factory=dict, max_length=32)
    count: int = Field(1, strict=True, ge=1, le=1_000_000)
    source: Literal["app", "syslog", "k8s", "otel", "other"] = "other"

    @field_validator("attributes", mode="before")
    @classmethod
    def scalar_values(cls, attrs):
        if not isinstance(attrs, dict) or any(type(v) not in (str, int, float, bool)
                                               or len(str(v)) > 512 for v in attrs.values()):
            raise ValueError("Expected bounded scalar attributes")
        return attrs

    @model_validator(mode="after")
    def resolve_level(self):
        mapped = LEVELS.get((self.level or "").upper())
        if mapped and self.severity and mapped != self.severity:
            raise ValueError("Conflicting severity and level")
        self.severity = mapped or self.severity
        if not self.severity:
            raise ValueError("Provide severity or a recognized level")
        return self


def signature(payload):
    message = re.sub(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", "<uuid>", payload["error_message"].casefold())
    message = " ".join(message.split())
    frames = (payload["stack_trace"] or "").splitlines()[1:]
    frame = next((line.strip() for line in frames if "node:internal" not in line and "node_modules" not in line), "")
    frame = re.sub(r":\d+(?::\d+)?", "", frame)
    frame = re.sub(r"(?:file://)?/(?:[^/()\s]+/)+", "", frame)
    fields = [payload["service_name"], payload["error_type"].casefold(), message, payload["endpoint"], str(payload["http_status"]), frame]
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def authenticate(authorization, token):
    if not token:
        raise HTTPException(503, "Authentication is not configured")
    if not authorization or not hmac.compare_digest(authorization.encode("utf-8"), ("Bearer " + token).encode("utf-8")):
        raise HTTPException(401, "Invalid credentials", headers={"WWW-Authenticate": "Bearer"})


async def webhook_auth(authorization: Annotated[str | None, Header()] = None):
    authenticate(authorization, get_settings().incident_webhook_token)


def management_auth(request: Request, authorization: Annotated[str | None, Header()] = None):
    if getattr(request.state, "actor", None):
        return
    settings = get_settings()
    if settings.environment != "development" or not settings.enable_incident_management or request.client.host not in ("127.0.0.1", "::1"):
        raise HTTPException(403, "Local incident management is disabled")
    authenticate(authorization, settings.incident_management_token)


def stamp(value):
    return value.replace(tzinfo=timezone.utc).isoformat() if value else None


def incident_json(row):
    fields = ("template", "recurrence_of", "id", "service_name", "title", "severity", "status", "error_signature", "error_type", "error_message", "stack_trace", "endpoint", "http_status", "occurrence_count")
    result = {key: getattr(row, key) for key in fields}
    result.update({key: stamp(getattr(row, key)) for key in ("first_seen", "last_seen", "created_at", "updated_at")})
    return result


def find(db, incident_id):
    row = db.get(Incident, str(incident_id))
    if row is None:
        raise HTTPException(404, "Incident not found")
    return row


def registered(factory, names):
    with factory() as db:
        return set(db.scalars(select(RegisteredService.name).where(RegisteredService.name.in_(names))))


async def allowed_services(request, events):
    names = {event.service_name for event in events}
    if get_settings().auto_register_services or not names:
        return names
    return await asyncio.to_thread(registered, request.app.state.factory, names)


@router.post("/incidents/events", dependencies=[Depends(webhook_auth)], status_code=202,
             responses={200: {"description": "Committed with wait=true"}, 429: {"description": "Queue full"}})
async def ingest(request: Request, event: EventInput | EventV2, wait: bool = False):
    if event.service_name not in await allowed_services(request, [event]):
        raise HTTPException(422, "Service is not registered")
    try:
        reply = request.app.state.ingest.submit((event, now()), wait)
    except asyncio.QueueFull:
        raise HTTPException(429, "Ingestion queue full", headers={"Retry-After": "1"}) from None
    if reply is None:
        return {"status": "accepted", "event_id": str(event.event_id)}
    result = await reply
    if result is None:
        raise HTTPException(503, "Could not confirm event persistence")
    def fetch_changes():
        with request.app.state.factory() as db:
            row = db.get(Incident, result["incident"]["id"])
            settings = get_settings()
            return suspects(db, row, settings.change_lookback_minutes, enabled=settings.root_cause_ranker_enabled)

    result["incident"]["suspect_changes"] = await asyncio.to_thread(fetch_changes)
    return JSONResponse(result, status_code=200)


event_adapter = TypeAdapter(EventInput | EventV2)


@router.post("/incidents/events/batch", dependencies=[Depends(webhook_auth)], status_code=202)
async def ingest_batch(request: Request, payload: list | dict = Body(...)):
    items = payload.get("events") if isinstance(payload, dict) else payload
    if not isinstance(items, list) or not 1 <= len(items) <= 500:
        raise HTTPException(422, "Expected 1 to 500 events")
    parsed = []
    for item in items:
        try:
            if len(json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode()) > 32768:
                parsed.append(413)
            else:
                parsed.append(event_adapter.validate_python(item))
        except ValueError:
            parsed.append(422)
    allowed = await allowed_services(request, (e for e in parsed if not isinstance(e, int)))
    results = []
    full = 0
    for event in parsed:
        if isinstance(event, int):
            results.append({"status": event})
            continue
        status = 422
        if event.service_name in allowed:
            try:
                request.app.state.ingest.submit((event, now()))
                status = 202
            except asyncio.QueueFull:
                status = 429
                full += 1
        results.append({"event_id": str(event.event_id), "status": status})
    return JSONResponse({"results": results}, status_code=429 if full == len(items) else 202,
                        headers={"Retry-After": "1"} if full else {})


def write_batch(factory, grouping, settings, batch):
    # Use admission time for deduplication, even after an extended DB outage.
    events = [event for event, _ in batch]
    with factory.begin() as db:
        lock_write(db)
        names = {event.service_name for event in events}
        known = set(db.scalars(select(RegisteredService.name).where(RegisteredService.name.in_(names))))
        ids = [str(event.event_id) for event in events]
        prior = dict(db.execute(select(IncidentEvent.event_id, IncidentEvent.incident_id)
                                .where(IncidentEvent.event_id.in_(ids))).all())
        active = {}
        history = []
        results = []
        for (event, received), event_id in zip(batch, ids):
            if event_id in prior:
                row = db.get(Incident, prior[event_id])
                results.append({"duplicate": True, "incident": incident_json(row)})
                continue
            name = event.service_name
            if settings.auto_register_services and name not in known:
                db.add(RegisteredService(name=name, display_name=name))
                known.add(name)
            row, record = store_event(db, grouping, settings, event, received, active)
            if row is None:
                # A recovery without retained firing evidence cannot create an incident.
                results.append({"duplicate": True, "ignored": True})
                continue
            prior[event_id] = row.id
            if getattr(event, "_alertmanager", False):
                # A recovery later in this same batch can look up its firing event.
                db.add(record)
                db.flush()
            else:
                history.append(record)
            results.append({"duplicate": False, "incident": incident_json(row)})
        db.add_all(history)
    return results


def clean_attribute(name, value, key):
    if re.search(r"password|passwd|token|secret|authorization|api[_-]?key", name, re.I):
        cleaned = redact(str(value), key=key)
        return cleaned if re.fullmatch(r"<[a-z]+:[a-f0-9]{16}>(?::<port>)?", cleaned) else "[REDACTED]"
    if isinstance(value, str):
        return redact(value, key=key)
    if type(value) is int:
        cleaned = redact(str(value), key=key)
        if cleaned != str(value):
            return cleaned
    return value


def store_event(db, grouping, settings, event, received, active):
    key_bytes = redaction_key(settings)

    def clean(value):
        return redact(value, key=key_bytes)

    evidence = event.model_dump(mode="json")
    count = 1
    if isinstance(event, EventV2):
        count = event.count
        evidence["attributes"] = {
            clean(key): clean_attribute(key, value, key_bytes)
            for key, value in event.attributes.items()
        }
        if event.level:
            evidence["level"] = clean(event.level)
    for key in ("error_message", "error_type", "stack_trace", "endpoint"):
        if evidence[key] is not None:
            evidence[key] = clean(evidence[key])
    evidence["error_type"] = evidence["error_type"].strip()
    # Queries and fragments are never part of the route evidence.
    if evidence["endpoint"]:
        evidence["endpoint"] = evidence["endpoint"].split("?", 1)[0].split("#", 1)[0]
    # Only the authenticated adapter can attach a recovery to a prior event.
    firing_id = getattr(event, "_firing_id", None)
    if firing_id:
        parent = db.scalar(select(IncidentEvent.incident_id).where(IncidentEvent.event_id == firing_id))
        if not parent:
            return None, None
        row = db.get(Incident, parent)
        return row, IncidentEvent(
            event_id=str(event.event_id), incident_id=row.id,
            timestamp=event.timestamp.astimezone(timezone.utc).replace(tzinfo=None),
            error_type=evidence["error_type"], message=evidence["error_message"], evidence=evidence,
        )
    if settings.grouping_mode == "legacy":
        sig, template = signature(evidence), None
    else:
        sig, template = grouping.group(evidence)
    cutoff = received - timedelta(seconds=max(1, settings.dedup_window_seconds))
    row = active.get(sig)
    if row is None or row.last_received_at < cutoff:
        row = db.scalar(select(Incident).where(Incident.error_signature == sig, Incident.status != "RESOLVED", Incident.last_received_at >= cutoff).order_by(Incident.updated_at.desc()).limit(1))
    source_time = event.timestamp.astimezone(timezone.utc).replace(tzinfo=None)
    critical = event.severity == "critical" or event.http_status in (503, 504)
    if row:
        if critical:
            row.severity = "critical"
        row.template = template
        row.occurrence_count += count
        row.first_seen = min(row.first_seen, source_time)
        row.last_seen = max(row.last_seen, source_time)
        row.updated_at = received
        row.last_received_at = received
    else:
        previous = db.scalar(select(Incident.id).where(Incident.error_signature == sig)
                             .order_by(Incident.last_received_at.desc()).limit(1))
        row = Incident(occurrence_count=count, template=template, recurrence_of=previous, service_name=event.service_name, title=f"{evidence['error_type']}: {event.service_name}",
            severity="critical" if critical else "high" if event.severity == "error" else "medium",
            status="OPEN", error_signature=sig, error_type=evidence["error_type"], error_message=evidence["error_message"],
            stack_trace=evidence["stack_trace"], endpoint=evidence["endpoint"], http_status=event.http_status,
            first_seen=source_time, last_seen=source_time, created_at=received, updated_at=received, last_received_at=received)
        db.add(row)
        db.flush()
    active[sig] = row
    return row, IncidentEvent(event_id=str(event.event_id), incident_id=row.id, timestamp=source_time,
        request_id=str(event.request_id) if event.request_id else None, error_type=evidence["error_type"], message=evidence["error_message"],
        http_status=event.http_status, duration_ms=event.duration_ms, evidence=evidence)


@router.get("/incidents/summary")
def summary(db: Session = Depends(get_db)):
    counts = {s: db.scalar(select(func.count()).select_from(Incident).where(Incident.status == s)) for s in ("OPEN", "INVESTIGATING", "RESOLVED")}
    critical = db.scalar(select(func.count()).select_from(Incident).where(Incident.severity == "critical", Incident.status != "RESOLVED"))
    severity = {s: db.scalar(select(func.count()).select_from(Incident).where(Incident.severity == s)) for s in ("critical", "high", "medium", "low")}
    history = db.execute(select(func.date(IncidentEvent.timestamp), func.count()).group_by(func.date(IncidentEvent.timestamp)).order_by(func.date(IncidentEvent.timestamp).desc()).limit(30)).all()
    return {"active": counts["OPEN"] + counts["INVESTIGATING"], "critical": critical, "resolved": counts["RESOLVED"], "total": sum(counts.values()), "by_severity": severity, "history": [{"date": d, "events": c} for d, c in reversed(history)]}


@router.get("/incidents")
def list_incidents(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
    severity: Severity | None = None, status: Status | None = None, service: ServiceName | None = None,
    search: str = Query("", max_length=200), db: Session = Depends(get_db)):
    filters = []
    if severity: filters.append(Incident.severity == severity)
    if status: filters.append(Incident.status == status)
    if service: filters.append(Incident.service_name == service)
    if search.strip():
        value = search.strip()
        filters.append(or_(*(column.contains(value, autoescape=True) for column in (Incident.id, Incident.title, Incident.service_name, Incident.error_message))))
    total = db.scalar(select(func.count()).select_from(Incident).where(*filters))
    rows = db.scalars(select(Incident).where(*filters).order_by(Incident.last_seen.desc(), Incident.id.desc()).offset((page-1)*page_size).limit(page_size))
    rows = list(rows)
    settings = get_settings()
    changes = suspect_map(db, rows, settings.change_lookback_minutes, enabled=settings.root_cause_ranker_enabled)
    return {"items": [dict(incident_json(row), suspect_changes=changes[row.id]) for row in rows], "total": total, "page": page, "page_size": page_size}


@router.get("/incidents/{incident_id}")
def detail(incident_id: UUID, db: Session = Depends(get_db)):
    row = find(db, incident_id)
    result = incident_json(row)
    result["outage_id"] = row.outage_id
    settings = get_settings()
    saved = db.get(learning.InvestigationFeedback, row.id)
    if saved:
        pred, changes = saved.prediction, saved.suspects
        result["feedback"] = learning.feedback_json(saved)
    else:
        pred, changes = learning.snapshot(db, row, settings)
    result["candidate_services"] = sorted(learning.candidate_services(db, row))
    result["suspect_changes"] = changes
    if settings.root_cause_ranker_enabled:
        result["root_cause_prediction"] = pred
    return {"incident": result}


@router.get("/incidents/{incident_id}/events")
def event_history(incident_id: UUID, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), db: Session = Depends(get_db)):
    find(db, incident_id)
    query = select(IncidentEvent).where(IncidentEvent.incident_id == str(incident_id))
    total = db.scalar(select(func.count()).select_from(IncidentEvent).where(IncidentEvent.incident_id == str(incident_id)))
    rows = db.scalars(query.order_by(IncidentEvent.timestamp.desc(), IncidentEvent.id.desc()).offset((page-1)*page_size).limit(page_size))
    return {"items": [{**row.evidence, "id": row.id, "incident_id": row.incident_id} for row in rows], "total": total, "page": page, "page_size": page_size}


class StatusInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Status
    feedback: learning.FeedbackInput | None = None


@router.patch("/incidents/{incident_id}/status", dependencies=[Depends(management_auth)])
def change_status(incident_id: UUID, body: StatusInput, request: Request, db: Session = Depends(get_db)):
    lock_write(db)
    row = find(db, incident_id)
    allowed = {"OPEN": {"INVESTIGATING"}, "INVESTIGATING": {"RESOLVED", "OPEN"}, "RESOLVED": {"OPEN"}}
    if body.status != row.status and body.status not in allowed[row.status]:
        raise HTTPException(409, "Invalid incident status transition")
    if body.feedback and body.status != "RESOLVED":
        raise HTTPException(422, "Only resolved incidents accept feedback")
    if body.status != row.status:
        row.updated_at = now()
        audit(db, getattr(request.state, "actor", "local-token"), "status." + body.status, row.id)
    row.status = body.status
    # last_received_at remains unchanged on status edits.
    if body.feedback:
        audit(db, getattr(request.state, "actor", "local-token"), "feedback.submit", row.id)
        learning.save(db, row, body.feedback, get_settings(), request.app.state.knowledge)
    else:
        db.commit()
    return detail(incident_id, db)


@router.post("/incidents/{incident_id}/feedback", dependencies=[Depends(management_auth)])
def submit_feedback(incident_id: UUID, body: learning.FeedbackInput, request: Request, db: Session = Depends(get_db)):
    lock_write(db)
    row = find(db, incident_id)
    if row.status != "RESOLVED":
        raise HTTPException(409, "Resolve the incident first")
    audit(db, getattr(request.state, "actor", "local-token"), "feedback.submit", row.id)
    saved = learning.save(db, row, body, get_settings(), request.app.state.knowledge)
    return {"feedback": learning.feedback_json(saved)}


@router.post("/incidents/{incident_id}/feedback/retry", dependencies=[Depends(management_auth)])
def retry_feedback(incident_id: UUID, request: Request, db: Session = Depends(get_db)):
    lock_write(db)
    row = find(db, incident_id)
    saved = db.get(learning.InvestigationFeedback, row.id)
    if not saved or row.status != "RESOLVED":
        raise HTTPException(409, "Resolved feedback required")
    audit(db, getattr(request.state, "actor", "local-token"), "feedback.retry", row.id)
    learning.publish(db, row, saved, get_settings(), request.app.state.knowledge)
    return {"feedback": learning.feedback_json(saved)}


@router.get("/feedback/summary")
def feedback_summary(db: Session = Depends(get_db)):
    return learning.summary(db)


@router.get("/incidents/{incident_id}/postmortem.md", response_class=PlainTextResponse)
def postmortem(incident_id: UUID, db: Session = Depends(get_db)):
    return PlainTextResponse(draft(db, find(db, incident_id), get_settings()), media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="postmortem-{incident_id}.md"',
                 "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


@router.patch("/services/{name}", dependencies=[Depends(management_auth)])
def update_service(name: ServiceName, body: ServiceUpdate, request: Request, db: Session = Depends(get_db)):
    service = db.get(RegisteredService, name)
    if service is None:
        raise HTTPException(404, "Service not found")
    try:
        body.apply(service, get_settings().agent_project_root)
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(422, "Invalid service source root or dependency list") from None
    audit(db, getattr(request.state, "actor", "local-token"), "service.edit", name)
    db.commit()
    return {"service": service_config(service)}


@router.get("/services")
def services(request: Request, db: Session = Depends(get_db)):
    counts = db.execute(select(Incident.service_name, Incident.status, func.count()).group_by(Incident.service_name, Incident.status)).all()
    totals = {}
    for service, status, count in counts:
        item = totals.setdefault(service, {'total':0, 'active':0, 'resolved':0})
        item['total'] += count
        item['resolved' if status == 'RESOLVED' else 'active'] += count
    return {"items": [
        {**request.app.state.monitor.states.get(service.name, unknown(service.name)),
         "display_name": service.display_name, "depends_on": service.depends_on or [], "monitored": bool(service.base_url),
         "incident_summary": totals.get(service.name, {"total": 0, "active": 0, "resolved": 0})}
        for service in db.scalars(select(RegisteredService).order_by(RegisteredService.name))
    ]}
