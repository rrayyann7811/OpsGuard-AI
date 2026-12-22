"""Frozen RE2 evaluation. No split generation or model fitting."""

import hashlib
import runpy
import zipfile

import joblib

from training.anomaly.data import DATA, RCA
from training.ranker.train import PATH, faults, observations
from app.root_cause import predict

CHECKSUMS = {
    "OB": "b9e23f8842c404b396ffd2becff15de4",
    "TT": "a7fbcd1ada406067dcc50771ae398408",
}


def unseen(system):
    archive = DATA / "raw" / f"RE2-{system}.zip"
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "md5").hexdigest() != CHECKSUMS[system]:
            raise ValueError(f"Zenodo checksum mismatch for {archive}")
    convert = runpy.run_path(str(DATA / "convert_rca.py"))["convert"]
    output = DATA / "generated" / "rcaeval-unseen"
    with zipfile.ZipFile(archive) as z:
        for name in sorted(z.namelist()):
            if name.endswith("/inject_time.txt"):
                prefix = name.rsplit("/", 1)[0]
                # OB includes a second export of checkoutservice_cpu/1.
                if not prefix.split("/")[-1].isdigit():
                    continue
                label = convert(z, prefix, output=output)
                yield output / label["run_id"], label


def score(path, bundle, train, search):
    events, metrics = RCA["load"](path)
    start = RCA["detect"](events, metrics)
    if start is None:
        return None
    neighbors = [train[i][1] for i in search(events, metrics, neighbors=True)]
    rows = observations(events, metrics, start, neighbors, bundle["kinds"], path)
    return {
        "ranker": [s["service_name"] for s in predict(bundle, rows)["services"]],
        "BARO": RCA["library"]("BARO", RCA["series"](metrics, start))[:3],
        "similar": RCA["vote"](neighbors)[0],
    }


def report(results):
    print("Detected", sum(p is not None for _, p in results), "of", len(results))
    for method in ("ranker", "BARO", "similar"):
        cells = [method]
        for k in (1, 3):
            pairs = [
                (target, p[method] if p else [], p["BARO"] if p else [])
                for target, p in results
            ]
            hits = sum(target in ranking[:k] for target, ranking, _ in pairs)
            cells.append(RCA["interval"](hits, len(results)))
            test = RCA["mcnemar"](pairs, k)
            cells.append(
                "—"
                if method == "BARO"
                else "{method_only}/{baro_only}, p={p:.6g}".format(**test)
            )
        print("| " + " | ".join(cells) + " |", flush=True)


def main(systems):
    bundle = joblib.load(PATH)
    train = faults("train")
    search, store = RCA["index"](train, detector=RCA["detect"])
    try:
        for system in systems:
            cases = (
                ((p, l) for p, l in faults("test") if l["source"] == "rcaeval")
                if system == "SS"
                else unseen(system)
            )
            results = []
            for path, label in cases:
                prediction = score(path, bundle, train, search)
                results.append((label["root_cause_service"], prediction))
            print(system)
            report(results)
    finally:
        store.close()


if __name__ == "__main__":
    import sys

    main(sys.argv[1:] or ["SS", "OB", "TT"])
