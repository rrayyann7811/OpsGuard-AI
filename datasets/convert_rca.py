"""Stream RCAEval cases directly from the verified RE2 archive."""

import csv, io, json, re, sys, uuid, hashlib, random, zipfile, math
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean
import jsonschema

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "backend"))
from app.incidents import EventV2

BATCH = HERE / "generated/batch-1000"
OUT = HERE / "generated/rcaeval"
ERROR = re.compile(
    r'(?i)\b(?:error|fatal|exception|panic)\b(?![":= ]+(?:null|false|none|<nil>))|status(?:code)?[" :=]+5\d\d\b'
)


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def records(z, name):
    with z.open(name) as stream:
        yield from csv.DictReader(io.TextIOWrapper(stream, encoding="utf8", newline=""))


def event(row, case, i):
    msg = row["message"].strip()
    level = row["level"].strip().lower()
    if not level and re.search(r"\b(INFO|DEBUG|WARN|TRACE)\b", msg):
        return
    if level not in ("error", "fatal", "critical", "severe") and (
        level or not ERROR.search(msg)
    ):
        return
    uid = uuid.UUID(
        bytes=hashlib.sha256(f"{case}/{i}".encode()).digest()[:16], version=4
    )
    kind = (
        "DependencyError"
        if re.search("upstream|connection refused", msg, re.I)
        else "LogError"
    )
    status = re.search(r'(?i)\bstatus(?:code)?[" :=]+(5\d\d)\b', msg)
    return EventV2(
        http_status=int(status[1]) if status else None,
        event_id=uid,
        schema_version="2",
        service_name=row["container_name"],
        timestamp=stamp(int(row["timestamp"]) / 1e9),
        severity="error",
        error_type=kind,
        error_message=(msg or level)[:4096],
        source="k8s",
    ).model_dump(mode="json", exclude_none=True)


def convert(z, prefix, *, output=None):
    archive, fault, n = prefix.split("/")
    system = archive.removeprefix("RE2-")
    if system not in {"SS", "OB", "TT"}:
        raise ValueError(archive)
    root, scenario = fault.rsplit("_", 1)
    case = f"{system.lower()}-{fault}-{n}"
    dest = (output or OUT) / case
    dest.mkdir(exist_ok=True, parents=True)
    # Use the observation clock even when injection is off the bucket grid.
    # Some RE2 exports contain trailing samples with no observation clock.
    def timed_rows():
        for row in records(z, prefix + "/metrics.csv"):
            if row["time"]:
                yield row

    start = int(float(next(timed_rows())["time"]))
    totals, errors = Counter(), Counter()
    with (dest / "events.jsonl").open("w") as out:
        for i, row in enumerate(records(z, prefix + "/logs.csv")):
            key = (
                row["container_name"],
                (int(row["timestamp"]) // 10**9 - start) // 10,
            )
            totals[key] += 1
            ev = event(row, case, i)
            if ev:
                errors[key] += 1
                print(json.dumps(ev), file=out)
    buckets = defaultdict(list)
    for row in timed_rows():
        t = int(float(row["time"]))
        buckets[(t - start) // 10].append(row)
    services = [k.split("_")[0] for k in row if k.endswith("_istio-request-total")]
    with (dest / "metrics.jsonl").open("w") as out:
        for b, rows in sorted(buckets.items()):
            if len(rows) != 10:
                continue
            for s in services:

                def value(metric):
                    vals = [float(r.get(s + "_istio-" + metric) or "nan") for r in rows]
                    return (
                        mean(v for v in vals if math.isfinite(v))
                        if any(map(math.isfinite, vals))
                        else 0
                    )

                rate = value("request-total")
                print(
                    json.dumps(
                        dict(
                            service_name=s,
                            timestamp=stamp(start + 10 * b),
                            seconds=10,
                            requests=round(rate * 10),
                            request_rate=rate,
                            error_rate=errors[s, b] / max(1, totals[s, b]),
                            p50_ms=value("latency-50") * 1000,
                            p95_ms=value("latency-95") * 1000,
                        )
                    ),
                    file=out,
                )
    label = dict(
        run_id=case,
        source="rcaeval",
        scenario=scenario,
        root_cause_service=root,
        root_cause_component=scenario,
        category="capacity" if scenario in ("cpu", "mem", "disk") else "network",
        fault_start=stamp(int(z.read(prefix + "/inject_time.txt"))),
        fault_end=stamp(max(int(float(r["time"])) for r in buckets[max(buckets)]) + 1),
        seed=int(n),
        notes=f"RE2-{system} replicate as seed; end of observation as fault_end",
    )
    jsonschema.Draft7Validator(
        json.loads((HERE / "labels.schema.json").read_text()),
        format_checker=jsonschema.FormatChecker(),
    ).validate(label)
    (dest / "labels.json").write_text(json.dumps(label, indent=2))
    return label


def split(labels, seed=1000):
    rng = random.Random(seed)
    groups = defaultdict(list)
    for x in labels:
        groups[x["source"], x["scenario"]].append(x["run_id"])
    result = dict(seed=seed, train=[], validation=[], test=[])
    for key, ids in sorted(groups.items()):
        ids.sort()
        rng.shuffle(ids)
        n = round(len(ids) / 5)
        result["test"] += ids[:n]
        result["validation"] += ids[n : 2 * n]
        result["train"] += ids[2 * n :]
    return result


if __name__ == "__main__":
    with (BATCH / "index.csv").open() as stream:
        labels = list(csv.DictReader(stream))
    with zipfile.ZipFile(HERE / "raw/RE2-SS.zip") as z:
        for path in sorted(z.namelist()):
            if path.endswith("/inject_time.txt"):
                labels.append(convert(z, path.rsplit("/", 1)[0]))
                print(path, flush=True)
    (HERE / "splits.json").write_text(json.dumps(split(labels), indent=2) + "\n")
