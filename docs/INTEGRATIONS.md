# Change correlation

The full backend (`app.main:app`) creates the changes table and adds the
optional dependency list to existing services on startup. The separate
hosted-readonly app refuses both POST routes, even with credentials.
The timeline is available at `/changes` on the full dashboard. OpsGuard
never executes a rollback.

## GitHub setup

1. Register each target service first. Configure the backend with
   `GITHUB_REPOSITORY_SERVICES='{"example/shop":"order-service","example/auth":"user-service"}'`.
   Keys are full owner/repository names, matched case-insensitively. An
   unmapped repository is ignored. One repository maps to one service.
2. Generate a random secret, for example with `openssl rand -hex 32`.
   Store it in the backend secret store as `GITHUB_WEBHOOK_SECRET` and
   restart the backend. Missing or blank secrets leave this endpoint
   disabled (503). Use a separate secret from the incident bearer token.
3. In **Repository → Settings → Webhooks → Add webhook** enter a payload
   URL such as `https://hooks.example.org/api/integrations/github`.
   Forward only that POST route over HTTPS to the full backend. Preserve
   request bytes and GitHub headers. Keep the dashboard, incident evidence
   and other API routes private.
4. Select **application/json**, paste the same secret into **Secret**,
   leave SSL verification enabled and select **Let me select individual
   events**. Tick **Pushes**, **Releases**, **Deployments** and
   **Deployment statuses**. Leave **Active** enabled and add the webhook.
5. Check **Recent Deliveries**. A signed ping returns `ignored`. A qualifying
   delivery returns `recorded`. Redelivering a stored ID returns
   `duplicate` without another timeline entry.

OpsGuard limits the body to 1 MiB (413), verifies X-Hub-Signature-256
over the original bytes with HMAC-SHA256 and a constant-time comparison
(401 on failure), then parses JSON. X-GitHub-Delivery identifies a delivery.
The database enforces global uniqueness, including concurrent submissions.
The signature covers the body only. Protect headers and transport too.
See [GitHub signature verification](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries)
and [webhook event payloads](https://docs.github.com/en/webhooks/webhook-events-and-payloads).

Default-branch pushes use `repository.pushed_at` (Unix seconds or an
offset-aware timestamp). When absent or null, OpsGuard uses the time
the webhook reached the handler. The response preserves the optional
head commit timestamp as `authored_at` for context. Branch deletions
and non-default branches are skipped. Releases use the published action
and publication time. Deployments require explicit success. A normal
deployment creation waits for the successful deployment_status delivery,
whose creation time is used. All three are recorded as deploy candidates.
Pushes and releases can precede production rollout.

Because delivery IDs are outside the signed body, OpsGuard also checks
service, kind and case-insensitive commit SHA, or service, kind and exact
version for releases. A database uniqueness constraint on GitHub identities
protects concurrent retries. A push and later successful deployment for the
same service and SHA share a single entry. The first timestamp wins,
including for deliberate redeploys. The migration keeps historical rows
and timestamps, including any duplicates, and backfills identity keys.
It cannot recover push times for older records.

## Manual and CI changes

POST /api/changes uses the existing incident webhook bearer token.
Service, kind, version and a timestamp with UTC offset are required.
Kinds are `deploy`, `config`, `feature_flag` and `infra`. Optional fields
are commit_sha (7–64 hex characters), authored_at, author, description, HTTP(S) url,
source (default manual, github reserved) and delivery_id. Send a stable
unique ID for retries. Otherwise the backend generates one.

```sh
curl --fail http://127.0.0.1:8080/api/changes \
  -H "Authorization: Bearer $INCIDENT_WEBHOOK_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"service":"order-service","kind":"config","version":"v42","timestamp":"2026-12-21T10:00:00Z","source":"ci","delivery_id":"shop-build-42","description":"Update checkout limits","url":"https://example.org/releases/42"}'
```

Author and description pass through app.redaction before storage.
Do not send secrets in versions, URLs or identifiers. GET /api/changes
returns items newest first, total, page and page_size (default 25,
maximum 100). A viewer session suffices for reads.

## Direct service dependencies

From backend, run
`.venv/bin/python -m app.services_cli set order-service --depends-on payment-service user-service`.
Use an empty `--depends-on` to clear the list. Admins can also send
`PATCH /api/services/order-service` with the [session cookie and CSRF
header](DEPLOYMENT.md#full-api-access-contract) and this replacement list.

```json
{"depends_on":["payment-service","user-service"]}
```

GET /api/services exposes depends_on. Incident list, detail, synchronous
event responses and status edits include suspect_changes. Each read uses
the current direct dependencies and the incident service. The interval is
inclusive from first_seen minus CHANGE_LOOKBACK_MINUTES (default 60) to
first_seen. Late deliveries appear on refresh. Changes after onset are
excluded. Suspects sort by descending score, then newest timestamp and
highest database ID. The Changes timeline remains chronological.
Investigation evidence snapshots the five highest-scoring suspects as
untrusted log entries.
Completed reports remain unchanged.

The optional ranker receives minutes_since_last_change for each candidate
at first_seen, or −1 if absent within the window. Offline training uses
the detection boundary. Existing model weights ignore the new feature.

### Suspect scores

Scores are heuristics on a 0–100 scale. They are not probabilities.

| Signal | Points |
| --- | ---: |
| Change within 15 minutes of first_seen | 50 |
| Over 15 through 30 minutes | 25 |
| Older within lookback | 10 |
| Same service as the incident | +20 |
| Ranker places the service first | +30 |
| Ranker places the service second or third | +10 |
| At least three server errors in the preceding minute | −50 |

Only one time band and at most one rank bonus apply. Scores bottom out
at zero. A score of 70 or higher is `likely`, otherwise `possible`.
The API includes `score`, `label`, `service_rank` (null if unranked)
and `prior_errors`. The latter counts HTTP 5xx and non-HTTP error or
critical occurrences, including coalesced counts, from 60 seconds before
the change up to but excluding the change. It excludes client errors
and warnings. This fixed count is a proxy for elevated errors. Services
with different traffic volumes may need different thresholds.

With the optional ranker disabled or unavailable, no rank bonus applies.
The UI suggests reviewing a rollback only for a likely change on the
first-ranked service. An operator still needs to verify causality.

When the ranker predicts network, hardware or capacity with category
confidence of at least 0.60, the label is capped at possible regardless
of score. The order stays the same and the rollback note is suppressed.

## Notifications and inbound alerts

Use the full backend with the migrations through revision 0009. The hosted
read-only application and public demo do not deliver or receive alerts.
Use HTTPS at the edge. Restrict inbound routes to the intended senders.
Keep the administration dashboard private. The Compose proxy forwards
`/api/*`, `/v1/logs` and `/v1/metrics` to the backend.

### Configure the worker

1. Set `PUBLIC_URL` to the browser-facing OpsGuard origin, for example
   `https://ops.example.org`. Set up [service targets and dependencies](SLOS.md).
2. Generate a Fernet key in a private shell using
   `backend/.venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`.
   Put it in the backend secret store as `NOTIFY_SECRET_KEY`. Never commit
   it. Back it up separately from the database. One key encrypts the
   endpoint URLs, PagerDuty routing keys and signing secrets. Losing it
   prevents recovery. Replacing it requires re-encryption of stored
   credentials first. Missing or invalid keys prevent channel creation.
   With any channels present the backend checks decryption at startup,
   including disabled channels.
3. Restart the backend. Sign in as admin and open **Admin → Notification
   channels → Add channel**. Give the channel a non-sensitive name.
   Choose its type, enter credentials, review the rules and save.
   Expand the channel to **Send test**. This queues real requests to the
   saved destination. PagerDuty tests trigger a real event followed by
   a resolve. Use a sandbox integration first.
4. Review **Delivery history** for the latest 100 results. API clients
   use the admin session and CSRF header for `POST /api/admin/channels`,
   `PATCH /api/admin/channels/{id}` and `POST /api/admin/channels/{id}/test`.
   Admin-only `GET /api/admin/notifications` returns channels with final
   four-character credential hints and sanitized delivery errors. Omit
   credential fields on edits to retain them. Creation, edits and tests
   are audited. Disable a channel to pause pending work and stop new
   episodes from routing to it. Re-enabling resumes pending work.
   Finish open episodes before changing a destination or routing key.
   Pending sends use the current saved credentials.

### Receivers

* **Slack** — [Enable incoming webhooks](https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks/)
  on a Slack app, authorize it for the target channel and save its
  incoming webhook URL in `endpoint` with kind `slack`. Messages use
  Block Kit with a fallback text field.
* **Microsoft Teams** — create a Teams Workflows flow using
  [When a Teams webhook request is received](https://learn.microsoft.com/en-us/connectors/teams/).
  Choose the trigger authentication mode that accepts a URL-only POST
  if your tenant permits it. Post the received Adaptive Card to the
  chosen chat or channel. Save the complete generated URL, including
  query parameters, as `endpoint` with kind `teams`. Protect the URL as
  a bearer secret. Assign a backup owner to the workflow. Legacy Office
  365 connector URLs and tenant OAuth flows are unsupported.
* **PagerDuty** — add an [Events API v2](https://docs.pagerduty.com/developer/send-alert-event)
  integration to the target service. Choose `pagerduty` and enter the
  routing key as `secret`. OpsGuard posts to
  `https://events.pagerduty.com/v2/enqueue`. Opens and updates use
  `trigger`, closes use `resolve`. The typed ID (`alert:42` or
  `outage:42`) prevents collisions between separate tables. See **Delivery
  history** for the persisted PagerDuty key.
* **Generic webhook** — use kind `webhook`, an `endpoint` URL and an
  independent high-entropy `secret` shared with the receiver. For example,
  generate 32 random bytes encoded as hex. Use that literal string as
  the signing key. The JSON body includes id, kind, entity_id, action,
  payload and url. The signature covers the ASCII Unix timestamp followed
  immediately by the exact raw body bytes. Verify before parsing JSON.

```python
import hmac
import time

def valid(headers, body, secret):
    stamp = headers.get("X-OpsGuard-Timestamp", "")
    if not stamp.isascii() or not stamp.isdecimal() or len(stamp) > 12:
        return False
    if abs(time.time() - int(stamp)) > 300:
        return False
    mac = hmac.digest(secret.encode(), stamp.encode("ascii") + body, "sha256")
    expected = "sha256=" + mac.hex()
    return hmac.compare_digest(
        headers.get("X-OpsGuard-Signature", "").encode(), expected.encode()
    )
```

After verification, atomically deduplicate by the signed body id, which
also appears as the `Idempotency-Key` header. Return 2xx for already
processed IDs. A timestamp limits replay age but cannot prevent repeated
requests within the five-minute window. Keep clocks synchronized.

### Routing, retries and network boundaries

Rules on one channel are alternatives. Within one rule, all nonempty
filters must match the same member. Empty filters match everything.
An empty rule list disables new matches. For example, a signed webhook
can use this rule list to receive order availability alerts and any
outage involving payment.

```json
[
  {"kinds":["alert"],"objectives":["availability"],"services":["order-service"]},
  {"kinds":["outage"],"services":["payment-service"]}
]
```

Slack, Teams and generic webhooks default to all events. PagerDuty
defaults to outages and availability alerts. Recipients are selected
when routing an open. Later rule edits do not detach the corresponding
updates or resolve. Outbox history preceding channel setup is excluded.
An independent delivery row per notification and channel records attempts,
retry time, last error and terminal status. The single backend writer
routes and drains these rows every two seconds. Never run another worker
against that database.

### PagerDuty handoff

Under default rules each outage has one PagerDuty key per channel.
When the alert and outage arrive together, only the outage pages. If an
availability alert has already paged, its outage reuses the first alert
key. The outage trigger updates that incident, including after retries or
restart. Clearing one member does not send a resolve. The outage closes
the shared key when all members resolve. Chat and generic receivers keep
their individual alert and outage messages. Custom rules can exclude
outages entirely, in which case matching alerts keep their own lifecycle.

Standalone alerts still page immediately. Two previously separate pages
can predate the incident that connects them. OpsGuard cannot retract
either page. It uses the earliest key for the outage, adds no third page
and holds any other already-paged member's resolve until outage closure.
History labels these deferred resolves `held`. A later independent alert
episode after resolution uses a new key, even on the same service.

### Delivery guarantees

Open and resolve bypass throttling. Updates are limited per entity and
channel by `NOTIFY_UPDATE_MINUTES` (15, zero disables suppression).
A pending trigger holds subsequent work for that entity and channel.
Failures use exponential backoff with jitter capped at 900 seconds.
HTTP 429 pauses that channel for Retry-After (seconds or HTTP date),
capped at 15 minutes per response. The channel list and delivery history
show **Paused until** in UTC while the pause is active. Revision 0009 also
limits outstanding long pauses and pending retries to 15 minutes from upgrade.
After `NOTIFY_MAX_ATTEMPTS` (12 by default) a delivery becomes `dead`.
Inspect the receiver and credentials before any manual remediation.
Successful rows are never retried. A crash between receiver acceptance
and database commit can still repeat a request. The same idempotency
key accompanies retries. Chat systems that ignore the header may
display duplicates.

In production only HTTPS is accepted. OpsGuard resolves each receiver,
checks all returned addresses, connects to a checked numeric address,
verifies the socket peer and uses the original hostname for TLS.
No redirects or ambient proxies are used. DNS has a three-second limit,
socket operations have four-second timeouts and response handling has
a six-second watchdog. Response bodies are discarded unread. Nonpublic
addresses are blocked by default. For an intentional internal receiver set
`NOTIFY_ALLOW_CIDRS='["10.20.30.40/32"]'` on the backend. Scope this
exception narrowly. Link-local and known metadata addresses stay blocked.
Also restrict egress at the network layer.

### Rotate notification keys

1. Back up the database and old key separately. Generate a fresh Fernet
   key as above. Stop old workers and writers before changing keys.
2. Set `NOTIFY_SECRET_KEY_PREVIOUS` to the old key and `NOTIFY_SECRET_KEY`
   to the new one on all backend instances. Restart with both keys.
   [MultiFernet](https://cryptography.io/en/latest/fernet/#cryptography.fernet.MultiFernet)
   reads either key and encrypts new credentials with the primary key.
3. From `backend/` with the same database and secrets, run
   `python -m app.notify_cli rotate-key`. This rewrites all channels,
   including disabled ones, and audits each rotation in one transaction.
   If decryption fails, correct the keys and retry. No changes commit on failure.
4. After success remove `NOTIFY_SECRET_KEY_PREVIOUS`, restart and verify
   that channels load. Keep the old key secured for pre-rotation backups.

### Inbound adapters

Register services first unless automatic registration is explicitly
enabled (the default). The three event adapters accept at most 1 MiB per request and
1,000 mapped events. They use the existing v2 redaction and ingest queue.
A full queue returns 429. Wait for a successful response before considering
the batch committed. Only OTLP supports gzip. Bearer credentials belong
in the Authorization header, never the URL.

**Prometheus Alertmanager.** Configure a [webhook receiver](https://prometheus.io/docs/alerting/latest/configuration/)
and reference it from the Alertmanager routing tree. Mount the backend's
`INCIDENT_WEBHOOK_TOKEN` as a protected file in Alertmanager.

```yaml
receivers:
  - name: opsguard
    webhook_configs:
      - url: https://ops.example.org/api/integrations/alertmanager
        send_resolved: true
        http_config:
          authorization:
            type: Bearer
            credentials_file: /run/secrets/opsguard
```

With `AUTO_REGISTER_SERVICES=false`, unregistered alerts are skipped.
HTTP 200 returns counts in `accepted` and `skipped`. Both Alertmanager
and OTLP log warning messages naming the unregistered services.

Use version 4 payloads with fingerprint, startsAt, status, labels.alertname
and annotations.summary. Service comes from the label named by
`ALERTMANAGER_SERVICE_LABEL` (default `service`), falling back to `job`.
The fingerprint and status are deduplicated within a service and start
time, allowing genuine recurrences. Keep startsAt consistent on recovery.
A matching recovery appends timeline evidence without resolving the
incident. Recoveries without retained firing evidence are ignored.
Deduplication and correlation rely on retained event history.

**Sentry.** Create a [Sentry integration platform webhook](https://docs.sentry.io/integrations/integration-platform/webhooks/)
at `https://ops.example.org/api/integrations/sentry`, enable issue or alert
subscriptions and set the backend's `SENTRY_CLIENT_SECRET` to the integration
client secret. Preserve the exact POST bytes and `Sentry-Hook-Signature`
header. Requests are authenticated by raw-body HMAC-SHA256 before decoding.
Map project slugs or numeric project IDs with
`SENTRY_PROJECT_SERVICES='{"checkout":"order-service","478":"order-service"}'`.
Otherwise the project identifier is the service name. Issue metadata and
event exceptions supply the error type, message and available stack frames.

**OpenTelemetry.** Configure an [OTLP/HTTP](https://opentelemetry.io/docs/specs/otlp/)
log exporter targeting `https://ops.example.org/v1/logs`. Use protobuf
(`application/x-protobuf`) or OTLP JSON (`application/json`). For a Collector
exporter that supports these settings, use the following configuration
and add `otlphttp/opsguard` to the logs pipeline.

```yaml
exporters:
  otlphttp/opsguard:
    logs_endpoint: https://ops.example.org/v1/logs
    compression: gzip
    headers:
      Authorization: "Bearer ${env:INCIDENT_WEBHOOK_TOKEN}"
```

Set resource attribute `service.name`. Numeric severity 17 (ERROR) and
above maps to incidents. Supply `exception.type`, `exception.message` and
`exception.stacktrace` as string attributes. The log body supplies a
fallback message. Trace and span IDs are stored as hex attributes.

Use identity or gzip encoding. Other content encodings return 415.
The 1 MiB wire limit still applies. Gzip output across all members is
limited to 8 MiB (413). Malformed gzip returns 400. When automatic
registration is off, valid records are retained and unknown services
produce HTTP 200 with OTLP `partial_success.rejected_log_records` and
`error_message` (JSON `partialSuccess.rejectedLogRecords` and
`errorMessage`). Check the warning and register missing services.

### OTLP span metrics

Send OTLP/HTTP POSTs to `/v1/metrics` on the full API with
`Authorization: Bearer <INCIDENT_WEBHOOK_TOKEN>`. Use the same JSON or
protobuf media types and optional gzip as logs. The wire limit is 1 MiB,
the gzip expansion limit is 8 MiB and the request limit is 1,000 data
points. HTTP 200 can contain partialSuccess.rejectedDataPoints (protobuf
partial_success.rejected_data_points). Check this count for unsupported
metrics, invalid windows and unregistered names when auto-registration is off.
The response uses the request's media type. Malformed payloads return 400,
unsupported encodings 415 and oversized requests 413.

Use the [Collector configuration](../deploy/otel-demo/otelcol-config-extras.yml)
with a ten-second flush and delta temporality. Send the whole flush in
one request from a single aggregating Collector. Keep the calls sum and
explicit duration histogram together. Cumulative counters, exponential
histograms and split exports are unsupported. Point-level service.name
overrides the resource name. Use registered lower-case OpsGuard service names.
Server and consumer spans count as requests. Missing span.kind is treated
as server. Client and internal spans are ignored to avoid counting a call twice.
STATUS_CODE_ERROR contributes to count_5xx for availability calculations.
This is a span error proxy. No HTTP status is inferred from span messages.

OpsGuard groups points by service and flush end rounded down to a ten-second
UTC boundary. The preceding ten seconds form the stored window. It sums
counts across dimensions, converts duration boundaries to milliseconds and
merges equal bucket layouts. Each quantile uses the first bucket reaching
the requested rank, capped at the last finite boundary for overflow.
Mismatched call and histogram totals reject the window. No traffic is
invented for absent services. A retry preserves the first stored window,
as for [native request metrics](INCIDENT_EVENT_CONTRACT.md#request-metrics).
Configure service objectives for burn alerts and dependencies for outage
correlation. The [Astronomy Shop guide](../deploy/otel-demo/README.md)
includes a registration script and an isolated trial.
