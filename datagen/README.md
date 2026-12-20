# Labelled incident runs

Run from the repository root with Python 3.11+ and Node 22.18+. No Docker, model downloads or existing server required. Skip setup if these dependencies are already installed.

```sh
python3 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements.lock.txt
npm ci --prefix services --include=dev
```

Run one checkout failure, the ten-run verification batch, or a larger batch.

```sh
backend/.venv/bin/python datagen/run_scenario.py --scenario db_down --duration 5 --seed 42
backend/.venv/bin/python datagen/run_batch.py --runs 10 --duration 120 --seed 42 --jobs 5
backend/.venv/bin/python datagen/run_batch.py --runs 100 --duration 120 --seed 1000
```

The default is one run at a time. **100 runs at 120 seconds take 3 h 20 min of traffic**, plus startup, flushing and export for each run. Budget roughly 3½ hours. Five concurrent stacks need at least 40 minutes and start 20 child processes. Use sequential runs for less interference. The minimum duration is three seconds. Prefer 120 seconds for training.

Each run binds ephemeral loopback ports, creates a temporary SQLite database, seeds six buyers and drives browser-like visits with a varying arrival rate. About 30% read profiles. The rest place orders and 80% of successful orders proceed to payment. Orders look up users through the TCP proxy and request payment quotes. Payment checks the order before recording a charge. A failed checkout dependency triggers 400 ms of backoff, so order errors can outnumber errors at the cause. Each service keeps its latest 1,000 records in this mode.

The seed controls traffic choices and fault timing. Start falls between 18% and 32% of the run, with a fault lasting 35% to 48%. Labels use actual UTC switch times. IDs, scheduling and measured latencies vary. Batches shuffle roughly one baseline per five runs and sample faults without replacement until the fault list is exhausted. Seeds increment from the given seed. Each success appends to `datasets/generated/index.csv` in completion order. Single runs print their label and leave the batch index alone.

| Scenario | Injection |
| --- | --- |
| baseline | No fault |
| db_down | Payment record store unavailable |
| slow_dependency | 1.2 s user lookup delay exceeds the 1 s deadline |
| network_partition | Close and reject order-to-user connections |
| bad_config_deploy | Invalid payment fee settings |
| memory_leak | User cache retains 512 KiB per call up to 4 MiB and rejects requests from 2 MiB |
| dependency_5xx | User identity provider failure |
| cpu_saturation | User worker spends 85 ms per request in a bounded busy loop and rejects it |
| expired_credentials | Payment provider authentication failure |
| clock_skew | Payment signature time check failure |

Database, provider, configuration and clock failures use controlled service errors. They leave host settings, real credentials and external systems untouched. The TCP proxy also supports seeded connection drops via `set_fault(drops=0.25)`. Call `set_fault()` to restore forwarding.

See the [data contract](../docs/DATAGEN.md) and [five-second sample](../datasets/sample/). To verify locally, including loopback tests, run

```sh
node services/shared/labels.cjs < datasets/sample/labels.json
(cd services && npm test)
backend/.venv/bin/python -m pytest datagen -q
```

A run with unexpected baseline events or no events under a fault fails before publishing labels or adding an index row. Incomplete directories can be identified by the missing labels.json.
