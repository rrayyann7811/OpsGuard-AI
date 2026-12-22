"""Train on v3 training faults. Select the service model on validation only."""

from collections import Counter
from datetime import datetime, timezone
from functools import partial
import json
import joblib
from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier
from sklearn.feature_extraction import DictVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from training.anomaly import detector
from training.anomaly.data import DATA, ROOT, MODELS, RCA, cases
from app.config import get_settings
from app.root_cause import service_rows, category_row

PATH = MODELS / "root-cause.joblib"


def faults(part):
    return [
        (path, label) for path, label in cases(part) if label["scenario"] != "baseline"
    ]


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


def observations(events, metrics, start, neighbors, kinds, path=None):
    series = RCA["series"](metrics, start) if start is not None else {}
    ranking, scores = (
        RCA["library"]("BARO", series, with_scores=True) if series else ([], {})
    )
    votes = Counter(l["root_cause_service"] for l in neighbors)
    services = {r["service_name"] for r in metrics + events}
    if path and (path / "candidates.json").exists():
        services.update(json.loads((path / "candidates.json").read_text()))
    rows = service_rows(
        services,
        events,
        series,
        ranking,
        scores,
        {s: n / len(neighbors) for s, n in votes.items()},
        kinds,
        change_minutes(path, start) if path else {},
    )
    return rows


def prepare(train, validation, detect, kinds):
    search, store = RCA["index"](train, detector=detect)
    try:
        for part in (train, validation):
            result = []
            for i, (path, label) in enumerate(part):
                events, metrics = RCA["load"](path)
                start = detect(events, metrics)
                ids = search(
                    events,
                    metrics,
                    neighbors=True,
                    exclude=i if part is train else None,
                )
                if part is train and i in ids:
                    raise ValueError("Self retrieval")
                rows = observations(
                    events, metrics, start, [train[j][1] for j in ids], kinds, path
                )
                result.append((rows, label, start is not None))
            yield result
    finally:
        store.close()


def validation_hits(model, rows):
    hits = 0
    for features, label, triggered in rows:
        probs = model.predict_proba(list(features.values()))[:, 1]
        if triggered and list(features)[probs.argmax()] == label["root_cause_service"]:
            hits += 1
    return hits


def feedback_cases(data=DATA):
    from uuid import UUID

    base = json.loads((data / "splits-v3.json").read_text())
    extra = json.loads((data / "splits-feedback.json").read_text())
    ids = extra["train"][len(base["train"]) :]
    if extra != dict(base, train=base["train"] + ids) or len(set(ids)) != len(ids):
        raise ValueError("Only append feedback to training")
    frozen = {
        uid for part in ("train", "validation", "test", "test_b") for uid in base[part]
    }
    for uid in ids:
        if str(UUID(uid)) != uid or uid in frozen or uid.replace("-", "") in frozen:
            raise ValueError("Invalid feedback split")
        path = data / "feedback" / uid
        label = json.loads((path / "labels.json").read_text())
        if label["source"] != "feedback" or label["run_id"] != uid:
            raise ValueError("Invalid feedback label")
        yield path, label


def train(with_feedback=False):
    anomaly = joblib.load(detector.PATH)
    detect = partial(detector.boundary, anomaly)
    corpus = faults("train")
    if with_feedback:
        corpus.extend(feedback_cases())
    counts = Counter(
        e["error_type"] for path, _ in corpus for e in RCA["load"](path)[0]
    )
    kinds = [k for k, _ in counts.most_common(12)]
    fitting, validation = prepare(corpus, faults("validation"), detect, kinds)
    x, y = [], []
    for rows, label, _ in fitting:
        for name, row in rows.items():
            x.append(row)
            y.append(int(label["root_cause_service"] == name))
    models = {}
    for c in (0.01, 0.1, 1, 10):
        models[f"logistic C={c}"] = make_pipeline(
            DictVectorizer(sparse=False),
            StandardScaler(),
            LogisticRegression(C=c, max_iter=2000, random_state=42),
        )
    for depth in (1, 2, 3):
        for n in (50, 120):
            models[f"boost depth={depth} trees={n}"] = make_pipeline(
                DictVectorizer(sparse=False),
                GradientBoostingClassifier(
                    n_estimators=n, max_depth=depth, learning_rate=0.05, random_state=42
                ),
            )
    scores = {
        name: validation_hits(model.fit(x, y), validation)
        for name, model in models.items()
    }
    winner = max(scores, key=scores.get)
    category = make_pipeline(
        DictVectorizer(sparse=False),
        RandomForestClassifier(n_estimators=200, random_state=42),
    )
    category.fit(
        [category_row(r) for r, _, _ in fitting], [l["category"] for _, l, _ in fitting]
    )
    metadata = dict(
        kinds=kinds,
        training_cases=len(fitting),
        rows=len(x),
        validation=len(validation),
        scores=scores,
        winner=winner,
    )
    print(json.dumps(metadata, indent=2))
    joblib.dump(
        dict(ranker=models[winner], category=category, **metadata), PATH, compress=3
    )
    (MODELS / "ranker-card.md").write_text(
        (ROOT / "training/ranker/MODEL_CARD.md").read_text()
        + "\n~~~json\n"
        + json.dumps(metadata, indent=2)
        + "\n~~~\n"
    )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--with-feedback", action="store_true")
    train(parser.parse_args().with_feedback)
