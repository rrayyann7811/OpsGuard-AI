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
from http.cookiejar import CookieJar
from urllib.error import HTTPError
from urllib.request import Request, urlopen, build_opener, HTTPCookieProcessor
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

    def reset(self):
        config = self.request("read")
        changed = False
        for entry in config["flags"].values():
            if "off" not in entry.get("variants", {}):
                continue
            values, key = selector(entry)
            if values[key] != "off" or entry["defaultVariant"] != "off":
                values[key] = entry["defaultVariant"] = "off"
                changed = True
        if changed:
            self.request("write", config)
            for _ in range(20):
                if self.idle():
                    return
                time.sleep(0.25)
            raise RuntimeError("Flag reset failed")

    def idle(self):
        return all(
            current(entry) == entry["defaultVariant"] == "off"
            for entry in self.request("read")["flags"].values()
            if "off" in entry.get("variants", {})
        )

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


class OpsGuard:
    def __init__(self, url):
        self.base = url.rstrip("/") + "/api/"
        self.browser = build_opener(HTTPCookieProcessor(CookieJar()))

    def status(self):
        try:
            with self.browser.open(self.base + "slos/status", timeout=10) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code != 401:
                raise
        data = dict(
            email=os.environ["OPSGUARD_EMAIL"], password=os.environ["OPSGUARD_PASSWORD"]
        )
        req = Request(
            self.base + "auth/login",
            data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json", "X-CSRF-Token": "login"},
        )
        with self.browser.open(req, timeout=10):
            pass
        with self.browser.open(self.base + "slos/status", timeout=10) as response:
            return json.load(response)


def append(path, row):
    with path.open("a") as out:
        print(json.dumps(row), file=out, flush=True)
        os.fsync(out.fileno())


def wait_clear(api, seconds, log, index, phase):
    started = time.monotonic()
    while True:
        status = api.status()
        elapsed = time.monotonic() - started
        clear = status["open_alerts"] == status["open_outages"] == 0
        if clear or elapsed >= seconds:
            append(
                log,
                dict(
                    index=index,
                    phase=phase,
                    at=now(),
                    seconds=round(elapsed, 3),
                    timeout=not clear,
                    **status,
                ),
            )
            if not clear:
                raise TimeoutError(
                    f"Run {index}: OpsGuard still active after {elapsed:.1f}s. See {log}"
                )
            return elapsed
        time.sleep(min(5, seconds - elapsed))


def resume(path, schedule, seed):
    rows = (
        [json.loads(line) for line in path.read_text().splitlines()]
        if path.exists()
        else []
    )
    campaign_id = rows[0]["campaign"] if rows else str(uuid4())
    for i, row in enumerate(rows):
        if (
            row["campaign"] != campaign_id
            or row["seed"] != seed
            or row["index"] != i
            or i >= len(schedule)
            or row["flag"] != schedule[i]
            or not row["end"]
        ):
            raise ValueError(
                "Labels do not match this schedule. Use the original options or a new output."
            )
    return campaign_id, len(rows)


def campaign(args, ui, api=None):
    try:
        ui.reset()
        schedule = plan(args.runs, args.seed, args.flags)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        campaign_id, completed = resume(args.output, schedule, args.seed)
        log = args.output.with_suffix(".waits.jsonl")
        if api is None:
            api = OpsGuard(args.opsguard_url)
        for i, flag in enumerate(schedule):
            if i < completed:
                continue
            if i:
                time.sleep(args.gap_seconds)
            waited = wait_clear(api, args.max_wait_seconds, log, i, "before_quiet")
            quiet = now()
            print(i + 1, flag or "baseline", quiet, flush=True)
            time.sleep(args.quiet_seconds)
            waited += wait_clear(
                api, max(0, args.max_wait_seconds - waited), log, i, "before_run"
            )
            if not ui.idle():
                raise RuntimeError("Unexpected enabled flag")
            service, variant = FLAGS[flag] if flag else (None, None)
            if flag:
                entry = ui.request("read")["flags"][flag]
                if entry["state"] != "ENABLED" or variant not in entry["variants"]:
                    raise RuntimeError(f"Unavailable flag {flag}")
                ui.set(flag, variant)
            start = now()
            time.sleep(args.fault_minutes * 60)
            end = now()
            ui.reset()
            append(
                args.output,
                dict(
                    campaign=campaign_id,
                    seed=args.seed,
                    index=i,
                    flag=flag,
                    variant=variant,
                    service=service,
                    quiet_start=quiet,
                    start=start,
                    end=end,
                    wait_seconds=round(waited, 3),
                ),
            )
    finally:
        ui.reset()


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
    parser.add_argument("--max-wait-seconds", type=int, default=600)
    parser.add_argument("--opsguard-url", default="http://127.0.0.1:58000")
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--flags", nargs="+", choices=FLAGS, default=list(FLAGS))
    args = parser.parse_args()
    if args.output.is_dir() or not args.output.suffix:
        args.output = args.output / "labels.jsonl"
    if (
        args.runs < 1
        or not math.isfinite(args.fault_minutes)
        or args.fault_minutes <= 0
        or args.max_wait_seconds < 0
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
