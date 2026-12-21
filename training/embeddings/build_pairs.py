"""Construct the additive split and train-only contrastive examples."""

import csv, json, random, runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "datasets"
MODEL = ROOT / "models/opsguard-minilm-v1"
RCA = runpy.run_path(str(ROOT / "scripts/evaluate-rca.py"))
SEED = 42
SKIP = {3031, 3046, 3062, 3070}


def batch_ids():
    with (DATA / "generated/batch-3000/index.csv").open() as f:
        return [row["run_id"] for row in csv.DictReader(f)]


def extended():
    split = json.loads((DATA / "splits.json").read_text())
    split["train"].extend(batch_ids())
    ids = split["train"] + split["validation"] + split["test"]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate case across splits")
    return split


def cases(part, for_pairs=False):
    if for_pairs and part != "train":
        raise ValueError("Pairs require training cases")
    split = json.loads((DATA / "splits-v2.json").read_text())
    if split != extended():
        raise ValueError("Index or original split changed")
    added = set(batch_ids())
    result = []
    for uid in split[part]:
        batch = (
            "batch-3000"
            if uid in added
            else "rcaeval" if uid.startswith("ss-") else "batch-1000"
        )
        path = DATA / "generated" / batch / uid
        label = json.loads((path / "labels.json").read_text())
        if label["run_id"] != uid:
            raise ValueError(uid)
        if label["scenario"] == "baseline" or (
            for_pairs and uid in added and label["seed"] in SKIP
        ):
            continue
        result.append((path, label))
    return result


def key(label):
    return tuple(label[k] for k in ("source", "scenario", "root_cause_service"))


def pairs(labels):
    rng = random.Random(SEED)
    keys = list(map(key, labels))
    for i, (source, scenario, service) in enumerate(keys):
        positives, other_service, other_scenario = [], [], []
        for j, (src, sc, svc) in enumerate(keys):
            if i == j or source != src:
                continue
            if sc == scenario and svc == service:
                positives.append(j)
            elif sc == scenario:
                other_service.append(j)
            elif svc == service:
                other_scenario.append(j)
        for pos in positives:
            yield (
                i,
                pos,
                *(rng.choice(pool) for pool in (other_service, other_scenario) if pool),
            )


def examples():
    train = cases("train", for_pairs=True)
    texts = [RCA["features"](*RCA["load"](path)) for path, _ in train]
    labels = [label for _, label in train]
    return texts, labels, list(pairs(labels))


if __name__ == "__main__":
    (DATA / "splits-v2.json").write_text(json.dumps(extended(), indent=2) + "\n")
    texts, labels, rows = examples()
    print(
        len(texts),
        "eligible cases",
        len(rows),
        "directed examples",
        len({r[0] for r in rows}),
        "anchors",
    )
    print("Example widths", sorted(set(map(len, rows))))
