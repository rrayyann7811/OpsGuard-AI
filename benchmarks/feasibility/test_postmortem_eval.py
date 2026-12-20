from types import SimpleNamespace

from postmortem_eval import split


def test_fixed_balanced_query_split():
    counts = {"config": 59, "hardware": 15, "database": 12, "conflict": 11, "time": 5, "unknown": 138}
    docs = [SimpleNamespace(id=f"{category}-{i}", category=category)
            for category, count in counts.items() for i in range(count)]
    train, test = split(docs)
    assert (train, test) == split(reversed(docs))
    assert len(train) == len(test) == 51
    assert len({d.id for d in train + test}) == 102
    assert {d.category for d in train} == {d.category for d in test} == counts.keys() - {"unknown"}
