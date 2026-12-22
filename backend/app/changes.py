"""Change timeline and authenticated delivery endpoints for the full API."""

import hmac, json
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    field_validator,
)
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.config import get_settings
from app.correlation import serialize
from app.database import get_db
from app.incidents import webhook_auth
from app.models import Change, Service, github_identity
from app.redaction import redact, redaction_key
from app.service_catalog import ServiceName

router = APIRouter(prefix="/api", tags=["Changes"])


class ChangeInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    service: ServiceName
    kind: Literal["deploy", "config", "feature_flag", "infra"]
    version: str = Field(min_length=1, max_length=256)
    timestamp: AwareDatetime
    authored_at: AwareDatetime | None = None
    commit_sha: str | None = Field(None, pattern=r"^[a-fA-F0-9]{7,64}$")
    author: str = Field("", max_length=512)
    description: str = Field("", max_length=4096)
    url: HttpUrl | None = None
    source: str = Field("manual", pattern=r"^[a-zA-Z0-9_.-]{1,64}$")
    delivery_id: str = Field(
        default_factory=lambda: uuid4().hex, pattern=r"^[a-zA-Z0-9_.:-]{1,128}$"
    )

    @field_validator("url")
    @classmethod
    def safe_link(cls, url):
        if url and (url.username or url.password or len(str(url)) > 2048):
            raise ValueError("Invalid change URL")
        return url


def record(db, item, settings):
    if not db.get(Service, item.service):
        raise HTTPException(422, "Unknown service")
    key = redaction_key(settings)
    data = item.model_dump()
    for field in ("author", "description"):
        data[field] = redact(data[field], key=key)
    data["timestamp"] = item.timestamp.astimezone(timezone.utc).replace(tzinfo=None)
    if item.authored_at:
        data["authored_at"] = item.authored_at.astimezone(timezone.utc).replace(
            tzinfo=None
        )
    if item.source == "github":
        # The signature covers the body, not the delivery header. The unique
        # identity also protects against concurrent redeliveries.
        data["github_identity"] = github_identity(
            item.service, item.kind, item.commit_sha, item.version
        )
        same = (
            func.lower(Change.commit_sha) == item.commit_sha.lower()
            if item.commit_sha
            else Change.version == item.version
        )
        if db.scalar(
            select(Change.id).where(
                Change.service == item.service, Change.kind == item.kind, same
            )
        ):
            return {"status": "duplicate"}
    data["url"] = str(item.url) if item.url else None
    row = Change(**data)
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        duplicate = Change.delivery_id == item.delivery_id
        if data.get("github_identity"):
            duplicate = duplicate | (Change.github_identity == data["github_identity"])
        if db.scalar(select(Change.id).where(duplicate)):
            return {"status": "duplicate"}
        raise
    return {"status": "recorded", "change": serialize(row)}


@router.post("/changes", dependencies=[Depends(webhook_auth)])
def manual(
    item: ChangeInput, db: Session = Depends(get_db), settings=Depends(get_settings)
):
    if item.source.lower() == "github":
        raise HTTPException(422, "Reserved source")
    return record(db, item, settings)


@router.get("/changes")
def timeline(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    db: Session = Depends(get_db),
):
    rows = db.scalars(
        select(Change)
        .order_by(Change.timestamp.desc(), Change.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return {
        "items": [serialize(row) for row in rows],
        "page": page,
        "page_size": page_size,
        "total": db.scalar(select(func.count(Change.id))),
    }


def github_change(event, payload, delivery, mapping, received_at=None):
    """Only successful deployments are evidence. Creation alone is pending."""
    repo = payload["repository"]
    service = mapping.get(repo["full_name"].lower())
    if not service:
        return None
    sender = (payload.get("sender") or {}).get("login", "")
    fields = dict(service=service, delivery_id=delivery, kind="deploy", source="github")
    if event == "push":
        if (
            payload.get("deleted")
            or payload["ref"] != "refs/heads/" + repo["default_branch"]
        ):
            return None
        head = payload.get("head_commit")
        if not head:
            return None
        sha = head["id"]
        return ChangeInput(
            **fields,
            version=sha[:12],
            commit_sha=sha,
            timestamp=(
                repo.get("pushed_at")
                if repo.get("pushed_at") is not None
                else (received_at or datetime.now(timezone.utc))
            ),
            authored_at=head.get("timestamp"),
            url=head.get("url") or payload.get("compare"),
            description=(head.get("message") or "")[:4096],
            author=(head.get("author") or {}).get("name") or sender
        )
    if event == "release":
        if payload.get("action") != "published":
            return None
        release = payload["release"]
        return ChangeInput(
            **fields,
            version=release["tag_name"],
            timestamp=release["published_at"],
            description=(release.get("body") or release.get("name") or "")[:4096],
            url=release.get("html_url"),
            author=(release.get("author") or {}).get("login") or sender
        )
    if event in ("deployment", "deployment_status"):
        deploy = payload["deployment"]
        status = payload.get("deployment_status") or (
            deploy if event == "deployment" else {}
        )
        if status.get("state") != "success":
            return None
        return ChangeInput(
            **fields,
            version=deploy.get("ref") or deploy["sha"][:12],
            commit_sha=deploy["sha"],
            timestamp=status.get("created_at") or deploy["created_at"],
            description=(status.get("description") or deploy.get("description") or "")[
                :4096
            ],
            url=status.get("log_url") or status.get("target_url") or deploy.get("url"),
            author=sender
        )
    return None


async def signed_body(request: Request, settings=Depends(get_settings)):
    request.state.received_at = datetime.now(timezone.utc)
    secret = settings.github_webhook_secret.get_secret_value()
    if not secret.strip():
        raise HTTPException(503, "GitHub webhook disabled")
    body = await request.body()
    expected = "sha256=" + hmac.digest(secret.encode(), body, "sha256").hex()
    signatures = request.headers.getlist("x-hub-signature-256")
    if len(signatures) != 1 or not hmac.compare_digest(
        expected.encode(), signatures[0].encode()
    ):
        raise HTTPException(401, "Invalid webhook signature")
    return body


@router.post("/integrations/github")
def github(
    request: Request,
    body: bytes = Depends(signed_body),
    db: Session = Depends(get_db),
    settings=Depends(get_settings),
):
    event = request.headers.get("x-github-event")
    delivery = request.headers.get("x-github-delivery")
    if not event or not delivery or len(delivery) > 128:
        raise HTTPException(400, "Missing or invalid webhook headers")
    if db.scalar(select(Change.id).where(Change.delivery_id == delivery)):
        return {"status": "duplicate"}
    if event not in ("push", "release", "deployment", "deployment_status"):
        return {"status": "ignored"}
    try:
        mapping = {k.lower(): v for k, v in settings.github_repository_services.items()}
        item = github_change(
            event, json.loads(body), delivery, mapping, request.state.received_at
        )
    except (KeyError, AttributeError, TypeError, ValueError, RecursionError):
        raise HTTPException(400, "Invalid webhook payload") from None
    if item is None:
        return {"status": "ignored"}
    return record(db, item, settings)
