"""Read a dedicated OpsGuard database and compare frozen and history-augmented RCA."""

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
from statistics import median
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from training.anomaly.data import RCA
from training.ranker.train import PATH, faults, prepare
from training.ranker.unseen import score
from app.metrics import read
from app.models import Alert, Incident, IncidentEvent, Outage, RequestMetric
import joblib
from sklearn.base import clone
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session


def utc(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("Expected timezone-aware labels")
    return stamp.astimezone(timezone.utc).replace(tzinfo=None)


def extract(db, label, path):
    quiet, start, end = (utc(label[k]) for k in ("quiet_start", "start", "end"))
    if not quiet <= start < end:
        raise ValueError("Invalid observation interval")

    def starts(model):
        return list(
            db.scalars(
                select(model.started)
                .where(model.started >= start, model.started < end)
                .order_by(model.started)
            )
        )

    alerts, outages = starts(Alert), starts(Outage)
    overlapping = list(
        db.scalars(
            select(Outage.id).where(
                Outage.started < end,
                (Outage.resolved.is_(None) | (Outage.resolved > start)),
            )
        )
    )
    events = []
    query = (
        select(IncidentEvent, Incident.service_name)
        .join(Incident)
        .where(IncidentEvent.timestamp >= quiet, IncidentEvent.timestamp < end)
        .order_by(IncidentEvent.timestamp, IncidentEvent.id)
    )
    for e, service in db.execute(query):
        stamp = e.timestamp.replace(tzinfo=timezone.utc).isoformat()
        events.append(
            dict(
                service_name=service,
                timestamp=stamp,
                error_type=e.error_type,
                http_status=e.http_status,
                message=e.message,
                metadata=dict(e.evidence, timestamp=stamp),
            )
        )
    services = select(RequestMetric.service_name).distinct()
    metrics = list(read(db, services, quiet, end - timedelta(seconds=10)))
    if not any(utc(m["timestamp"]) >= start for m in metrics):
        raise ValueError(f"No complete active metric windows for run {label['index']}")
    event_times = [utc(e["timestamp"]) for e in events if utc(e["timestamp"]) >= start]
    path.mkdir()
    for name, rows in (("metrics", metrics), ("events", events)):
        (path / (name + ".jsonl")).write_text(
            "".join(json.dumps(row) + "\n" for row in rows)
        )
    return dict(
        path=path,
        target=label["service"],
        flag=label.get("flag") or label["service"],
        alerts=len(alerts),
        overlapping=overlapping,
        event_delay=(event_times[0] - start).total_seconds() if event_times else None,
        outages=len(outages),
        delay=(alerts[0] - start).total_seconds() if alerts else None,
    )


def split(runs, seed):
    rng = random.Random(seed)
    faults_only = [r for r in runs if r["target"]]
    baselines = [r for r in runs if not r["target"]]
    rng.shuffle(faults_only)
    rng.shuffle(baselines)
    n = len(faults_only) // 2
    b = len(runs) // 2 - n
    return faults_only[:n] + baselines[:b], faults_only[n:] + baselines[b:]


def retrain(bundle, corpus):
    # Match the frozen estimator's hyperparameters. Exclude self in training retrieval.
    fitting = prepare(corpus, [], RCA["detect"], bundle["kinds"])
    try:
        rows = next(fitting)
    finally:
        fitting.close()
    x, y = [], []
    for candidates, label, _ in rows:
        for service, features in candidates.items():
            x.append(features)
            y.append(int(service == label["root_cause_service"]))
    return dict(bundle, ranker=clone(bundle["ranker"]).fit(x, y))


def span_baro(path):
    # BARO scores each column independently. A sparse service should not drop
    # observations from unrelated services during the library's dropna step.
    events, metrics = RCA["load"](path)
    start = RCA["detect"](events, metrics)
    if start is None:
        return []
    signals = RCA["series"](metrics, start)
    scores = {}
    for service in dict.fromkeys(s for s, _ in signals):
        subset = {key: values for key, values in signals.items() if key[0] == service}
        _, values = RCA["library"]("BARO", subset, with_scores=True)
        if service in values:
            scores[service] = values[service]
    return sorted(scores, key=scores.get, reverse=True)


def predict_cases(bundle, corpus, runs, key):
    search, store = RCA["index"](corpus, detector=RCA["detect"])
    try:
        for r in runs:
            if r["target"]:
                result = score(r["path"], bundle, corpus, search)
                r[key] = result["ranker"] if result else []
                if key == "frozen":
                    r["BARO"] = span_baro(r["path"])
    finally:
        store.close()


def summary(runs):
    for fault in (True, False):
        group = [r for r in runs if bool(r["target"]) == fault]
        if not group:
            continue
        delays = [r["delay"] for r in group if r["delay"] is not None]
        print(
            "Faults" if fault else "Baselines",
            len(group),
            "with new alerts",
            RCA["interval"](len(delays), len(group)),
            "alerts",
            sum(r["alerts"] for r in group),
            "outages",
            sum(r["outages"] for r in group),
        )
        event_delays = [r["event_delay"] for r in group if r["event_delay"] is not None]
        print(
            "Distinct overlapping outages",
            len({o for r in group for o in r["overlapping"]}),
        )
        print(
            "Runs with incident events", RCA["interval"](len(event_delays), len(group))
        )
        if fault:
            print(
                "Median first incident event (s)",
                round(median(event_delays), 2) if event_delays else "n/a",
            )
            print(
                "Median first alert (s)", round(median(delays), 2) if delays else "n/a"
            )


def table(runs, methods):
    group = [r for r in runs if r["target"]]
    for method in methods:
        hits = sum(r["target"] in r[method][:1] for r in group)
        print(
            method,
            RCA["interval"](hits, len(group)),
            "abstained",
            sum(not r[method] for r in group),
        )
        for reference in ("BARO", "frozen") if method == "history" else ("BARO",):
            if method != reference:
                paired = RCA["mcnemar"](
                    (r["target"], r[method], r[reference]) for r in group
                )
                print(
                    "vs",
                    reference,
                    "wins",
                    paired["method_only"],
                    "losses",
                    paired["baro_only"],
                    "p",
                    paired["p"],
                )


def per_flag(runs):
    def hits(group, method):
        count = sum(r["target"] in r[method][:1] for r in group)
        return f"{count}/{len(group)}" if group else "n/a"

    print(
        "Flag | detected | median alert (s) | BARO | frozen | held BARO | held frozen | held history"
    )
    for flag in sorted({r["flag"] for r in runs if r["target"]}):
        group = [r for r in runs if r["flag"] == flag and r["target"]]
        held = [r for r in group if "history" in r]
        delays = [r["delay"] for r in group if r["delay"] is not None]
        print(
            flag,
            f"{len(delays)}/{len(group)}",
            f"{median(delays):.2f}" if delays else "n/a",
            hits(group, "BARO"),
            hits(group, "frozen"),
            hits(held, "BARO"),
            hits(held, "frozen"),
            hits(held, "history"),
            sep=" | ",
        )


def evaluate(runs, seed):
    summary(runs)
    if not any(r["target"] for r in runs):
        return
    bundle = joblib.load(PATH)
    corpus = faults("train")
    predict_cases(bundle, corpus, runs, "frozen")
    print("All faults")
    table(runs, ["BARO", "frozen"])
    history, held = split(runs, seed)
    extra = [
        (r["path"], dict(root_cause_service=r["target"], category="unknown"))
        for r in history
        if r["target"]
    ]
    if not extra:
        print("Insufficient faults for history comparison")
        return
    corpus = corpus + extra
    fitted = retrain(bundle, corpus)
    predict_cases(fitted, corpus, held, "history")
    print("Held-out half, seed", seed, "added faults", len(extra))
    table(held, ["BARO", "frozen", "history"])
    per_flag(runs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--labels", type=Path, default=Path("datasets/otel-demo/labels.jsonl")
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--database-url")
    args = parser.parse_args()
    from app.config import get_settings

    labels = [
        json.loads(line)
        for line in args.labels.read_text().splitlines()
        if line.strip()
    ]
    labels.sort(key=lambda row: utc(row["quiet_start"]))
    if not labels or any(
        utc(a["end"]) > utc(b["quiet_start"]) for a, b in zip(labels, labels[1:])
    ):
        parser.error("Expected nonempty, non-overlapping runs")
    engine = create_engine(args.database_url or get_settings().database_url)
    with TemporaryDirectory() as tmp:
        with Session(engine) as db:
            runs = [
                extract(db, label, Path(tmp) / str(i)) for i, label in enumerate(labels)
            ]
        evaluate(runs, args.seed)


if __name__ == "__main__":
    main()
