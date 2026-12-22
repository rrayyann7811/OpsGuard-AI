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
docker compose up -d --build --wait
docker compose ps
curl -fsS http://127.0.0.1:3000/api/health
```

The three variables in `.env.example` with empty values are mandatory.
Preserve REDACTION_SALT across restarts and restores for stable redaction
tokens. Send INCIDENT_WEBHOOK_TOKEN only to trusted publishers as a
bearer credential. POSTGRES_PASSWORD initializes the application role
on a new volume. Changing the file alone cannot rotate an existing role.
Use the database administrator socket and `\password opsguard` in psql,
then update the file and recreate the API container.

Open http://127.0.0.1:3000 on the Docker host, or use an SSH tunnel.
Next.js forwards /api requests to the backend. Direct API access binds
to 127.0.0.1:8000. Postgres and Qdrant have no published ports.
The API has unauthenticated read endpoints. Only expose the UI behind
a trusted network or an authenticating TLS reverse proxy. Restrict
webhook paths to authorized senders. The local-only management routes
retain their development and loopback restrictions. Paid execution,
fault injection and the trained ranker remain disabled.

For all three sample services use
`docker compose --profile demo up -d --build --wait`. They publish
events and metrics internally. Without the profile their seeded
monitor URLs are unavailable. Configure the service registry for your
own workloads. To send one real smoke incident from a trusted host
with Python 3 and the generated environment file, run
`(set -a; . ./.env; python3 smoke.py)`. The check writes via the UI
proxy and reads the returned incident ID directly from the API.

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
