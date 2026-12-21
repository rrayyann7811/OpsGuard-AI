"""V3 is additive. No training operation needs to open either test set."""

import csv, json, runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "datasets"
MODELS = ROOT / "models"
RCA = runpy.run_path(str(ROOT / "scripts/evaluate-rca.py"))


def indexed(batch):
    with (DATA / "generated" / batch / "index.csv").open() as f:
        return [row["run_id"] for row in csv.DictReader(f)]


def split():
    result = json.loads((DATA / "splits-v2.json").read_text())
    result["test_b"] = indexed("batch-5000")
    ids = sum([result[k] for k in ("train", "validation", "test", "test_b")], [])
    if len(ids) != len(set(ids)) or len(result["test_b"]) != 100:
        raise ValueError("Duplicate or incomplete split")
    return result


def cases(part):
    parts = json.loads((DATA / "splits-v3.json").read_text())
    v2 = json.loads((DATA / "splits-v2.json").read_text())
    if any(parts[key] != ids for key, ids in v2.items()):
        raise ValueError("Split mismatch")
    if part == "test_b" and parts != split():
        raise ValueError("Invalid test_b")
    added = set(indexed("batch-3000"))
    for uid in parts[part]:
        batch = (
            "batch-5000"
            if part == "test_b"
            else (
                "batch-3000"
                if uid in added
                else "rcaeval" if uid.startswith("ss-") else "batch-1000"
            )
        )
        path = DATA / "generated" / batch / uid
        label = json.loads((path / "labels.json").read_text())
        if label["run_id"] != uid:
            raise ValueError(uid)
        yield path, label


if __name__ == "__main__":
    (DATA / "splits-v3.json").write_text(json.dumps(split(), indent=2) + "\n")
