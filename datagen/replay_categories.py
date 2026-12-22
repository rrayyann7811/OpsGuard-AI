"""Recompute the category guard on a frozen, ranked balanced export."""

import argparse
import csv
import json
from datetime import timedelta
from pathlib import Path
from app.root_cause import load_bundle, predict, service_rows
from app.correlation import suspect_label
from change_check import utc, rows
from scenarios import SERVICES


def replay(folder):
    bundle = load_bundle()
    with (folder / "index.csv").open() as stream:
        for label in csv.DictReader(stream):
            path = folder / label["run_id"]
            cases = list(rows(path / "incidents.jsonl"))
            events = sorted(
                rows(path / "events.jsonl"),
                key=lambda e: (e["timestamp"], e["id"]),
                reverse=True,
            )
            for incident in cases:
                if not incident["suspect_changes"]:
                    continue
                end = utc(incident["last_seen"])
                batch = [
                    e
                    for e in events
                    if end - timedelta(seconds=120) < utc(e["timestamp"]) <= end
                ][:2000]
                features = service_rows(
                    SERVICES, batch, {}, [], {}, {}, bundle["kinds"]
                )
                pred = predict(bundle, features)
                ranks = [r["service_name"] for r in pred["services"]]
                for change in incident["suspect_changes"]:
                    if ranks.index(change["service"]) + 1 != change["service_rank"]:
                        raise ValueError(
                            "Ranker does not reproduce saved service order"
                        )
                    change["label"] = suspect_label(change["score"], pred)
            yield label, cases


if __name__ == "__main__":
    from tempfile import TemporaryDirectory
    from shutil import copyfile
    from change_check import score

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    print("Original", score(args.folder, balanced=True))
    with TemporaryDirectory() as tmp:
        out = Path(tmp)
        copyfile(args.folder / "index.csv", out / "index.csv")
        for label, cases in replay(args.folder):
            run = out / label["run_id"]
            run.mkdir()
            copyfile(args.folder / run.name / "changes.jsonl", run / "changes.jsonl")
            (run / "incidents.jsonl").write_text(
                "".join(json.dumps(i) + "\n" for i in cases)
            )
        print("Guarded", score(out, balanced=True))
