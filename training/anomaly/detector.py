"""Fit exclusively on complete, normal training windows."""

from collections import Counter, defaultdict
from datetime import datetime
from statistics import median
import math
import joblib
from sklearn.ensemble import IsolationForest
from training.anomaly.data import RCA, MODELS, cases

PATH = MODELS / "anomaly.joblib"


def timestamp(value):
    return datetime.fromisoformat(value).timestamp()


def windows(events, metrics):
    origin = {}
    for row in metrics:
        s = row["service_name"]
        origin[s] = min(origin.get(s, math.inf), timestamp(row["timestamp"]))
    errors = defaultdict(Counter)
    for event in events:
        s = event["service_name"]
        if s not in origin:
            continue
        meta = event["metadata"]
        b = math.floor((timestamp(meta["timestamp"]) - origin[s]) / 10)
        n = meta.get("count", 1)
        bucket = errors[s, b]
        bucket[event["error_type"]] += n
        bucket[(event.get("http_status") or 0) // 100] += n
    for row in sorted(metrics, key=lambda x: x["timestamp"]):
        if row["seconds"] != 10:
            continue
        t = timestamp(row["timestamp"])
        s = row["service_name"]
        counts = errors[s, round((t - origin[s]) / 10)]
        total = max(row["requests"], 1)
        yield s, t, [
            counts[5] / total,
            counts[4] / total,
            row["p95_ms"] or 0,
            row["request_rate"],
        ], counts


def vector(row, kinds):
    return row[2] + [row[3][k] for k in kinds]


def normal(rows, cutoff):
    return [r for r in rows if cutoff is None or r[1] + 10 <= cutoff]


def fit():
    train = defaultdict(list)
    counts = Counter()
    for path, label in cases("train"):
        cutoff = timestamp(label["fault_start"]) if label["fault_start"] else None
        for row in normal(windows(*RCA["load"](path)), cutoff):
            train[row[0]].append(row)
            counts.update({k: v for k, v in row[3].items() if isinstance(k, str)})
    kinds = [k for k, _ in counts.most_common(8)]
    forests = {}
    for s, rows in train.items():
        forests[s] = IsolationForest(n_estimators=120, random_state=42).fit(
            [vector(r, kinds) for r in rows]
        )
    return dict(
        forests=forests, kinds=kinds, normal={s: len(v) for s, v in train.items()}
    )


def scores(model, events, metrics):
    grouped = defaultdict(list)
    for row in windows(events, metrics):
        grouped[row[0]].append(row)
    result = []
    for service, rows in grouped.items():
        if service not in model["forests"]:
            continue
        forest = model["forests"][service]
        values = -forest.score_samples([vector(r, model["kinds"]) for r in rows])
        result.extend((service, row[1], float(v)) for row, v in zip(rows, values))
    return result


def detect(scored, threshold):
    """Return first window start. The alert is available 20 seconds later."""
    last = {}
    starts = []
    for service, t, value in scored:
        if value >= threshold:
            if last.get(service) == t - 10:
                starts.append(t - 10)
            last[service] = t
    return min(starts, default=None)


def summary(delays):
    observed = [d for d in delays if d is not None]
    return dict(
        n=len(delays),
        detected=len(observed),
        early=sum(d < 0 for d in observed),
        median=median(observed) if observed else None,
        low=min(observed, default=None),
        high=max(observed, default=None),
    )


def tune(model):
    by_source = defaultdict(list)
    for path, label in cases("validation"):
        by_source[label["source"]].append(
            (
                scores(model, *RCA["load"](path)),
                timestamp(label["fault_start"]) if label["fault_start"] else None,
            )
        )
    thresholds = {}
    for source, rows in by_source.items():
        options = []
        for i in range(300, 801, 2):
            threshold = i / 1000
            delays = []
            false = 0
            for scored, truth in rows:
                start = detect(scored, threshold)
                if truth is None:
                    false += start is not None
                else:
                    delays.append(None if start is None else start + 20 - truth)
            stats = summary(delays)
            missed = stats["n"] - stats["detected"]
            cost = (
                max(0, missed - 1),
                stats["early"] + false + missed,
                missed,
                abs(stats["median"] or 0),
                -threshold,
            )
            options.append((cost, threshold, stats, false))
        _, threshold, stats, false = min(options)
        thresholds[source] = threshold
        print(source, threshold, stats, "false", false)
    model["thresholds"] = thresholds


def boundary(model, events, metrics):
    source = (
        "datagen"
        if any(r["service_name"].endswith("-service") for r in metrics)
        else "rcaeval"
    )
    return detect(scores(model, events, metrics), model["thresholds"][source])


if __name__ == "__main__":
    model = fit()
    print(model["normal"], model["kinds"])
    tune(model)
    MODELS.mkdir(exist_ok=True)
    joblib.dump(model, PATH, compress=3)
