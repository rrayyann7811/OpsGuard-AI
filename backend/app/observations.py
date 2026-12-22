"""Observation-only RCA features shared by training, evaluation and live inference."""

from collections import Counter, defaultdict
from statistics import mean, pstdev
from datetime import datetime, timezone
import json
import math
from app.root_cause import service_rows
from app.config import get_settings
from app.service_catalog import DEMO_NAMES

FIELDS = ("error_rate", "p95_ms")


def load(path):
    events = []
    for i, line in enumerate((path / "events.jsonl").read_text().splitlines()):
        row = json.loads(line)
        if "metadata" not in row:
            row = dict(row, id=i, metadata=row, message=row["error_message"])
        events.append(row)
    return events, [
        json.loads(line) for line in (path / "metrics.jsonl").read_text().splitlines()
    ]


def features(events, metrics, detector=None):
    """Observation-only text. Never take a case path or a label."""
    start = (detector or detect)(events, metrics)
    changes = defaultdict(list)
    if start is not None:
        for (service, field), values in sorted(series(metrics, start).items()):
            before = [v for t, v in values.items() if t < 0]
            after = [v for t, v in values.items() if t >= 0]
            if before and after:
                delta = mean(after) - mean(before)
                changes[service].append(
                    f"errors {100*delta:+.1f}pp"
                    if field == "error_rate"
                    else f"p95 {delta:+.0f}ms"
                )
    counts = Counter()
    first = {}
    for e in sorted(events, key=lambda x: x["metadata"]["timestamp"]):
        key = e["service_name"], e["error_type"]
        counts[key] += e["metadata"].get("count", 1)
        first.setdefault(key, " ".join(e["message"].split())[:90])
    lines = [f"{s} {' '.join(changes[s])}" for s in sorted(changes)]
    if start is None:
        lines.append("No detected change")
    lines.extend(f"{s} {kind} x{n}" for (s, kind), n in sorted(counts.items()))
    lines.extend(dict.fromkeys(first.values()))
    return "\n".join(lines) or "No logged errors"


def series(metrics, start):
    result = defaultdict(dict)
    # BARO breaks equal scores by column order. Preserve datagen's original
    # service order even when windows came from an SQL query or a network batch.
    order = {name: i for i, name in enumerate(DEMO_NAMES)}
    for r in sorted(
        metrics,
        key=lambda r: (
            order.get(r["service_name"], len(order)),
            r["service_name"],
            r["timestamp"],
        ),
    ):
        t = datetime.fromisoformat(r["timestamp"]).timestamp() - start
        if t < 0 and t + r["seconds"] > 0:
            continue
        for field in FIELDS:
            if r[field] is None:
                continue
            result[r["service_name"], field][round(t, 3)] = r[field]
    return result


def onset(data):
    hits = {}
    for (s, field), points in data.items():
        base = [v for t, v in points.items() if t < 0]
        if len(base) < 2:
            continue
        mu = mean(base)
        scale = max(pstdev(base), 0.001 if field == "error_rate" else 1)
        for t, v in points.items():
            z = (v - mu) / scale
            if t >= 0 and z >= 3:
                hits[s] = min(hits.get(s, (math.inf, 0)), (t, -z))
    return sorted(hits, key=lambda s: (*hits[s], s))


def library(method, data, with_scores=False):
    import pandas as pd
    from RCAEval.e2e import nsigma
    from RCAEval.e2e.baro import baro

    df = (
        pd.DataFrame({s + "_" + k: d for (s, k), d in data.items()})
        .sort_index()
        .dropna()
    )
    df["time"] = df.index
    if not (df.time.lt(0).any() and df.time.ge(0).any()):
        return ([], {}) if with_scores else []
    result = {"BARO": baro, "NSigma": nsigma}[method](
        df, inject_time=0, dataset="causalrca-sock-shop"
    )
    services = list(dict.fromkeys(k.split("_")[0] for k in result["ranks"]))
    if with_scores:
        scores = {}
        for key in result["ranks"]:
            scores.setdefault(key.split("_")[0], result["scores"][key])
        return services, scores
    return services


def vote(labels):
    return (
        [s for s, n in Counter(x["root_cause_service"] for x in labels).most_common(3)],
        Counter(x["category"] for x in labels).most_common(1)[0][0],
    )


def index(train, model_path=None, detector=None):
    from app.knowledge_store import KnowledgeStore
    from app.knowledge_documents import HistoricalIncident
    from app.config import Settings
    from qdrant_client import QdrantClient

    store = KnowledgeStore(
        Settings(
            _env_file=None,
            embedding_model_path=model_path,
            embedding_model=Settings.model_fields["embedding_model"].default,
            embedding_revision=Settings.model_fields["embedding_revision"].default,
            embedding_local_only=True,
            knowledge_semantic_min_score=-1,
        ),
        client=QdrantClient(":memory:"),
    )
    docs = []
    for i, (path, label) in enumerate(train):
        text = features(*load(path), detector=detector)
        docs.append(
            HistoricalIncident(
                id=f"case{i}",
                title="Incident",
                service_name="system",
                symptoms=text,
                summary=text,
                source_ref="training",
                source="synthetic",
            )
        )
    store.index(docs)

    def search(events, metrics, *, neighbors=False, exclude=None):
        hits = store.search(
            features(events, metrics, detector),
            exclude_id=None if exclude is None else f"case{exclude}",
            top_k=5,
            min_score=0,
            ranking="hybrid",
        )
        if len(hits) != 5:
            raise ValueError(f"Expected five hits, got {len(hits)}")
        ids = [int(h["incident"]["id"][4:]) for h in hits]
        return ids if neighbors else vote([train[i][1] for i in ids])

    return search, store


def request_windows(events, metrics):
    failures = Counter()
    origins = {}
    for row in metrics:
        service = row["service_name"]
        time = datetime.fromisoformat(row["timestamp"]).timestamp()
        origins[service] = min(origins.get(service, time), time)
    for event in events:
        service = event["service_name"]
        if service not in origins or not 500 <= (event.get("http_status") or 0) < 600:
            continue
        meta = event["metadata"]
        time = datetime.fromisoformat(meta["timestamp"]).timestamp()
        failures[service, math.floor((time - origins[service]) / 10)] += meta.get(
            "count", 1
        )
    for row in sorted(metrics, key=lambda r: datetime.fromisoformat(r["timestamp"])):
        if row["seconds"] != 10:
            continue
        service = row["service_name"]
        time = datetime.fromisoformat(row["timestamp"]).timestamp()
        count = failures[service, round((time - origins[service]) / 10)]
        if row.get("count_5xx") is not None:
            count = row["count_5xx"]
        yield dict(row, count_5xx=count), time


def detect(events, metrics):
    history = defaultdict(list)
    for row, time in request_windows(events, metrics):
        service = row["service_name"]
        count = row["count_5xx"]
        rate = count / row["requests"] if row["requests"] else None
        for signal, value in (("5xx", rate), ("p95", row["p95_ms"])):
            if value is None:
                continue
            past = history[service, signal]
            if len(past) >= 2 and value > mean(past) + 3 * pstdev(past):
                return time
            past.append(value)
    return None


def change_minutes(path, start):
    changes = path / "changes.jsonl"
    result = {}
    if start is not None and changes.exists():
        for line in changes.read_text().splitlines():
            change = json.loads(line)
            at = datetime.fromisoformat(change["timestamp"])
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
            age = (start - at.timestamp()) / 60
            service = change["service"]
            if 0 <= age <= get_settings().change_lookback_minutes:
                result[service] = min(result.get(service, age), age)
    return result


def observations(
    events, metrics, start, neighbors, kinds, path=None, *, candidates=(), minutes=None
):
    signals = series(metrics, start) if start is not None else {}
    ranking, scores = (
        library("BARO", signals, with_scores=True) if signals else ([], {})
    )
    votes = Counter(l["root_cause_service"] for l in neighbors)
    services = {r["service_name"] for r in metrics + events}
    services.update(candidates)
    if path and (path / "candidates.json").exists():
        services.update(json.loads((path / "candidates.json").read_text()))
    rows = service_rows(
        services,
        events,
        signals,
        ranking,
        scores,
        {s: n / len(neighbors) for s, n in votes.items()},
        kinds,
        change_minutes(path, start) if path else minutes,
    )
    return rows


def training_corpus():
    """Load only the frozen training cases used for benchmark vote features."""
    import csv
    from pathlib import Path

    data = Path(__file__).resolve().parents[2] / "datasets"
    generated = data / "generated"
    with (generated / "batch-3000/index.csv").open() as stream:
        added = {r["run_id"] for r in csv.DictReader(stream)}
    for uid in json.loads((data / "splits-v3.json").read_text())["train"]:
        batch = (
            "batch-3000"
            if uid in added
            else "rcaeval" if uid.startswith("ss-") else "batch-1000"
        )
        path = generated / batch / uid
        label = json.loads((path / "labels.json").read_text())
        if label["run_id"] != uid:
            raise ValueError("Training case mismatch")
        if label["scenario"] != "baseline":
            yield path, label
