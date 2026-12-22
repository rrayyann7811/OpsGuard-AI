"""Full deployment only. Machine routes retain their own bearer/HMAC dependencies."""

import hashlib
import secrets
from datetime import timedelta, timezone
from math import ceil
from threading import Lock
from typing import Literal

from argon2 import PasswordHasher, Type
from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, SecretStr, field_validator
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.database import get_db, lock_write
from app.models import User, LoginSession, LoginLimit, Audit, RetentionPolicy, now

router = APIRouter(prefix="/api")
Role = Literal["viewer", "responder", "admin"]
ROLES = ("viewer", "responder", "admin")
POLICY = {
    "login": "POST auth/login",
    "machine": """POST incidents/events
POST incidents/events/batch
POST metrics
POST changes
POST integrations/alertmanager
POST integrations/sentry
POST /v1/logs
POST /v1/metrics
POST integrations/github""",
    "viewer": """GET auth/me
POST auth/logout
GET health
GET ops-health
GET slos
GET slos/status
GET outages
GET incidents
GET incidents/summary
GET incidents/{incident_id}
GET incidents/{incident_id}/events
GET incidents/{incident_id}/postmortem.md
GET feedback/summary
GET services
GET changes
GET knowledge/status
GET knowledge/incidents
GET knowledge/incidents/{document_id}
POST knowledge/search
POST knowledge/similar/{incident_id}
GET investigations/configuration
GET investigations/readiness
GET investigations/summary
GET investigations
GET investigations/{id}
GET investigations/{id}/events
GET investigations/{id}/report""",
    "responder": """PATCH incidents/{incident_id}/status
POST incidents/{incident_id}/feedback
POST incidents/{incident_id}/feedback/retry
POST incidents/{incident_id}/investigate
POST investigations/{id}/cancel""",
    "admin": """POST investigations/runtime/acknowledge-stop
PATCH services/{name}
PUT slos/{name}
GET admin/notifications
POST admin/channels
PATCH admin/channels/{id}
POST admin/channels/{id}/test
GET admin/audit
GET admin/users
POST admin/users
PATCH admin/users
GET admin/settings
PATCH admin/settings""",
}
ACCESS = {
    (method, path if path.startswith("/") else "/api/" + path): role
    for role, entries in POLICY.items()
    for method, path in (line.split() for line in entries.splitlines())
}
hasher = PasswordHasher(type=Type.ID)
DUMMY = hasher.hash(secrets.token_urlsafe())
TTL = 8 * 3600
IP_LIMIT = 30
ACCOUNT_LIMIT = 60
verify_lock = Lock()


def digest(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def enforce(request: Request, response: Response, settings):
    role = ACCESS.get((request.method, request.scope["route"].path))
    if not role:
        raise HTTPException(403, "No access policy")
    if role == "machine":
        return
    response.headers["Cache-Control"] = "private, no-store"
    production = settings.environment.strip().lower() == "production"
    request.state.cookie = "__Host-opsguard" if production else "opsguard"
    request.state.secure = production
    if (
        not settings.auth_required
        and not request.scope["route"].path.startswith("/api/auth/")
        and role != "admin"
    ):
        return
    if not settings.auth_required and request.scope["route"].path in (
        "/api/services/{name}",
        "/api/investigations/runtime/acknowledge-stop",
    ):
        return
    if (
        request.method != "GET"
        and request.headers.get("sec-fetch-site") == "cross-site"
    ):
        raise HTTPException(403, "Cross-site request")
    supplied = request.headers.get("x-csrf-token", "")
    if role == "login":
        # Custom header forces a browser preflight. Production has no cross-origin grants.
        if production and request.headers.get("origin") not in (
            None,
            "https://" + request.headers.get("host", ""),
        ):
            raise HTTPException(403, "Invalid login origin")
        if supplied != "login":
            raise HTTPException(403, "Login header required")
        return
    raw = request.cookies.get(request.state.cookie, "")
    if not raw:
        raise HTTPException(401, "Login required")
    with request.app.state.factory() as db:
        user = db.scalar(
            select(User)
            .join(LoginSession)
            .where(
                LoginSession.digest == digest(raw),
                LoginSession.expires > now(),
                User.enabled.is_(True),
            )
        )
        if not user:
            raise HTTPException(401, "Session expired")
        if ROLES.index(user.role) < ROLES.index(role):
            raise HTTPException(403, "Insufficient role")
        request.state.actor = user.email
        request.state.role = user.role
        request.state.csrf = digest("csrf:" + raw)
        if request.method != "GET" and not secrets.compare_digest(
            supplied.encode(), request.state.csrf.encode()
        ):
            raise HTTPException(403, "Invalid CSRF token")


class Credentials(BaseModel):
    email: str = Field(max_length=254, pattern=r"^[^\s@/]+@[^\s@/]+\.[^\s@/]+$")
    password: SecretStr = Field(min_length=1, max_length=256)

    @field_validator("email", mode="before")
    @classmethod
    def canonical(cls, value):
        return value.strip().lower() if isinstance(value, str) else value


class NewUser(Credentials):
    role: Role
    password: SecretStr = Field(min_length=12, max_length=256)


class EditUser(BaseModel):
    email: str
    role: Role
    enabled: bool


def audit(db, actor, action, target):
    db.add(Audit(actor=actor, action=action, target=target))


def create_user(db, body, actor):
    password_hash = hasher.hash(body.password.get_secret_value())
    lock_write(db)
    if db.get(User, body.email):
        raise HTTPException(409, "Account already exists")
    db.add(User(email=body.email, password_hash=password_hash, role=body.role))
    audit(db, actor, "user.create." + body.role, body.email)


def clear_delays(db, email):
    account = digest(email)
    db.execute(
        delete(LoginLimit).where(LoginLimit.key.startswith("account:" + account + ":"))
    )


def check_limit(db, key, at, maximum=None):
    row = db.get(LoginLimit, key)
    if row is None or row.expires <= at:
        return LoginLimit(
            key=key, count=0, expires=at + timedelta(minutes=1), retry_at=at
        )
    if (maximum is not None and row.count >= maximum) or row.retry_at > at:
        until = row.expires if maximum is not None else row.retry_at
        raise HTTPException(
            429,
            "Try again later",
            headers={"Retry-After": str(ceil((until - at).total_seconds()))},
        )
    return row


def verify_login(db, body, address, previous):
    # Uvicorn resolves the client from the trusted proxy. Never parse request
    # headers here. Use identical limits and verification work for unknown emails.
    ip = digest(address)
    account = "account:" + digest(body.email) + ":"
    at = now()
    check_limit(db, "ip:" + ip, at, IP_LIMIT)
    check_limit(db, account + "all", at, ACCOUNT_LIMIT)
    pair_key = account + ip
    check_limit(db, pair_key, at)
    expected = db.scalar(select(User.password_hash).where(User.email == body.email))
    # Return the connection before Argon2. Re-read counters after verification
    # so CLI recovery and password resets are visible in this transaction.
    db.rollback()
    try:
        valid = hasher.verify(expected or DUMMY, body.password.get_secret_value())
    except VerifyMismatchError:
        valid = False
    lock_write(db)
    at = now()
    for key, maximum in (("ip:" + ip, IP_LIMIT), (account + "all", ACCOUNT_LIMIT)):
        counter = check_limit(db, key, at, maximum)
        counter.count += 1
        db.merge(counter)
    pair = check_limit(db, pair_key, at)
    user = db.get(User, body.email)
    if not valid or not user or not user.enabled or user.password_hash != expected:
        pair.count = min(pair.count + 1, 7)
        pair.retry_at = at + timedelta(seconds=min(60, 2 ** (pair.count - 1)))
        pair.expires = at + timedelta(minutes=15)
        db.merge(pair)
        db.commit()
        raise HTTPException(401, "Invalid credentials")
    if pair.count:
        db.delete(pair)
    raw = secrets.token_urlsafe(32)
    db.execute(delete(LoginSession).where(LoginSession.digest == digest(previous)))
    db.add(
        LoginSession(
            digest=digest(raw), email=user.email, expires=at + timedelta(seconds=TTL)
        )
    )
    result = dict(email=user.email, role=user.role, csrf=digest("csrf:" + raw))
    db.commit()
    return raw, result


@router.post("/auth/login")
def login(
    body: Credentials,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    # Serialize admission through commit in the single writer process. Waiting
    # requests recheck limits before doing any password work.
    with verify_lock:
        try:
            raw, result = verify_login(
                db,
                body,
                request.client.host,
                request.cookies.get(request.state.cookie, ""),
            )
        finally:
            # Release the read transaction of a throttled request before
            # another login can borrow a connection from the pool.
            db.rollback()
    response.set_cookie(
        request.state.cookie,
        raw,
        max_age=TTL,
        secure=request.state.secure,
        httponly=True,
        samesite="lax",
    )
    return result


@router.get("/auth/me")
def me(request: Request):
    return dict(
        email=request.state.actor, role=request.state.role, csrf=request.state.csrf
    )


@router.post("/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    db.execute(
        delete(LoginSession).where(
            LoginSession.digest == digest(request.cookies[request.state.cookie])
        )
    )
    db.commit()
    response.delete_cookie(
        request.state.cookie, secure=request.state.secure, httponly=True, samesite="lax"
    )
    return {"ok": True}


@router.get("/admin/users")
def users(db: Session = Depends(get_db)):
    return [
        dict(email=u.email, role=u.role, enabled=u.enabled)
        for u in db.scalars(select(User).order_by(User.email))
    ]


@router.post("/admin/users", status_code=201)
def add(body: NewUser, request: Request, db: Session = Depends(get_db)):
    create_user(db, body, request.state.actor)
    db.commit()
    return {"ok": True}


@router.patch("/admin/users")
def edit(body: EditUser, request: Request, db: Session = Depends(get_db)):
    lock_write(db)
    if body.email == request.state.actor:
        raise HTTPException(409, "Cannot modify your own access")
    u = db.get(User, body.email)
    if not u:
        raise HTTPException(404, "Unknown user")
    u.role, u.enabled = body.role, body.enabled
    db.execute(delete(LoginSession).where(LoginSession.email == u.email))
    audit(
        db,
        request.state.actor,
        "user." + ("enable." if u.enabled else "disable.") + u.role,
        u.email,
    )
    db.commit()
    return {"ok": True}


@router.get("/admin/audit")
def log(before: int | None = None, db: Session = Depends(get_db)):
    stmt = select(Audit).order_by(Audit.id.desc()).limit(100)
    if before is not None:
        stmt = stmt.where(Audit.id < before)
    return [
        dict(
            id=r.id,
            actor=r.actor,
            action=r.action,
            target=r.target,
            at=r.at.replace(tzinfo=timezone.utc),
        )
        for r in db.scalars(stmt)
    ]


class Policy(BaseModel):
    event_retention_days: int = Field(ge=1, le=36500)
    change_retention_days: int = Field(ge=1, le=36500)


@router.get("/admin/settings")
def settings(request: Request, db: Session = Depends(get_db)):
    return Policy.model_validate(
        db.get(RetentionPolicy, 1) or request.app.state.config, from_attributes=True
    )


@router.patch("/admin/settings")
def update(body: Policy, request: Request, db: Session = Depends(get_db)):
    lock_write(db)
    db.merge(RetentionPolicy(id=1, **body.model_dump()))
    audit(db, request.state.actor, "settings.retention", body.model_dump_json())
    db.commit()
    return body


@router.get("/ops-health")
def health(request: Request, db: Session = Depends(get_db)):
    from sqlalchemy import func
    from app.models import Incident
    from app.feedback import summary

    start = now().date() - timedelta(days=29)
    daily = {str(start + timedelta(days=i)): 0 for i in range(30)}
    day = func.date(Incident.created_at)
    for d, count in db.execute(
        select(day, func.count()).where(Incident.created_at >= start).group_by(day)
    ):
        daily[str(d)] = count
    ratio = db.scalar(select(func.avg(Incident.occurrence_count)))

    def elapsed(status):
        first = (
            select(Audit.target, func.min(Audit.at).label("at"))
            .where(Audit.action == "status." + status)
            .group_by(Audit.target)
            .subquery()
        )
        seconds = [
            (end - begin).total_seconds()
            for begin, end in db.execute(
                select(Incident.created_at, first.c.at).join(
                    first, Incident.id == first.c.target
                )
            )
        ]
        return sum(seconds) / len(seconds) if seconds else None

    return dict(
        acknowledge_seconds=elapsed("INVESTIGATING"),
        resolve_seconds=elapsed("RESOLVED"),
        incidents_per_day=daily,
        events_per_incident=float(ratio) if ratio is not None else None,
        ingest=request.app.state.ingest.metrics(),
        feedback=summary(db)["total"],
    )
