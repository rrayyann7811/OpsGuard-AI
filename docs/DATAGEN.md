# Incident dataset contract

[Runner and reproduction commands](../datagen/README.md) · [Draft 7 schema](../datasets/labels.schema.json)

One directory under `datasets/generated/<run_id>/` represents one independent stack. Use `run_id` as the split unit to keep related evidence together. Use the JSON label as ground truth. Avoid feeding the label or CSV columns into a classifier.

* `labels.json` requires every schema field. Sources are datagen, rcaeval, lemma, loghub and feedback. Scenario names are open for other sources. For baseline, category is none and both cause fields and both timestamps are null. Otherwise use a non-none category, service and component strings, and increasing RFC 3339 timestamps. The validator checks ordering after schema validation. The start is inclusive and end exclusive. For a broken link, service identifies the upstream target and component identifies the link. Seed is an integer and notes is a string.
* `index.csv` uses the same fields with empty cells for nulls. Entries point to completed batch runs. UUIDs distinguish repeated seeds.
* `events.jsonl` contains persisted incident_events rows with service_name and decoded metadata. Join incident_id to id in `incidents.jsonl`, the final incident snapshots from the isolated database. SQLite datetime strings are UTC. The normal publisher may combine repeats, so use metadata.count for occurrence totals. Baseline runs include ordinary client errors and transient deadline failures.
* `monitor_checks.jsonl` contains OpsGuard monitor state per check attempted within the load window. Checks go directly to /health every second, bypassing the proxy. An isolated link can fail while health remains green.
* `metrics.jsonl` groups completed business requests by service_name and UTC bucket start timestamp. Each bucket spans seconds (10 except a partial final bucket). requests includes downstream calls. request_rate is requests per second and error_rate is the fraction with HTTP status at least 400. p50_ms and p95_ms are nearest-rank response times in milliseconds. Idle buckets have zero rates and null latencies. Health, setup and control requests are excluded.

## Local demo API

Payment accepts POST /quote with the same positive integer amount_cents as /payments and returns data.total_cents including the fee. Setting PAYMENT_QUOTE_URL on orders enables this check before saving an order.

POST /simulate/window/{name} needs NODE_ENV=development, ENABLE_FAULT_INJECTION=true and a configured FAULT_CONTROL_TOKEN as a bearer token. The runner supplies a temporary token. The runner also sets STORE_PORT, PEER_URL and PEER_SIGNING_KEY for the development runtime. Use bad_config_deploy, clock_skew, expired_credentials, memory_leak or cpu_saturation, or off to clear state. The leak accepts an interval in milliseconds for allocating each MiB. Its end is the first successful health probe after restart. The response contains timestamp at the transition. The runner controls the TCP proxy and policy availability directly. Existing single-request simulations remain available under their original gates.

## Leakage checks and root-cause evaluation

Use `backend/.venv/bin/python datagen/leakage_check.py datasets/generated/verification-42` after the verification command in the [runner guide](../datagen/README.md). The export gate and the sample test inspect error types and messages, including event metadata, for scenario and category names, camel-case variants and telltale terms. Keep labels, seeds, index rows and run paths out of model features. Use fresh seeds for held-out runs.

Score one prediction per fault run across the entire observation window, including background errors. Baselines have no culprit and are excluded from service accuracy. Count repeated occurrences using metadata.count. The first-error rule uses the earliest event timestamp, breaking ties by persisted event ID. The other two rules select the service with the most errors, either overall or after excluding types starting with `Dependency`. Break count ties by first appearance. A missing prediction counts as a miss. Since the gate disallows the category word dependency, the filtered and unfiltered counts coincide on this batch.

### Seed 42 verification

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

Later models must beat all three rules on the same held-out runs. This small check gives a provisional threshold of 37.5%. Both count rules picked order-service on every fault run. Rerun the rules on the larger evaluation set because eight faults give a noisy estimate. The separate database outage sample exercises the scenario omitted by this draw.

### Batch 1000 leakage check

The indexed batch contains 100 runs (20 baselines and 80 faults). Roots were
order-service 28, user-service 26 and payment-service 26. Across all 80 faults,
most errors got 19/80, first error 20/80 and most non-dependency errors 19/80.
Always choosing order-service gives 28/80 (35%). These are whole-batch diagnostics,
separate from the held-out scores in BENCHMARKS.md.
