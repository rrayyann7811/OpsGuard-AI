"""Score all Loghub systems in file order, keeping the original seven separate."""
import argparse
import json
import statistics
import sys
from pathlib import Path

import loghub_events
from ingest_eval import opsguard_key, score

HERE = Path(__file__).resolve().parent


def evaluate(root):
    from app.grouping import Grouping

    systems = sorted(p.name for p in root.iterdir() if (p / f"{p.name}_2k.log_structured.csv").exists())
    tuned = set(loghub_events.SYSTEMS)
    if len(systems) != 16 or not tuned.issubset(systems):
        raise ValueError("Expected 16 Loghub systems including all seven tuned systems")
    results = {}
    for name in systems:
        rows = list(loghub_events.rows(root, name))
        if len(rows) != 2000:
            raise ValueError(f"Expected 2000 records for {name}, found {len(rows)}")
        labels = [row["EventId"] for row in rows]
        events = [{"service_name": name.lower(), "error_type": "log", "error_message": row["Content"]}
                  for row in rows]
        results[name] = {"split": "tuned" if name in tuned else "unseen"}
        for mode, grouping in (("legacy", None), ("template", Grouping())):
            keys = [opsguard_key(event, grouping) for event in events]
            metrics = score(labels, keys)
            results[name][mode] = {key: metrics[key] for key in
                                   ("events", "true_groups", "predicted_groups", "grouping_accuracy")}
    means = {
        split: {mode: round(statistics.mean(row[mode]["grouping_accuracy"]
                                            for row in results.values() if row["split"] == split), 6)
                for mode in ("legacy", "template")}
        for split in ("tuned", "unseen")
    }
    return {"systems": results, "mean_accuracy": means}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--loghub", type=Path, default=HERE / "data/loghub")
    parser.add_argument("--backend", type=Path, default=HERE.parents[1] / "backend")
    parser.add_argument("--out", type=Path, default=HERE / "results/local/heldout_results.json")
    args = parser.parse_args()
    sys.path.insert(0, str(args.backend.resolve()))
    report = evaluate(args.loghub)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    output = json.dumps(report, indent=2)
    args.out.write_text(output + "\n")
    print(output)


if __name__ == "__main__":
    main()
