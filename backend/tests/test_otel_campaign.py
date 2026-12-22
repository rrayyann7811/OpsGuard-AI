import json
from pathlib import Path
from types import SimpleNamespace
import runpy
import pytest

campaign = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "scripts/otel_fault_campaign.py")
)


def test_plan():
    plan = campaign["plan"]
    names = list(campaign["FLAGS"])
    runs = plan(35, 42, names)
    assert runs == plan(35, 42, names) and runs != plan(35, 43, names)
    assert runs.count(None) == 7
    assert all(runs.count(name) == 4 for name in names)


@pytest.mark.parametrize("interrupt", [False, True])
def test_restore_and_append(tmp_path, monkeypatch, interrupt):
    ui = campaign["FlagUI"]("http://localhost")
    state = {
        "flags": {
            "paymentFailure": {
                "state": "ENABLED",
                "variants": {"off": 0, "100%": 1},
                "defaultVariant": "off",
            },
            "other": {"defaultVariant": "unchanged"},
        }
    }
    writes = []

    def request(endpoint, data=None):
        if endpoint == "read":
            return json.loads(json.dumps(state))
        assert endpoint == "write"
        assert data["flags"]["other"]["defaultVariant"] == "unchanged"
        state.update(data)
        writes.append(state["flags"]["paymentFailure"]["defaultVariant"])

    def sleep(seconds):
        if interrupt and seconds == 60:
            raise KeyboardInterrupt

    monkeypatch.setattr(ui, "request", request)
    monkeypatch.setattr(campaign["time"], "sleep", sleep)
    args = SimpleNamespace(
        output=tmp_path / "labels",
        runs=1,
        seed=1,
        flags=["paymentFailure"],
        gap_seconds=1,
        quiet_seconds=10,
        fault_minutes=1,
        max_wait_seconds=1,
    )
    api = SimpleNamespace(status=lambda: dict(open_alerts=0, open_outages=0))
    if interrupt:
        with pytest.raises(KeyboardInterrupt):
            campaign["campaign"](args, ui, api)
        assert not args.output.exists()
    else:
        campaign["campaign"](args, ui, api)
        assert json.loads(args.output.read_text())["service"] == "payment"
    assert writes == ["100%", "off"]


def test_catalog_preserves_product_condition():
    entry = {
        "defaultVariant": "off",
        "targeting": {
            "if": [{"==": [{"var": "product_id"}, "OLJCESPC7Z"]}, "off", "off"]
        },
    }
    ui = campaign["FlagUI"]("http://localhost")
    state = {"flags": {"productCatalogFailure": entry}}
    ui.request = lambda *args: state
    entry["variants"] = {"on": True, "off": False}
    ui.set("productCatalogFailure", "on")
    assert entry["targeting"]["if"][1:] == ["on", "off"]
    assert entry["defaultVariant"] == "off"
    ui.set("productCatalogFailure", "off")
    assert entry["targeting"]["if"][1:] == ["off", "off"]


def test_output_directory(tmp_path, monkeypatch):
    import sys

    monkeypatch.setattr(sys, "argv", ["campaign", "--output", str(tmp_path / "batch")])
    observed = []
    monkeypatch.setitem(
        campaign["main"].__globals__,
        "campaign",
        lambda args, ui: observed.append(args.output),
    )
    monkeypatch.setattr(campaign["signal"], "signal", lambda *_: None)
    campaign["main"]()
    assert observed == [tmp_path / "batch/labels.jsonl"]


def test_reset_all_flags_even_without_remaining_runs(tmp_path, monkeypatch):
    ui = campaign["FlagUI"]("http://localhost")
    state = {
        "flags": {
            "adFailure": {
                "defaultVariant": "on",
                "variants": {"on": True, "off": False},
            },
            "productCatalogFailure": {
                "defaultVariant": "off",
                "variants": {"on": True, "off": False},
                "targeting": {"if": [{"var": "product"}, "on", "off"]},
            },
        }
    }
    writes = []

    def request(action, config=None):
        if action == "write":
            writes.append(config)
            state.update(config)
        return json.loads(json.dumps(state))

    monkeypatch.setattr(ui, "request", request)
    path = tmp_path / "labels.jsonl"
    path.write_text(
        json.dumps(dict(campaign="a", index=0, seed=42, flag="adHighCpu", end="done"))
        + "\n"
    )
    args = SimpleNamespace(output=path, seed=42, flags=["adHighCpu"], runs=1)
    campaign["campaign"](args, ui, object())
    assert ui.idle() and len(writes) == 1
    assert len(path.read_text().splitlines()) == 1


def test_timeout_safe_resume_and_wait(tmp_path, monkeypatch):
    from unittest.mock import Mock

    ui = Mock()
    ui.idle.return_value = True
    ui.request.return_value = {
        "flags": {"paymentFailure": {"state": "ENABLED", "variants": {"100%": 1}}}
    }
    args = SimpleNamespace(
        output=tmp_path / "labels.jsonl",
        seed=42,
        flags=["paymentFailure"],
        runs=3,
        quiet_seconds=0,
        gap_seconds=0,
        fault_minutes=1,
        max_wait_seconds=10,
    )
    clear = dict(open_alerts=0, open_outages=0)
    firing = dict(open_alerts=1, open_outages=0)
    open_group = dict(open_alerts=0, open_outages=1)
    api = Mock()
    clock = [0.0]
    monkeypatch.setattr(campaign["time"], "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        campaign["time"], "sleep", lambda s: clock.__setitem__(0, clock[0] + s)
    )
    api.status.side_effect = [firing, clear, clear, open_group, open_group, open_group]
    with pytest.raises(TimeoutError):
        campaign["campaign"](args, ui, api)
    first = json.loads(args.output.read_text())
    assert first["wait_seconds"] == 5
    log = tmp_path / "labels.waits.jsonl"
    assert json.loads(log.read_text().splitlines()[-1])["timeout"] is True
    api.status.side_effect = None
    api.status.return_value = clear
    campaign["campaign"](args, ui, api)
    rows = [json.loads(s) for s in args.output.read_text().splitlines()]
    assert [r["index"] for r in rows] == [0, 1, 2]
    assert {r["campaign"] for r in rows} == {first["campaign"]}
    assert [r["flag"] for r in rows] == campaign["plan"](3, 42, args.flags)
    assert ui.set.call_count == 2
    args.seed = 43
    with pytest.raises(ValueError):
        campaign["campaign"](args, ui, api)


def test_calibration_math():
    module = runpy.run_path(
        str(Path(__file__).resolve().parents[2] / "scripts/calibrate_otel_demo.py")
    )
    choose = module["choose"]

    def row(n, errors, ms):
        return SimpleNamespace(requests=n, count_5xx=errors, p95_ms=ms)

    stats = choose([row(199, 4, 100), row(1, 0, 9000)], 120, 60)
    assert stats["p95_ms"] == 100 and stats["requests_per_second"] == pytest.approx(
        200 / 120
    )
    targets = stats["targets"]
    assert targets["min_requests"] == 50 and targets["latency_ms"] > 100
    assert stats["error_rate"] / (1 - targets["availability"] / 100) < 1
    assert choose([row(5, 0, 5)], 120, 60)["targets"]["min_requests"] == 10
    assert choose([row(1000, 0, 5)], 120, 60)["targets"]["min_requests"] == 100
    with pytest.raises(ValueError):
        choose([row(10, 10, 200)], 120, 60)
