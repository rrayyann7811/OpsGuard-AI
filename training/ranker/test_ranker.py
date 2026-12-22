from training.ranker.train import service_rows, category_row, validation_hits
from unittest.mock import Mock
import numpy as np


def test_candidate_features():
    events = [
        dict(
            timestamp=i,
            service_name=s,
            error_type="Bad",
            metadata={"count": 2},
            http_status=502,
        )
        for i, s in [(2, "user"), (1, "orders")]
    ]
    series = {
        ("user", "p95_ms"): {-1: 5, 0: 10, 1: 30},
        ("user", "error_rate"): {-1: 0, 0: 0.5},
    }
    rows = service_rows(
        ["user", "orders"],
        events,
        series,
        ["orders", "user"],
        {"user": 3},
        {"user": 0.6},
        ["Bad"],
    )
    r = rows["user"]
    assert r["type:Bad"] == r["5xx"] == r["depth"] == r["baro_rank"] == 2
    assert r["first"] == 0 and rows["orders"]["first"] == 1
    assert (r["vote"], r["baro_score"], r["error_rate"]) == (0.6, 3, 0.5)
    assert r["p95_ms"] == 15 and category_row(rows)["p95_ms_peak_max"] == 25


def test_missing_detection_counts_as_miss():
    model = Mock()
    model.predict_proba.return_value = np.array([[0.1, 0.9], [0.9, 0.1]])
    assert (
        validation_hits(
            model,
            [
                ({"a": {}, "b": {}}, {"root_cause_service": "a"}, triggered)
                for triggered in (True, False)
            ],
        )
        == 1
    )


def test_change_age_is_per_service_and_observable(tmp_path):
    from training.ranker.train import change_minutes

    (tmp_path / "changes.jsonl").write_text(
        '{"service":"api","timestamp":"1970-01-01 00:00:00"}\n'
        '{"service":"api","timestamp":"1970-01-01 00:09:30"}\n'
        '{"service":"db","timestamp":"1970-01-01 00:10:01"}\n'
    )
    ages = change_minutes(tmp_path, 600)
    rows = service_rows(["api", "db"], [], {}, [], {}, {}, [], ages)
    assert rows["api"]["minutes_since_last_change"] == 0.5
    assert rows["db"]["minutes_since_last_change"] == -1
    assert change_minutes(tmp_path, None) == {}


def test_feedback_manifest_and_event_only_candidates(tmp_path):
    import json
    import pytest
    from uuid import uuid4
    from training.ranker.train import feedback_cases, observations

    uid = str(uuid4())
    directory = tmp_path / "feedback" / uid
    directory.mkdir(parents=True)
    label = dict(run_id=uid, source="feedback", root_cause_service="orders")
    (directory / "labels.json").write_text(json.dumps(label))
    (directory / "candidates.json").write_text(json.dumps(["user", "orders"]))
    base = dict(train=["train"], validation=["val"], test=["a"], test_b=["b"])
    (tmp_path / "splits-v3.json").write_text(json.dumps(base))
    target = tmp_path / "splits-feedback.json"
    extra = dict(base, train=["train", uid])
    target.write_text(json.dumps(extra))
    assert list(feedback_cases(tmp_path)) == [(directory, label)]
    events = [
        dict(
            service_name="user",
            timestamp=1,
            error_type="Bad",
            http_status=502,
            metadata={},
        )
    ]
    assert set(observations(events, [], None, [], [], directory)) == {"user", "orders"}
    for part in ("validation", "test", "test_b"):
        target.write_text(json.dumps(extra | {part: [uid]}))
        with pytest.raises(ValueError):
            list(feedback_cases(tmp_path))


def test_unseen_report_counts_missed_detections_and_pairs_each_cutoff(capsys):
    from training.ranker.unseen import report

    report(
        [
            ("api", None),
            ("api", {"ranker": ["other", "api"], "BARO": ["api"], "similar": []}),
        ]
    )
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "Detected 1 of 2"
    assert "| ranker | 0/2 " in lines[1]
    assert "| 0/1, p=1 | 1/2 " in lines[1]
    assert lines[1].endswith("| 0/0, p=1 |")
    assert lines[3].count("0/2 ") == 2
