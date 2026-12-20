import asyncio
from datetime import datetime
from pathlib import Path

import pytest

from proxy import HOST, Proxy
from run_batch import plan
from leakage_check import check_directory, check_record, predict, rows
from scenarios import SERVICES, SCENARIOS, target_for
from run_scenario import run


def test_plan():
    cases = plan(100, 42)
    assert cases == plan(100, 42)
    assert sum(name == "baseline" for name, _ in cases) == 20
    assert len(set(name for name, _ in cases)) == 10


def test_proxy():
    async def echo(reader, writer):
        writer.write(await reader.read(1))
        await writer.drain()
        writer.close()

    async def check():
        upstream = await asyncio.start_server(echo, HOST, 0)
        proxy = Proxy(upstream.sockets[0].getsockname()[1], 42)
        server = await asyncio.start_server(proxy.connect, HOST, 0)

        async def probe():
            reader, writer = await asyncio.open_connection(
                HOST, server.sockets[0].getsockname()[1]
            )
            try:
                writer.write(b"x")
                return await asyncio.wait_for(reader.read(1), 2)
            except ConnectionError:
                return b""
            finally:
                writer.close()

        async with upstream, server:
            proxy.set_fault(latency=0.06)
            start = asyncio.get_running_loop().time()
            assert await probe() == b"x"
            assert asyncio.get_running_loop().time() - start >= 0.05
            proxy.set_fault(drops=1)
            assert not await probe()
            proxy.set_fault(partition=True)
            assert not await probe()
            proxy.set_fault()
            assert await probe() == b"x"
            upstream.close()
            await upstream.wait_closed()
            assert not await probe()

    asyncio.run(check())


def test_checkout_cascade(tmp_path):
    label = asyncio.run(run("db_down", 5, 42, tmp_path))
    path = tmp_path / label["run_id"]
    assert label["root_cause_service"] == target_for("db_down", 42)
    assert datetime.fromisoformat(label["fault_start"]) < datetime.fromisoformat(
        label["fault_end"]
    )
    incidents = list(rows(path / "incidents.jsonl"))
    assert any(
        r["service_name"] == label["root_cause_service"]
        and r["error_type"] == "TransportError"
        for r in incidents
    )
    assert len({r["service_name"] for r in incidents}) > 1
    check_directory(path)
    assert {r["incident_id"] for r in rows(path / "events.jsonl")} == {
        r["id"] for r in incidents
    }
    assert len(list(rows(path / "metrics.jsonl"))) == 3
    assert len(list(rows(path / "monitor_checks.jsonl"))) >= 3


def test_baseline(tmp_path):
    label = asyncio.run(run("baseline", 3, 24, tmp_path))
    path = tmp_path / label["run_id"]
    assert label["category"] == "none" and label["fault_start"] is None
    statuses = {row["http_status"] for row in rows(path / "events.jsonl")}
    assert 400 in statuses and 504 in statuses
    check_directory(path)


def test_target_coverage():
    for name in set(SCENARIOS) - {"baseline"}:
        assert {target_for(name, seed) for seed in range(60)} == set(SERVICES)


def test_leakage():
    check_directory(Path(__file__).resolve().parents[1] / "datasets/sample")
    for term in [
        *SCENARIOS,
        "DatabaseConnectionError",
        "ConfigurationError",
        "AuthenticationError",
        "ClockError",
        "MemoryLimit",
        "CpuLimit",
        "credential expired",
        "NetworkFailure",
        "HardwareError",
        "Conflict",
    ]:
        for field in ("error_type", "message", "error_message"):
            with pytest.raises(ValueError):
                check_record({"metadata": {field: term}})


def test_rules():
    def event(i, name, count, kind):
        return dict(
            id=i,
            timestamp=str(i),
            service_name=name,
            metadata={"count": count},
            error_type=kind,
        )

    assert predict(
        [
            event(3, "a", 4, "GatewayError"),
            event(1, "b", 1, "AccessDenied"),
            event(2, "c", 6, "DependencyUnavailable"),
        ]
    ) == {"most": "c", "first": "b", "non_dependency": "a"}


@pytest.mark.parametrize(
    ("scenario", "seed", "status"),
    [
        ("clock_skew", 43, 401),
        ("expired_credentials", 44, 401),
        ("bad_config_deploy", 42, 422),
        ("cpu_saturation", 46, 504),
        ("dependency_5xx", 47, 503),
        ("network_partition", 51, 503),
        ("slow_dependency", 49, 504),
        ("memory_leak", 45, 503),
    ],
)
def test_mechanism(tmp_path, scenario, seed, status):
    label = asyncio.run(run(scenario, 7, seed, tmp_path))
    path = tmp_path / label["run_id"]
    start = datetime.fromisoformat(label["fault_start"])
    end = datetime.fromisoformat(label["fault_end"])
    events = [
        r
        for r in rows(path / "events.jsonl")
        if start <= datetime.fromisoformat(r["metadata"]["timestamp"]) <= end
        and r["http_status"] == status
    ]
    assert events
    root = label["root_cause_service"]
    if scenario in ("clock_skew", "bad_config_deploy"):
        assert all(r["service_name"] != root for r in events)
    if scenario == "expired_credentials":
        assert all(r["service_name"] == root for r in events)


def test_metric_windows(tmp_path):
    import json
    from run_scenario import metrics, SERVICES

    for name in SERVICES:
        with (tmp_path / name).open("w") as stream:
            for second, status, latency, route in [
                (1, 200, 1, "/orders"),
                (2, 503, 4, "/orders"),
                (3, 200, 9, "/health"),
                (10, 200, 5, "/orders"),
                (12, 500, 6, "/orders"),
            ]:
                print(
                    json.dumps(
                        dict(
                            timestamp=f"2026-01-01T00:00:{second:02d}Z",
                            method="GET",
                            path=route,
                            status_code=status,
                            duration_ms=latency,
                        )
                    ),
                    file=stream,
                )
    start = datetime.fromisoformat("2026-01-01T00:00:00Z").timestamp()
    windows = list(metrics(tmp_path, start, 12))
    assert len(windows) == 6
    assert windows[0]["p50_ms"] == 1 and windows[0]["p95_ms"] == 4
    assert windows[0]["error_rate"] == 0.5 and windows[0]["request_rate"] == 0.2
    assert windows[1]["seconds"] == 2 and windows[1]["request_rate"] == 0.5
