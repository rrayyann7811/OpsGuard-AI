import asyncio
from datetime import datetime

from proxy import HOST, Proxy
from run_batch import plan
from run_scenario import ORDER, PAYMENT, rows, run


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

    asyncio.run(check())


def test_checkout_cascade(tmp_path):
    label = asyncio.run(run("db_down", 5, 42, tmp_path))
    path = tmp_path / label["run_id"]
    assert label["root_cause_service"] == PAYMENT
    assert datetime.fromisoformat(label["fault_start"]) < datetime.fromisoformat(
        label["fault_end"]
    )
    incidents = list(rows(path / "incidents.jsonl"))
    assert {r["service_name"] for r in incidents} == {ORDER, PAYMENT}
    assert {r["incident_id"] for r in rows(path / "events.jsonl")} == {
        r["id"] for r in incidents
    }
    assert len(list(rows(path / "metrics.jsonl"))) == 3
    assert len(list(rows(path / "monitor_checks.jsonl"))) >= 3


def test_baseline(tmp_path):
    label = asyncio.run(run("baseline", 3, 24, tmp_path))
    path = tmp_path / label["run_id"]
    assert label["category"] == "none" and label["fault_start"] is None
    assert not list(rows(path / "events.jsonl"))
    assert not list(rows(path / "incidents.jsonl"))
    for row in rows(path / "metrics.jsonl"):
        assert row["requests"] > 0 and row["error_rate"] == 0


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
