"""Open-loop replay through the Node publisher and a disposable FastAPI server."""
import argparse
import json
import subprocess
import tempfile
import time
from pathlib import Path

import httpx

import loghub_events
from ingest_eval import Server, TOKEN, connection


def storm(server, events, rate, seconds):
    origin = f"http://127.0.0.1:{server.port}"
    request = {"url": origin + "/api/incidents/events", "token": TOKEN,
               "events": events, "rate": rate, "seconds": seconds}
    result = subprocess.run(["node", str(Path(__file__).with_name("storm_publisher.mjs"))],
                            input=json.dumps(request), capture_output=True, text=True,
                            timeout=seconds + 30, check=True)
    stats = json.loads(result.stdout)
    deadline = time.monotonic() + 60
    with httpx.Client(base_url=origin) as client:
        while True:
            health = client.get("/api/health").raise_for_status().json()["ingest"]
            if health["written"] + health["duplicates"] >= health["accepted"]:
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Queue did not drain: {health}")
            time.sleep(.05)
    with connection(server) as db:
        stored = db.exec_driver_sql("SELECT coalesce(sum(occurrence_count), 0) FROM incidents").fetchone()[0]
        rows = db.exec_driver_sql("SELECT count(*) FROM incident_events").fetchone()[0]
    return {**stats, "total_offered_eps": rate, "stored_rows": rows, "stored_in_db": stored,
            "stored_pct": round(stored * 100 / stats["emitted"], 3), "writer": health}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--loghub", required=True)
    parser.add_argument("--backend", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--rates", default="300,1000", help="Total errors per second across three publishers")
    parser.add_argument("--seconds", type=float, default=20)
    args = parser.parse_args()
    events = [item["event"] for item in loghub_events.build(args.loghub)]
    report = {"storms": {}}
    for rate in map(int, args.rates.split(",")):
        if rate <= 0 or rate * args.seconds < 1:
            parser.error("Positive rate and at least one event required")
        with tempfile.TemporaryDirectory() as tmp, Server(args.backend.resolve(), tmp) as server:
            result = storm(server, events, rate, args.seconds)
        report["storms"][f"{rate}_eps"] = result
        print(rate, result, flush=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
