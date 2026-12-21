"""Offline, case-level RCA benchmark. No hosted calls by default."""

import sys, json, hashlib, math, asyncio
from datetime import datetime
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, pstdev, median

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("backend", "datagen")]
from leakage_check import predict

DATA = ROOT / "datasets"
CACHE = DATA / "generated/rca-cache"
from app.root_cause import DEPTH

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


def detect(events, metrics):
    """Return the first anomalous full window's start without consulting labels."""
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
    history = defaultdict(list)
    for row in sorted(metrics, key=lambda r: datetime.fromisoformat(r["timestamp"])):
        if row["seconds"] != 10:
            continue
        service = row["service_name"]
        time = datetime.fromisoformat(row["timestamp"]).timestamp()
        count = failures[service, round((time - origins[service]) / 10)]
        rate = count / row["requests"] if row["requests"] else None
        for signal, value in (("5xx", rate), ("p95", row["p95_ms"])):
            if value is None:
                continue
            past = history[service, signal]
            if len(past) >= 2 and value > mean(past) + 3 * pstdev(past):
                return time
            past.append(value)
    return None


def training_stats(train):
    labels = defaultdict(list)
    candidates = defaultdict(set)
    for path, label in train:
        source = label["source"]
        labels[source].append(label)
        for stream in load(path):
            candidates[source].update(row["service_name"] for row in stream)
    return {source: vote(rows) for source, rows in labels.items()}, candidates


def mcnemar(rows):
    """Exact two-sided McNemar for paired top-1 predictions vs BARO."""
    wins = losses = 0
    for target, ranking, baro in rows:
        hit = target in ranking[:1]
        reference = target in baro[:1]
        wins += hit and not reference
        losses += reference and not hit
    n = wins + losses
    # Under the null each discordant case favors either method with p=1/2.
    tail = sum(math.comb(n, i) for i in range(min(wins, losses) + 1))
    return dict(method_only=wins, baro_only=losses, p=min(1.0, 2 * tail / 2**n))


def report(mode, results, candidates):
    groups = defaultdict(list)
    print(f"\n#### {mode}\n")
    for label, preds in results:
        for group in [
            "All",
            label["source"],
            label["source"] + " / " + label["scenario"],
        ]:
            groups[group].append((label, preds))
    for group, rows in groups.items():
        top3 = group.startswith("rcaeval")
        print(f"\n##### {group}\n")
        paired = group == "All" and "BARO" in rows[0][1]
        extra = "Method only|BARO only|Exact p|" if paired else ""
        print("|Method|Top 1|" + ("Top 3|" if top3 else "") + "Category|" + extra)
        print(
            "|---|---|"
            + ("---|" if top3 else "")
            + "---|"
            + ("---|" * 3 if paired else "")
        )
        if group in candidates:
            n = len(candidates[group])
            print(
                f"|Random (N={n})|{1/n:.1%}|" + (f"{3/n:.1%}|" if top3 else "") + "—|"
            )
        for method in rows[0][1]:
            cells = [method]
            for k in ([1, 3] if top3 else [1]):
                hits = sum(
                    label["root_cause_service"] in preds[method][0][:k]
                    for label, preds in rows
                )
                cells.append(interval(hits, len(rows)))
            cat_hits = sum(
                label["category"] == preds[method][1] for label, preds in rows
            )
            cells.append(
                interval(cat_hits, len(rows))
                if method in ("majority", "similar")
                else "—"
            )
            if paired:
                if method == "BARO":
                    cells.extend(["—"] * 3)
                else:
                    test = mcnemar(
                        (
                            label["root_cause_service"],
                            preds[method][0],
                            preds["BARO"][0],
                        )
                        for label, preds in rows
                    )
                    cells.extend(
                        [
                            str(test["method_only"]),
                            str(test["baro_only"]),
                            f"{test['p']:.4f}",
                        ]
                    )
            print("|" + "|".join(cells) + "|")


def predictions(events, metrics, start, majority, methods, search):
    if start is None:
        return {
            name: ([], None)
            for name in [
                *predict([]),
                "majority",
                "topology",
                "onset",
                *methods,
                "similar",
            ]
        }
    data = series(metrics, start)
    latency = onset({key: v for key, v in data.items() if key[1] == "p95_ms"})
    suspects = set(latency) | {x["service_name"] for x in events}
    topo = sorted(suspects, key=lambda s: (-DEPTH.get(s, 0), s))
    preds = {k: ([v] if v else [], None) for k, v in predict(events).items()}
    preds.update(
        majority=(majority[0][:1], majority[1]),
        topology=(topo[:3], None),
        onset=(onset(data)[:3], None),
    )
    for name in methods:
        preds[name] = (library(name, data)[:3], None)
    preds["similar"] = search(events, metrics)
    return preds


def delays(rows):
    print("|Source|Detected|Early|Never|Median seconds|Range seconds|")
    print("|---|---|---|---|---|---|")
    for source, values in rows.items():
        observed = [d for d in values if d is not None]
        stats = (
            f"{median(observed):.2f}|{min(observed):.2f} to {max(observed):.2f}"
            if observed
            else "—|—"
        )
        print(
            f"|{source}|{len(observed)}/{len(values)}|{sum(d<0 for d in observed)}|{len(values)-len(observed)}|{stats}|"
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
    majorities, candidates = training_stats(train)
    print(majorities, candidates, file=sys.stderr)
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
    results = {"Detected": [], "Oracle": []}
    timing = defaultdict(list)
    for path, label in test:
        events, metrics = load(path)
        detected = detect(events, metrics)
        oracle = datetime.fromisoformat(label["fault_start"]).timestamp()
        for group in ("All", label["source"]):
            timing[group].append(None if detected is None else detected - oracle)
        for mode, start in (("Detected", detected), ("Oracle", oracle)):
            folder = cache / mode
            folder.mkdir(exist_ok=True)
            file = folder / (path.name + ".json")
            if file.exists():
                preds = json.loads(file.read_text())
            else:
                if search is None:
                    search, store = index(train)
                preds = predictions(
                    events, metrics, start, majorities[label["source"]], methods, search
                )
                tmp = file.with_suffix(".tmp")
                tmp.write_text(json.dumps(preds))
                tmp.replace(file)
            for name, method in (plugins or {}).items():
                preds[name] = (
                    optional_prediction(method, path, folder, name)
                    if start is not None
                    else ([], None)
                )
            results[mode].append((label, preds))
    if search is not None:
        store.close()
    for name in plugins or {}:
        if any(p[name] is None for rows in results.values() for _, p in rows):
            for rows in results.values():
                for _, p in rows:
                    p.pop(name, None)
    for name in ("Ollama", "Codex"):
        if name not in results["Detected"][0][1]:
            print(f"{name} pending (not run).\n")
    print("**First flagged window start relative to injection**\n")
    delays(timing)
    print("\n**Alert availability at window close relative to injection**\n")
    delays(
        {
            group: [None if d is None else d + 10 for d in values]
            for group, values in timing.items()
        }
    )
    for mode, rows in results.items():
        report(mode, rows, candidates)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--detector",
        choices=("simple", "isolation", "both"),
        help="Run the v3 held-out comparison",
    )
    mode.add_argument("--embeddings", action="store_true")
    parser.add_argument("--postmortems", action="store_true")
    args = parser.parse_args()
    if args.detector:
        sys.path.insert(0, str(ROOT))
        from training.ranker.evaluate import compare

        compare(args.detector)
    elif args.embeddings:
        sys.path.insert(0, str(ROOT / "training/embeddings"))
        from evaluate import main

        main(args.postmortems)
    else:
        run()
