"""Score deploy correlation once per indexed run."""

import argparse
import csv
from datetime import datetime, timezone
from pathlib import Path

from leakage_check import rows


def utc(value):
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def first_suspect(label, incidents):
    affected = [
        i
        for i in incidents
        if i["service_name"] == label["root_cause_service"]
        and utc(label["fault_start"]) <= utc(i["first_seen"]) < utc(label["fault_end"])
    ]
    first = min(affected, key=lambda i: utc(i["first_seen"]), default=None)
    return first["suspect_changes"][:1] if first else []


def score(folder, balanced=False):
    harmless_first_likely = harmless_rollback = 0
    real_likely_top = harmless_likely = 0
    seen = set()
    true = []
    harmless = []
    with (folder / "index.csv").open() as stream:
        for label in csv.DictReader(stream):
            run = folder / label["run_id"]
            if label["run_id"] in seen:
                raise ValueError("Duplicate run")
            seen.add(label["run_id"])
            incidents = list(rows(run / "incidents.jsonl"))
            changes = list(rows(run / "changes.jsonl"))
            if balanced:
                if len(changes) != 1 or not label["fault_start"]:
                    raise ValueError("Balanced runs need one deployment and a fault")
                if any(
                    c.get("label") not in ("likely", "possible")
                    for i in incidents
                    for c in i["suspect_changes"]
                ):
                    raise ValueError("Unscored suspect")
            if label["scenario"] == "bad_config_deploy":
                (change,) = changes
                start = utc(label["fault_start"])
                if (
                    utc(change["timestamp"]) != start
                    or change["service"] != label["root_cause_service"]
                ):
                    raise ValueError("Deploy does not match injected change")
                top = first_suspect(label, incidents)
                true.append(
                    bool(top and top[0]["delivery_id"] == change["delivery_id"])
                )
                if true[-1] and top[0].get("label") == "likely":
                    real_likely_top += 1
            elif changes:
                (change,) = changes
                if balanced and utc(change["timestamp"]) >= utc(label["fault_start"]):
                    raise ValueError("Control deployment did not precede fault")
                matches = [
                    c
                    for i in incidents
                    for c in i["suspect_changes"]
                    if c["delivery_id"] == change["delivery_id"]
                ]
                harmless.append(bool(matches))
                if balanced:
                    top = first_suspect(label, incidents)
                    harmless_first_likely += bool(
                        top and top[0] in matches and top[0]["label"] == "likely"
                    )
                    likely = [c for c in matches if c["label"] == "likely"]
                    harmless_likely += bool(likely)
                    harmless_rollback += any(c.get("service_rank") == 1 for c in likely)
    result = {
        "real_top": sum(true),
        "real": len(true),
        "harmless_flagged": sum(harmless),
        "harmless": len(harmless),
    }

    if balanced:
        if (len(true), len(harmless)) != (10, 10):
            raise ValueError("Expected ten real and ten harmless deploys")
        result.update(
            real_likely_top=real_likely_top,
            harmless_likely=harmless_likely,
            harmless_first_likely=harmless_first_likely,
            harmless_rollback=harmless_rollback,
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--balanced", action="store_true")
    print(score(**vars(parser.parse_args())))
