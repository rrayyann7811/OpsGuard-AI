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
    )
    if interrupt:
        with pytest.raises(KeyboardInterrupt):
            campaign["campaign"](args, ui)
        assert not args.output.read_text()
    else:
        campaign["campaign"](args, ui)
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
