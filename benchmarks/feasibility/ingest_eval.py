"""Replay real Loghub events through OpsGuard's real FastAPI ingest endpoint and score the grouping.

Usage: python ingest_eval.py --loghub <loghub repo> --backend <opsguard backend dir> --out results.json
"""
import argparse
import asyncio
import json
import os
import re
import socket
import uuid
from contextlib import contextmanager
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx
from sklearn import metrics

sys.path.insert(0, str(Path(__file__).parent))
import loghub_events  # noqa: E402

TOKEN = "feasibility-test-token-not-a-secret"


# ---------- server ----------
def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, backend, workdir):
        self.backend, self.workdir = Path(backend), Path(workdir)
        self.port = free_port()
        self.db = self.workdir / "opsguard.db"

    def __enter__(self):
        self.context=disposable_database(self.db)
        self.url=self.context.__enter__()
        try:
            return self.start()
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise

    def start(self):
        env = {**os.environ, "AUTH_REQUIRED": "false", "TEMPLATE_STATE_PATH": str(self.workdir / "templates"), "DATABASE_URL": self.url, "INCIDENT_WEBHOOK_TOKEN": TOKEN,
               "MONITOR_ENABLED": "false", "AGENT_EXECUTION_ENABLED": "false", "AGENT_MANAGED_ENABLED": "false",
               "AGENT_MANAGED_HTTP_ENABLED": "false", "QDRANT_PATH": str(self.workdir / "qdrant")}
        self.proc = subprocess.Popen([str(self.backend / ".venv/bin/python"), "-m", "uvicorn", "app.main:app",
                                      "--host", "127.0.0.1", "--port", str(self.port), "--log-level", "warning"],
                                     cwd=self.workdir, env={**env, "PYTHONPATH": str(self.backend)},
                                     stdout=subprocess.DEVNULL, stderr=open(self.workdir / "server.log", "w"))
        for _ in range(100):
            try:
                if httpx.get(f"http://127.0.0.1:{self.port}/api/health", timeout=1).status_code == 200:
                    return self
            except httpx.HTTPError:
                pass
            time.sleep(.1)
        raise RuntimeError("server did not start: " + (self.workdir / "server.log").read_text()[-2000:])

    def __exit__(self, *exc):
        try:
            if hasattr(self,"proc"):
                self.proc.terminate()
                try:
                    self.proc.wait(30)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(10)
        finally:
            self.context.__exit__(*exc)


@contextmanager
def disposable_database(path):
    target=os.environ.get("BENCHMARK_POSTGRES_URL")
    if not target:
        yield f"sqlite:///{path}"
        return
    url=make_url(target)
    if url.drivername!="postgresql+psycopg":
        raise ValueError("Expected a psycopg benchmark database")
    schema="bench_"+uuid.uuid4().hex
    engine=create_engine(url)
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA "+schema)
    try:
        yield url.update_query_dict({"options":"-csearch_path="+schema}).render_as_string(hide_password=False)
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql("DROP SCHEMA "+schema+" CASCADE")
        engine.dispose()


@contextmanager
def connection(server):
    engine=create_engine(server.url)
    try:
        with engine.connect() as conn:
            yield conn
    finally:
        engine.dispose()


async def replay(port, items, concurrency):
    sem = asyncio.Semaphore(concurrency)
    results = [None] * len(items)
    headers = {"Authorization": "Bearer " + TOKEN}
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers=headers, limits=limits, timeout=30) as client:
        async def one(i, item):
            async with sem:
                t0 = time.perf_counter()
                try:
                    r = await client.post("/api/incidents/events", json=item["event"])
                    code, body = r.status_code, (r.json() if r.headers.get("content-type", "").startswith("application/json") else None)
                except httpx.HTTPError as e:
                    code, body = f"transport:{type(e).__name__}", None
                results[i] = {"code": code, "ms": (time.perf_counter() - t0) * 1000, "t_done": time.perf_counter(),
                              "errors": body.get("errors") if isinstance(body, dict) and code == 422 else None}
        t0 = time.perf_counter()
        await asyncio.gather(*(one(i, it) for i, it in enumerate(items)))
        wall = time.perf_counter() - t0
        accepted = sum(r["code"] == 202 for r in results)
        deadline = time.perf_counter() + 180
        while True:
            stats = (await client.get("/api/health")).json()["ingest"]
            if stats["written"] + stats["duplicates"] >= accepted:
                break
            if time.perf_counter() >= deadline:
                raise RuntimeError(f"Writer did not finish: {stats}")
            await asyncio.sleep(.05)
    return results, wall, t0


def pct(values, p):
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p / 100 * (len(values) - 1))))] if values else None


def latency_summary(results, wall, n):
    ok = [r["ms"] for r in results if r["code"] == 202]
    return {"events": n, "accepted": len(ok), "status_counts": dict(Counter(str(r["code"]) for r in results)),
            "wall_s": round(wall, 3), "throughput_eps": round(len(ok) / wall, 1),
            "p50_ms": round(pct(ok, 50), 2), "p95_ms": round(pct(ok, 95), 2), "p99_ms": round(pct(ok, 99), 2),
            "max_ms": round(max(ok), 2) if ok else None}


def db_assignments(server):
    with connection(server) as conn:
        return dict(conn.exec_driver_sql("select event_id, incident_id from incident_events").all())


# ---------- alternative groupers (offline, same events) ----------
MASKS = [
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b"), "<ip>"),
    (re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.I), "<uuid>"),
    (re.compile(r"\bblk_-?\d+\b"), "<blk>"),
    (re.compile(r"\b0x[0-9a-f]+\b", re.I), "<hex>"),
    (re.compile(r"\b[0-9a-f]{12,}\b", re.I), "<hex>"),
    (re.compile(r"(?:/[\w.\-]+){2,}/?"), "<path>"),
    (re.compile(r"(?<![A-Za-z])[-+]?\d+(?:\.\d+)?(?![A-Za-z])"), "<num>"),
]


def mask(text):
    for pattern, token in MASKS:
        text = pattern.sub(token, text)
    return " ".join(text.split())


def opsguard_key(event, grouping):
    from app.incidents import redact, signature
    ev = dict.fromkeys(("endpoint", "http_status", "stack_trace")) | event
    for k in ("error_message", "error_type", "stack_trace", "endpoint"):
        if ev[k] is not None:
            ev[k] = redact(ev[k])
    ev["error_type"] = ev["error_type"].strip()
    if ev["endpoint"]:
        ev["endpoint"] = ev["endpoint"].split("?", 1)[0].split("#", 1)[0]
    return grouping.group(ev)[0] if grouping else signature(ev)


def masked_key(event):
    return (event["service_name"], event["error_type"].casefold(), mask(event["error_message"]).casefold(), event.get("endpoint"))


def drain_keys(items):
    from drain3 import TemplateMiner
    from drain3.template_miner_config import TemplateMinerConfig
    miners = {}
    keys = []
    for it in items:
        ev = it["event"]
        scope = (ev["service_name"], ev.get("endpoint"))
        if scope not in miners:
            cfg = TemplateMinerConfig()
            cfg.profiling_enabled = False
            miners[scope] = TemplateMiner(config=cfg)
        res = miners[scope].add_log_message(mask(ev["error_message"]))
        keys.append((scope, res["cluster_id"]))
    return keys


def score(truth, pred):
    pred = [p if isinstance(p, str) else json.dumps(p) for p in pred]
    groups_t, groups_p = defaultdict(set), defaultdict(set)
    for i, (t, p) in enumerate(zip(truth, pred)):
        groups_t[t].add(i)
        groups_p[p].add(i)
    correct = sum(len(members) for p, members in groups_p.items()
                  if members == groups_t[truth[next(iter(members))]])
    return {"events": len(truth), "true_groups": len(groups_t), "predicted_groups": len(groups_p),
            "oversplit_factor": round(len(groups_p) / len(groups_t), 2),
            "alert_reduction": round(1 - len(groups_p) / len(truth), 4),
            "grouping_accuracy": round(correct / len(truth), 4),
            "homogeneity": round(metrics.homogeneity_score(truth, pred), 4),
            "completeness": round(metrics.completeness_score(truth, pred), 4),
            "v_measure": round(metrics.v_measure_score(truth, pred), 4),
            "ari": round(metrics.adjusted_rand_score(truth, pred), 4)}


def per_system(items, pred):
    out = {}
    by = defaultdict(list)
    for i, it in enumerate(items):
        by[it["system"]].append(i)
    for system, idx in sorted(by.items()):
        out[system] = score([items[i]["label"] for i in idx], [pred[i] for i in idx])
    return out


def window_simulation(items, signatures, window_s=300):
    """Re-run OpsGuard's dedup rule using the logs' real timestamps as arrival times.

    A matching unresolved incident absorbs an event only if its last arrival was within window_s.
    """
    out = {}
    by = defaultdict(list)
    for it in items:
        if it["source_ts"] is not None:
            by[it["system"]].append(it)
    for system, its in sorted(by.items()):
        its.sort(key=lambda it: it["source_ts"])
        last, incidents, sigs = {}, 0, set()
        for it in its:
            sig = signatures[it["event"]["event_id"]]
            sigs.add(sig)
            ts = it["source_ts"].timestamp()
            if sig not in last or ts - last[sig] > window_s:
                incidents += 1
            last[sig] = ts
        span_h = (its[-1]["source_ts"] - its[0]["source_ts"]).total_seconds() / 3600
        out[system] = {"events": len(its), "span_hours": round(span_h, 2), "distinct_signatures": len(sigs),
                       "incidents_with_300s_window": incidents}
    return out


def redaction_audit(items):
    ip = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
    user = re.compile(r"\b(?:user|for|by)\s+[A-Za-z][\w.-]{1,31}\b", re.I)
    host = re.compile(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)+\.(?:com|net|org|edu|gov|local|lan)\b", re.I)
    from app.incidents import redact
    counts = Counter()
    for it in items:
        msg = redact(it["event"]["error_message"])
        counts["events"] += 1
        counts["ip_after_redaction"] += bool(ip.search(msg))
        counts["username_like_after_redaction"] += bool(user.search(msg))
        counts["hostname_after_redaction"] += bool(host.search(msg))
    return dict(counts)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--loghub", required=True)
    ap.add_argument("--backend", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--skip-load", action="store_true", help="Skip the all-lines load sweep")
    ap.add_argument("--load-concurrency", default="1,8,32")
    args = ap.parse_args()
    sys.path.insert(0, args.backend)
    os.environ.setdefault("INCIDENT_WEBHOOK_TOKEN", TOKEN)
    report = {"adaptations_forced_by_schema": loghub_events.ADAPTATIONS}

    # 1. Realistic set: only ERROR/WARN/FATAL lines from the 7 systems that have log levels.
    items = loghub_events.build(args.loghub)
    report["dataset"] = {"events": len(items), "by_system": dict(Counter(it["system"] for it in items)),
                         "by_level": dict(Counter(it["level"] for it in items))}
    with tempfile.TemporaryDirectory() as tmp, Server(args.backend, tmp) as srv:
        results, wall, _ = asyncio.run(replay(srv.port, items, 4))
        report["ingest_realistic"] = latency_summary(results, wall, len(items))
        report["rejections"] = [{"system": items[i]["system"], "errors": r["errors"]}
                                for i, r in enumerate(results) if r["code"] == 422][:20]
        assign = db_assignments(srv)
    accepted = [(it, assign[it["event"]["event_id"]]) for it in items if it["event"]["event_id"] in assign]
    acc_items = [it for it, _ in accepted]
    server_pred = [inc for _, inc in accepted]
    truth = [it["label"] for it in acc_items]

    from app.grouping import Grouping
    from app.config import get_settings
    grouping = Grouping() if get_settings().grouping_mode == "template" else None
    offline = [opsguard_key(it["event"], grouping) for it in acc_items]
    signatures = {it["event"]["event_id"]: sig for it, sig in zip(acc_items, offline)}
    # sanity: offline re-implementation must reproduce server grouping exactly
    report["offline_matches_server"] = metrics.adjusted_rand_score(server_pred, offline) == 1.0 and len(set(offline)) == len(set(server_pred))
    masked = [masked_key(it["event"]) for it in acc_items]
    drain = drain_keys(acc_items)
    report["grouping"] = {"opsguard_current": score(truth, server_pred),
                          "opsguard_plus_variable_masking": score(truth, masked),
                          "drain3_template_mining": score(truth, drain)}
    report["grouping_per_system"] = {"opsguard_current": per_system(acc_items, server_pred),
                                     "opsguard_plus_variable_masking": per_system(acc_items, masked),
                                     "drain3_template_mining": per_system(acc_items, drain)}
    # largest over-split true groups under current signature
    # sanity check before the expensive load phase
    print(json.dumps(report["grouping"], indent=1), flush=True)
    split = defaultdict(set)
    for it, p in zip(acc_items, server_pred):
        split[it["label"]].add(p)
    worst = sorted(split.items(), key=lambda kv: -len(kv[1]))[:5]
    examples = []
    for label, preds in worst:
        msgs = [it["event"]["error_message"] for it in acc_items if it["label"] == label][:3]
        examples.append({"true_template": label, "incidents_created": len(preds), "sample_messages": msgs})
    report["worst_oversplits"] = examples
    report["dedup_window_simulation"] = window_simulation(acc_items, signatures)
    report["redaction_audit"] = redaction_audit(acc_items)

    if not args.skip_load:
        run_load(args, report)

    Path(args.out).write_text(json.dumps(report, indent=2, default=str))
    print(json.dumps({k: report[k] for k in ("dataset", "ingest_realistic", "offline_matches_server", "grouping")}, indent=1))


def run_load(args, report):
    # 2. Load: every line of all 16 Loghub samples (32k), fresh DB per concurrency level.
    stress = loghub_events.build_all_lines(args.loghub)
    report["load"] = {}
    for conc in [int(c) for c in args.load_concurrency.split(",")]:
        for it in stress:  # fresh ids per run
            it["event"]["event_id"] = loghub_events.uuid.uuid4().__str__()
        with tempfile.TemporaryDirectory() as tmp, Server(args.backend, tmp) as srv:
            results, wall, t0 = asyncio.run(replay(srv.port, stress, conc))
            summary = latency_summary(results, wall, len(stress))
            # throughput in successive fifths of the run, to see degradation as the DB grows
            done = sorted(r["t_done"] - t0 for r in results if r["code"] == 202)
            fifth = len(done) // 5
            summary["throughput_by_fifth_eps"] = [round(fifth / (done[(k + 1) * fifth - 1] - (done[k * fifth - 1] if k else 0)), 1) for k in range(5)]
            with connection(srv) as conn:
                summary["incidents_created"] = conn.exec_driver_sql("select count(*) from incidents").fetchone()[0]
                summary["db_mb"] = round((srv.db.stat().st_size if conn.dialect.name=="sqlite" else conn.exec_driver_sql("SELECT sum(pg_total_relation_size(oid)) FROM pg_class WHERE relnamespace=current_schema()::regnamespace AND relkind='r'").scalar_one()) / 1_000_000, 2)
            summary["true_templates"] = len({it["label"] for it in stress})
            report["load"][f"concurrency_{conc}"] = summary
            print("load", conc, summary, flush=True)

if __name__ == "__main__":
    main()
