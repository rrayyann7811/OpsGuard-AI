import argparse
import asyncio
import csv
import random
from pathlib import Path

from run_scenario import OUTPUT, SCENARIOS, run, harmless_deploy


def plan(runs, seed):
    rng = random.Random(seed)
    faults = sorted(set(SCENARIOS) - {"baseline"})
    names = ["baseline"] * round(runs / 5)
    while len(names) < runs:
        names.extend(rng.sample(faults, min(len(faults), runs - len(names))))
    rng.shuffle(names)
    return [(name, seed + i) for i, name in enumerate(names)]


def balanced_plan(seed):
    """Choose controls by the seeded schedule only, before seeing any events."""
    treated = "bad_config_deploy"
    others = sorted(set(SCENARIOS) - {"baseline", treated})
    result = [(treated, seed + i) for i in range(10)]
    candidate = seed + 10
    while len(result) < 20:
        scheduled = harmless_deploy(candidate, 1)
        # Fault injection never starts before 18% of the run.
        if scheduled and scheduled[0] < 0.17:
            result.append((others[(len(result) - 10) % len(others)], candidate))
        candidate += 1
    random.Random(seed).shuffle(result)
    return result


async def batch(runs, duration, seed, jobs, output=OUTPUT, balanced_changes=False):
    if runs < 1 or jobs < 1:
        raise ValueError("runs and jobs must be positive")
    output.mkdir(parents=True, exist_ok=True)
    limit = asyncio.Semaphore(jobs)
    index = output / "index.csv"

    if balanced_changes:
        if runs != 20 or index.exists():
            raise ValueError("Use a fresh directory and 20 runs for the balanced check")
        from app.root_cause import load_bundle

        load_bundle()

    async def generate(name, number):
        async with limit:
            label = await run(name, duration, number, output, ranked=balanced_changes)
            with index.open("a", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(label))
                if stream.tell() == 0:
                    writer.writeheader()
                writer.writerow(label)
            print(number, name, label["run_id"], flush=True)

    async with asyncio.TaskGroup() as tasks:
        for name, number in (
            balanced_plan(seed) if balanced_changes else plan(runs, seed)
        ):
            tasks.create_task(generate(name, number))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--balanced-changes", action="store_true")
    parser.add_argument("--runs", type=int, required=True)
    parser.add_argument("--duration", type=float, required=True)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    asyncio.run(batch(**vars(parser.parse_args())))
