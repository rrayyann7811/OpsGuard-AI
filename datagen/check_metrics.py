"""Compare service summaries against independent access-log aggregation."""

import asyncio, json, tempfile, math
from datetime import datetime, timezone
from pathlib import Path
from run_scenario import run


def compare(path):
    def load(name):
        out = {}
        for line in (path / (name + ".jsonl")).read_text().splitlines():
            row = json.loads(line)
            stamp = datetime.fromisoformat(row.pop("timestamp")).replace(
                tzinfo=timezone.utc
            )
            out[row.pop("service_name"), stamp] = row
        return out

    live = load("live_metrics")
    expected = load("metrics")
    for key, row in expected.items():
        for field, value in row.items():
            actual = live[key][field]
            if actual != value and (
                None in (value, actual)
                or not math.isclose(value, actual, rel_tol=0, abs_tol=1e-6)
            ):
                raise ValueError((key, field, value, actual))
    print(
        path.name,
        len(expected),
        "windows matched",
        sum(r["requests"] for r in expected.values()),
        "requests",
        flush=True,
    )


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        for seed, scenario in enumerate(
            ("bad_config_deploy", "slow_dependency", "dependency_5xx"), 8000
        ):
            print(scenario, seed, flush=True)
            label = await run(scenario, 40, seed, Path(tmp))
            compare(Path(tmp) / label["run_id"])


if __name__ == "__main__":
    asyncio.run(main())
