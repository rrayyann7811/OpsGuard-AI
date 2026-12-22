"""Inject one documented Astronomy Shop flag at a time via flagd UI."""

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import random
import signal
import time
from urllib.request import Request, urlopen
from uuid import uuid4

FLAGS = {
    "paymentFailure": ("payment", "100%"),
    "cartFailure": ("cart", "100%"),
    "productCatalogFailure": ("product-catalog", "on"),
    "adHighCpu": ("ad", "on"),
    "emailMemoryLeak": ("email", "10x"),
    "recommendationCacheFailure": ("recommendation", "on"),
    "kafkaQueueProblems": ("fraud-detection", "3sec"),
}


def plan(runs, seed, flags):
    rng = random.Random(seed)
    baselines = max(1, round(runs / 5)) if runs > 1 else 0
    schedule = []
    while len(schedule) < runs - baselines:
        schedule.extend(rng.sample(flags, len(flags)))
    schedule = schedule[: runs - baselines] + [None] * baselines
    rng.shuffle(schedule)
    return schedule


def selector(entry):
    # The UI edits the matching branch for targeted flags (productCatalogFailure).
    if "targeting" in entry:
        branches = entry["targeting"].get("if")
        if not isinstance(branches, list) or len(branches) != 3 or branches[2] != "off":
            raise ValueError("Unexpected targeting rule")
        return branches, 1
    return entry, "defaultVariant"


def current(entry):
    values, key = selector(entry)
    return values[key]


class FlagUI:
    def __init__(self, url):
        self.url = url.rstrip("/") + "/feature/api/"

    def request(self, endpoint, data=None):
        body = None if data is None else json.dumps({"data": data}).encode()
        req = Request(
            self.url + endpoint, data=body, headers={"Content-Type": "application/json"}
        )
        with urlopen(req, timeout=10) as response:
            return json.load(response)

    def set(self, name, variant):
        config = self.request("read")
        entry = config["flags"][name]
        if variant not in entry["variants"]:
            raise ValueError(f"Unknown variant for {name}")
        values, key = selector(entry)
        values[key] = variant
        self.request("write", config)
        for _ in range(20):
            if current(self.request("read")["flags"][name]) == variant:
                return
            time.sleep(0.25)
        raise RuntimeError(f"Could not verify {name}={variant}")


def now():
    return datetime.now(timezone.utc).isoformat()


def campaign(args, ui):
    schedule = plan(args.runs, args.seed, args.flags)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    campaign_id = str(uuid4())
    with args.output.open("a") as out:
        for i, flag in enumerate(schedule):
            if i:
                time.sleep(args.gap_seconds)
            quiet = now()
            print(i + 1, flag or "baseline", quiet, flush=True)
            time.sleep(args.quiet_seconds)
            state = ui.request("read")["flags"]
            for key in FLAGS.keys() & state.keys():
                if current(state[key]) != "off":
                    raise RuntimeError(f"Turn off {key} before running")
            service, variant = FLAGS[flag] if flag else (None, None)
            if flag and (
                state[flag]["state"] != "ENABLED"
                or variant not in state[flag]["variants"]
            ):
                raise RuntimeError(f"Unavailable flag {flag}")
            try:
                if flag:
                    ui.set(flag, variant)
                start = now()
                time.sleep(args.fault_minutes * 60)
                end = now()
            finally:
                if flag:
                    ui.set(flag, "off")
            row = dict(
                campaign=campaign_id,
                seed=args.seed,
                index=i,
                flag=flag,
                variant=variant,
                service=service,
                quiet_start=quiet,
                start=start,
                end=end,
            )
            print(json.dumps(row), file=out, flush=True)
            os.fsync(out.fileno())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=35)
    parser.add_argument("--fault-minutes", type=float, default=5)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--output", type=Path, default=Path("datasets/otel-demo/labels.jsonl")
    )
    parser.add_argument("--quiet-seconds", type=int, default=120)
    parser.add_argument("--gap-seconds", type=int, default=300)
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--flags", nargs="+", choices=FLAGS, default=list(FLAGS))
    args = parser.parse_args()
    if args.output.is_dir() or not args.output.suffix:
        args.output = args.output / "labels.jsonl"
    if (
        args.runs < 1
        or not math.isfinite(args.fault_minutes)
        or args.fault_minutes <= 0
        or args.gap_seconds < 0
        or args.quiet_seconds < 0
    ):
        parser.error("Invalid schedule")

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    campaign(args, FlagUI(args.url))


if __name__ == "__main__":
    main()
