"""Create an opt-in training manifest without modifying the frozen benchmark."""

import json
from pathlib import Path
from uuid import UUID

DATA = Path(__file__).resolve().parents[1] / "datasets"


def add_feedback(data=DATA):
    parts = json.loads((data / "splits-v3.json").read_text())
    occupied = {
        uid for part in ("train", "validation", "test", "test_b") for uid in parts[part]
    }
    added = []
    for path in sorted((data / "feedback").glob("*/labels.json")):
        folder = path.parent
        if folder.name.startswith("."):
            continue
        uid = folder.name
        if folder.is_symlink() or path.is_symlink() or str(UUID(uid)) != uid:
            raise ValueError("Feedback must use local incident UUID directories")
        if uid in occupied or uid.replace("-", "") in occupied:
            raise ValueError("Feedback overlaps a frozen split")
        label = json.loads(path.read_text())
        if (
            label["source"] != "feedback"
            or label["run_id"] != uid
            or not label["root_cause_service"]
            or label["root_cause_service"]
            not in json.loads((folder / "candidates.json").read_text())
            or not (folder / "events.jsonl").stat().st_size
            or not (folder / "metrics.jsonl").is_file()
        ):
            raise ValueError("Incomplete or invalid feedback case")
        added.append(uid)
    parts["train"].extend(added)
    target = data / "splits-feedback.json"
    target.write_text(json.dumps(parts, indent=2) + "\n")
    return len(added)


if __name__ == "__main__":
    print(
        f"Added {add_feedback()} feedback cases to training in datasets/splits-feedback.json"
    )
