"""Keep incident summaries and confirmed feedback beyond raw evidence retention."""

import asyncio
import logging
from datetime import timedelta
from sqlalchemy import delete
from app.database import lock_write
from app.models import (
    IncidentEvent,
    Change,
    now,
    LoginSession,
    LoginLimit,
    RetentionPolicy,
)


def cleanup_history(factory, settings):
    cutoff = now()
    with factory.begin() as db:
        lock_write(db)
        db.execute(delete(LoginSession).where(LoginSession.expires <= cutoff))
        db.execute(delete(LoginLimit).where(LoginLimit.expires <= cutoff))
        settings = db.get(RetentionPolicy, 1) or settings
        for table, days in (
            (IncidentEvent, settings.event_retention_days),
            (Change, settings.change_retention_days),
        ):
            db.execute(
                delete(table).where(table.timestamp < cutoff - timedelta(days=days))
            )


async def periodic(stop, interval, operation, *args):
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), interval)
        except TimeoutError:
            try:
                await asyncio.to_thread(operation, *args)
            except Exception:
                logging.getLogger(__name__).exception(
                    "Retention failed for %s", operation.__name__
                )
