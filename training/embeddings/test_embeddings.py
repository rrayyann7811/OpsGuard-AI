import json
from datetime import datetime, timezone
import pytest
from build_pairs import DATA, RCA, cases, key, pairs
from train import batches, retrieval
from evaluate import choose, fusion
import random


def label(scenario, service, source="datagen"):
    return dict(source=source, scenario=scenario, root_cause_service=service)


def test_fixed_holdouts():
    old, new = [
        json.loads((DATA / file).read_text())
        for file in ("splits.json", "splits-v2.json")
    ]
    assert all(old[k] == new[k] for k in ("test", "validation", "seed"))
    assert new["train"][: len(old["train"])] == old["train"]
    ids = new["train"] + new["test"] + new["validation"]
    assert len(ids) == len(set(ids)) == 290
    with pytest.raises(ValueError):
        cases("test", for_pairs=True)


def test_positive_and_hard_negatives():
    labels = [
        label("a", "one"),
        label("a", "one"),
        label("a", "two"),
        label("b", "one"),
        label("a", "one", "rcaeval"),
    ]
    rows = list(pairs(labels))
    assert rows == [(0, 1, 2, 3), (1, 0, 2, 3)]
    assert len(list(batches(rows, labels, random.Random(42)))) == 2


def test_observation_text():
    def stamp(t):
        return datetime.fromtimestamp(t, timezone.utc).isoformat()

    metrics = [
        dict(
            service_name="orders",
            timestamp=stamp(t),
            seconds=10,
            requests=10,
            error_rate=e,
            p95_ms=p,
        )
        for t, e, p in [(0, 0, 10), (10, 0, 10), (20, 0.5, 20)]
    ]
    events = [
        dict(
            service_name="orders",
            message=msg,
            error_type="Error",
            metadata=dict(timestamp=stamp(t), count=2),
            scenario="hidden",
            seed=3031,
            run_id="secret",
        )
        for t, msg in ((22, "second"), (20, "first"))
    ]
    text = RCA["features"](events, metrics)
    assert "orders Error x4" in text and "first" in text
    assert "+50.0pp" in text and "+10ms" in text
    assert not any(word in text for word in ("second", "hidden", "3031", "secret"))
    assert "No detected change" in RCA["features"]([], metrics[:2])


def test_retrieval_and_fusion():
    result = retrieval(["a", "a", "b"], ["a", "c"], [[2, 0, 1], [1, 2, 0]])
    assert result["recall1"] == 0 and result["recall5"] == 0.5
    assert result["mrr"] == 0.25 and result["unanswerable"] == 1
    assert fusion([], [], 0.5) == []
    assert fusion(["b", "a"], ["a", "b"], 0.75)[0] == "b"
    weight, _ = choose([("a", ["b"], ["a"])])
    assert weight <= 0.5


def test_postmortem_gate():
    from evaluate import passes

    row = dict(base={"micro_precision_at_3": 0.3}, fine={"micro_precision_at_3": 0.3})
    assert passes({"hybrid": row})
    assert not passes(
        {"hybrid": row, "minilm": dict(row, fine={"micro_precision_at_3": 0.2})}
    )


def test_pair_pool_excludes_weak_and_unindexed(tmp_path, monkeypatch):
    import build_pairs

    monkeypatch.setattr(build_pairs, "DATA", tmp_path)
    old = dict(seed=1000, train=[], validation=[], test=[])
    (tmp_path / "splits.json").write_text(json.dumps(old))
    batch = tmp_path / "generated/batch-3000"
    batch.mkdir(parents=True)
    ids = ["a", "b", "c", "d", "e", "f"]
    (batch / "index.csv").write_text("run_id\n" + "\n".join(ids))
    for uid, seed in zip(
        ids + ["unindexed"], [3031, 3046, 3062, 3070, 3010, 3011, 3012]
    ):
        folder = batch / uid
        folder.mkdir()
        (folder / "labels.json").write_text(
            json.dumps(
                dict(
                    run_id=uid,
                    seed=seed,
                    scenario="baseline" if uid == "e" else "fault",
                )
            )
        )
    (tmp_path / "splits-v2.json").write_text(json.dumps(build_pairs.extended()))
    assert [p.name for p, _ in cases("train", for_pairs=True)] == ["f"]
    assert len(cases("train")) == 5
