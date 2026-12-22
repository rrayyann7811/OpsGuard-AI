"""Immutable per-service request windows. UTC in storage, offset timestamps on the wire."""

import asyncio
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from app.database import get_db
from app.incidents import webhook_auth
from app.models import RequestMetric, now
from app.service_catalog import ServiceName

router = APIRouter()
Count = Annotated[int, Field(strict=True, ge=0, le=2147483647)]
Value = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class Window(BaseModel):
    model_config = ConfigDict(extra="forbid")
    service_name: ServiceName
    timestamp: AwareDatetime
    seconds: Literal[10]
    requests: Count
    count_4xx: Count
    count_5xx: Count
    request_rate: Value
    error_rate: Value
    p50_ms: Value | None
    p95_ms: Value | None

    @model_validator(mode="after")
    def consistent(self):
        errors = self.count_4xx + self.count_5xx
        if (
            errors > self.requests
            or not math.isclose(self.request_rate, self.requests / 10)
            or not math.isclose(
                self.error_rate, errors / self.requests if self.requests else 0
            )
        ):
            raise ValueError("Inconsistent rates")
        if self.requests:
            if self.p50_ms is None or self.p95_ms is None or self.p50_ms > self.p95_ms:
                raise ValueError("Invalid percentiles")
        elif self.p50_ms is not None or self.p95_ms is not None:
            raise ValueError("Empty window")
        return self


def store(db, rows):
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    payload = []
    for row in rows:
        stamp = (
            datetime.fromisoformat(str(row["timestamp"]))
            .astimezone(timezone.utc)
            .replace(tzinfo=None)
        )
        payload.append(dict(row, timestamp=stamp))
    if payload:
        db.execute(
            insert(RequestMetric.__table__).on_conflict_do_nothing(
                index_elements=["service_name", "timestamp"]
            ),
            payload,
        )


@router.post("/api/metrics", dependencies=[Depends(webhook_auth)])
def ingest(
    windows: Annotated[list[Window], Field(min_length=1, max_length=100)],
    db: Session = Depends(get_db),
):
    store(db, [w.model_dump() for w in windows])
    db.commit()
    return {"results": [{"status": 202} for _ in windows]}


def read(db, services, start, end):
    query = (
        select(RequestMetric)
        .where(
            RequestMetric.service_name.in_(services),
            RequestMetric.timestamp >= start,
            RequestMetric.timestamp <= end,
        )
        .order_by(RequestMetric.timestamp, RequestMetric.service_name)
    )
    for w in db.scalars(query):
        row = {c.name: getattr(w, c.name) for c in RequestMetric.__table__.columns}
        row["timestamp"] = w.timestamp.replace(tzinfo=timezone.utc).isoformat()
        yield row


def cleanup(factory, days):
    with factory.begin() as db:
        db.execute(
            delete(RequestMetric).where(
                RequestMetric.timestamp < now() - timedelta(days=days)
            )
        )


async def retention(factory, days, stop):
    while not stop.is_set():
        try:
            await asyncio.to_thread(cleanup, factory, days)
        except Exception:
            logging.getLogger(__name__).exception("Metric cleanup failed")
        try:
            await asyncio.wait_for(stop.wait(), 3600)
        except TimeoutError:
            pass
