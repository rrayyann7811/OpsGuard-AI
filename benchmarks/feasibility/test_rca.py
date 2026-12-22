"""Run in the benchmark environment with jsonschema installed."""

import runpy
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
from heldout_eval import zip_rows

convert = runpy.run_path(str(ROOT / "datasets/convert_rca.py"))
rca = runpy.run_path(str(ROOT / "scripts/evaluate-rca.py"))


def test_stream_limit(tmp_path):
    path = tmp_path / "Test.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("X/X_full.log_structured.csv", "EventId,Content\nA,one\nB,two\n")
    assert list(zip_rows(path, 1)) == [{"EventId": "A", "Content": "one"}]
    assert list(tmp_path.iterdir()) == [path]


def test_split_is_disjoint_and_stable():
    labels = [dict(run_id=str(i), source="a", scenario=str(i % 2)) for i in range(20)]
    split = convert["split"](labels)
    assert split == convert["split"](reversed(labels))
    assert [len(split[k]) for k in ("train", "validation", "test")] == [12, 4, 4]
    assert len(set(split["train"] + split["validation"] + split["test"])) == 20


def test_event_level_and_stable_id():
    row = dict(
        level="",
        message="upstream connect error",
        container_name="orders",
        timestamp="1705824258014339936",
    )
    event = convert["event"]
    e = event(row, "a", 1)
    assert e == event(row, "a", 1) and e["schema_version"] == "2"
    assert event(dict(row, level="info"), "a", 2) is None
    assert event(dict(row, message="INFO Exception"), "a", 3) is None
    assert event(dict(row, message="healthy"), "a", 4) is None


def test_onset_and_majority():
    data = {
        ("a", "error_rate"): {-20: 0, -10: 0, 0: 0, 10: 1},
        ("b", "p95_ms"): {-20: 2, -10: 2, 0: 8},
    }
    assert rca["onset"](data) == ["b", "a"]
    labels = [dict(root_cause_service=s, category="code") for s in "ababc"]
    assert rca["vote"](labels) == (["a", "b", "c"], "code")
    assert rca["interval"](0, 1) == "0/1 0.0% [0.0, 79.3]"


def test_adapter_unavailable_and_parsing():
    class Adapter:
        async def run(self, bundle):
            return {"analysis": {"suspected_root_cause": {"statement": bundle}}}

    assert rca["llm"](None, None, str) is None
    assert rca["llm"](Adapter(), "orders", str) == "orders"


def test_optional_cache_and_invalid_plugin(tmp_path):
    for name in ("events", "metrics"):
        (tmp_path / (name + ".jsonl")).write_text("")
    calls = []

    def plugin(events, metrics):
        calls.append(True)
        return ["a", "a", "b"], "capacity"

    plugin.cache_version = "v1"
    for _ in range(2):
        assert rca["optional_prediction"](plugin, tmp_path, tmp_path, "model") == [
            ["a", "b"],
            "capacity",
        ]
    assert len(calls) == 1
    assert (
        rca["optional_prediction"](
            lambda *args: ("bad", "bad"), tmp_path, tmp_path, "bad"
        )
        is None
    )


def test_conversion(tmp_path, monkeypatch):
    prefix = "RE2-SS/user_cpu/1"
    convert_case = convert["convert"]
    monkeypatch.setitem(convert_case.__globals__, "OUT", tmp_path)
    with zipfile.ZipFile(tmp_path / "fixture.zip", "w") as archive:
        archive.writestr(prefix + "/inject_time.txt", "1705824258")
        archive.writestr(
            prefix + "/logs.csv",
            "timestamp,container_name,message,level\n1705824258014339936,user,failed,error\n",
        )
        archive.writestr(
            prefix + "/metrics.csv",
            "time,user_istio-request-total,user_istio-latency-50,user_istio-latency-95\n"
            + "".join(f"{t},1,0.001,0.005\n" for t in range(1705824258, 1705824268)),
        )
        for system in ("OB", "TT"):
            for name in list(archive.namelist()):
                if name.startswith(prefix):
                    data = archive.read(name)
                    if system == "OB" and name.endswith("metrics.csv"):
                        data = (
                            data.replace(b"user_istio-latency-95", b"unused")
                            + b",3,4,5\n"
                        )
                    archive.writestr(name.replace("RE2-SS", f"RE2-{system}"), data)
    with zipfile.ZipFile(tmp_path / "fixture.zip") as archive:
        for system in ("OB", "TT"):
            other = convert_case(
                archive, prefix.replace("SS", system), output=tmp_path / "unseen"
            )
            assert other["run_id"] == f"{system.lower()}-user_cpu-1"
            _, windows = rca["load"](tmp_path / "unseen" / other["run_id"])
            assert windows[0]["p95_ms"] == (0 if system == "OB" else 5)
        label = convert_case(archive, prefix)
        assert label["run_id"] == "ss-user_cpu-1"
    events, metrics = rca["load"](tmp_path / label["run_id"])
    assert label["category"] == "capacity" and label["root_cause_service"] == "user"
    assert (
        len(events) == 1 and metrics[0]["p95_ms"] == 5 and metrics[0]["requests"] == 10
    )


def test_download_resume_and_checksum(tmp_path, monkeypatch):
    import hashlib, json, subprocess

    fetch = runpy.run_path(str(ROOT / "datasets/download.py"))["fetch"]
    monkeypatch.setitem(fetch.__globals__, "RAW", tmp_path)
    item = dict(
        key="RE2-SS.zip", size=3, checksum="md5:" + hashlib.md5(b"abc").hexdigest()
    )
    monkeypatch.setattr(
        subprocess,
        "check_output",
        lambda args: json.dumps({"files": [item, dict(key="RE2-OB.zip")]}),
    )
    calls = []

    def curl(args):
        calls.append(args)
        with args[args.index("-o") + 1].open("ab") as f:
            f.write(b"a" if len(calls) == 1 else b"bc")
        return subprocess.CompletedProcess(args, 18 if len(calls) == 1 else 0)

    monkeypatch.setattr(subprocess, "run", curl)
    fetch(14590730)
    fetch(14590730)
    assert len(calls) == 2 and (tmp_path / "RE2-SS.zip").read_bytes() == b"abc"


def window(t, latency=1, service="api"):
    return dict(
        timestamp=convert["stamp"](t),
        service_name=service,
        seconds=10,
        requests=20,
        error_rate=1,
        p95_ms=latency,
    )


def test_detector_strict_threshold_per_service_and_no_lookahead():
    rows = [window(0, 1), window(10, 3), window(20, 5), window(0, 200, "other")]
    assert rca["detect"]([], rows) is None
    assert (
        rca["detect"]([], list(reversed(rows + [window(30, 12), window(40, 1000)])))
        == 30
    )
    assert rca["detect"]([], [window(0), window(10), window(20, 1.01)]) == 20
    assert (
        rca["detect"]([], [window(0), window(10), dict(window(20, 50), seconds=5)])
        is None
    )


def test_detect_uses_only_server_errors():
    rows = [window(i) for i in (0, 10, 20)]
    event = dict(
        metadata=dict(timestamp=convert["stamp"](21)),
        service_name="api",
        http_status=404,
    )
    assert rca["detect"]([event], rows) is None
    assert rca["detect"]([dict(event, http_status=503)], rows) == 20
    assert (
        convert["event"](
            dict(
                level="",
                message='{"statusCode":503}',
                timestamp="1705824258014339936",
                container_name="orders",
            ),
            "x",
            1,
        )["http_status"]
        == 503
    )


def test_never_detected_and_source_reports(capsys):
    predictions = rca["predictions"]([], [], None, (["api"], "code"), ["BARO"], None)
    assert all(v == ([], None) for v in predictions.values())
    label = dict(
        source="datagen", scenario="fault", root_cause_service="api", category="code"
    )
    rca["report"]("Detected", [(label, predictions)], {"datagen": {"a", "b", "c"}})
    text = capsys.readouterr().out
    assert (
        "Top 3" not in text
        and "33.3%" in text
        and "|most|0/1 0.0% [0.0, 79.3]|—|" in text
    )
    rca["report"](
        "Oracle",
        [(dict(label, source="rcaeval"), predictions)],
        {"rcaeval": set("abcde")},
    )
    assert "20.0%|60.0%" in capsys.readouterr().out


def test_per_source_majority(tmp_path):
    for name in ("metrics", "events"):
        (tmp_path / (name + ".jsonl")).write_text("")
    train = [
        (tmp_path, dict(source=s, root_cause_service=s, category=s)) for s in "aab"
    ]
    majorities, _ = rca["training_stats"](train)
    assert majorities == {"a": (["a"], "a"), "b": (["b"], "b")}


def test_exact_mcnemar_discordant_pairs():
    win = ("a", ["a"], ["b", "a"])
    loss = ("a", [], ["a"])
    ties = [("a", ["a"], ["a"]), ("a", [], [])]
    test = rca["mcnemar"]
    assert test([win] * 6 + [loss], k=3) == dict(method_only=0, baro_only=1, p=1)
    assert test([("a", ["x", "y", "a"], ["x", "y", "z", "a"])] * 6, k=3) == dict(
        method_only=6, baro_only=0, p=0.03125
    )
    assert test(ties) == dict(method_only=0, baro_only=0, p=1.0)
    assert test([win] * 10 + [loss] * 9 + ties * 8 + ties[:1]) == dict(
        method_only=10, baro_only=9, p=1.0
    )
    assert test([win] * 6 + ties)["p"] == 0.03125
    assert test([loss] * 6 + [win])["p"] == test([win] * 6 + [loss])["p"] == 0.125


def test_mcnemar_only_in_pooled_table(capsys):
    label = dict(
        source="datagen", scenario="fault", root_cause_service="api", category="code"
    )
    preds = {"BARO": (["api"], None), "first": ([], None)}
    rca["report"]("Detected", [(label, preds)], {})
    output = capsys.readouterr().out
    assert output.count("Exact p") == 1
    assert "|0|1|1.0000|" in output
