"""Measure dense retrieval, OpsGuard hybrid voting and detected RCA fusion."""

import json
import subprocess
import sys
from tempfile import TemporaryDirectory
from pathlib import Path
from collections import Counter
from build_pairs import ROOT, MODEL, RCA, cases, key
from train import dense, retrieval


def fusion(similar, baro, weight):
    scores = Counter()
    for ranking, factor in ((similar, weight), (baro, 1 - weight)):
        for rank, service in enumerate(ranking, 1):
            scores[service] += factor / (60 + rank)
    return sorted(scores, key=lambda s: (-scores[s], s))


def score(rows, weight=None):
    correct = 0
    for target, similar, baro in rows:
        ranked = similar if weight is None else fusion(similar, baro, weight)
        correct += target in ranked[:1]
    return RCA["interval"](correct, len(rows))


def choose(rows):
    grid = (0.5, 0.25, 0.75, 0.1, 0.9)

    def hits(w):
        return sum(
            target in fusion(similar, baro, w)[:1] for target, similar, baro in rows
        )

    return max(grid, key=hits), {w: hits(w) for w in grid}


def measure(train, queries, search, store):
    neighbors = []
    rows = []
    for path, label in queries:
        events, metrics = RCA["load"](path)
        ids = search(events, metrics, neighbors=True)
        neighbors.append(ids)
        start = RCA["detect"](events, metrics)
        similar, baro = [], []
        if start is not None:
            similar = RCA["vote"]([train[i][1] for i in ids])[0]
            baro = RCA["library"]("BARO", RCA["series"](metrics, start))
        rows.append((label["root_cause_service"], similar, baro))
    hybrid = retrieval(
        [key(l) for _, l in train], [key(l) for _, l in queries], neighbors
    )
    hybrid["mrr5"] = hybrid.pop("mrr")
    return (
        dict(
            n=len(rows),
            dense=dense(store.embedder.load(), train, queries),
            hybrid=hybrid,
            similar=score(rows),
            baro=score([(t, b, []) for t, _, b in rows]),
        ),
        rows,
    )


def regression():
    benchmark = ROOT / "benchmarks/feasibility"
    scores = {}
    with TemporaryDirectory() as temp:
        out = Path(temp) / "postmortems.json"
        for mode in ("minilm", "hybrid"):
            scores[mode] = {}
            for name in ("base", "fine"):
                cmd = [
                    sys.executable,
                    benchmark / "postmortem_eval.py",
                    "--readme",
                    benchmark / "data/post-mortems.md",
                    "--backend",
                    ROOT / "backend",
                    "--embedder",
                    mode,
                    "--out",
                    out,
                ]
                if name == "fine":
                    cmd.extend(["--model-path", MODEL])
                subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
                result = json.loads(out.read_text())["retrieval"]
                scores[mode][name] = {
                    k: result[k]
                    for k in ("test", "micro_precision_at_3", "macro_precision_at_3")
                }
    return scores


def passes(scores):
    return all(
        row["fine"]["micro_precision_at_3"] >= row["base"]["micro_precision_at_3"]
        for row in scores.values()
    )


def main(postmortems=False):
    train = cases("train")
    report = {"corpus": len(train)}
    for name, path in (("fine", MODEL), ("base", None)):
        search, store = RCA["index"](train, path)
        try:
            result = report[name] = {}
            for part in ("validation", "test"):
                result[part], rows = measure(train, cases(part), search, store)
                if path:
                    if part == "validation":
                        weight, grid = choose(rows)
                        report.update(weight=weight, validation_hits=grid)
                    result[part]["fusion"] = score(rows, weight)
                if part == "test":
                    paired = result[part]["mcnemar_vs_baro"] = {
                        "similar": RCA["mcnemar"](rows)
                    }
                    if path:
                        paired["fusion"] = RCA["mcnemar"](
                            (target, fusion(similar, baro, weight), baro)
                            for target, similar, baro in rows
                        )
                print(name, part, result[part], flush=True)
        finally:
            store.close()
    if postmortems:
        report["postmortems"] = regression()
        report["regression_passed"] = passes(report["postmortems"])
    training = json.loads((MODEL / "training.json").read_text())
    (MODEL / "results.json").write_text(json.dumps(report, indent=2))
    card = (
        """# OpsGuard MiniLM v1

Experimental 384-dimensional sentence encoder for incident retrieval. The
training sources are indexed datagen batches 1000 and 3000 and RCAEval
RE2-SS. Splits are by case. Training excludes baselines and four weak
batch-3000 faults. The search corpus includes all solved training faults.

Only the last transformer block was updated with AdamW and
MultipleNegativesRankingLoss. Each anchor draws a positive with matching
source, scenario and root service and two same-source negatives differing
in service or scenario. Batch size up to eight, one sample per anchor per
epoch, fixed seed and validation MRR selection. Text contains observed
errors and detection-relative metric changes. Labels define relevance only.

Validation and test retrieval use full dense cosine ranks and the five
hybrid results. Recall is the fraction of all relevant documents recovered.
Root service votes and fusion use detected boundaries. Untriggered cases
miss. Small held-out samples limit generalization. Check the repository
benchmark report for the postmortem regression gate before deployment.

"""
        + "~~~json\n"
        + json.dumps(dict(training=training, results=report), indent=2)
        + "\n~~~\n"
    )
    (MODEL / "README.md").write_text(card)
    print(json.dumps(report, indent=2))
    if postmortems and not report["regression_passed"]:
        raise SystemExit("Held-out postmortem precision@3 regressed")


if __name__ == "__main__":
    main("--postmortems" in sys.argv)
