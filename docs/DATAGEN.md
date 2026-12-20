# Incident dataset contract

[Runner and reproduction commands](../datagen/README.md) · [Draft 7 schema](../datasets/labels.schema.json)

One directory under `datasets/generated/<run_id>/` represents one independent stack. Use `run_id` as the split unit to keep related evidence together. Use the JSON label as ground truth. Avoid feeding the label or CSV columns into a classifier.

* `labels.json` requires every schema field. Sources are datagen, rcaeval, lemma, loghub and feedback. Scenario names are open for other sources. For baseline, category is none and both cause fields and both timestamps are null. Otherwise use a non-none category, service and component strings, and increasing RFC 3339 timestamps. The validator checks ordering after schema validation. The start is inclusive and end exclusive. For a broken link, service identifies the upstream target and component identifies the link. Seed is an integer and notes is a string.
* `index.csv` uses the same fields with empty cells for nulls. Entries point to completed batch runs. UUIDs distinguish repeated seeds.
* `events.jsonl` contains persisted incident_events rows with service_name and decoded metadata. Join incident_id to id in `incidents.jsonl`, the final incident snapshots from the isolated database. SQLite datetime strings are UTC. The normal publisher may combine repeats, so use metadata.count for occurrence totals. Empty files are expected on clean baselines.
* `monitor_checks.jsonl` contains OpsGuard monitor state per check attempted within the load window. Checks go directly to /health every second, bypassing the proxy. An isolated link can fail while health remains green.
* `metrics.jsonl` groups completed business requests by service_name and UTC bucket start timestamp. Each bucket spans seconds (10 except a partial final bucket). requests includes downstream calls. request_rate is requests per second and error_rate is the fraction with HTTP status at least 400. p50_ms and p95_ms are nearest-rank response times in milliseconds. Idle buckets have zero rates and null latencies. Health, setup and control requests are excluded.

## Local demo API

Payment accepts POST /quote with the same positive integer amount_cents as /payments and returns data.total_cents including the fee. Setting PAYMENT_QUOTE_URL on orders enables this check before saving an order.

POST /simulate/window/{name} needs NODE_ENV=development, ENABLE_FAULT_INJECTION=true and a configured FAULT_CONTROL_TOKEN as a bearer token. The runner supplies a temporary token. Use a service fault name from the runner table or off to clear it. The response contains timestamp at the transition. Proxy faults operate outside this route. Existing single-request simulations remain available under their original gates.
