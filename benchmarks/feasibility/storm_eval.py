"""Incident-storm test: open-loop error bursts sent the way OpsGuard's own publisher sends them.

Publisher rules copied from services/shared/events.js + docs/INCIDENT_EVENT_CONTRACT.md:
at most 16 pending events per service, 2 s overall deadline, up to 3 attempts of 500 ms each,
50/100 ms backoff, retry on network errors / 429 / 5xx, saturation drops new events.
"""
import argparse
import asyncio
import json
import sys
import tempfile
import time
import uuid
from collections import Counter
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent))
import loghub_events  # noqa: E402
from ingest_eval import Server, TOKEN  # noqa: E402

SERVICES = ("user-service", "order-service", "payment-service")


async def publish(client, payload, stats):
    async def attempts():
        for attempt in range(3):
            try:
                r = await client.post("/api/incidents/events", json=payload, timeout=0.5)
                if r.status_code == 200:
                    return "delivered"
                if r.status_code != 429 and r.status_code < 500:
                    return f"rejected_{r.status_code}"
            except httpx.HTTPError:
                pass
            if attempt < 2:
                await asyncio.sleep(0.05 * (attempt + 1))
        return "failed_after_retries"
    try:
        stats[await asyncio.wait_for(attempts(), 2.0)] += 1
    except asyncio.TimeoutError:
        stats["deadline_exceeded"] += 1


async def storm(port, items, rate_per_service, seconds):
    stats = Counter()
    pending = {s: 0 for s in SERVICES}
    tasks = []
    limits = httpx.Limits(max_connections=64, max_keepalive_connections=64)
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", limits=limits,
                                 headers={"Authorization": "Bearer " + TOKEN}) as client:
        async def run(payload, service):
            pending[service] += 1
            try:
                await publish(client, payload, stats)
            finally:
                pending[service] -= 1
        interval = 1 / rate_per_service
        start = time.perf_counter()
        n, k = int(rate_per_service * seconds), 0
        for i in range(n):
            target = start + i * interval
            delay = target - time.perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)
            for service in SERVICES:
                stats["emitted"] += 1
                if pending[service] >= 16:
                    stats["dropped_publisher_full"] += 1
                    continue
                payload = dict(items[k % len(items)]["event"], event_id=str(uuid.uuid4()), service_name=service)
                k += 1
                tasks.append(asyncio.create_task(run(payload, service)))
        await asyncio.gather(*tasks)
    stats["delivered_pct"] = round(100 * stats["delivered"] / stats["emitted"], 2)
    return dict(stats)


def peak_rates(items):
    """Real burst rates in the contiguous Loghub samples (events per second, by second bucket)."""
    out = {}
    for system in sorted({it["system"] for it in items}):
        ts = [it["source_ts"] for it in items if it["system"] == system and it["source_ts"] is not None]
        buckets = Counter(t.replace(microsecond=0) for t in ts)
        out[system] = {"peak_events_in_one_second": max(buckets.values()) if buckets else None}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--loghub", required=True)
    ap.add_argument("--backend", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--rates", default="10,50,100,200,400")
    ap.add_argument("--seconds", type=float, default=20)
    args = ap.parse_args()
    items = loghub_events.build(args.loghub)
    report = {"real_peak_rates": peak_rates(items), "storms": {}}
    for rate in [int(r) for r in args.rates.split(",")]:
        with tempfile.TemporaryDirectory() as tmp, Server(args.backend, tmp) as srv:
            res = asyncio.run(storm(srv.port, items, rate, args.seconds))
            time.sleep(3)  # let the server finish requests the publisher already abandoned
            import sqlite3
            with sqlite3.connect(srv.db) as conn:
                res["stored_in_db"] = conn.execute("select count(*) from incident_events").fetchone()[0]
            res["stored_pct"] = round(100 * res["stored_in_db"] / res["emitted"], 2)
        res["total_offered_eps"] = rate * len(SERVICES)
        report["storms"][f"{rate * len(SERVICES)}_eps"] = res
        print(rate * 3, res, flush=True)
    Path(args.out).write_text(json.dumps(report, indent=2))
    print(json.dumps(report["real_peak_rates"], indent=1))


if __name__ == "__main__":
    main()
