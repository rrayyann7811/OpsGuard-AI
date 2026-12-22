from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import String, Text, Integer, Float, DateTime, ForeignKey, JSON, Index, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.database import Base


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Service(Base):
    __tablename__ = "services"
    name: Mapped[str] = mapped_column(String(63), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(128))
    base_url: Mapped[str | None] = mapped_column(String(2048))
    depends_on: Mapped[list[str] | None] = mapped_column(JSON)
    source_root: Mapped[str | None] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Incident(Base):
    __tablename__ = "incidents"
    outage_id: Mapped[int | None]
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    service_name: Mapped[str] = mapped_column(String(64), index=True)
    title: Mapped[str] = mapped_column(String(256))
    severity: Mapped[str] = mapped_column(String(16), index=True)
    status: Mapped[str] = mapped_column(String(16), default="OPEN", index=True)
    template: Mapped[str | None] = mapped_column(Text)
    recurrence_of: Mapped[str | None] = mapped_column(String(36))
    error_signature: Mapped[str] = mapped_column(String(64), index=True)
    error_type: Mapped[str] = mapped_column(String(128))
    error_message: Mapped[str] = mapped_column(Text)
    stack_trace: Mapped[str | None] = mapped_column(Text)
    endpoint: Mapped[str | None] = mapped_column(String(512))
    http_status: Mapped[int | None] = mapped_column(Integer)
    first_seen: Mapped[datetime] = mapped_column(DateTime)
    last_seen: Mapped[datetime] = mapped_column(DateTime, index=True)
    occurrence_count: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    last_received_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    __table_args__ = (
        CheckConstraint("status IN ('OPEN','INVESTIGATING','RESOLVED')"),
        CheckConstraint("occurrence_count >= 1"),
        Index("ix_incident_outage_start", "outage_id", "first_seen"),
        Index("ix_incident_dedup", "error_signature", "status", "last_received_at"),
    )


class IncidentEvent(Base):
    __tablename__ = "incident_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(36), unique=True)
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id"), index=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime, index=True)
    request_id: Mapped[str | None] = mapped_column(String(36), index=True)
    error_type: Mapped[str] = mapped_column(String(128))
    message: Mapped[str] = mapped_column(Text)
    http_status: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[float | None] = mapped_column(Float)
    evidence: Mapped[dict] = mapped_column("metadata", JSON)


class Change(Base):
    __tablename__ = "changes"
    __table_args__ = (Index("ix_changes_service_time", "service", "timestamp"), {"sqlite_autoincrement": True})
    id: Mapped[int] = mapped_column(primary_key=True)
    service: Mapped[str] = mapped_column(String(63))
    kind: Mapped[str] = mapped_column(String(16))
    version: Mapped[str] = mapped_column(String(256))
    commit_sha: Mapped[str | None] = mapped_column(String(64))
    author: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(String(2048))
    timestamp: Mapped[datetime] = mapped_column(DateTime, index=True)
    source: Mapped[str] = mapped_column(String(64))
    authored_at: Mapped[datetime | None] = mapped_column(DateTime)
    github_identity: Mapped[str | None] = mapped_column(String(64), unique=True)
    delivery_id: Mapped[str] = mapped_column(String(128), unique=True)


def github_identity(service, kind, sha, version):
    import hashlib
    import json
    identity = ("commit", sha.lower()) if sha else ("release", version)
    return hashlib.sha256(json.dumps([service, kind, *identity]).encode()).hexdigest()


class InvestigationFeedback(Base):
    __tablename__ = "investigation_feedback"
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id"), primary_key=True)
    resolved_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    root_cause_service: Mapped[str] = mapped_column(String(63))
    category: Mapped[str] = mapped_column(String(24))
    resolution: Mapped[str] = mapped_column(Text)
    prediction_rating: Mapped[str | None] = mapped_column(String(12))
    change_cause: Mapped[str] = mapped_column(String(4))
    change_id: Mapped[int | None] = mapped_column(Integer)  # Historical ID survives retention.
    notes: Mapped[str] = mapped_column(Text)
    action_items: Mapped[list] = mapped_column(JSON)
    prediction: Mapped[dict | None] = mapped_column(JSON)
    suspects: Mapped[list] = mapped_column(JSON)
    candidates: Mapped[list] = mapped_column(JSON)
    indexed: Mapped[bool] = mapped_column(default=False)
    exported: Mapped[bool] = mapped_column(default=False)


class RequestMetric(Base):
    __tablename__ = "request_metrics"
    service_name: Mapped[str] = mapped_column(String(63), primary_key=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime, primary_key=True, index=True)
    seconds: Mapped[float]
    requests: Mapped[int]
    count_4xx: Mapped[int | None]
    count_5xx: Mapped[int | None]
    request_rate: Mapped[float]
    error_rate: Mapped[float]
    p50_ms: Mapped[float | None]
    p95_ms: Mapped[float | None]


class User(Base):
    __tablename__ = "users"
    email: Mapped[str] = mapped_column(String(254), primary_key=True)
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(16))
    enabled: Mapped[bool] = mapped_column(default=True)


class LoginLimit(Base):
    __tablename__ = "login_limits"
    key: Mapped[str] = mapped_column(String(140), primary_key=True)
    count: Mapped[int]
    expires: Mapped[datetime] = mapped_column(index=True)
    retry_at: Mapped[datetime]


class LoginSession(Base):
    __tablename__ = "login_sessions"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str] = mapped_column(ForeignKey("users.email"), index=True)
    expires: Mapped[datetime] = mapped_column(index=True)


class Audit(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[str] = mapped_column(String(300))
    action: Mapped[str] = mapped_column(String(80))
    target: Mapped[str] = mapped_column(String(254))
    at: Mapped[datetime] = mapped_column(default=now)


class RetentionPolicy(Base):
    __tablename__ = "retention_policy"
    id: Mapped[int] = mapped_column(primary_key=True)
    event_retention_days: Mapped[int]
    change_retention_days: Mapped[int]


class SLO(Base):
    min_requests: Mapped[int | None]
    __tablename__ = "slos"
    service: Mapped[str] = mapped_column(ForeignKey("services.name"), primary_key=True)
    availability: Mapped[float] = mapped_column(Float)
    latency_ms: Mapped[float] = mapped_column(Float)
    latency_target: Mapped[float] = mapped_column(Float)


class Alert(Base):
    __tablename__ = "alerts"
    recovering_since: Mapped[datetime | None]
    outage_id: Mapped[int | None]
    id: Mapped[int] = mapped_column(primary_key=True)
    service: Mapped[str]
    objective: Mapped[str]
    started: Mapped[datetime]
    resolved: Mapped[datetime | None]
    rates: Mapped[list] = mapped_column(JSON)


Index("ix_alert_outage_start", Alert.outage_id, Alert.started)
Index("uq_firing_alert", Alert.service, Alert.objective, unique=True,
      sqlite_where=Alert.resolved.is_(None), postgresql_where=Alert.resolved.is_(None))


class Outage(Base):
    __tablename__ = "outages"
    id: Mapped[int] = mapped_column(primary_key=True)
    started: Mapped[datetime]
    resolved: Mapped[datetime | None]
    origin: Mapped[str]
    ranked: Mapped[bool]
    members: Mapped[list] = mapped_column(JSON)


class Notification(Base):
    __tablename__ = "notifications_outbox"
    id: Mapped[int] = mapped_column(primary_key=True)
    created: Mapped[datetime] = mapped_column(default=now)
    kind: Mapped[str]
    entity_id: Mapped[int]
    action: Mapped[str]
    payload: Mapped[dict] = mapped_column(JSON)
    sent_at: Mapped[datetime | None]
    routed_at: Mapped[datetime | None] = mapped_column(index=True)


class Channel(Base):
    __tablename__ = "notification_channels"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    kind: Mapped[str]
    enabled: Mapped[bool]
    credentials: Mapped[str] = mapped_column(Text)
    retry_at: Mapped[datetime | None]
    rules: Mapped[list] = mapped_column(JSON)
    created: Mapped[datetime] = mapped_column(default=now)


class Delivery(Base):
    __tablename__ = "notification_deliveries"
    page_key: Mapped[str | None] = mapped_column(String(64))
    notification_id: Mapped[int] = mapped_column(ForeignKey("notifications_outbox.id"), primary_key=True)
    channel_id: Mapped[int] = mapped_column(ForeignKey("notification_channels.id"), primary_key=True)
    status: Mapped[str] = mapped_column(default="pending")
    attempts: Mapped[int] = mapped_column(default=0)
    next_at: Mapped[datetime]
    sent_at: Mapped[datetime | None]
    error: Mapped[str | None]
    __table_args__ = (Index("ix_delivery_due", "status", "next_at"),)

Index("ix_page_order", Delivery.channel_id, Delivery.page_key, Delivery.notification_id)
Index("ix_outbox_entity", Notification.kind, Notification.entity_id, Notification.id)
