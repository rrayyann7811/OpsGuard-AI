import asyncio
from sqlalchemy.exc import OperationalError
import pytest
from app.config import Settings
from app.ingestion import IngestQueue


def test_batch_bound_order_and_graceful_drain():
    async def run():
        batches = []

        def write(events):
            batches.append(events)
            return [{"duplicate": False} for _ in events]

        queue = IngestQueue(Settings(ingest_batch_size=2, ingest_queue_size=5), write)
        for i in range(5):
            queue.submit(i)
        with pytest.raises(asyncio.QueueFull):
            queue.submit(6)
        await queue.close()
        assert batches == [[0, 1], [2, 3], [4]]
        assert queue.written == 5 and queue.dropped == 1

    asyncio.run(run())


def test_transient_failure_retries_and_waits_for_commit():
    async def run():
        attempts = []

        def write(events):
            attempts.append(events)
            if len(attempts) == 1:
                raise OperationalError("busy", {}, Exception())
            return [{"duplicate": False}]

        queue = IngestQueue(Settings(ingest_batch_max_wait_ms=1), write)
        result = await asyncio.wait_for(queue.submit("id", True), timeout=2)
        assert not result["duplicate"] and attempts == [["id"], ["id"]]
        await queue.close()
        assert queue.dropped == 0 and queue.written == 1

    asyncio.run(run())


def test_shutdown_timeout_accounts_for_inflight_and_pending(caplog):
    async def run():
        def unavailable(events):
            raise OperationalError("busy", {}, Exception())

        settings = Settings(ingest_batch_size=1, ingest_shutdown_timeout_seconds=.03)
        queue = IngestQueue(settings, unavailable)
        waiting = [queue.submit(i, True) for i in range(3)]
        await queue.close()
        assert all(reply.result() is None for reply in waiting)
        assert queue.dropped == 3 and queue.queue.empty()
        assert "Shutdown" in caplog.text

    asyncio.run(run())


def test_shutdown_interrupts_long_batch_timer():
    async def run():
        queue = IngestQueue(Settings(ingest_batch_max_wait_ms=60000, ingest_shutdown_timeout_seconds=.5),
                            lambda events: [{"duplicate": False} for _ in events])
        reply = queue.submit("id", True)
        await asyncio.sleep(.01)
        await queue.close()
        assert reply.result() == {"duplicate": False}

    asyncio.run(run())


def test_sqlite_pool_and_pragmas(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    code = """
from app.database import engine
assert engine.pool.size() == 3 and engine.pool._max_overflow == 4
with engine.connect() as conn:
    assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
    assert conn.exec_driver_sql("PRAGMA synchronous").scalar() == 1
    assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
"""
    subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1], check=True,
                   env={**os.environ, "DATABASE_URL": f"sqlite:///{tmp_path}/test.db",
                        "POOL_SIZE": "3", "MAX_OVERFLOW": "4"})
