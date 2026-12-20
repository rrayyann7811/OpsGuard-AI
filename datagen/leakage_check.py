"""Check evidence for label leakage and score simple whole-run RCA rules."""

import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path

from scenarios import SCENARIOS

DATASETS = Path(__file__).resolve().parents[1] / "datasets"
OUTPUT = DATASETS / "generated"


def rows(path):
    with path.open() as stream:
        for line in stream:
            yield json.loads(line)


WORDS = {
    "clock",
    "cpu",
    "credential",
    "credentials",
    "configuration",
    "authentication",
    "memory",
    "leak",
    "partition",
    "saturation",
    "skew",
    "expired",
    "db",
}
WORDS.update(
    json.loads((DATASETS / "labels.schema.json").read_text())["properties"]["category"][
        "enum"
    ]
)
SCENARIO_NAMES = {name.replace("_", "") for name in SCENARIOS}
FIELDS = {"error_type", "message", "error_message"}


def check_record(record):
    for field, value in record.items():
        if isinstance(value, dict):
            check_record(value)
        elif field in FIELDS and value:
            split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
            split = re.sub(r"([A-Z])([A-Z][a-z])", r"\1 \2", split)
            tokens = re.findall("[a-z0-9]+", split.lower())
            flat = "".join(tokens)
            if (
                WORDS.intersection(tokens)
                or any(name in flat for name in SCENARIO_NAMES)
                or any(
                    term in flat
                    for term in (
                        "database",
                        "credential",
                        "config",
                        "memory",
                        "clock",
                        "cpu",
                        "authentication",
                        "dependency",
                        "capacity",
                        "network",
                        "hardware",
                        "conflict",
                    )
                )
            ):
                raise ValueError(f"Label leakage in {field}: {value!r}")


def check_directory(path):
    for filename in ("events.jsonl", "incidents.jsonl"):
        for number, record in enumerate(rows(path / filename), 1):
            try:
                check_record(record)
            except ValueError as exc:
                raise ValueError(f"{path / filename}:{number}: {exc}") from exc


def predict(events):
    ordered = sorted(events, key=lambda event: (event["timestamp"], event["id"]))
    totals = Counter()
    filtered = Counter()
    for event in ordered:
        service = event["service_name"]
        count = event["metadata"].get("count", 1)
        totals[service] += count
        if not event["error_type"].startswith("Dependency"):
            filtered[service] += count
    return {
        "most": max(totals, key=totals.get, default=None),
        "first": ordered[0]["service_name"] if ordered else None,
        "non_dependency": max(filtered, key=filtered.get, default=None),
    }


def report(directory):
    correct = Counter()
    roots = Counter()
    with (directory / "index.csv").open() as stream:
        labels = list(csv.DictReader(stream))
    for label in sorted(labels, key=lambda row: int(row["seed"])):
        path = directory / label["run_id"]
        check_directory(path)
        events = list(rows(path / "events.jsonl"))
        root = label["root_cause_service"]
        guesses = predict(events)
        occurrences = sum(row["metadata"].get("count", 1) for row in events)
        print(
            label["seed"],
            label["scenario"],
            root or "-",
            len(events),
            "events",
            occurrences,
            "errors",
            guesses,
        )
        if label["scenario"] != "baseline":
            roots[root] += 1
            for rule, guess in guesses.items():
                correct[rule] += int(guess == root)
    print("Root services", dict(roots))
    for rule, score in correct.items():
        print(rule, f"{score}/{roots.total()} ({score / roots.total():.1%})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?", default=OUTPUT)
    directory = parser.parse_args().directory
    if (directory / "labels.json").exists():
        check_directory(directory)
    else:
        report(directory)
