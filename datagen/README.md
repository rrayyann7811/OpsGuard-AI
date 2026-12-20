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
backend/.venv/bin/python datagen/run_batch.py --runs 10 --duration 120 --seed 42 --jobs 5 --output datasets/generated/verification-42
backend/.venv/bin/python datagen/leakage_check.py datasets/generated/verification-42
backend/.venv/bin/python datagen/run_batch.py --runs 100 --duration 120 --seed 1000 --output datasets/generated/training-1000
```

The default is one run at a time. **100 runs at 120 seconds take 3 h 20 min of traffic**, plus startup, flushing and export for each run. Budget roughly 3½ hours. Five concurrent stacks need at least 40 minutes and start 20 child processes. Use sequential runs for less interference. The minimum duration is three seconds. Prefer 120 seconds for training.

Each run binds ephemeral loopback ports, creates a temporary SQLite database, seeds six buyers and drives browser-like visits with a varying arrival rate. About 30% read profiles. The rest place orders and 80% of successful orders proceed to payment. Orders look up users and request payment quotes. Payment checks the order before recording a charge. A failed checkout dependency triggers 400 ms of backoff, so order errors can outnumber errors at the cause. Each service keeps its latest 1,000 records in this mode.

Each business request asks a peer to authorize the transaction. User calls order, order calls payment, and payment calls user. The receiver checks a signed timestamp, currency and a policy stored alongside records in a local TCP store. The store survives service restarts. Each service can be the target of every fault.

Every run includes malformed client requests at jittered intervals (one per 15 seconds) and occasional delayed store reads (one per 30 seconds). These can overlap the fault. The noise uses a separate random stream and carries no labels.

The seed controls target selection, traffic choices and fault timing. Start falls between 18% and 32% of the run, with a fault lasting 35% to 48%. Labels use actual UTC switch times. IDs, scheduling and measured latencies vary. Batches shuffle roughly one baseline per five runs and sample faults without replacement until the fault list is exhausted. Seeds increment from the given seed. Each success appends to `datasets/generated/index.csv` in completion order. Use a fresh --output directory to isolate a batch from older data. Single runs print their label and leave the batch index alone.

| Scenario | Injection |
| --- | --- |
| baseline | Background traffic and noise only |
| db_down | Partition the target’s TCP connection to the record store |
| slow_dependency | Delay inbound service calls by 1.2 seconds |
| network_partition | Close and reject inbound peer connections |
| bad_config_deploy | Change the sender currency from USD to US, causing validation failures at the receiver |
| memory_leak | Retain and scan a growing buffer cache. A 32 MiB watchdog exits the process and the runner restarts it |
| dependency_5xx | Interrupt policy reads at the provider so peers receive 503s |
| cpu_saturation | Increase work per authorization on a single worker thread until callers exceed their 350 ms deadline |
| expired_credentials | Rotate the receiver’s signing key while the sender continues using its existing key |
| clock_skew | Advance only the sender’s signed timestamp by two minutes, outside the receiver’s 30-second tolerance |

The TCP proxy also supports seeded connection drops via `set_fault(drops=0.25)`. Call `set_fault()` to restore forwarding.

See the [data contract](../docs/DATAGEN.md) and [five-second sample](../datasets/sample/). To verify locally, including loopback tests, run

```sh
node services/shared/labels.cjs < datasets/sample/labels.json
(cd services && npm test)
backend/.venv/bin/python -m pytest datagen -q
```

The runner checks event and incident error types and messages for leaked labels before publishing labels.json. The checker also accepts an individual run directory. For a batch it scores the three rules described in the data contract.
