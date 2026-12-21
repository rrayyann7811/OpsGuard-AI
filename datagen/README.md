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
backend/.venv/bin/python datagen/run_batch.py --runs 10 --duration 120 --seed 42 --jobs 5 --output datasets/generated/variety-check-42
backend/.venv/bin/python datagen/leakage_check.py datasets/generated/variety-check-42
backend/.venv/bin/python datagen/run_batch.py --runs 100 --duration 120 --seed 1000 --output datasets/generated/training-1000
```

The default is one run at a time. **100 runs at 120 seconds take 3 h 20 min of traffic**, plus startup, flushing and export for each run. Budget roughly 3½ hours. Five concurrent stacks need at least 40 minutes and start 20 child processes. Use sequential runs for less interference. The minimum duration is three seconds. Prefer 120 seconds for training.

Each run binds ephemeral loopback ports, creates a temporary SQLite database, seeds six buyers and drives browser-like visits with a varying arrival rate. Each run draws a base of 3–18 visits/s and uses a steady rate, a linear ramp from 0.5× to 1.5×, or a 2× burst lasting 12% of the run. Interarrival times jitter between 0.4× and 1.6× the current interval. The profile-read probability ranges from 10% to 65%. Other visits place orders, with a 35%–95% chance of paying after success. Orders look up users and request payment quotes. Payment checks the order before recording a charge. A failed checkout dependency triggers 400 ms of backoff, so order errors can outnumber errors at the cause. Each service keeps its latest 1,000 records in this mode.

Each business request asks a peer to authorize the transaction. User calls order, order calls payment, and payment calls user. The receiver checks a signed timestamp, currency and a policy stored alongside records in a local TCP store. The store survives service restarts. Each service can be the target of every fault.

Two independent Poisson streams send malformed requests and trigger transient store timeouts. Each run draws rates of 0.25 × U² and 0.12 × V² requests/s respectively, where U and V are independent uniform draws from zero to one. Quiet runs can have no noise. Independently, 20% of runs in expectation send 20 extra malformed requests to one service over five seconds (or the run length if shorter). Baselines and faults use the same process. None of these requests opens a fault window.

For a fixed duration and seed, `datagen/traffic.py` reproduces visit times, buyer choices, amounts, payment intent, background requests and fault strength. The schedules use a monotonic clock and independent random streams. Failed orders skip payment without changing future choices. The seed and scenario determine the target. Start falls between 18% and 32% of the run, with a fault lasting 35% to 48%. Labels use actual UTC switch times. IDs, actual scheduling, connection order, latencies and observed error counts can vary on the live stack. Batches shuffle roughly one baseline per five runs and sample faults without replacement until the fault list is exhausted. Seeds increment from the given seed. Each success appends to `datasets/generated/index.csv` in completion order. Use a fresh --output directory to isolate a batch from older data. Single runs print their label and leave the batch index alone.

| Scenario | Injection |
| --- | --- |
| baseline | Background traffic and noise only |
| db_down | Partition the target’s TCP connection to the record store |
| slow_dependency | Delay inbound service calls by 300–2,000 ms |
| network_partition | Close existing connections and drop either all new connections or a seeded 35%–85% fraction |
| bad_config_deploy | Change the sender currency from USD to US, causing validation failures at the receiver |
| memory_leak | Allocate one MiB per tick, targeting the watchdog at 35%–78% of the hold time (20 ms minimum tick). A 32 MiB watchdog exits the process and the runner restarts it |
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
