"""Exercise both CLI modes with a tiny synthetic Loghub sample."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


@pytest.mark.parametrize("skip_load", [True, False])
def test_load_is_optional(tmp_path, skip_load):
    for system in ("Apache", "HDFS", "OpenStack", "Android", "Hadoop", "BGL", "Zookeeper"):
        folder = tmp_path / system
        folder.mkdir()
        (folder / f"{system}_2k.log_structured.csv").write_text(
            "Level,Content,EventId\nERROR,Request failed,E1\nINFO,Request completed,E2\n"
        )
    output = tmp_path / "report.json"
    command = [
        sys.executable, str(HERE / "ingest_eval.py"),
        "--backend", str(HERE.parents[1] / "backend"),
        "--loghub", str(tmp_path), "--out", str(output), "--load-concurrency", "1",
    ]
    if skip_load:
        command.append("--skip-load")
    subprocess.run(command, check=True, timeout=90)
    report = json.loads(output.read_text())
    assert report["ingest_realistic"]["accepted"] == 7
    assert report["grouping"]["opsguard_current"]["events"] == 7
    assert report["redaction_audit"]["events"] == 7
    assert "dedup_window_simulation" in report
    if skip_load:
        assert "load" not in report
    else:
        assert report["load"]["concurrency_1"]["accepted"] == 14


def test_v2_adapter_uses_system_and_omits_http(tmp_path):
    import loghub_events
    folder = tmp_path / "HDFS"
    folder.mkdir()
    (folder / "HDFS_2k.log_structured.csv").write_text(
        "Level,Content,EventId,Component,Date,Time\nFATAL,Block lost,E1,DataNode,081109,203615\n"
    )
    event = loghub_events.build(tmp_path, ["HDFS"])[0]["event"]
    assert event["schema_version"] == "2" and event["service_name"] == "hdfs"
    assert event["severity"] == "critical" and event["timestamp"].startswith("2008-11-09")
    assert not {"endpoint", "http_status", "request_id", "duration_ms"} & event.keys()
