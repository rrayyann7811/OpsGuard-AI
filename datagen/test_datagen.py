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
    label = asyncio.run(run("baseline", 3, 4, tmp_path))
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
    assert windows[0]["count_4xx"] == 0 and windows[0]["count_5xx"] == 1
    assert windows[0]["error_rate"] == 0.5 and windows[0]["request_rate"] == 0.2
    assert windows[1]["seconds"] == 2 and windows[1]["request_rate"] == 0.5


def test_seeded_visit_profiles():
    from traffic import visits

    counts, reads, payments, shapes = [], [], [], set()
    for seed in range(40):
        plan = list(visits(seed, 120))
        assert plan == list(visits(seed, 120))
        assert all(0 <= t < 120 and 0 <= buyer < 6 for t, buyer, _, _ in plan)
        counts.append(len(plan))
        orders = [pay for _, _, amount, pay in plan if amount is not None]
        reads.append(1 - len(orders) / len(plan))
        payments.append(sum(orders) / len(orders))
        bins = [sum(i * 10 <= v[0] < (i + 1) * 10 for v in plan) for i in range(12)]
        if bins[-1] > 2 * bins[0]:
            shapes.add("ramp")
        if max(bins[1:-1]) > 1.6 * max(bins[0], bins[-1]):
            shapes.add("burst")
    assert shapes == {"ramp", "burst"}
    assert max(counts) > 3 * min(counts)
    assert max(reads) - min(reads) > 0.35
    assert max(payments) - min(payments) > 0.4


def test_seeded_background():
    from traffic import background

    for seed in range(60):
        plan = background(seed, 120)
        assert plan == sorted(background(seed, 120))
        assert all(0 <= t < 120 and service in SERVICES for t, service, _ in plan)
    assert not background(51, 120)
    burst = background(50, 120)
    assert len(burst) == 20
    assert burst[-1][0] - burst[0][0] < 5
    assert len({service for _, service, _ in burst}) == 1
    assert not any(timeout for _, _, timeout in burst)
    assert sum(timeout for _, _, timeout in background(49, 120)) > 5


def test_seeded_strength():
    from traffic import strength

    plans = [strength(seed, 40) for seed in range(50)]
    assert plans == [strength(seed, 40) for seed in range(50)]
    latency, loss, interval = map(set, zip(*plans))
    assert 0.3 <= min(latency) < 0.5 < 1.8 < max(latency) <= 2
    assert 0.35 <= min(loss) < 0.85 and max(loss) == 1
    assert 20 <= min(interval) < max(interval) < 40000 / 32


def test_harmless_deploy_schedule():
    from run_scenario import harmless_deploy

    planned = [harmless_deploy(seed, 120) for seed in range(1000)]
    assert planned == [harmless_deploy(seed, 120) for seed in range(1000)]
    assert 250 < sum(bool(x) for x in planned) < 350
    assert all(
        0 <= t < 120 and service in SERVICES for t, service in filter(None, planned)
    )


@pytest.mark.parametrize(
    "scenario,seed", [("bad_config_deploy", 7001), ("baseline", 7010)]
)
def test_changes_recorded(tmp_path, scenario, seed):
    label = asyncio.run(run(scenario, 7, seed, tmp_path))
    folder = tmp_path / label["run_id"]
    (change,) = rows(folder / "changes.jsonl")
    assert change["source"] == "datagen" and change["kind"] == "deploy"
    if scenario == "bad_config_deploy":
        from datetime import timezone

        assert change["service"] == label["root_cause_service"]
        assert datetime.fromisoformat(change["timestamp"]).replace(
            tzinfo=timezone.utc
        ) == datetime.fromisoformat(label["fault_start"])
        assert any(i["suspect_changes"] for i in rows(folder / "incidents.jsonl"))


def test_change_report_counts_once_per_run(tmp_path):
    import json
    from change_check import score

    (tmp_path / "index.csv").write_text("run_id,scenario\na,baseline\nb,clock_skew\n")
    for name in ("a", "b"):
        folder = tmp_path / name
        folder.mkdir()
        change = {"delivery_id": name}
        (folder / "changes.jsonl").write_text(json.dumps(change))
        incident = {"suspect_changes": [change] if name == "a" else []}
        (folder / "incidents.jsonl").write_text((json.dumps(incident) + "\n") * 2)
    assert score(tmp_path) == dict(real_top=0, real=0, harmless_flagged=1, harmless=2)


def test_balanced_schedule():
    from run_batch import balanced_plan
    from run_scenario import harmless_deploy

    plan = balanced_plan(7100)
    assert plan == balanced_plan(7100)
    assert len(set(seed for _, seed in plan)) == 20
    assert sum(name == "bad_config_deploy" for name, _ in plan) == 10
    for name, seed in plan:
        if name != "bad_config_deploy":
            assert name != "baseline"
            assert harmless_deploy(seed, 60)[0] < 60 * 0.18


def test_balanced_report(tmp_path):
    import json
    from change_check import score

    index = ["run_id,scenario,root_cause_service,fault_start,fault_end"]
    for i in range(20):
        folder = tmp_path / str(i)
        folder.mkdir()
        scenario = "bad_config_deploy" if i < 10 else "clock_skew"
        index.append(f"{i},{scenario},orders,2026-01-01T00:00:10Z,2026-01-01T00:00:20Z")
        change = {
            "delivery_id": str(i),
            "timestamp": "2026-01-01T00:00:10Z" if i < 10 else "2026-01-01T00:00:05Z",
            "service": "orders",
        }
        (folder / "changes.jsonl").write_text(json.dumps(change))
        incident = {
            "service_name": "orders",
            "first_seen": "2026-01-01T00:00:12Z",
            "suspect_changes": [dict(change, label="likely" if i % 2 else "possible")],
        }
        (folder / "incidents.jsonl").write_text((json.dumps(incident) + "\n") * 2)
    (tmp_path / "index.csv").write_text("\n".join(index))
    result = score(tmp_path, balanced=True)
    assert result["real_likely_top"] == result["harmless_likely"] == 5
    assert result["harmless_first_likely"] == 5 and result["harmless_rollback"] == 0
    (folder / "changes.jsonl").write_text(
        json.dumps(dict(change, timestamp="2026-01-01T00:00:11Z"))
    )
    with pytest.raises(ValueError, match="precede"):
        score(tmp_path, balanced=True)
