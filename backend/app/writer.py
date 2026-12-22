"""One API lifespan owns the ingest queue and Drain3 snapshots."""

import os
import sys
from contextlib import contextmanager
from pathlib import Path


def check_workers():
    values = [
        os.environ.get(name, "1")
        for name in ("WEB_CONCURRENCY", "UVICORN_WORKERS", "WORKERS")
    ]
    args = sys.argv[1:] + os.environ.get("GUNICORN_CMD_ARGS", "").split()
    for i, arg in enumerate(args):
        if arg in ("--workers", "-w") and i + 1 < len(args):
            values.append(args[i + 1])
        if arg.startswith("--workers="):
            values.append(arg.split("=", 1)[1])
    if any(value != "1" for value in values):
        raise RuntimeError(
            "OpsGuard requires exactly one API worker for the ingest writer and GROUPING_MODE=template. Set --workers 1 and WEB_CONCURRENCY=1."
        )


@contextmanager
def writer_owner(engine):
    """Also guard against two independent launchers pointing at the same database."""
    check_workers()
    message = (
        "Another OpsGuard ingest writer owns this database. Run exactly one API worker."
    )
    if engine.dialect.name == "postgresql":
        from sqlalchemy.pool import NullPool
        from sqlalchemy import create_engine

        # Never return a session-level lock to the application pool.
        owner = create_engine(
            engine.url, poolclass=NullPool, isolation_level="AUTOCOMMIT"
        )
        with owner.connect() as conn:
            if not conn.exec_driver_sql(
                "SELECT pg_try_advisory_lock(684211, 1)"
            ).scalar_one():
                raise RuntimeError(message)
            yield
    elif engine.url.database and engine.url.database != ":memory:":
        import fcntl

        with Path(str(Path(engine.url.database).resolve()) + ".writer.lock").open(
            "a"
        ) as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError(message) from None
            yield
    else:
        yield
