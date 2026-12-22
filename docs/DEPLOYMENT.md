# Full OpsGuard deployment

Use a Docker host with Compose v2 supporting `up --wait`, persistent
storage and outbound access for the initial image builds. Run the
commands from `deploy/`. The full app is `app.main:app`. Its persistent
API ingests incidents, changes and request metrics, manages Drain3 state,
and runs the investigation worker. The Render demo runs `app.hosted`,
a stateless read-only API with writes and execution disabled. It has
no shared database with this stack.

## First start

Create the file once on the deployment host. Keep it private and out of Git.

```sh
cd deploy
umask 077
test ! -e .env && for key in POSTGRES_PASSWORD REDACTION_SALT INCIDENT_WEBHOOK_TOKEN; do
  printf '%s=%s\n' "$key" "$(openssl rand -hex 32)"
done > .env
# Replace this hostname with your DNS name.
echo DOMAIN=ops.example.org >> .env
docker compose --profile proxy up -d --build --wait
docker compose --profile proxy ps
docker compose exec backend python -m app.users_cli create owner@example.org --role admin
```

The three variables in `.env.example` with empty values are mandatory.
Preserve REDACTION_SALT across restarts and restores for stable redaction
tokens. Send INCIDENT_WEBHOOK_TOKEN only to trusted publishers as a
bearer credential. POSTGRES_PASSWORD initializes the application role
on a new volume. Changing the file alone cannot rotate an existing role.
Use the database administrator socket and `\password opsguard` in psql,
then update the file and recreate the API container.

## HTTPS and accounts

Before first start, point the domain's A record (and AAAA if used) at
the Docker host. Permit inbound TCP 80 and 443. The optional proxy profile
runs Caddy, which redirects HTTP, obtains and renews certificates and
keeps its data in named volumes. Use a bare hostname for DOMAIN. The
localhost default uses a private CA for CI. For an existing TLS terminator
omit the proxy profile, preserve Host and forward /api/* to 127.0.0.1:8000
and everything else to 127.0.0.1:3000 on the same origin. Keep these
loopback ports private. Production session cookies require HTTPS.

Caddy must receive client connections directly. It replaces incoming
X-Forwarded-For with the peer address. Uvicorn trusts proxy headers only
from Caddy at 172.29.231.2. Compose reserves that address outside the
dynamic pool, including when the profile is off. On upgrade use
`docker compose --profile proxy --profile demo down` without -v before
starting again to recreate the network. If 172.29.231.0/24 overlaps your
network, adjust the subnet, dynamic range and proxy_ip anchor together.
For another proxy use a dedicated fixed proxy IP and set FORWARDED_ALLOW_IPS
to that address alone. Strip incoming forwarding headers at the edge.
Without that configuration clients behind another proxy share its IP quota.

Run the create command interactively with your own email address.
It prompts twice for a 12–256 character password. There is no public
registration. For a native install run from backend/ with the same database
configuration as the server and the virtual environment activated.

```sh
python -m app.users_cli create owner@example.org --role admin
```

For recovery, run these commands from deploy/ as needed.

```sh
docker compose exec backend python -m app.users_cli unlock owner@example.org
docker compose exec backend python -m app.users_cli reset-password owner@example.org
```

Unlock clears the account counter and all its IP-specific delays while
preserving active sessions. Password reset prompts twice, clears the same
limits and revokes all sessions for that account. Neither operation changes
roles, reactivates a disabled user or clears the shared source IP quota.
Both write audit entries in the same transaction.

Visit https://ops.example.org/login. Admins can create users, change roles,
disable access, edit service monitors, override event/change retention and
view the audit log in Administration. Changes to a user's role or access
revoke that user's sessions. You cannot edit your own access. CLI events
record the operating system username, which may be shared in a container.
Restrict access to the Docker host and database backups. Restoring the
database can restore unexpired sessions. Clear login_sessions before
resuming traffic after a restore.

Use both `--profile proxy --profile demo` to add sample publishers.
Without demo, seeded sample monitor URLs are unavailable. Agent execution
still requires an explicitly enabled backend and per-run consent.

## Full API access contract

AUTH_REQUIRED defaults to true and is fixed on in Compose. All reads,
including /api/health, require login. Interactive OpenAPI routes are
disabled. Only use AUTH_REQUIRED=false for isolated native development
or disposable benchmarks. This exposes reads and retains the older
loopback token checks for development actions. Production logs a startup
warning if authentication is disabled. The Render app is separate.

| Minimum role | Operations |
| --- | --- |
| Viewer | Read operational data, search knowledge and download postmortems |
| Responder | Change status, submit or retry feedback, start and cancel investigations |
| Admin | Update services, manage users and retention settings, review audit history, acknowledge a stopped runtime |

POST /api/auth/login accepts JSON email and password and requires the
X-CSRF-Token header with value `login`. This forces browser preflight
for cross-origin requests. Production disallows cross-origin access.
Passwords use Argon2id. Each IP gets 30 attempts and each normalized
email gets 60 attempts per fixed 60-second window starting at first use.
A failed password check delays only that email and IP combination for
1, 2, 4, 8, 16, 32 and then 60 seconds. A successful login from that IP
or 15 minutes without a failure resets its delay. Rejected requests
return HTTP 429 with Retry-After in seconds and do not extend the delay.
Counters persist across restarts. Shared networks share the IP quota and
distributed traffic can reach the account quota. The daily cleanup removes
expired entries.

Login returns email, role and csrf, also available via
GET /api/auth/me. Keep csrf in memory and send it in X-CSRF-Token on all
session POST and PATCH requests, including POST /api/auth/logout.
The HttpOnly, SameSite=Lax cookie expires after eight hours and is Secure
in production. Logout deletes the server session. Event and batch ingestion,
metrics, changes POST and the GitHub webhook still require their own bearer
or signature. A session never authorizes these endpoints.

Admin endpoints under /api/admin include GET and POST /users (email,
password, role), PATCH /users (email, role, enabled), GET and PATCH
/settings (event_retention_days and change_retention_days, each 1–36500)
and GET /audit (100 newest entries, use ?before=ID to page backwards).
Database overrides apply at the next scheduled cleanup or startup.

GET /api/ops-health powers /ops-health. Times are mean seconds from
incident creation to the first audited INVESTIGATING or RESOLVED transition,
excluding missing transitions. Counts cover 30 UTC days including today.
Noise uses lifetime occurrences per incident. Queue counters cover the
current process. Accuracy is the fraction of reviewed top service
predictions matching the confirmed service. Missing metrics are null.

The backend image includes the CPU retrieval dependencies. Provision
the pinned model once if semantic search is needed. For example,
`docker compose exec -e EMBEDDING_LOCAL_ONLY=false backend python -c 'from app.config import get_settings; from app.knowledge_embeddings import LocalEmbedder; LocalEmbedder(get_settings()).load()'`
populates the persistent Hugging Face cache. Model weights, agent
credentials and local inference runtimes are separate from the images.

## One writer and schema upgrades

Run **one backend replica with one Uvicorn worker**. The admission
queue, Drain3 clusters and snapshot updates belong to that process.
Database transaction locks cannot reconcile two independent cluster
histories. Compose fixes `--workers 1`. Startup checks worker settings
and acquires a database-wide Postgres advisory lock or an SQLite
sidecar file lock. Use a direct Postgres connection with session affinity.
Stop the previous replica before starting a replacement. Ingestion,
investigation updates and feedback use a separate transaction-scoped
advisory lock on Postgres and BEGIN IMMEDIATE on SQLite.

For a native backend install backend/requirements.lock.txt, set
`DATABASE_URL=postgresql+psycopg://opsguard@db.example.org:5432/opsguard`
and provide the password via PGPASSWORD or a URL-encoded password in
the DSN. For remote databases use verified TLS. The application role
needs DDL rights in its own schema. Set TEMPLATE_STATE_PATH to a durable
writable directory for template mode. SQLite remains the local default.
Use the same working directory and URL for all migration commands.

Back up first. Startup applies Alembic through head. To run the upgrade
explicitly from backend/ use `.venv/bin/alembic upgrade head` followed by
`.venv/bin/alembic current`. The baseline creates missing tables and
the next revision upgrades legacy SQLite installations in place,
including nullable event fields and GitHub identities. Do not stamp
an old file as current. To move data between database engines, a
separate data transfer is required. Roll back by restoring a matched
backup with the previous application version.

## Retention and backups

EVENT_RETENTION_DAYS defaults to 30 and CHANGE_RETENTION_DAYS to 90.
At startup and daily, the API deletes older event and change rows by
their UTC source timestamps. METRICS_RETENTION_DAYS defaults to 7 with
hourly cleanup. Incidents, occurrence totals, investigation history,
feedback and confirmed change snapshots survive. Expired event IDs and
delivery IDs no longer deduplicate retries. Old postmortems can have
less evidence. Manage exported feedback files separately.

The named volumes hold Postgres data, Qdrant storage and backend state
(templates, feedback exports and model cache). Pause publishers, stop
the writer and take a consistent snapshot. Store dumps and the original
salt securely off-host. For example, from deploy/ run

```sh
umask 077
docker compose stop backend
docker compose exec -T postgres pg_dump -U postgres -Fc opsguard > opsguard.dump
docker compose run --rm --no-deps -T backend tar -C /state -czf - . > state.tar.gz
docker compose start backend
```

Back up Qdrant separately using its collection snapshots, or rebuild
its index from retained source documents. To restore, use a fresh
Compose project with the same secrets and empty volumes. Start Postgres
and Qdrant, restore the database and backend files, then start the app.

```sh
docker compose up -d --wait postgres qdrant
docker compose exec -T postgres pg_restore --exit-on-error -U postgres -d opsguard < opsguard.dump
docker compose run --rm --no-deps -T backend tar -C /state -xzf - < state.tar.gz
docker compose up -d --build --wait
```

Test the restore before switching traffic. Ordinary `docker compose down`
keeps the named volumes. Adding `-v` removes persistent data.
