import json
import pytest
from . import scoring as s
from .record_results import record, HERE

TEXT = "Candidates: a, b\nObservations:\na errors +4pp\nb slow"
ANSWER = dict(
    root_cause_service="a",
    category="network",
    confidence=0.9,
    evidence=["a errors +4pp", "b slow"],
)


def test_strict():
    good = json.dumps(ANSWER)
    assert s.parse(good, TEXT) == ANSWER
    for raw in [
        "null",
        "{}",
        good + " OK",
        "```json" + good + "```",
        '{"category":"time",' + good[1:],
    ]:
        assert s.parse(raw, TEXT) is None
    for diff in [
        dict(extra=1),
        dict(confidence=True),
        dict(confidence=float("nan")),
        dict(confidence=1.1),
        dict(category="fake"),
        dict(root_cause_service="c"),
        dict(evidence=["b slow"] * 2),
        dict(evidence=["b slow", "invented"]),
        dict(evidence=["b slow", "Candidates: a, b"]),
    ]:
        assert s.parse(json.dumps(ANSWER | diff), TEXT) is None


def test_stats():
    assert s.interval(15, 36) == pytest.approx([27.1, 57.8], abs=0.05)
    assert s.paired([True] * 6, [False] * 6) == dict(wins=6, losses=0, p=0.03125)
    assert s.paired([False], [False])["p"] == 1


def test_record(tmp_path):
    rows = [
        dict(
            split=split,
            input=TEXT,
            output=ANSWER,
            baro="a" if i < b else None,
            ranker="a" if i < r else "b",
        )
        for split, n, b, r in [("test", 36, 15, 21), ("test_b", 80, 16, 55)]
        for i in range(n)
    ]
    for name in ("test.jsonl", "test_hints.jsonl"):
        (tmp_path / name).write_text("".join(json.dumps(r) + "\n" for r in rows))
    result = dict(
        model=s.MODELS[1],
        digest=s.fingerprint(tmp_path),
        outputs={m: ["bad"] + [json.dumps(ANSWER)] * 115 for m in s.MODES},
    )
    doc = tmp_path / "report.md"
    doc.write_text("original")
    record(result, tmp_path, doc)
    first = doc.read_text()
    assert "35/36" in first and "80/80" in first and first.startswith("original")
    record(result, tmp_path, doc)
    assert doc.read_text() == first
    result["outputs"]["base"].pop()
    with pytest.raises(ValueError):
        record(result, tmp_path, doc)
    assert doc.read_text() == first


def test_notebook():
    notebook = json.loads((HERE / "colab_finetune.ipynb").read_text())
    for cell in notebook["cells"]:
        src = "".join(cell["source"])
        if cell["cell_type"] == "code" and not src.startswith("%"):
            compile(src, "colab", "exec")


def test_export(monkeypatch):
    from . import build_dataset as build

    monkeypatch.setitem(
        build.RCA,
        "load",
        lambda p: ([], [dict(service_name="a"), dict(service_name="b")]),
    )
    monkeypatch.setitem(
        build.RCA,
        "features",
        lambda *_: "a Failure x1000\nb Failure x1\n2026-12-22 ERROR\nrequest_id secret",
    )
    label = dict(
        root_cause_service="a", category="time", scenario="timeout", run_id="private"
    )
    plain, hinted = build.example(None, label, "train", dict(top=[["b", 0.9]]))
    other = build.example(
        None,
        label | dict(root_cause_service="b", category="code"),
        "train",
        dict(top=[]),
    )[0]
    assert (
        plain["input"]
        == other["input"]
        == "Candidates: a, b\nObservations:\na Failure x1000\nb Failure x1"
    )
    assert "ranker" not in plain and "Ranker estimates" in hinted["input"]
    assert s.parse(json.dumps(plain["output"]), plain["input"])


def test_lenient_first_object():
    valid = '{"root_cause_service":"a"}'
    wrapped = "Answer {bad}\n```json\n" + valid + "\n``` done"
    assert s.parse(wrapped, TEXT) is None
    assert s.parse_answer(wrapped, TEXT) == {"root_cause_service": "a"}
    assert (
        s.parse_answer('{"root_cause_service":"b"}' + valid, TEXT)["root_cause_service"]
        == "b"
    )
    for bad in [
        "",
        "{}",
        '{"root_cause_service":"other"}',
        '{"root_cause_service":true}',
    ]:
        assert s.parse_answer(bad, TEXT) is None
    assert s.parse_answer("{}" + valid, TEXT) is None


def test_lenient_evidence():
    repeated = json.dumps(ANSWER | {"evidence": ["b slow", "b slow"]})
    assert s.parse(repeated, TEXT) is None
    assert s.parse_answer(repeated, TEXT)["root_cause_service"] == "a"
