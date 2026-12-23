# Calibrated Astronomy Shop trial

Use a disposable [OpenTelemetry Demo](https://opentelemetry.io/docs/demo/docker-deployment/)
checkout, a fresh OpsGuard database and synthetic traffic only. The
[flagd UI](https://github.com/open-telemetry/opentelemetry-demo/blob/0ebfeb51d756a858415e7dd60781b32c23e5ef74/src/flagd-ui/README.md)
replaces its entire configuration on writes. Disable its scheduler and
keep the demo private. Use a single operator. The trial resets every flag
with an off variant, including flags outside the campaign.

Allocate **at least 8 GB to Docker Desktop** for full mode with Kafka.
Below 8 GB use minimal mode, which excludes Kafka, accounting, fraud
detection and kafkaQueueProblems. Check Docker's allocation, not the
Mac's total RAM. Keep the Mac plugged in and the lid open. The full plan
takes about seven hours plus 30 minutes of calibration and any recovery waits.

## Start a dedicated trial

Run these blocks in the same macOS Terminal (zsh or bash) from the OpsGuard
repository root with the [backend environment](../../docs/SETUP_GUIDE.md)
installed. Keep this Terminal open for resume. The demo Collector uses
host.docker.internal to reach the host on Docker Desktop.

```sh
export OPSGUARD_ROOT="$PWD"
source deploy/otel-demo/trial.env.sh
trial="$PWD/datasets/otel-demo/full-42"
mkdir -p "$trial"
export DATABASE_URL="sqlite:///$trial/trial.db"
export INCIDENT_WEBHOOK_TOKEN="$(openssl rand -hex 32)"
export REDACTION_SALT="$(openssl rand -hex 32)"
export OPSGUARD_ENDPOINT=http://host.docker.internal:58000
export OPSGUARD_EMAIL=trial@example.org
export OPSGUARD_PASSWORD="$(openssl rand -hex 24)"
deploy/otel-demo/register.sh
(cd backend && printf '%s\n' "$OPSGUARD_PASSWORD" |
  .venv/bin/python -m app.users_cli create "$OPSGUARD_EMAIL" --role viewer --password-stdin)
backend/.venv/bin/python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 58000 >"$trial/api.log" 2>&1 &
api_pid=$!
```

For create and reset-password, `--password-stdin` reads one line from
a pipe or file and refuses terminal input. Never pass the password as a
command argument. Omit the flag for interactive entry and confirmation.

Registration installs service names and dependencies only. Do not reuse
the uncalibrated smoke database. Use one backend writer. The trial shell
exports compressed burn pairs of 120/60 and 240/120 seconds, a 30-second
recovery hold, and SLO_OUTAGE_ALERTS_ONLY=true. In this mode outages close
when all linked alerts recover. Incident records retain their own status.
The setting defaults to false in the application and Compose. Production keeps its original windows and requires every member to resolve.
The trial also sets LOCUST_USERS=25 to give low-volume services more traffic.

## Connect the demo

The light overlay keeps Locust HTTP traffic and disables browser traffic
in both modes. On an 8 GB Mac, browser traffic overloaded the demo during
warm-up. Recommendation failed 89.5% of requests and frontend calls to
product-catalog hit two-second deadlines.

The commands select full or minimal using Docker's reported memory.
The base Compose file loads the extras snippet. The overlay passes
the endpoint and bearer token to the Collector. Keep local secrets out
of source control. Do not share rendered Compose configuration.

```sh
demo="$(mktemp -d)/opentelemetry-demo"
git clone https://github.com/open-telemetry/opentelemetry-demo.git "$demo"
cd "$demo"
git checkout 0ebfeb51d756a858415e7dd60781b32c23e5ef74
cp "$OPSGUARD_ROOT/deploy/otel-demo/otelcol-config-extras.yml" src/otel-collector/
layers=(-f compose.yaml)
trial_flags=(paymentFailure cartFailure productCatalogFailure adHighCpu emailMemoryLeak recommendationCacheFailure)
if [ "$(docker info --format '{{.MemTotal}}')" -ge 8000000000 ]; then
  layers+=(-f compose.full.yaml)
  trial_flags+=(kafkaQueueProblems)
fi
layers+=(-f "$OPSGUARD_ROOT/deploy/otel-demo/compose.otel.yaml")
layers+=(-f "$OPSGUARD_ROOT/deploy/otel-demo/compose.light.yaml")
start_demo() {
  docker compose "${layers[@]}" up -d --wait || echo "Checking startup failures"
  docker compose "${layers[@]}" ps -a
  local unhealthy
  unhealthy=$(docker compose "${layers[@]}" ps -q |
    xargs docker inspect --format '{{if .State.Health}}{{if eq .State.Health.Status "unhealthy"}}{{.Name}}{{end}}{{end}}' |
    sed -n 's|^/||p')
  if [ -n "$unhealthy" ]; then
    printf 'Restarting unhealthy containers\n%s\n' "$unhealthy"
    printf '%s\n' "$unhealthy" | xargs docker restart || return 1
  fi
  docker compose "${layers[@]}" up -d --wait --wait-timeout 180 || return 1
  docker compose "${layers[@]}" ps -a
}
start_demo
```

Continue only after the final wait succeeds and every service is healthy
(or running for services without health checks). If product-catalog or
another service stays unhealthy, inspect its Compose logs, fix the cause
and rerun `start_demo` from the demo checkout before calibrating.

```sh
cd "$OPSGUARD_ROOT"
curl -fsS http://127.0.0.1:8080/feature/api/read >/dev/null
sqlite3 "$trial/trial.db" 'select service_name,max(timestamp),sum(requests) from request_metrics group by 1'
```

Wait for regular traffic, especially payment and checkout, before calibrating.
If timestamps are stale check the Collector logs and the [OTLP contract](../../docs/INTEGRATIONS.md#otlp-span-metrics).
The [smoke measurements](../../docs/BENCHMARKS.md#calibrated-astronomy-shop-smoke)
use a shorter warm-up and minimal mode.

## Calibrate once

```sh
caffeinate -i backend/.venv/bin/python scripts/calibrate_otel_demo.py --warmup-minutes 30 --output "$trial"
cat "$trial/calibration.json"
```

The script resets flags, checks them throughout warm-up, waits for the
last flush and installs targets for observed registered services. It aborts
if fewer than 90% of expected ten-second slots have telemetry or a measured
service fails at least half its requests. Fix startup issues and repeat
calibration before collecting labels. Check unobserved names, especially
fault targets. No SLO is invented for services without samples.

The output records the UTC interval, counts, error fraction, requests per
second, estimated p95 and chosen SLOs. The latency estimate is the
request-weighted 95th percentile of window p95s. Raw request durations
are unavailable. The threshold is 125% of this estimate rounded up to
milliseconds, at least 50 ms, with a 95% latency objective. Availability
allows twice the observed error fraction (at least 1%, capped halfway
between that fraction and 100%). The per-service minimum is half the
expected requests in the shortest burn window, rounded down and clamped
to 10–100. Very sparse services may still fall short of 10 requests.

## Run or resume

```sh
caffeinate -i backend/.venv/bin/python scripts/otel_fault_campaign.py \
  --runs 35 --fault-minutes 5 --seed 42 --output "$trial" \
  --quiet-seconds 120 --gap-seconds 300 --max-wait-seconds 600 \
  --flags "${trial_flags[@]}"
```

Full mode schedules four of each fault and seven no-flag baselines. Minimal
mode distributes the 28 fault runs across six flags. An interval starts
after both a quiet period and a clear status check. Before quiet and again
before measurement the script polls GET /api/slos/status every five
seconds until both counts are zero. Both checks share the wait budget.
labels.waits.jsonl logs each check phase, including timeouts. A timeout
stops the campaign without marking the run complete. Completed labels
include wait_seconds and UTC times. The trial logs in as a viewer and
renews the session when required.

Repeat only the **run** command with the same arguments to skip completed
indices. An interrupted run repeats. Do not recalibrate or change the
schedule during resume. Ctrl-C and SIGTERM run flag cleanup. After a
network failure or hard kill verify the flags manually before continuing.

| Flag | Variant | Expected service |
| --- | --- | --- |
| paymentFailure | 100% | payment |
| cartFailure | 100% | cart |
| productCatalogFailure | on for the configured product | product-catalog |
| adHighCpu | on | ad |
| emailMemoryLeak | 10x | email |
| recommendationCacheFailure | on | recommendation |
| kafkaQueueProblems | 3sec | fraud-detection |

## Score and stop

Wait for the last export. Use the [offline RCA prerequisites](../../docs/BENCHMARKS.md#reproduce-the-frozen-evaluation)
including the v3 training cases and frozen model. Run from the same shell.

```sh
backend/.venv/bin/python -m pip install -r datasets/requirements-rca.txt
HF_HUB_OFFLINE=1 backend/.venv/bin/python scripts/evaluate_otel_demo.py --seed 42 --labels "$trial/labels.jsonl"
(cd "$demo" && docker compose "${layers[@]}" down)
kill "$api_pid"
unset OPSGUARD_PASSWORD INCIDENT_WEBHOOK_TOKEN REDACTION_SALT
```
