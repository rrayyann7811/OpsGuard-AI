"""Measure quiet traffic on an isolated demo and install per-service SLOs."""

import argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import signal
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "scripts")]
from sqlalchemy import select
from app.config import get_settings
from app.database import SessionLocal, lock_write
from app.models import RequestMetric, Service
from app.slo import Targets, save_targets
from otel_fault_campaign import FlagUI


def choose(rows, seconds, short):
    n = sum(row.requests for row in rows)
    if not n or any(row.count_5xx is None or row.p95_ms is None for row in rows):
        raise ValueError("Incomplete request windows")
    errors = sum(row.count_5xx for row in rows)
    if errors * 2 >= n:
        raise ValueError(
            "At least half the requests failed during calibration. Check demo health."
        )
    # Only per-window p95s are retained. Weight the upper tail by request volume.
    rank = math.ceil(0.95 * n)
    for row in sorted(rows, key=lambda row: row.p95_ms):
        rank -= row.requests
        if rank <= 0:
            p95 = row.p95_ms
            break
    error = errors / n
    rps = n / seconds
    budget = max(0.01, min(2 * error, (1 + error) / 2))
    targets = Targets(
        availability=round(100 * (1 - budget), 8),
        latency_ms=max(50, math.ceil(1.25 * p95)),
        latency_target=95,
        min_requests=max(10, min(100, math.floor(rps * short / 2))),
    )
    return dict(
        requests=n,
        errors=errors,
        error_rate=error,
        p95_ms=p95,
        requests_per_second=rps,
        targets=targets.model_dump(),
    )


def install(start, end, output):
    cfg = get_settings()
    report = dict(
        start=start.isoformat(),
        end=end.isoformat(),
        windows=cfg.slo_windows,
        hold_seconds=cfg.slo_resolve_hold_seconds,
        services={},
        unobserved=[],
    )
    with SessionLocal.begin() as db:
        lock_write(db)
        groups = defaultdict(list)
        for row in db.scalars(
            select(RequestMetric).where(
                RequestMetric.timestamp >= start.replace(tzinfo=None),
                RequestMetric.timestamp
                <= end.replace(tzinfo=None) - timedelta(seconds=10),
                RequestMetric.seconds == 10,
                RequestMetric.requests > 0,
            )
        ):
            groups[row.service_name].append(row)
        coverage = (
            len({row.timestamp for rows in groups.values() for row in rows})
            * 10
            / (end - start).total_seconds()
        )
        if coverage < 0.9:
            raise ValueError(
                "Less than 90% of warm-up windows received. Check Collector and sleep settings."
            )
        report["coverage"] = coverage
        for name in db.scalars(select(Service.name).order_by(Service.name)).all():
            if name not in groups:
                report["unobserved"].append(name)
                continue
            try:
                stats = choose(
                    groups[name], (end - start).total_seconds(), min(cfg.slo_windows)
                )
            except ValueError as error:
                raise ValueError(f"{name}: {error}") from error
            save_targets(db, name, Targets(**stats["targets"]), "cli:otel-calibration")
            report["services"][name] = stats
        if not report["services"]:
            raise ValueError("No registered services with completed metrics")
    tmp = output.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, indent=2) + "\n")
    tmp.replace(output)
    print("Saved", output, "services", len(report["services"]), flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url", default="http://127.0.0.1:8080")
    p.add_argument("--warmup-minutes", type=float, default=30)
    p.add_argument("--output", type=Path, default=Path("datasets/otel-demo"))
    args = p.parse_args()
    if not math.isfinite(args.warmup_minutes) or args.warmup_minutes < 1:
        p.error("Use at least one minute")
    args.output.mkdir(parents=True, exist_ok=True)
    if (args.output / "labels.jsonl").exists():
        p.error("Use a new trial directory before collecting labels")
    ui = FlagUI(args.url)

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        ui.reset()
        start = datetime.fromtimestamp(math.ceil(time.time() / 10) * 10, timezone.utc)
        end = start + timedelta(seconds=math.ceil(args.warmup_minutes * 6) * 10)
        print("No-flag measurement", start, "to", end, flush=True)
        while (remaining := end.timestamp() + 15 - time.time()) > 0:
            if not ui.idle():
                raise RuntimeError("Flag changed during calibration")
            time.sleep(min(10, remaining))
        if not ui.idle():
            raise RuntimeError("Flag changed during calibration")
        install(start, end, args.output / "calibration.json")
    finally:
        ui.reset()


if __name__ == "__main__":
    main()
