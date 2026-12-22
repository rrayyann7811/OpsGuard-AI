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
maximum 100). Changes appear in read APIs without a bearer token.

## Direct service dependencies

From backend, run
`.venv/bin/python -m app.services_cli set order-service --depends-on payment-service user-service`.
Use an empty `--depends-on` to clear the list. Alternatively enable
local incident management in development and send the replacement list
from loopback using the management token.

```sh
curl --fail -X PATCH http://127.0.0.1:8080/api/services/order-service \
  -H "Authorization: Bearer $INCIDENT_MANAGEMENT_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"depends_on":["payment-service","user-service"]}'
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
