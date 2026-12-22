# Incident dataset contract

[Runner and reproduction commands](../datagen/README.md) · [Draft 7 schema](../datasets/labels.schema.json)

One directory under `datasets/generated/<run_id>/` represents one independent stack. Use `run_id` as the split unit to keep related evidence together. Use the JSON label as ground truth. Avoid feeding the label or CSV columns into a classifier.

* `labels.json` requires every schema field. Sources are datagen, rcaeval, lemma, loghub and feedback. Scenario names are open for other sources. For baseline, category is none and both cause fields and both timestamps are null. Otherwise use a non-none category, service and component strings, and increasing RFC 3339 timestamps. The validator checks ordering after schema validation. The start is inclusive and end exclusive. For a broken link, service identifies the upstream target and component identifies the link. Seed is an integer and notes is a string.
* `index.csv` uses the same fields with empty cells for nulls. Entries point to completed batch runs. UUIDs distinguish repeated seeds.
* `events.jsonl` contains persisted incident_events rows with service_name and decoded metadata. Join incident_id to id in `incidents.jsonl`, the final incident snapshots from the isolated database. SQLite datetime strings are UTC. The normal publisher may combine repeats, so use metadata.count for occurrence totals. Baseline runs include ordinary client errors and transient deadline failures.
* `monitor_checks.jsonl` contains OpsGuard monitor state per check attempted within the load window. Checks go directly to /health every second, bypassing the proxy. An isolated link can fail while health remains green.
* `metrics.jsonl` groups completed business requests by service_name and UTC bucket start timestamp. Each bucket spans seconds (10 except a partial final bucket). requests includes downstream calls. request_rate is requests per second and error_rate is the fraction with HTTP status at least 400. p50_ms and p95_ms are nearest-rank response times in milliseconds. New runs also report count_4xx and count_5xx. Idle buckets have zero rates and null latencies. Health, setup and control requests are excluded.

## Local record limit

In development with fault injection enabled and a fault control token,
each service keeps the latest 1,000 successfully saved records. After the
external write succeeds, the service evicts oldest entries until there is
room and inserts the new record without yielding. A failed write does not
evict local data. Requests for evicted records can return 404.

Outside this mode a full store still returns HTTP 503 and preserves existing
records. The API error type and incident error type are `StoreLimitReached`
with the message `Local record store is full`. No leakage-check exemption
is needed.

## Local demo API

Payment accepts POST /quote with the same positive integer amount_cents as /payments and returns data.total_cents including the fee. Setting PAYMENT_QUOTE_URL on orders enables this check before saving an order.

POST /simulate/window/{name} needs NODE_ENV=development, ENABLE_FAULT_INJECTION=true and a configured FAULT_CONTROL_TOKEN as a bearer token. The runner supplies a temporary token. The runner also sets STORE_PORT, PEER_URL and PEER_SIGNING_KEY for the development runtime. Use bad_config_deploy, clock_skew, expired_credentials, memory_leak or cpu_saturation, or off to clear state. The leak accepts an interval in milliseconds for allocating each MiB. Its end is the first successful health probe after restart. The response contains timestamp at the transition. The runner controls the TCP proxy and policy availability directly. Existing single-request simulations remain available under their original gates.

## Leakage checks and root-cause evaluation

Use `backend/.venv/bin/python datagen/leakage_check.py datasets/generated/variety-check-42` after the verification command in the [runner guide](../datagen/README.md). The export gate and the sample test inspect error types and messages, including event metadata, for scenario and category names, camel-case variants and telltale terms. Keep labels, seeds, index rows and run paths out of model features. Use fresh seeds for held-out runs.

Score one prediction per fault run across the entire observation window, including background errors. Baselines have no culprit and are excluded from service accuracy. Count repeated occurrences using metadata.count. The first-error rule uses the earliest event timestamp, breaking ties by persisted event ID. The other two rules select the service with the most errors, either overall or after excluding types starting with `Dependency`. Break count ties by first appearance. A missing prediction counts as a miss. Since the gate disallows the category word dependency, the filtered and unfiltered counts coincide on this batch.

### Historical seed 42 verification with fixed noise

Ten 120-second runs with five concurrent stacks gave eight faults and two baselines. Both baselines (48 and 50) produced eight HTTP 400s and four HTTP 504s each. Root services were order-service three times, user-service three times and payment-service twice.

| Seed | Scenario | Root service | Persisted event rows |
| --- | --- | --- | ---: |
| 42 | bad_config_deploy | payment-service | 152 |
| 43 | clock_skew | payment-service | 179 |
| 44 | expired_credentials | user-service | 173 |
| 45 | memory_leak | user-service | 34 |
| 46 | cpu_saturation | order-service | 127 |
| 47 | dependency_5xx | order-service | 186 |
| 49 | slow_dependency | order-service | 135 |
| 51 | network_partition | user-service | 92 |

| Rule | Correct | Root-service accuracy |
| --- | ---: | ---: |
| Most errors | 3/8 | 37.5% |
| First error | 2/8 | 25.0% |
| Most errors excluding Dependency* | 3/8 | 37.5% |

Use the detected held-out baseline in [BENCHMARKS.md](BENCHMARKS.md) for model comparisons. Both count rules picked order-service on every fault run. Rerun the rules on the larger evaluation set because eight faults give a noisy estimate. The separate database outage sample exercises the scenario omitted by this draw.

### Batch 1000 leakage check

The indexed batch contains 100 runs (20 baselines and 80 faults). Roots were
order-service 28, user-service 26 and payment-service 26. Across all 80 faults,
most errors got 19/80, first error 20/80 and most non-dependency errors 19/80.
Always choosing order-service gives 28/80 (35%). These are whole-batch diagnostics,
separate from the held-out scores in BENCHMARKS.md.

### Seed 42 verification with varied traffic, noise and fault strength

The [runner guide](../datagen/README.md) describes the seeded schedules.
Across seeds 42–51, the planner scheduled 551–2,218 visits per 120 seconds
and 0–47 background requests. Seeds 44, 45 and 50 included a burst.
Payment intent is sampled before the order response. Only successful orders
can proceed to payment. These controls leave the scenario labels unchanged.

The check used five concurrent stacks and the ten indexed runs in
`variety-check-42`. All ten passed the leakage check and label validation.
Each recorded 357 monitor checks. An earlier attempt with a wall-clock
gap was excluded in full. On macOS, prefix the batch command with
`caffeinate -i` to inhibit idle sleep during collection.

Counts below are persisted rows in events.jsonl, pooled across root services
within each scenario. The comparison uses only indexed runs in batch-1000.
One observation gives identical minimum and maximum. The seed-42 draw omits
db_down and cannot estimate within-fault variability. In particular, its CPU
fault targets order-service, so it cannot establish the new range for
payment-service CPU faults.

| Scenario | Old n | Old mean | Old range | New n | New mean | New range |
|---|---:|---:|---:|---:|---:|---:|
| bad_config_deploy | 9 | 157.3 | 89–196 | 1 | 165.0 | 165–165 |
| baseline | 20 | 12.0 | 12–12 | 2 | 7.5 | 5–10 |
| clock_skew | 9 | 137.7 | 92–209 | 1 | 162.0 | 162–162 |
| cpu_saturation | 9 | 96.0 | 50–142 | 1 | 96.0 | 96–96 |
| db_down | 9 | 148.1 | 93–189 | 0 | — | — |
| dependency_5xx | 9 | 150.8 | 84–193 | 1 | 194.0 | 194–194 |
| expired_credentials | 8 | 161.6 | 91–209 | 1 | 194.0 | 194–194 |
| memory_leak | 9 | 24.4 | 19–38 | 1 | 83.0 | 83–83 |
| network_partition | 9 | 83.1 | 46–137 | 1 | 8.0 | 8–8 |
| slow_dependency | 9 | 84.6 | 50–143 | 1 | 137.0 | 137–137 |

Counting occurrences with metadata.count, baseline 48 had nine HTTP 400s
and one 504 in ten rows. Baseline 50 had twenty HTTP 400s in five rows
and no timeouts. Batch-1000 baselines had eight 400s and four 504s each.
The new baseline occurrence mean was 15 (10–20), versus 12 (12–12).

| Service rule | Batch-1000 | Varied seed 42 |
|---|---:|---:|
| Most errors | 19/80 (23.75%) | 1/8 (12.5%) |
| First error | 20/80 (25%) | 3/8 (37.5%) |
| Most non-dependency errors | 19/80 (23.75%) | 1/8 (12.5%) |

These are whole-run diagnostics on different samples. Keep the held-out
RCA benchmark unchanged. For training, generate fresh runs and check count
distributions by scenario and service before treating counts as a safe feature.

### Batch 5000 leakage check

The indexed 100 runs include 20 baselines and 80 faults. The leakage
checker passed. Most errors, first error and most non-dependency errors
each identified 24/80 roots (30%). Roots were payment-service 31,
order-service 28 and user-service 21. The noisiest baseline had 50
occurrences including metadata.count. Five faults were at or below that
level (5013, 5034, 5039, 5060, 5092). Counting persisted rows instead,
eight faults had at most the baseline maximum of 34 rows. None of the
three stop conditions fired. All 100 runs, including weak faults, are
held out exclusively in test_b.

## Change correlation check

The runner posts one deploy at the exact fault start for bad_config_deploy.
Each other run, including baselines, independently schedules one harmless
deploy with probability 0.30, using a seed-specific random stream for
timing and service. Both use POST /api/changes with the same neutral
payload shape. changes.jsonl contains the SQLite rows (UTC timestamps).
After the queue drains, incidents.jsonl includes suspect_changes from
the API's correlation query. In this stack orders depend on users and
payment quotes, and payments depend on orders.

```sh
backend/.venv/bin/python datagen/run_batch.py --runs 20 --duration 120 --seed 7000 --jobs 5 --output datasets/generated/change-check-7000
backend/.venv/bin/python datagen/change_check.py datasets/generated/change-check-7000
backend/.venv/bin/python datagen/leakage_check.py datasets/generated/change-check-7000
```

Use a fresh output directory. In 20 indexed runs (16 faults, four clean),
the real deploy was first for the first incident on the affected service
opening during the fault in **2/2** bad_config_deploy runs (7001, 7003).
A missing incident counts as a miss. Three of the other 18 runs sampled
a harmless deploy. **3/3** appeared in at least one incident's suspects
(7010 baseline, 7011 clock skew, 7018 dependency 5xx), or **3/18** of
eligible runs. Count each deploy once. The 60-minute lookback spans the
entire two-minute run, and each stack has at most one change. This tests
temporal matching, with no evidence of discrimination among competing
changes. Leakage checks passed. Most errors and most non-dependency
errors each identified 5/16 roots, and first error identified 4/16.

### Balanced change check

Run from the repository root with the trusted local ranker installed and
a fresh output directory.

```sh
PYTHONPATH=backend backend/.venv/bin/python datagen/run_batch.py --balanced-changes --runs 20 --duration 60 --seed 7100 --jobs 4 --output datasets/generated/balanced-changes-7100
backend/.venv/bin/python datagen/change_check.py datasets/generated/balanced-changes-7100 --balanced
```

The balanced plan uses ten consecutive bad_config_deploy seeds. It cycles
through the eight other fault scenarios using the first ten later seeds
whose existing harmless deploy schedule falls before 17% of the run.
Fault injection begins at 18% or later. Selection is independent of the
target service, observed errors and ranker predictions. The checker
validates the actual timestamps, unique run IDs and group sizes. It
requires the deploy to precede each control fault, and to coincide with
the injected change on the true service in treated runs. After ingestion
drains, the frozen event-only model scores each incident on its recorded
events. This does not change the product's ranker setting or train a model.

## Feedback training cases

[Resolution feedback](FEEDBACK.md) writes one private directory per
incident under `datasets/feedback/<incident_id>/` (backend FEEDBACK_PATH).
Keep these local and out of version control. labels.json uses the shared
schema with source feedback, scenario resolved_incident and placeholder
seed 0. First seen and resolution bound the estimated fault interval
(extended past the last event if needed). These are observational proxies.
events.jsonl and metrics.jsonl contain persisted candidate-service events
and request windows starting from 120 seconds before first seen through
last seen inclusive. This includes the detector baseline. Missing or expired
windows are omitted. incidents.jsonl describes those incidents and
candidates.json preserves candidates without events.

Run `backend/.venv/bin/python scripts/add-feedback-to-training.py` from
the repository root to rebuild datasets/splits-feedback.json using the
default export directory. Only train gains incident UUIDs. Validation,
test and test_b stay as in splits-v3.json. Overlapping IDs fail the build.
With the ranker training prerequisites installed, use
`backend/.venv/bin/python -m training.ranker.train --with-feedback` to
opt in. Resolving an incident never retrains a model automatically.


## Live request check

Run `backend/.venv/bin/python datagen/check_metrics.py` to launch three
40-second scenarios in temporary directories. After setup, the authenticated
development control route synchronizes window starts across services.
live_metrics.jsonl captures the database rows. metrics.jsonl is independently
calculated from access logs. The check compares every expected window by
service and UTC start, with absolute tolerance 0.000001. Only complete
10-second windows are sent live. Partial final windows in other runs
remain available in the log-derived export.
