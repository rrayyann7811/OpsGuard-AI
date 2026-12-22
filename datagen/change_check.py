"""Score deploy correlation once per indexed run."""

import argparse
import csv
from datetime import datetime, timezone
from pathlib import Path

from leakage_check import rows


def utc(value):
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def score(folder):
    true = []
    harmless = []
    with (folder / "index.csv").open() as stream:
        for label in csv.DictReader(stream):
            run = folder / label["run_id"]
            incidents = list(rows(run / "incidents.jsonl"))
            changes = list(rows(run / "changes.jsonl"))
            if label["scenario"] == "bad_config_deploy":
                (change,) = changes
                start = utc(label["fault_start"])
                if (
                    utc(change["timestamp"]) != start
                    or change["service"] != label["root_cause_service"]
                ):
                    raise ValueError("Deploy does not match injected change")
                affected = [
                    i
                    for i in incidents
                    if i["service_name"] == change["service"]
                    and start <= utc(i["first_seen"]) < utc(label["fault_end"])
                ]
                first = min(affected, key=lambda i: utc(i["first_seen"]), default=None)
                top = first["suspect_changes"][:1] if first else []
                true.append(
                    bool(top and top[0]["delivery_id"] == change["delivery_id"])
                )
            elif changes:
                (change,) = changes
                harmless.append(
                    any(
                        c["delivery_id"] == change["delivery_id"]
                        for i in incidents
                        for c in i["suspect_changes"]
                    )
                )
    return {
        "real_top": sum(true),
        "real": len(true),
        "harmless_flagged": sum(harmless),
        "harmless": len(harmless),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    print(score(parser.parse_args().folder))
