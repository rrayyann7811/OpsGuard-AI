# Incident event contract

POST to `/api/incidents/events` with a bearer token. An absent `schema_version`
selects v1. Send the string `"2"` for [v2](../services/incident-event.v2.schema.json).
Both versions use the same authentication, 32 KiB body limit, deduplication
and event ID retry rules.

## Admission and persistence

Both versions accept the same bearer token. A successful single POST returns
HTTP 202 and `{"status":"accepted","event_id":"<uuid>"}` once validated and
queued. Use `POST /api/incidents/events?wait=true` for the original HTTP 200
`{"duplicate":false,"incident":{...}}` response after commit. A retry of a
committed ID has `duplicate: true` and leaves the occurrence count unchanged.
If a waiting request loses its connection or returns 503, retry the same ID.

`POST /api/incidents/events/batch` accepts a JSON array of 1–500 events or an
object containing that array under `events`. V1 and v2 can be mixed. The
response preserves input order. For example, a valid event followed by an
invalid one returns HTTP 202 with these results.

```json
{"results":[{"event_id":"f4ddabe6-7879-4c65-b6ba-e922ef41dbfd","status":202},{"status":422}]}
```

Each item has status 202 (queued), 422 (invalid or unregistered), 413
(over 32 KiB compact JSON) or 429 (queue full). Inspect every result, even
on HTTP 202. A full queue returns HTTP 429 for single requests or fully
backpressured batches. Any 429 includes `Retry-After: 1` on the response.
Retry only transient failures with unchanged IDs. The entire batch body, including
JSON framing and whitespace, is limited to 2 MiB (2,097,152 bytes) by default.
Set `INGEST_BATCH_MAX_BYTES` to change it. Larger requests return HTTP 413
before any events are queued. Split them into smaller batches. Malformed
envelopes fail with 422. Authentication applies to the entire request.

| Setting | Default | Meaning |
| --- | ---: | --- |
| INGEST_QUEUE_SIZE | 10000 | Waiting event envelopes per backend process |
| INGEST_BATCH_SIZE | 200 | Maximum envelopes per database transaction |
| INGEST_BATCH_MAX_WAIT_MS | 50 | Collection window measured from the first queued item |
| INGEST_SHUTDOWN_TIMEOUT_SECONDS | 10 | Grace period for draining the writer |
| POOL_SIZE | 5 | Persistent SQLAlchemy connections |
| MAX_OVERFLOW | 10 | Additional temporary connections |

One writer owns grouping and database writes. It preserves arrival order,
uses admission time for the deduplication window and retries temporary
database failures with bounded backoff. SQLite uses WAL and synchronous
NORMAL. Run one application worker per database and template directory.

`GET /api/health` includes an `ingest` object. `queue_depth` excludes a batch
already being processed. Process-lifetime counters track admitted envelopes
(`accepted`), committed unique records (`written`), duplicate deliveries
(`duplicates`) and rejected, dropped or unconfirmed envelopes (`dropped`).
`last_batch_ms` measures the last successful batch write, including retries.
These are envelope counts. Sum incident occurrence counts for original errors.

HTTP 202 acknowledges an in-memory queue. It does not guarantee durable
storage. An abrupt process loss can lose queued events. The writer logs
failed batches and reports unconfirmed writes if the shutdown grace period
expires. A database operation already in progress may still commit. Retain
producer IDs for safe retries.

## V2 events

```json
{
  "schema_version": "2",
  "service_name": "hdfs",
  "event_id": "f4ddabe6-7879-4c65-b6ba-e922ef41dbfd",
  "timestamp": "2026-12-19T10:30:00Z",
  "error_type": "DataNode",
  "error_message": "Block recovery failed",
  "level": "FATAL",
  "source": "syslog",
  "attributes": { "attempts": 3, "retryable": false },
  "count": 12
}
```

Keep the v1 event ID, timestamp, error type and message constraints. The
service name must match `^[a-z0-9][a-z0-9._-]{0,62}$`. Omit or send null for
unknown `stack_trace`, `http_status`, `endpoint`, `request_id` and `duration_ms`.
Missing HTTP data appears as null in event history and incident details.

Supply `severity` or a recognized raw `level`. The server maps levels
case-insensitively and rejects conflicting values with 422. Other raw levels
can accompany explicit severity.

| Raw level | Severity | Initial incident priority |
| --- | --- | --- |
| FATAL, CRITICAL, EMERG, ALERT | critical | critical |
| ERROR, SEVERE | error | high |
| WARN, WARNING | warning | medium |

- `source` accepts app, syslog, k8s, otel or other (default).
- `attributes` accepts up to 32 keys of at most 64 characters each. Values
  are strings, finite numbers or booleans up to 512 characters. Sensitive
  credential keys have their values redacted. Do not send secrets.
- `count` is an integer from 1 through 1,000,000 and defaults to 1. A delivery
  adds its count once to incident occurrences. History contains one row per
  unique event ID. Any critical event or HTTP 503/504 promotes the incident
  to critical for the rest of its lifetime.

## Service registry and upgrades

On startup the local backend seeds missing demo rows from the configured
service URLs. The SQLite upgrade preserves existing incidents and events
while making HTTP fields nullable. Back up the database and template state
before upgrading.

With `AUTO_REGISTER_SERVICES=true` (default), the first accepted v2 event
creates a service with its name as display name and no URL or source root.
Set it to false to reject unknown services with 422. Operators can use the [service registry CLI and protected PATCH endpoint](ARCHITECTURE.md#service-registry-management) to configure the `services` table. Its columns are `name`, `display_name`,
`base_url`, `source_root` and `created_at` (UTC). Event payloads cannot
configure monitoring or source access.

The monitor refreshes the registry each tick and polls only configured URLs.
`GET /api/services` includes display names, monitoring configuration status
(`monitored`), health and incident totals. It omits source paths and URLs.
A source root may be any approved subdirectory relative to `AGENT_PROJECT_ROOT`.
The seeded demos at their original paths also share the demo fixture and
shared-code directories. A null root permits no source files.
See [investigation source evidence](ARCHITECTURE.md#investigation-source-evidence)
for suffixes, stack handling and path restrictions.
The stateless hosted API uses the seed names, while the offline public demo
derives services from its synthetic records.

## V1 events

The Phase 2 envelope and [`services/incident-event.schema.json`](../services/incident-event.schema.json) are unchanged. Producers are validated against that actual JSON Schema with Ajv/formats tests; FastAPI validates the same fields with Pydantic. No field is silently dropped.

| Required field | Meaning |
| --- | --- |
| event_id | UUID v4, unique delivery identity; retries reuse it |
| service_name | user-service, order-service, payment-service |
| timestamp | Timezone-aware source timestamp, stored/canonicalized as UTC |
| severity | warning or error, preserved on event evidence |
| error_type | Nonblank classification, maximum 128 characters |
| error_message | Nonblank safe description, maximum 4096 characters |
| stack_trace | String up to 16384 characters, or null |
| http_status | Integer 400–599 |
| request_id | Server-generated UUID v4 for request correlation |
| endpoint | Route template starting with /, maximum 512 characters |
| duration_ms | Finite nonnegative number, at most 86400000 |

FastAPI operational limits supplement the original schema: request body at most 32 KiB, bounded strings/duration, nonblank classification/message, UUID v4 identities. Current producers meet them. Extras and malformed input return 422 without echoing submitted values; oversized bodies return 413. HTTP authentication uses `Authorization: Bearer <INCIDENT_WEBHOOK_TOKEN>`. Empty backend token disables ingestion with 503; missing/wrong credentials return 401.

### Redaction before grouping and storage

The backend scans messages, error types, stack traces, endpoints and v2
attribute values. It drops endpoint query strings and fragments after scanning.
It replaces IPv4 and IPv6 addresses, MAC addresses, JWTs, AWS access key IDs,
common API tokens, email addresses and Luhn-valid card candidates with typed
tokens such as `<ip:8ad329ff103beaae>`. Addresses with ports retain a
`:<port>` marker. A numeric card attribute becomes a string. Generic
credentials, URL userinfo and unrecognized values under credential keys
remain suppressed. Never send credentials or raw request bodies.

Each token contains the first 16 hexadecimal characters of HMAC-SHA256 over
the type and normalized value. Template grouping removes the digest before
matching messages, frames, routes and error types. Repeated values remain
correlatable in stored evidence. Treat this as pseudonymous data. Format
detection can miss secrets and Luhn-valid numeric identifiers can match cards.

Card candidates must also match one of these issuer ranges after removing
spaces and hyphens. HDFS block IDs prefixed with `blk_` or `blk_-` are excluded.

| Issuer | Prefix | Digits |
| --- | --- | --- |
| Visa | 4 | 13, 16, 19 |
| Mastercard | 51–55 or 2221–2720 | 16 |
| Amex | 34 or 37 | 15 |
| Discover | 6011, 644–649 or 65 | 16–19 |

Set `REDACTION_SALT` to a strong random secret shared across backend processes
and restarts within one deployment. Both entry points refuse startup with
`ENVIRONMENT=production` if it is missing or blank. Development falls back to
a random per-process key and logs a warning. Rotation changes future tokens.
Previously stored evidence is unchanged.

#### Backfill historical incidents

From `backend/` with the backend environment activated, use the deployment's
`DATABASE_URL` and `REDACTION_SALT`. Back up the database and pause ingestion
for a consistent scan. Review the dry-run counts before applying changes.

```sh
python -m app.redaction_backfill --dry-run
python -m app.redaction_backfill --apply
```

Both modes print only scanned and changed row counts per table. Dry-run
does not write. Apply commits each batch of up to 500 rows independently.
After an interruption, rerun with the same salt. Existing tokens stay intact,
including false positives whose original values cannot be recovered.

The command scans incident `error_message`, `stack_trace` and `endpoint`,
plus event `message` and nested `evidence` (the `metadata` JSON column).
It removes endpoint queries and fragments and leaves incident signatures,
templates and group membership unchanged.

Incident severity maps warning → medium, error → high, with 503/504 → critical. Source severity remains intact in each event. A successful webhook delivery never resolves an incident.

## Publication

`createApp(service, { publish })` retains the Phase 2 injection point and stdout event adapter. Setting INCIDENT_INGESTION_URL enables an additional HTTP transport; INCIDENT_WEBHOOK_TOKEN is required. Without a URL, services still generate local JSON event logs. A safe PublicationFailure log indicates unsuccessful remote delivery.

Local logging and injected callbacks still receive individual v1 events.
The optional HTTP publisher appends `/batch` to the configured events URL.
Within each fixed `AGGREGATE_MS` window (default 1000, zero for immediate
delivery), it groups by service, error type, masked message and endpoint.
It sends a v2 representative with the first event ID and request evidence,
sums `count` and retains critical severity. A batch flushes early at 500 groups
or before a count would exceed 1,000,000. Only the representative request
appears in remote history. The service flushes outstanding groups on shutdown.

At most 16 batches are in flight by default. Each has a five-second overall
deadline including collection, up to four 500 ms HTTP attempts, and full
jitter from zero to the smaller of two seconds and 100 ms doubled per retry.
Network failures, 429 and 5xx can retry. The publisher respects Retry-After
and never follows redirects. Lost receipts can lead to repeat delivery of
the same IDs. Expiry or saturation can lose events. There is no disk spool.

When the HTTP publisher is configured, service `GET /health` reports
`data.publisher` counters. `sent` counts acknowledged occurrences, `dropped`
counts unconfirmed or rejected occurrences, and `aggregated` counts occurrences
folded into another message. The latter overlaps the first two counters.

For direct macOS processes use `http://127.0.0.1:8000/api/incidents/events`. For Docker Desktop against FastAPI on the Mac, configure `http://host.docker.internal:8000/api/incidents/events` and ensure the host API bind/firewall permits the container route. For a backend on a Compose network, configure its actual DNS name. There is no hardcoded container hostname and no backend container is added in this phase.

## Deduplication

In legacy mode FastAPI generates SHA-256 over service, lowercased error type, normalized message, endpoint, HTTP status and first relevant stack frame. Messages collapse whitespace and replace UUIDs; ordinary numeric evidence remains significant. Stack checkout prefixes and line/column numbers are excluded, and node internal/dependency frames are ignored. This groups related call-site errors while preserving different services, operations and substantive evidence. Stack changes can intentionally split groups.

A configurable DEDUP_WINDOW_SECONDS (default 300, bounded 1–86400) uses the latest received event time. Only OPEN/INVESTIGATING incidents qualify. Source timestamps determine first_seen/last_seen through min/max and can arrive out of order. `last_received_at` tracks receipt separately from `updated_at` status changes. The initial incident preserves its first error evidence; each occurrence retains its own evidence in event history.

A unique event_id prevents reinsertions and count inflation, even if the incident is later resolved. The first accepted payload wins for a reused event ID. SQLite BEGIN IMMEDIATE serializes ingestion transactions; incident and event updates commit together. Matching events outside the window or after resolution create a new OPEN incident. Explicit reopening uses the restricted management API and never happens implicitly.

## Template grouping and recurrence

`GROUPING_MODE=template` (default) groups redacted, variable-masked messages
with a Drain3 miner per service. The signature includes the service, casefolded
error type, cluster ID, normalized endpoint and top application frame.
`GROUPING_MODE=legacy` retains the prior signature including HTTP status.
Grouping mode changes do not rewrite historical signatures.

Incident responses include nullable `template` and `recurrence_of`. The latter
identifies the previous incident with this signature when a new incident is
created after resolution or expiry. Existing rows get nulls on startup.

Template state is per process until it moves into the database. Use **one
writer** per database and state directory. The lock only coordinates threads
in that process. Set `TEMPLATE_STATE_PATH` to a private persistent directory.
For file-backed SQLite it defaults to `<sqlite database>.templates`. For
other database engines template mode refuses startup without an explicit path.
In-memory SQLite without a path uses transient state.

Each new service miner adds a random epoch to the signature. Its epoch and
Drain3 snapshot are written together. A missing or empty snapshot at startup
gets a fresh epoch so reused cluster numbers cannot match old incidents.
Pre-epoch files retain the original signature format. Changes in message
masking can still create new clusters. Keep snapshots and database backups
together, restore them together and only load trusted snapshots.

## Request metrics

The [OTLP metrics adapter](INTEGRATIONS.md#otlp-span-metrics) writes the same windows from spanmetrics delta exports.

Local services with INCIDENT_INGESTION_URL and INCIDENT_WEBHOOK_TOKEN
send completed windows to POST /api/metrics on the ingestion origin.
Use application/json and the incident webhook bearer token. Hosted
read-only mode rejects writes. Send an array of 1–100 objects within
32 KiB. A valid batch returns HTTP 200 with a results array containing
one status 202 per input. Invalid batches fail together. For example,

```json
[{"service_name":"order-service","timestamp":"2026-12-22T10:00:00Z","seconds":10,"requests":20,"count_4xx":1,"count_5xx":2,"request_rate":2,"error_rate":0.15,"p50_ms":7,"p95_ms":92}]
```

The timestamp is the inclusive UTC window start. Each process counts
completed requests, including downstream calls, excluding health and
simulation routes. Latencies use nearest rank. Idle windows have zero
rates and null percentiles. The overall error rate counts both error
classes. The detector uses the 5xx count, falling back to event counts
for historical data. Delivery uses bounded retries. Shutdown drains
completed windows and discards the partial window.

The request_metrics primary key is service_name and timestamp. The
first write wins on replay. Use one publisher per service name because
this format has no replica identifier. Cleanup runs at startup and
hourly. METRICS_RETENTION_DAYS defaults to 7 and accepts 1–3650.
Cleanup applies to the database. Previously exported feedback files
have a separate lifecycle.

## Optional predicted root cause

GET /api/incidents/{incident_id} omits incident.root_cause_prediction
by default. To enable metric-backed predictions, install the backend RAG
dependencies and datasets/requirements-rca.txt, provision a trusted
models/root-cause.joblib, cached base MiniLM and the frozen v3 training
cases (batch-1000, batch-3000 and RCAEval). Run the
[parity check](BENCHMARKS.md#live-request-metrics-and-ranker-parity)
with the test fixtures. Once parity holds, set ROOT_CAUSE_RANKER_ENABLED=true
and restart the backend. The first metric-backed prediction builds a
process-local hybrid search index from training faults only. Allow for
model loading time. The field is null if inference is unavailable.

```json
{
  "label": "predicted",
  "evidence": "events_and_metrics",
  "services": [{"service_name": "payment-service", "confidence": 0.64}],
  "category": "network",
  "confidence": 0.55
}
```

Up to three candidates are ordered by decreasing independent confidence.
The outer confidence belongs to the category. All scores are uncalibrated
estimates in [0,1]. The backend reads candidate-service events and
stored window starts from 120 seconds before first_seen through last_seen
inclusive. It separates demo services from registered non-demo services.
When metrics exist, the simple detector requires two earlier observations.
No detection yields null. A completed window may arrive after the first
detail request. With no stored windows, events_only uses at most 2,000
recent events from the last 120 seconds and zero-fills missing signals.
This read-only prediction leaves event payloads and incident status unchanged.

## Suspect changes

Incident list and detail, status edits and committed event responses
include a `suspect_changes` array ordered by descending score, then recency. The current registry and
the incident's first event time determine matches at read time. See
[change ingestion and correlation](INTEGRATIONS.md) for fields and
lookback rules. No event input fields or asynchronous acknowledgements
changed.
