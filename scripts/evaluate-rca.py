"""Offline, case-level RCA benchmark. No hosted calls by default."""

import sys, json, hashlib, math, asyncio
from datetime import datetime
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, pstdev

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("backend", "datagen")]
from leakage_check import predict

DATA = ROOT / "datasets"
CACHE = DATA / "generated/rca-cache"
# Longest path from entry after collapsing the order/payment cycle.
# Sock Shop shipping publishes through RabbitMQ to queue-master.
DEPTH = {
    "rabbitmq": 3,
    "queue-master": 4,
    "order-service": 0,
    "payment-service": 0,
    "user-service": 1,
    "front-end": 0,
    "orders": 1,
    "user": 2,
    "carts": 2,
    "catalogue": 1,
    "shipping": 2,
    "payment": 2,
    "orders-db": 2,
    "user-db": 3,
    "carts-db": 3,
    "catalogue-db": 2,
}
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


def features(events):
    examples = {}
    counts = Counter()
    for x in events:
        key = x["service_name"], x["error_type"]
        examples.setdefault(key, x["message"][:100])
        counts[key] += x["metadata"].get("count", 1)
    return (
        "\n".join(
            f"{s} {kind} x{count} {examples[s,kind]}"
            for (s, kind), count in counts.most_common()
        )
        or "No logged errors"
    )


def series(metrics, start):
    result = defaultdict(dict)
    for r in metrics:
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


def library(method, data):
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
        return []
    result = {"BARO": baro, "NSigma": nsigma}[method](
        df, inject_time=0, dataset="causalrca-sock-shop"
    )
    return list(dict.fromkeys(k.split("_")[0] for k in result["ranks"]))


def vote(labels):
    return (
        [s for s, n in Counter(x["root_cause_service"] for x in labels).most_common(3)],
        Counter(x["category"] for x in labels).most_common(1)[0][0],
    )


def index(train):
    from app.knowledge_store import KnowledgeStore
    from app.knowledge_documents import HistoricalIncident
    from app.config import Settings
    from qdrant_client import QdrantClient

    store = KnowledgeStore(
        Settings(_env_file=None, knowledge_semantic_min_score=-1),
        client=QdrantClient(":memory:"),
    )
    docs = []
    for i, (path, label) in enumerate(train):
        text = features(load(path)[0])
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

    def search(events):
        hits = store.search(features(events), top_k=5, min_score=0, ranking="hybrid")
        if len(hits) != 5:
            raise ValueError(f"Expected five hits, got {len(hits)}")
        return vote([train[int(h["incident"]["id"][4:])][1] for h in hits])

    return search


def llm(adapter, bundle, parse, **kwargs):
    """Supply an OpsGuard evidence bundle and a Finding -> (services, category) parser."""
    try:
        result = asyncio.run(adapter.run(bundle, **kwargs))
        return parse(result["analysis"]["suspected_root_cause"]["statement"])
    except Exception:
        return None


def adapters(settings, client=None):
    from app.ollama_adapter import OllamaAdapter
    from app.managed_codex_adapter import ManagedCodexAdapter

    return {
        "Ollama": OllamaAdapter(settings),
        "Codex": ManagedCodexAdapter(settings, client),
    }


def interval(k, n):
    z = 1.95996398454
    center = (k + z * z / 2) / (n + z * z)
    half = z * math.sqrt(k * (1 - k / n) + z * z / 4) / (n + z * z)
    return f"{k}/{n} {100*k/n:.1f}% [{100*max(0,center-half):.1f}, {100*min(1,center+half):.1f}]"


def report(results):
    groups = defaultdict(list)
    for label, preds in results:
        for group in [
            "All",
            label["source"],
            label["source"] + " / " + label["scenario"],
        ]:
            groups[group].append((label, preds))
    for group, rows in groups.items():
        print(f"\n#### {group}\n\n|Method|Top 1|Top 3|Category|\n|---|---|---|---|")
        for method in rows[0][1]:
            scores = [0, 0, 0]
            for label, preds in rows:
                services, cat = preds[method]
                for j, k in enumerate((1, 3)):
                    scores[j] += label["root_cause_service"] in services[:k]
                scores[2] += cat == label["category"]
            print(
                "|"
                + method
                + "|"
                + "|".join(interval(k, len(rows)) for k in scores)
                + "|"
            )


def optional_prediction(method, path, cache, name):
    """Only cache successful predictions for explicitly versioned plugins."""
    try:
        version = getattr(method, "cache_version", None)
        key = hashlib.sha256(
            json.dumps([name, version, path.name]).encode()
        ).hexdigest()
        file = cache / (key + ".plugin")
        if version and file.exists():
            return json.loads(file.read_text())
        services, category = method(*load(path))
        if not (
            isinstance(services, (list, tuple))
            and all(isinstance(s, str) for s in services)
            and isinstance(category, str)
        ):
            return None
        prediction = [list(dict.fromkeys(services))[:3], category]
        if version:
            tmp = file.with_suffix(".tmp")
            tmp.write_text(json.dumps(prediction))
            tmp.replace(file)
        return prediction
    except Exception as exc:
        print(f"{name} not run ({type(exc).__name__})", file=sys.stderr)
        return None


def run(plugins=None):
    split = json.loads((DATA / "splits.json").read_text())
    ids = split["train"] + split["validation"] + split["test"]
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate case")
    digest = hashlib.sha256(
        Path(__file__).read_bytes() + (DATA / "splits.json").read_bytes()
    )

    def cases(part):
        for uid in split[part]:
            path = (
                DATA
                / "generated"
                / ("rcaeval" if uid.startswith("ss-") else "batch-1000")
                / uid
            )
            label = json.loads((path / "labels.json").read_text())
            if label["scenario"] == "baseline":
                continue
            for name in ("events.jsonl", "metrics.jsonl", "labels.json"):
                digest.update((path / name).read_bytes())
            yield path, label

    for module in (
        "datagen/leakage_check.py",
        "backend/app/knowledge_store.py",
        "backend/app/knowledge_documents.py",
        "backend/app/knowledge_embeddings.py",
        "backend/app/config.py",
        "backend/app/redaction.py",
    ):
        digest.update((ROOT / module).read_bytes())
    train = list(cases("train"))
    test = list(cases("test"))
    cache = CACHE / digest.hexdigest()
    cache.mkdir(parents=True, exist_ok=True)
    majority, category = vote([l for _, l in train])
    print("Training majority", majority[0], category, file=sys.stderr)
    try:
        from RCAEval.e2e import nsigma
        from RCAEval.e2e.baro import baro

        methods = ("BARO", "NSigma")
    except ImportError as exc:
        methods = ()
        print(f"BARO and NSigma skipped ({exc}).")
    cache = cache / ("library" if methods else "core")
    cache.mkdir(exist_ok=True)
    search = None
    results = []
    for path, label in test:
        file = cache / (path.name + ".json")
        if file.exists():
            preds = json.loads(file.read_text())
        else:
            events, metrics = load(path)
            data = series(
                metrics, datetime.fromisoformat(label["fault_start"]).timestamp()
            )
            early = onset(data)
            latency = onset({key: v for key, v in data.items() if key[1] == "p95_ms"})
            suspects = set(latency) | {x["service_name"] for x in events}
            topo = sorted(suspects, key=lambda s: (-DEPTH.get(s, 0), s))
            preds = {
                k: ([v] if v else [], category) for k, v in predict(events).items()
            }
            preds.update(
                majority=(majority[:1], category),
                topology=(topo[:3], category),
                onset=(early[:3], category),
            )
            for name in methods:
                preds[name] = (library(name, data)[:3], category)
            if search is None:
                search = index(train)
            preds["similar"] = search(events)
            tmp = file.with_suffix(".tmp")
            tmp.write_text(json.dumps(preds))
            tmp.replace(file)
        for name, method in (plugins or {}).items():
            preds[name] = optional_prediction(method, path, cache, name)
        results.append((label, preds))
    for name in plugins or {}:
        if any(not p[name] for _, p in results):
            for _, p in results:
                p.pop(name, None)
    for name in ("Ollama", "Codex"):
        if name not in results[0][1]:
            print(f"{name} pending (not run).\n")
    report(results)


if __name__ == "__main__":
    run()
