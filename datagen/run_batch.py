import argparse
import asyncio
import csv
import random
from pathlib import Path

from run_scenario import OUTPUT, SCENARIOS, run


def plan(runs, seed):
    rng = random.Random(seed)
    faults = sorted(set(SCENARIOS) - {"baseline"})
    names = ["baseline"] * round(runs / 5)
    while len(names) < runs:
        names.extend(rng.sample(faults, min(len(faults), runs - len(names))))
    rng.shuffle(names)
    return [(name, seed + i) for i, name in enumerate(names)]


async def batch(runs, duration, seed, jobs, output=OUTPUT):
    if runs < 1 or jobs < 1:
        raise ValueError("runs and jobs must be positive")
    output.mkdir(parents=True, exist_ok=True)
    limit = asyncio.Semaphore(jobs)
    index = output / "index.csv"

    async def generate(name, number):
        async with limit:
            label = await run(name, duration, number, output)
            with index.open("a", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(label))
                if stream.tell() == 0:
                    writer.writeheader()
                writer.writerow(label)
            print(number, name, label["run_id"], flush=True)

    async with asyncio.TaskGroup() as tasks:
        for name, number in plan(runs, seed):
            tasks.create_task(generate(name, number))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, required=True)
    parser.add_argument("--duration", type=float, required=True)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    asyncio.run(batch(**vars(parser.parse_args())))
