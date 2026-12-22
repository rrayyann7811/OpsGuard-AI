"""Route once and deliver in entity order under the backend's writer_owner."""

import asyncio
import hmac
import json
import logging
import random
from datetime import timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Literal
from cryptography.fernet import Fernet, MultiFernet
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select, update, or_, and_
from sqlalchemy.orm import aliased

from app import notify_http
from app.accounts import audit
from app.database import get_db, lock_write
from app.models import Alert, Channel, Delivery, Notification, Outage, now
from app.service_catalog import ServiceName

router = APIRouter(prefix="/api/admin")
PD = "https://events.pagerduty.com/v2/enqueue"
ChannelKind = Literal["slack", "teams", "pagerduty", "webhook"]


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kinds: list[Literal["alert", "outage"]] = []
    objectives: list[Literal["availability", "latency"]] = []
    services: list[ServiceName] = []


class Changes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(None, min_length=1, max_length=80)
    enabled: bool | None = None
    endpoint: SecretStr | None = Field(None, max_length=4096)
    secret: SecretStr | None = Field(None, max_length=512)
    rules: list[Rule] | None = Field(None, max_length=50)


class Create(Changes):
    name: str = Field(min_length=1, max_length=80)
    kind: ChannelKind


def defaults(kind):
    if kind == "pagerduty":
        return [
            Rule(kinds=["outage"]),
            Rule(kinds=["alert"], objectives=["availability"]),
        ]
    return [Rule()]


def cipher(config):
    keys = [Fernet(config.notify_secret_key.get_secret_value().encode())]
    previous = config.notify_secret_key_previous.get_secret_value()
    if previous:
        keys.append(Fernet(previous.encode()))
    return MultiFernet(keys)


def decrypt(channel, config):
    return json.loads(cipher(config).decrypt(channel.credentials.encode()))


def validate(factory, config):
    try:
        with factory() as db:
            for c in db.scalars(select(Channel)):
                decrypt(c, config)
    except Exception:
        raise RuntimeError(
            "Cannot load channels. Check NOTIFY_SECRET_KEY and database access."
        ) from None


def public(channel, config):
    result = {
        k: getattr(channel, k) for k in ("id", "name", "kind", "enabled", "rules")
    }
    result["paused_until"] = (
        channel.retry_at.replace(tzinfo=timezone.utc)
        if channel.retry_at and channel.retry_at > now()
        else None
    )
    result["hints"] = {k: v[-4:] for k, v in decrypt(channel, config).items()}
    return result


def save(db, request, c, body, creating):
    config = request.app.state.config
    try:
        creds = {} if creating else decrypt(c, config)
        for k in ("endpoint", "secret"):
            value = getattr(body, k)
            if value is not None:
                creds[k] = value.get_secret_value()
        expected = {"pagerduty": {"secret"}, "webhook": {"endpoint", "secret"}}.get(
            c.kind, {"endpoint"}
        )
        if set(creds) != expected or any(len(v) < 5 for v in creds.values()):
            raise ValueError
        if "endpoint" in creds:
            notify_http.target(creds["endpoint"], config)
        c.credentials = cipher(config).encrypt(json.dumps(creds).encode()).decode()
    except Exception:
        raise HTTPException(
            422, "Check channel credentials, HTTPS and NOTIFY_SECRET_KEY"
        ) from None
    if body.name is not None:
        c.name = body.name
    if body.enabled is not None:
        c.enabled = body.enabled
    if body.rules is not None or creating:
        rules = body.rules if body.rules is not None else defaults(c.kind)
        c.rules = [rule.model_dump() for rule in rules]
    if creating and db.scalar(select(Channel.id).limit(1)) is None:
        # Do not fan out historical notifications from before first setup.
        db.execute(
            update(Notification)
            .where(Notification.routed_at.is_(None))
            .values(routed_at=now())
        )
    db.add(c)
    db.flush()
    audit(
        db,
        request.state.actor,
        "channel.create" if creating else "channel.edit",
        str(c.id),
    )
    result = public(c, config)
    db.commit()
    return result


@router.post("/channels")
def create(body: Create, request: Request, db=Depends(get_db)):
    lock_write(db)
    return save(db, request, Channel(kind=body.kind, enabled=True), body, True)


def lookup(db, id):
    lock_write(db)
    c = db.get(Channel, id)
    if not c:
        raise HTTPException(404, "Unknown channel")
    return c


@router.patch("/channels/{id}")
def edit(id: int, body: Changes, request: Request, db=Depends(get_db)):
    return save(db, request, lookup(db, id), body, False)


@router.post("/channels/{id}/test")
def send_test(id: int, request: Request, db=Depends(get_db)):
    c = lookup(db, id)
    if not c.enabled:
        raise HTTPException(409, "Enable this channel first")
    stamp = now()
    for action in (["open", "resolve"] if c.kind == "pagerduty" else ["open"]):
        n = Notification(
            kind="test",
            entity_id=id,
            action=action,
            payload={"service": "opsguard", "objective": "test"},
            routed_at=stamp,
        )
        db.add(n)
        db.flush()
        db.add(Delivery(notification_id=n.id, channel_id=id, next_at=stamp))
    audit(db, request.state.actor, "channel.test", str(id))
    db.commit()
    return {"queued": True}


@router.get("/notifications")
def history(request: Request, db=Depends(get_db)):
    rows = db.execute(
        select(Delivery, Notification)
        .join(Notification)
        .order_by(Delivery.notification_id.desc(), Delivery.channel_id)
        .limit(100)
    )
    return {
        "channels": [
            public(c, request.app.state.config)
            for c in db.scalars(select(Channel).order_by(Channel.id))
        ],
        "deliveries": [
            dict(
                notification_id=n.id,
                page_key=d.page_key,
                channel_id=d.channel_id,
                kind=n.kind,
                entity_id=n.entity_id,
                action=n.action,
                status=d.status,
                attempts=d.attempts,
                last_error=d.error,
                next_at=d.next_at,
                sent_at=d.sent_at,
            )
            for d, n in rows
        ],
    }


def matches(rules, n):
    for rule in rules:
        if rule["kinds"] and n.kind not in rule["kinds"]:
            continue
        for item in n.payload.get("members") or [n.payload]:
            if rule["services"] and item["service"] not in rule["services"]:
                continue
            if rule["objectives"] and item.get("objective") not in rule["objectives"]:
                continue
            return True
    return False


def previous(n, c):
    return (
        select(Delivery)
        .join(Notification)
        .where(
            Delivery.channel_id == c.id,
            Notification.kind == n.kind,
            Notification.entity_id == n.entity_id,
            Notification.id < n.id,
        )
    )


def opening(db, c, kind, entity_id):
    return db.scalar(
        select(Delivery)
        .join(Notification)
        .where(
            Delivery.channel_id == c.id,
            Notification.kind == kind,
            Notification.entity_id == entity_id,
            Notification.action == "open",
        )
        .order_by(Delivery.notification_id)
    )


def member_ids(n):
    return [
        int(m["key"].split(":")[1])
        for m in n.payload["members"]
        if m.get("key", "").startswith("alert:")
    ]


def page_owner(db, c, n):
    """Return the original trigger key when an outage takes over a page."""
    ids = member_ids(n)
    if not ids:
        return None
    row = db.execute(
        select(Delivery, Notification.entity_id)
        .join(Notification)
        .where(
            Delivery.channel_id == c.id,
            Notification.kind == "alert",
            Notification.action == "open",
            Notification.entity_id.in_(ids),
        )
        .order_by(Delivery.notification_id)
    ).first()
    return (row[0].page_key or f"alert:{row[1]}") if row else None


def folded(db, c, n):
    alert = db.get(Alert, n.entity_id)
    if not alert or not alert.outage_id:
        return False
    parent = opening(db, c, "outage", alert.outage_id)
    if parent:
        return True
    # Alert and outage are committed together. Outbox IDs normally put
    # the alert first, so check the opening snapshot before routing it.
    group = db.scalar(
        select(Notification)
        .where(
            Notification.kind == "outage",
            Notification.entity_id == alert.outage_id,
            Notification.action == "open",
        )
        .order_by(Notification.id)
    )
    return bool(
        group
        and group.routed_at is None
        and c.enabled
        and c.created <= group.created
        and matches(c.rules, group)
    )


def route(db, at, config):
    channels = db.scalars(select(Channel)).all()
    if not channels:
        return
    notes = db.scalars(
        select(Notification)
        .where(Notification.routed_at.is_(None))
        .order_by(Notification.id)
        .limit(500)
    ).all()
    for n in notes:
        for c in channels:
            pd = c.kind == "pagerduty"
            key = f"{n.kind}:{n.entity_id}" if pd else None
            if n.action == "open":
                if not c.enabled or c.created > n.created or not matches(c.rules, n):
                    continue
                if pd and n.kind == "outage":
                    key = page_owner(db, c, n) or key
            else:
                first = opening(db, c, n.kind, n.entity_id)
                if not first:
                    continue
                key = first.page_key or key
                if n.action == "update":
                    cutoff = n.created - timedelta(minutes=config.notify_update_minutes)
                    if db.scalar(
                        previous(n, c).where(
                            Notification.action == "update",
                            Notification.created > cutoff,
                        )
                    ):
                        continue
            status = "pending"
            if pd and n.kind == "alert" and folded(db, c, n):
                if n.action != "resolve":
                    continue
                alert = db.get(Alert, n.entity_id)
                group = db.get(Outage, alert.outage_id)
                parent = opening(db, c, "outage", group.id)
                if not parent or key == parent.page_key:
                    continue
                # Separate pages can predate a later bridge between services.
                # They cannot be recalled. Close those keys only with the outage.
                if group.resolved is None:
                    status = "held"
            if pd and n.kind == "outage" and n.action == "resolve":
                ids = member_ids(n)
                db.execute(
                    update(Delivery)
                    .where(
                        Delivery.channel_id == c.id,
                        Delivery.status == "held",
                        Delivery.notification_id.in_(
                            select(Notification.id).where(
                                Notification.kind == "alert",
                                Notification.entity_id.in_(ids),
                            )
                        ),
                    )
                    .values(status="pending", next_at=at)
                )
            db.add(
                Delivery(
                    channel_id=c.id,
                    notification_id=n.id,
                    next_at=at,
                    page_key=key,
                    status=status,
                )
            )
        n.routed_at = at
        db.flush()


def describe(n, config):
    p = n.payload
    members = p.get("members", [])
    link = config.public_url.rstrip("/") + (
        "/outages#outage-" + str(n.entity_id) if members else "/#slos"
    )
    lines = [f"OpsGuard {n.kind} #{n.entity_id} · {n.action}"]
    if members:
        lines.append("Probable origin: " + p["origin"])
    for item in members or [p]:
        rates = item.get("rates") or []
        line = item["service"] + " · " + item.get("objective", "incident")
        if rates:
            line += " · burn " + " / ".join(
                "—" if v is None else f"{v:.2f}×" for v in rates
            )
        lines.append(line)
    return "\n".join(dict.fromkeys(lines))[:2400], link


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def message(c, n, config, at, page_key=None):
    creds = decrypt(c, config)
    key = f"opsguard-{n.id}-{c.id}"
    headers = {"Idempotency-Key": key}
    text, link = describe(n, config)
    url = PD if c.kind == "pagerduty" else creds["endpoint"]
    if c.kind == "slack":
        payload = {
            "text": text + " " + link,
            "blocks": [
                {"type": "section", "text": {"type": "plain_text", "text": text}},
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": f"<{link}|Open OpsGuard>"},
                },
            ],
        }
    elif c.kind == "teams":
        payload = {
            "type": "message",
            "attachments": [
                {
                    "contentType": "application/vnd.microsoft.card.adaptive",
                    "contentUrl": None,
                    "content": {
                        "type": "AdaptiveCard",
                        "version": "1.4",
                        "body": [{"type": "TextBlock", "text": text, "wrap": True}],
                        "actions": [
                            {
                                "type": "Action.OpenUrl",
                                "title": "Open OpsGuard",
                                "url": link,
                            }
                        ],
                    },
                }
            ],
        }
    elif c.kind == "pagerduty":
        payload = {
            "routing_key": creds["secret"],
            "dedup_key": page_key or f"{n.kind}:{n.entity_id}",
            "event_action": "resolve" if n.action == "resolve" else "trigger",
        }
        if n.action != "resolve":
            payload.update(
                payload={
                    "summary": text[:1000],
                    "source": n.payload.get("origin") or n.payload["service"],
                    "severity": "critical",
                    "custom_details": {"message": text, "idempotency_key": key},
                },
                links=[{"href": link, "text": "OpsGuard"}],
            )
    else:
        body = encode(
            dict(
                id=key,
                kind=n.kind,
                entity_id=n.entity_id,
                action=n.action,
                payload=n.payload,
                url=link,
            )
        )
        timestamp = str(int(at.replace(tzinfo=timezone.utc).timestamp()))
        headers["X-OpsGuard-Timestamp"] = timestamp
        headers["X-OpsGuard-Signature"] = (
            "sha256="
            + hmac.digest(
                creds["secret"].encode(), timestamp.encode() + body, "sha256"
            ).hex()
        )
        return url, body, headers
    return url, encode(payload), headers


MAX_RETRY_SECONDS = 900


def retry_after(value, at):
    if not value:
        return 0
    value = value.strip()
    try:
        if value.isdecimal():
            seconds = int((value.lstrip("0") or "0")[:5])
        else:
            deadline = (
                parsedate_to_datetime(value)
                .astimezone(timezone.utc)
                .replace(tzinfo=None)
            )
            seconds = (deadline - at).total_seconds()
        return min(MAX_RETRY_SECONDS, max(0, seconds))
    except (ValueError, TypeError, OverflowError):
        return 0


def due(at):
    # A retrying trigger holds its own updates and resolve, never other entities.
    old = aliased(Delivery)
    earlier = aliased(Notification)
    blocked = (
        select(old.channel_id)
        .join(earlier, old.notification_id == earlier.id)
        .where(
            old.channel_id == Delivery.channel_id,
            old.notification_id < Delivery.notification_id,
            old.status == "pending",
            or_(
                old.page_key == Delivery.page_key,
                and_(
                    earlier.kind == Notification.kind,
                    earlier.entity_id == Notification.entity_id,
                ),
            ),
        )
        .correlate(Delivery, Notification)
        .exists()
    )
    return (
        select(Delivery, Channel, Notification)
        .select_from(Delivery)
        .join(Channel)
        .join(Notification, Notification.id == Delivery.notification_id)
        .where(
            Channel.enabled.is_(True),
            Channel.retry_at.is_(None) | (Channel.retry_at <= at),
            Delivery.status == "pending",
            Delivery.next_at <= at,
            ~blocked,
        )
        .order_by(Delivery.next_at, Delivery.notification_id)
        .limit(1)
    )


def cycle(factory, config, at=None, transport=notify_http.post, stop=None):
    # writer_owner holds a database-wide singleton lock for the entire lifespan.
    # An idle poll must not contend with ingestion or commit a write transaction.
    with factory() as db:
        if db.scalar(select(Channel.id).limit(1)) is None:
            return
        unrouted = db.scalar(
            select(Notification.id).where(Notification.routed_at.is_(None)).limit(1)
        )
    if unrouted is not None:
        with factory.begin() as db:
            lock_write(db)
            route(db, at or now(), config)
    cutoff = at or now()
    for _ in range(50):
        if stop and stop.is_set():
            break
        stamp = at or now()
        with factory() as db:
            row = db.execute(due(cutoff)).first()
            if not row:
                break
            d, c, n = row
            ids = (n.id, c.id)
            if n.action == "update":
                last = db.scalar(
                    previous(n, c)
                    .where(
                        Notification.action == "update", Delivery.sent_at.is_not(None)
                    )
                    .order_by(Delivery.sent_at.desc())
                )
                if (
                    last
                    and last.sent_at + timedelta(minutes=config.notify_update_minutes)
                    > stamp
                ):
                    d.status = "suppressed"
                    db.commit()
                    continue
            db.expunge_all()
        delay = 0
        try:
            code, after = transport(*message(c, n, config, stamp, d.page_key), config)
            error = None if 200 <= code < 300 else f"HTTP {code}"
            if code == 429:
                delay = retry_after(after, stamp)
        except notify_http.Blocked:
            error = "Destination blocked"
        except Exception:
            error = "Delivery failed"
        with factory.begin() as db:
            lock_write(db)
            delivery = db.get(Delivery, ids)
            delivery.attempts += 1
            delivery.error = error
            finished = at or now()
            if delay:
                db.get(Channel, c.id).retry_at = finished + timedelta(seconds=delay)
            if error is None:
                delivery.status = "sent"
                delivery.sent_at = finished
                db.flush()
                if not db.scalar(
                    select(Delivery).where(
                        Delivery.notification_id == n.id, Delivery.status != "sent"
                    )
                ):
                    db.get(Notification, n.id).sent_at = finished
            elif delivery.attempts >= config.notify_max_attempts:
                delivery.status = "dead"
            else:
                backoff = min(MAX_RETRY_SECONDS, 2**delivery.attempts)
                seconds = max(delay, random.uniform(backoff / 2, backoff))
                delivery.next_at = finished + timedelta(seconds=seconds)


async def worker(stop, factory, config):
    while not stop.is_set():
        try:
            await asyncio.to_thread(cycle, factory, config, stop=stop)
        except Exception:
            logging.getLogger(__name__).error("Notification worker failed; retrying")
        try:
            await asyncio.wait_for(stop.wait(), 2)
        except TimeoutError:
            pass
