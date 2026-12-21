"""Export verified v3 faults and cross-fitted hints for Colab."""

import csv, json, re, zipfile
from pathlib import Path
from functools import lru_cache
import joblib, jsonschema
from sklearn.base import clone
from sklearn.model_selection import KFold
from training.anomaly.data import DATA, RCA, cases
from training.ranker.train import PATH, prepare

HERE = Path(__file__).parent
OUT = HERE / "data"
SCHEMA = json.loads((DATA / "labels.schema.json").read_text())


@lru_cache(None)
def index(folder):
    with (folder / "index.csv").open() as f:
        return {r["run_id"]: r for r in csv.DictReader(f)}


def verified(part):
    result = []
    for path, l in cases(part):
        jsonschema.validate(l, SCHEMA)
        if l["scenario"] == "baseline":
            continue
        if l["source"] == "datagen":
            ref = index(path.parent)[path.name]
            ok = all(
                ref[k] == str(l[k])
                for k in [
                    "scenario",
                    "category",
                    "root_cause_service",
                    "seed",
                    "source",
                ]
            )
        elif l["source"] == "rcaeval":
            expected = "ss-{}_{}-{}".format(
                l["root_cause_service"], l["scenario"], l["seed"]
            )
            category = (
                "capacity" if l["scenario"] in ("cpu", "mem", "disk") else "network"
            )
            ok = path.name == expected and l["category"] == category
        else:
            ok = False
        if not ok:
            raise ValueError("Unverified label " + path.name)
        result.append((path, l))
    return result


def hints(train, held, bundle, fit):
    fitting, queries = prepare(train, held, RCA["detect"], bundle["kinds"])
    model = bundle["ranker"]
    if fit:
        pairs = [
            (r, int(s == l["root_cause_service"]))
            for rows, l, _ in fitting
            for s, r in rows.items()
        ]
        model = clone(model).fit(*zip(*pairs))
    for rows, l, detected in queries:
        ps = model.predict_proba(list(rows.values()))[:, 1]
        top = sorted(zip(rows, ps), key=lambda pair: -pair[1])[:3]
        baro = next((s for s, r in rows.items() if r["baro_rank"] == 1), None)
        yield l["run_id"], dict(
            top=[[s, round(float(p), 5)] for s, p in top],
            baro=baro if detected else None,
            ranker=top[0][0] if detected else None,
        )


def observation(events, metrics):
    # Retain the shared summary and plain messages. Drop raw timestamped
    # logs and structured response bodies with connection or request IDs.
    lines = RCA["features"](events, metrics).splitlines()
    return [
        s
        for s in lines
        if re.fullmatch(
            r"[\w-]+ (?:errors [+-][\d.]+pp )?p95 [+-]\d+ms|[\w-]+ [\w-]+ x\d+", s
        )
        or not re.search(r'^\d|[{}"]|\d{4,}|\b(?:seed|run_id|request_id)\b', s, re.I)
    ]


def example(path, l, part, hint):
    events, metrics = RCA["load"](path)
    services = sorted({r["service_name"] for r in events + metrics})
    lines = observation(events, metrics)
    root = l["root_cause_service"]
    if root not in services or len(set(lines)) < 2:
        raise ValueError(path)
    # Labels guide evidence selection only on the answer side.
    evidence = sorted(
        dict.fromkeys(lines), key=lambda line: not line.startswith(root + " ")
    )[:3]
    text = "Candidates: " + ", ".join(services) + "\nObservations:\n" + "\n".join(lines)
    if l["run_id"] in text or re.search(
        r"\b" + re.escape(l["scenario"]) + r"\b", text, re.I
    ):
        raise ValueError("Unsafe input " + str(path))
    row = dict(
        split=part,
        input=text,
        output=dict(
            root_cause_service=root,
            category=l["category"],
            evidence=evidence,
            confidence=1.0,
        ),
    )
    if part in ("test", "test_b"):
        row.update(baro=hint["baro"], ranker=hint["ranker"])
    return row, dict(
        row,
        input=text
        + "\nRanker estimates: "
        + json.dumps(hint["top"], separators=(",", ":")),
    )


def package():
    with zipfile.ZipFile(HERE / "colab_bundle.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for p in [
            *(
                OUT / (part + suffix + ".jsonl")
                for part in ("train", "validation", "test")
                for suffix in ("", "_hints")
            ),
            HERE / "scoring.py",
            HERE / "colab_finetune.ipynb",
            HERE / "README.md",
        ]:
            z.write(p, p.name)


def main():
    parts = {p: verified(p) for p in ("train", "validation", "test", "test_b")}
    train = parts["train"]
    bundle = joblib.load(PATH)
    predictions = {}
    for i, (a, b) in enumerate(KFold(3, shuffle=True, random_state=42).split(train)):
        print("Fold", i + 1, flush=True)
        predictions.update(
            hints([train[j] for j in a], [train[j] for j in b], bundle, True)
        )
    held = parts["validation"] + parts["test"] + parts["test_b"]
    predictions.update(hints(train, held, bundle, False))
    OUT.mkdir(exist_ok=True)
    for split in ("train", "validation", "test"):
        examples = [
            example(p, l, k, predictions[p.name])
            for k in ([split, "test_b"] if split == "test" else [split])
            for p, l in parts[k]
        ]
        for suffix, rows in zip(("", "_hints"), zip(*examples)):
            (OUT / (split + suffix + ".jsonl")).write_text(
                "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows)
            )
        print(split, len(examples))
    from .scoring import parse, read, score, MODELS, MODES, fingerprint

    for part, n in (("train", 178), ("validation", 36), ("test", 116)):
        for suffix in ("", "_hints"):
            rows = read(OUT, part + suffix)
            if len(rows) != n or not all(
                parse(json.dumps(r["output"]), r["input"]) for r in rows
            ):
                raise ValueError("Invalid training or evaluation targets")
    # Confirm both published paired references before writing the archive.
    score(
        OUT,
        dict(
            model=MODELS[0],
            digest=fingerprint(OUT),
            outputs={m: [""] * 116 for m in MODES},
        ),
    )
    package()


if __name__ == "__main__":
    main()
