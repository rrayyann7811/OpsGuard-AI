from training.anomaly.detector import detect, normal, vector, windows
from training.anomaly.data import DATA
import json


def test_split():
    parts = json.loads((DATA / "splits-v3.json").read_text())
    extra = parts.pop("test_b")
    assert parts == json.loads((DATA / "splits-v2.json").read_text())
    assert len(set(extra)) == len(extra) == 100
    assert set(extra).isdisjoint(parts["train"] + parts["validation"] + parts["test"])


def test_consecutive():
    assert detect([("a", 0, 0.8), ("b", 10, 0.8), ("a", 20, 0.8)], 0.7) is None
    assert (
        detect([("a", 0, 0.8), ("a", 10, 0.6), ("a", 20, 0.8), ("a", 30, 0.7)], 0.7)
        == 20
    )


def test_complete_normal_windows():
    t = "2026-01-01T00:00:"
    metrics = [
        dict(
            service_name="x",
            seconds=10,
            timestamp=t + s + "Z",
            requests=10,
            request_rate=1,
            p95_ms=99,
        )
        for s in ["00", "10"]
    ]
    events = [
        dict(
            service_name="x",
            error_type="Bad",
            metadata=dict(timestamp=t + s + "Z", count=2),
            http_status=status,
        )
        for s, status in [("09", 400), ("10", 503)]
    ]
    rows = list(windows(events, metrics))
    assert vector(rows[0], ["Bad"]) == [0, 0.2, 99, 1, 2]
    assert vector(rows[1], ["Bad"]) == [0.2, 0, 99, 1, 2]
    assert normal(rows, rows[0][1] + 19) == rows[:1]
    assert normal(rows, None) == rows
