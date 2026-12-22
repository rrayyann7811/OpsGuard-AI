# Astronomy Shop trial

Run only against an isolated [OpenTelemetry Demo](https://opentelemetry.io/docs/demo/docker-deployment/).
This changes running application behaviour. Use a fresh database, synthetic traffic,
a disposable demo checkout and one operator. Leave the flag scheduler and other
faults off. The [flagd UI API](https://github.com/open-telemetry/opentelemetry-demo/blob/0ebfeb51d756a858415e7dd60781b32c23e5ef74/src/flagd-ui/README.md)
replaces the whole document on writes. Keep its HTTP port private.

## Start OpsGuard

From the OpsGuard repository root, use the [backend environment](../../docs/SETUP_GUIDE.md)
and a new local database. These commands assume Docker Desktop with access
to the host via host.docker.internal. On Linux, use a private network address
reachable from the Collector. Use TLS between machines.

```sh
export OPSGUARD_ROOT="$PWD"
mkdir -p datasets/otel-demo
export DATABASE_URL="sqlite:///$PWD/datasets/otel-demo/trial.db"
export INCIDENT_WEBHOOK_TOKEN="$(openssl rand -hex 32)"
export REDACTION_SALT="$(openssl rand -hex 32)"
export MONITOR_ENABLED=false
export OPSGUARD_ENDPOINT=http://host.docker.internal:58000
deploy/otel-demo/register.sh
backend/.venv/bin/python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 58000 &
api_pid=$!
```

Keep this shell open. The registry script sets direct dependencies and
99.9% availability, 500 ms p95 and 99% latency targets. It overwrites
dependencies and SLOs for those names. Use a single backend writer. SLO
calculation runs independently of HTTP health polling.

## Connect the demo

Use a fresh clone without local customizations. The base Compose file includes
the extras configuration. The full overlay adds Kafka and fraud detection.
The override below passes the exporter settings only to the Collector.
The extra pipelines share the OTLP receiver without replacing upstream arrays.

```sh
demo="$(mktemp -d)/opentelemetry-demo"
git clone https://github.com/open-telemetry/opentelemetry-demo.git "$demo"
cd "$demo"
git checkout 0ebfeb51d756a858415e7dd60781b32c23e5ef74
cp "$OPSGUARD_ROOT/deploy/otel-demo/otelcol-config-extras.yml" src/otel-collector/
docker compose -f compose.yaml -f compose.full.yaml -f "$OPSGUARD_ROOT/deploy/otel-demo/compose.otel.yaml" up -d --wait
cd "$OPSGUARD_ROOT"
curl -fsS http://127.0.0.1:8080/feature/api/read >/dev/null
sqlite3 datasets/otel-demo/trial.db 'select service_name,max(timestamp),sum(requests) from request_metrics group by 1'
```

Wait for load-generator traffic and at least several fresh windows before
proceeding. Check Collector logs if the query is empty. The backend should
receive successful POSTs to /v1/logs and /v1/metrics. See the
[spanmetrics contract](../../docs/INTEGRATIONS.md#otlp-span-metrics).

## Run the campaign

```sh
python3 scripts/otel_fault_campaign.py --runs 35 --fault-minutes 5 --seed 42 --output datasets/otel-demo/labels.jsonl
```

The default plan shuffles four runs of each flag and seven baselines.
Each has 120 seconds of quiet traffic before the five-minute measurement.
The gap is 300 seconds between runs. Allow about seven hours. The quiet
period does not reset alert recovery, data caches or memory usage.
Use a new output path for a new experiment. A directory argument to
`--output` writes labels.jsonl inside it. Completed runs append UTC
intervals to the ignored JSONL file. A null flag denotes a baseline.

| Flag | Variant | Expected service |
| --- | --- | --- |
| paymentFailure | 100% | payment |
| cartFailure | 100% | cart |
| productCatalogFailure | on for the configured product | product-catalog |
| adHighCpu | on | ad |
| emailMemoryLeak | 10x | email |
| recommendationCacheFailure | on | recommendation |
| kafkaQueueProblems | 3sec | fraud-detection |

The campaign reads /feature/api/read, edits the variant as the UI does,
POSTs the configuration under data to /feature/api/write, then checks
the readback. The catalog flag uses the matching branch of its targeting
rule. After interruption verify that all flags are off, especially after
network failure or a hard kill. Flag activation does not guarantee a request
exercised the affected path.

For a shorter check without Kafka, omit compose.full.yaml and run
`python3 scripts/otel_fault_campaign.py --runs 3 --flags paymentFailure cartFailure --seed 44 --fault-minutes 1 --quiet-seconds 60 --gap-seconds 30 --output datasets/otel-demo/smoke.jsonl`.
For the smoke evaluation use `--seed 44 --labels datasets/otel-demo/smoke.jsonl`.
Use a separate database for the full trial.

## Score and stop

Wait for the last export. The evaluator uses the backend database URL from
the environment or --database-url. Run it with the same offline dependencies,
base MiniLM cache, v3 training data and trusted root-cause.joblib as the
[frozen benchmark](../../docs/BENCHMARKS.md#reproduce-the-frozen-evaluation).
No model is downloaded or overwritten by the evaluator.

```sh
HF_HUB_OFFLINE=1 backend/.venv/bin/python scripts/evaluate_otel_demo.py --seed 42 --labels datasets/otel-demo/labels.jsonl
(cd "$demo" && docker compose -f compose.yaml -f compose.full.yaml -f "$OPSGUARD_ROOT/deploy/otel-demo/compose.otel.yaml" down)
kill "$api_pid"
```

Read [the trial protocol and results](../../docs/BENCHMARKS.md#opentelemetry-demo-trial)
before comparing the scores. The live dashboard ranker is optional. Offline
scoring recomputes predictions from the stored evidence.
