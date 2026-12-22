# Architecture

The full FastAPI app serves an authenticated Next.js dashboard. The
[Docker stack](DEPLOYMENT.md) uses PostgreSQL. Native development can use
SQLite with WAL. The [public API](CLOUD_OPTION_A.md) runs a separate app.

## Queued incident ingestion

The [event API](INCIDENT_EVENT_CONTRACT.md) validates v1 events and counted
v2 batches. One writer drains the process-local queue, redacts evidence,
groups errors with Drain3 and commits events and incident updates.
Use a single POST with `?wait=true` for commit confirmation.

Request windows feed the optional [ranker](INCIDENT_EVENT_CONTRACT.md#optional-predicted-root-cause)
and [SLO calculations](SLOS.md). Change suspects, burn alerts and outage
membership provide context for responders. The [notification worker](INTEGRATIONS.md)
handles delivery retries separately.

## Investigations

A responder starts a read-only investigation. The worker gathers bounded
source and Git evidence, incident observations, suspect changes and
[historical matches](RAG_PIPELINE.md). Execution depends on backend
configuration and consent. Review report evidence and citations before
recording [resolution feedback](FEEDBACK.md). The separate
[LoRA evaluation](../training/llm/README.md) does not enable an inference
service in Compose.

## Investigation source evidence

At the start of each investigation the worker snapshots the affected
service's `services.source_root` and the backend's `AGENT_SOURCE_SUFFIXES`.
A source root is a project-relative directory such as `apps/billing` or
`src` inside `AGENT_PROJECT_ROOT`. A project can omit the `services/`
directory entirely. A missing or null registration grants no source access.
Only the three seeded demo services at their original paths additionally
share `services/shared` and `services/fixtures`. Incident events cannot
configure a root.

The suffix setting is a JSON array. An override replaces the full list.
For example, `AGENT_SOURCE_SUFFIXES='[".py",".go"]'` limits collection to
Python and Go. The defaults and accepted frame formats are below.

| Source | Default suffixes | Example frame |
| --- | --- | --- |
| JavaScript and TypeScript | `.js`, `.mjs`, `.cjs`, `.ts` | `at handle (/app/src/app.ts:31:8)` |
| Python | `.py` | `File "/app/billing/invoice.py", line 24, in invoice_total` |
| Java and Kotlin | `.java`, `.kt` | `at com.example.Stock.reserve(Stock.java:23)` |
| Go | `.go` | `/home/app/gateway/internal/proxy/router.go:23 +0xf4` |
| Ruby | `.rb` | `from ledger.rb:31:in 'post'` |
| .NET C# | `.cs` | `at Billing.Ledger.Post() in src/Ledger.cs:line 31` |

Stack frames only help select files discovered under approved roots.
The reader handles absolute and relative traces, including Windows drive
letters and Node ESM `file://` URLs. It normalizes separators and removes
the URL prefix, drive letter and leading slashes only for matching. It
compares trailing path components, starting with the filename, and uses
the JVM package when available. A unique longest suffix wins. A filename
alone can match a single discovered file. Ties and invalid line numbers
do not select a frame window. The collector never opens a trace path.
Standard library frames such as `java.base`,
Python library paths and Go runtime frames are skipped. Dependency and
cache directories including `site-packages`, `node_modules`, `vendor`,
`GOROOT` and `__pycache__` are excluded from discovery.

Registry roots and file reads must be project-relative. Absolute paths,
parent traversal, hidden components, symbolic links at any level and paths
resolving outside the project are rejected. Reads walk directory descriptors with `O_NOFOLLOW`,
check the opened file is regular and enforce a 64 KiB maximum. Git uses
explicit, literal approved file paths and the existing bounded read-only
commands. It rejects inherited parent repositories and Git indirection.

The worker reads up to 20 files. Frame windows take priority over file
starts and error-text matches. Each window includes up to 12 lines before
and 18 after the cited line. The collector returns up to seven windows per
file and 30 total. Each excerpt carries its project-relative path, actual
one-based line range, sanitized content and SHA-256 of the original file.

## Service registry management

Run the CLI from `backend/` with its Python environment active and the same
`DATABASE_URL` and `AGENT_PROJECT_ROOT` as the running backend. The CLI
uses direct database access and prints JSON. In this example the directory
`apps/billing` must already exist inside the project.

```sh
python -m app.services_cli list
python -m app.services_cli set billing --source-root apps/billing
python -m app.services_cli set billing --base-url http://127.0.0.1:4100
```

`set` creates a missing service with its name as the display name. Supply
one or both options. Omitted settings stay unchanged. Source roots must
pass the same relative-path, containment and symlink checks as evidence
collection. The monitor appends `/health` to the base URL on its next poll.
Use a trusted HTTP or HTTPS endpoint without credentials, query parameters
or a fragment. New investigations pick up the updated root.

Admins can also PATCH `/api/services/{name}` with the session cookie and
CSRF header. Send `source_root`, `base_url` or both. An explicit null clears
the corresponding setting. See [access rules](DEPLOYMENT.md#full-api-access-contract).
