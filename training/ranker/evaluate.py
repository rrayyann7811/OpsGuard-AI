"""Frozen v3 comparison. Run via scripts/evaluate-rca.py --detector both."""

import sys
from functools import partial
from contextlib import ExitStack
import joblib
from training.anomaly import detector
from training.anomaly.data import RCA, ROOT, MODELS, cases
from training.ranker.train import PATH, faults, observations
from app.root_cause import predict, service_rows

sys.path.insert(0, str(ROOT / "training/embeddings"))
from training.embeddings.evaluate import fusion


def top(bundle, rows):
    result = predict(bundle, rows)
    return [s["service_name"] for s in result["services"]], result["category"]


def evaluate(bundle, train, majorities, detect, delay, base, fine, part):
    results = []
    delays = []
    false = []
    for path, label in cases(part):
        events, metrics = RCA["load"](path)
        start = detect(events, metrics)
        if label["scenario"] == "baseline":
            false.append(start is not None)
            continue
        delays.append(
            None
            if start is None
            else start + delay - detector.timestamp(label["fault_start"])
        )
        neighbors = []
        if start is not None:
            neighbors = [train[i][1] for i in base(events, metrics, neighbors=True)]
        predictions = RCA["predictions"](
            events,
            metrics,
            start,
            majorities[label["source"]],
            ("BARO", "NSigma"),
            lambda *_: RCA["vote"](neighbors),
        )
        if start is None:
            for method in ("fine", "fusion", "ranker", "event-only"):
                predictions[method] = ([], None)
        else:
            rows = observations(
                events, metrics, start, neighbors, bundle["kinds"], path
            )
            predictions["ranker"] = top(bundle, rows)
            predictions["event-only"] = top(
                bundle, service_rows(rows, events, {}, [], {}, {}, bundle["kinds"])
            )
            predictions["fine"] = fine(events, metrics)
            baro = RCA["library"]("BARO", RCA["series"](metrics, start))
            predictions["fusion"] = (
                fusion(predictions["fine"][0], baro, 0.75)[:3],
                None,
            )
        results.append((label, predictions))
    print(f"\n#### {part}\n")
    print(
        detector.summary(delays), "baseline alerts", sum(false), len(false), flush=True
    )
    table(results)
    sock = [row for row in results if row[0]["source"] == "rcaeval"]
    if sock:
        print("\nSock Shop subset\n")
        table(sock, True)


def table(results, top3=False):
    print(
        "|Method|Top 1|"
        + ("Top 3|" if top3 else "")
        + "Category|Only method|Only BARO|Exact p|"
    )
    print("|---" * (7 if top3 else 6) + "|")
    for method in results[0][1]:
        cells = [method]
        for k in ([1, 3] if top3 else [1]):
            hits = sum(l["root_cause_service"] in p[method][0][:k] for l, p in results)
            cells.append(RCA["interval"](hits, len(results)))
        category = sum(l["category"] == p[method][1] for l, p in results)
        cells.append(
            RCA["interval"](category, len(results))
            if method in ("majority", "similar", "fine", "ranker", "event-only")
            else "—"
        )
        test = RCA["mcnemar"](
            (l["root_cause_service"], p[method][0], p["BARO"][0]) for l, p in results
        )
        cells.extend(
            ["—"] * 3
            if method == "BARO"
            else [str(test["method_only"]), str(test["baro_only"]), f"{test['p']:.5g}"]
        )
        print("|" + "|".join(cells) + "|", flush=True)


def compare(mode):
    bundle = joblib.load(PATH)
    train = faults("train")
    majorities, _ = RCA["training_stats"](train)
    for name in (("simple", "isolation") if mode == "both" else [mode]):
        print(f"\n### Detector {name}\n", flush=True)
        simple = name == "simple"
        detect = (
            RCA["detect"]
            if simple
            else partial(detector.boundary, joblib.load(detector.PATH))
        )
        with ExitStack() as stack:
            base, store = RCA["index"](train, detector=detect)
            stack.callback(store.close)
            fine, store = RCA["index"](
                train, MODELS / "opsguard-minilm-v1", detector=detect
            )
            stack.callback(store.close)
            for part in ("test", "test_b"):
                evaluate(
                    bundle,
                    train,
                    majorities,
                    detect,
                    10 if simple else 20,
                    base,
                    fine,
                    part,
                )
