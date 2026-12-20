# Historical incident retrieval — Phase 4

## Architecture and truth boundaries

```text
Historical JSON, Markdown reports or attributed postmortem lists
 → Pydantic validation, normalization and redaction
 → structured document text
 → tokenizer-aware chunks only when necessary
 → local Sentence Transformers CPU embeddings
 → dedicated Qdrant collection (cosine distance)
 → query embedding / metadata filters / actual Qdrant scores
 → document-level BM25 and reciprocal rank fusion by default
 → ranked, deduplicated historical sources
 → FastAPI → Next.js Historical Knowledge and incident evidence dialog

SQLite current incident → read-only evidence query → same retrieval pipeline
```

SQLite remains the source of truth for operational incidents. This phase does not change incident tables, lifecycle, ingestion or microservices. The curated historical source is `knowledge/data/incidents.json`, containing 24 original synthetic incidents (eight per service), not real operational incidents or copied company postmortems. Qdrant is its rebuildable search index. Source root causes/resolutions are authored synthetic facts, never inferred conclusions about the current operational incident. No LLM, generation, Codex agent or Phase 5 workflow is implemented.

## Model and compatibility

Model: `sentence-transformers/all-MiniLM-L6-v2`, pinned to commit `c9745ed1d9f207416be6d2e6f8de32d1f16199bf`. It produces normalized 384-dimensional vectors; collection distance is cosine. CPU execution is explicit. Model loading is lazy and guarded by a lock, and model dimension is checked. `trust_remote_code=False` and `local_files_only=True` are defaults. There are no random/hash-vector fallbacks or paid APIs.

Python 3.14.3 on macOS ARM64 was verified with Sentence Transformers 5.7.0, PyTorch 2.15.0 and qdrant-client 1.20.0. Compatible binary wheels installed without changing existing Phase 1–3 locked versions; `pip check` passed. The original backend environment was retained, not replaced. Python 3.12 is available on this machine but a fallback environment was unnecessary and is not claimed tested. On another platform lacking compatible wheels, create a separate project-local `.venv-rag` with Python 3.12 and install the RAG requirements there; do not destroy a working backend environment.

A complete model snapshot was already cached locally: weights 90,868,376 bytes (about 91 MB), plus tokenizer/config files. It loaded and encoded offline; no model assets were downloaded during implementation. For a new machine, model assets require roughly 92 MB plus Python dependencies. Obtain approval before downloading those assets. After approval, explicitly populate the pinned cache, for example:

```sh
# Only after approval; from backend/ with RAG dependencies installed:
.venv/bin/python -c 'from sentence_transformers import SentenceTransformer; SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2", revision="c9745ed1d9f207416be6d2e6f8de32d1f16199bf", device="cpu", trust_remote_code=False)'
```

Normal operation and tests do not execute that command. Missing assets produce an actionable 503 from retrieval while incident monitoring remains available. Python package downloads (including PyTorch) are separate from model weights and consume additional disk space.

Model sources: [official model card](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2), [Sentence Transformers installation](https://www.sbert.net/docs/installation.html).

## Qdrant modes

Default: the official Python client's **persistent local mode**, using `QdrantClient(path=...)`. This is embedded storage in the FastAPI process, not a running Qdrant server, HTTP endpoint, container, or cloud service. Status reports `embedded-local`. It is appropriate for this small development dataset and integration tests. Only one process may hold a persistent path at a time; use one Uvicorn worker and stop the API before indexing/evaluating that same path. Thread access is serialized within the application. Another holder of the path is reported as unavailable/locked.

QDRANT_URL switches to a real server connection and overrides QDRANT_PATH. QDRANT_API_KEY is server-only. Server mode has a three-second client timeout; its runtime connectivity is not verified in this environment. Docker is still unavailable and was not installed. [Official local-mode documentation](https://github.com/qdrant/qdrant-client) describes the supported development option.

| Variable | Default |
| --- | --- |
| QDRANT_URL | Empty: persistent embedded-local mode |
| QDRANT_PATH | Absolute project-derived `knowledge/.qdrant` |
| QDRANT_API_KEY | Empty; do not expose in frontend variables |
| QDRANT_COLLECTION | opsguard_history_v1 |
| EMBEDDING_MODEL | sentence-transformers/all-MiniLM-L6-v2 |
| EMBEDDING_REVISION | Pinned 40-character commit above |
| EMBEDDING_DIMENSION | 384 |
| EMBEDDING_LOCAL_ONLY | true |

Qdrant URLs must be HTTP(S) without embedded credentials/query. An existing collection must have matching vector size and cosine distance; incompatible collections are rejected, never recreated. Changing models/revisions changes the model identity filter and invalidates embedding reuse; use a new dedicated collection name when changing geometry or comparing models. Existing foreign points are protected against overwrite. There are no delete/recreate operations.

## Dataset and processing

The bundled 24 records now use `source: synthetic`. For older JSON replace
`synthetic: true` with that field and rerun `index`. Text preparation uses a
new model key (`text-v2`), so rebuild the local index and reimport any
additional sources before restarting the API. Existing point IDs are stable.

Each record needs an ID matching `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`,
a title, free-text service name, source reference, symptoms and at least
one of root cause or summary. Source is one of `synthetic`, `real`, `imported`
or `resolved_incident`. The optional category defaults to `unknown` and can
also be config, hardware, database, time, conflict, code, dependency,
capacity or network. HTTP(S) URL, error type and message, HTTP status,
resolution, runbook, code context, severity and date can be absent.
Technology defaults to an empty list. The per-input limit is
`KNOWLEDGE_MAX_DOCUMENTS` (50,000). This is a validation limit, not a
measured capacity guarantee.

### Import reports

From `backend/`, install the RAG requirements and use the following commands.

```sh
.venv/bin/python -m app.knowledge_cli import-markdown reports/ --dry-run
.venv/bin/python -m app.knowledge_cli import-list ../benchmarks/feasibility/data/post-mortems.md --dry-run
```

Remove `--dry-run` to index locally. Both commands report valid and invalid
counts with entry numbers and error types. Empty, duplicate-ID or invalid
inputs fail before writing. Dry-run requires no model or Qdrant. Text passes
through Unicode normalization and app redaction before indexing. Review
sensitive sources locally because pattern matching can miss secrets.

Markdown accepts one file or recursively reads `*.md`. Optional YAML front
matter between `---` lines can set schema fields. By default the first H1
or filename supplies the title, the body supplies symptoms and summary,
service is unknown and source is imported. The relative filename supplies
the reference and determines the default ID. Supply explicit unique IDs when
importing separate directories with overlapping names.

Lists use `[Company](https://example.org/report). Summary` under category
headings such as `## Config Errors`. These entries use source real, company
as service, a URL-derived ID and the summary as symptoms. The importer
does not fetch links. Category, URL and source metadata stay outside the
retrieval text.

Preparation retains structured symptoms/error/cause/resolution/steps/technology/code context. Source metadata is retained in the payload. Short records stay as one chunk; all 24 current records fit one chunk each. Longer documents use tokenizer boundaries below the 256-token model budget, with 24-token overlap. Point UUIDs are deterministic from source ID and chunk number. A hash includes source content, model commit, dimension and text preparation version. Unchanged sources skip embedding and upsert entirely.

Indexing first computes valid embeddings before changing the source's currently searchable chunks. Old chunks are marked inactive, replacements are upserted inactive, and only successfully written replacement IDs become active. Old extra chunks are retained inactive, not deleted. A failed write can temporarily make that source unavailable until rerun; no atomic whole-dataset snapshot is claimed. A failed embedding leaves the previous searchable source unchanged. Records omitted from a later source file are not automatically purged. Partial batches are recoverable by rerunning; unchanged complete sources are reused. This favors non-destructive development indexing over complex migration infrastructure.

Payloads contain owner/model identifiers, document/chunk IDs, content hash, service/severity, indexed_at, chunk text and the attributed historical document. The index does not replicate the operational incident-management schema. Status counts distinct active source IDs, active chunks and distinct source references for the selected model; last_indexed_at is the latest successful document indexing timestamp, not an assertion that every attempted batch succeeded.

## Commands without Docker

```sh
cd backend
# Adds the optional full pinned RAG stack; base lock remains unchanged.
.venv/bin/python -m pip install -r requirements-rag.lock.txt
# Stop any API using the same local Qdrant path before indexing.
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 .venv/bin/python -m app.knowledge_cli index
# Repeat: reports indexed=0, unchanged=24 on an unchanged dataset.
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 .venv/bin/python -m app.knowledge_cli status
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

In another terminal, from frontend/: `npm run dev` (or `npm run dev -- --webpack` for the known environment-specific Turbopack permission issue). Open /knowledge. Search for `Payment fee was subtracted instead of added to the total`. Inspect the actual score and source record. Select a real current incident and click **Find Similar Historical Incidents** for a read-only SQLite-driven search.

With Docker available, optionally run a loopback-bound Qdrant server and configure QDRANT_URL. Use the same Python indexing/search code; local mode is not a substitute claim for server/container verification. No Docker image was pulled or server started here. Do not reuse/delete unrelated collections or volumes.

## APIs

| Method | Endpoint | Behavior |
| --- | --- | --- |
| GET | /api/knowledge/status | Collection/mode/counts/model configuration/load state/indexing timestamp |
| GET | /api/knowledge/incidents | Paginated indexed sources; service/severity filters |
| GET | /api/knowledge/incidents/{id} | Full attributed historical source |
| POST | /api/knowledge/search | Validated query, top_k 1–10, service/severity, optional min_score -1–1, hybrid or semantic ranking |
| POST | /api/knowledge/similar/{operational-incident-id} | Read existing SQLite evidence and retrieve history; never changes the incident |

```sh
curl -s http://127.0.0.1:8000/api/knowledge/status
curl -s 'http://127.0.0.1:8000/api/knowledge/incidents?page=1&page_size=6&service=payment-service'
curl -s http://127.0.0.1:8000/api/knowledge/incidents/SYN-PAY-004
curl -s -X POST http://127.0.0.1:8000/api/knowledge/search -H 'Content-Type: application/json' -d '{"query":"Payment fee subtracted instead of added", "service":"payment-service", "top_k":3, "ranking":"hybrid"}'
# Replace with a real operational ID; body may be {}:
curl -s -X POST http://127.0.0.1:8000/api/knowledge/similar/ACTUAL-INCIDENT-UUID -H 'Content-Type: application/json' -d '{}'
```

Responses include actual cosine similarity, separate rank_score, matched_chunk, full historical source, source_ref, timing, ranking method and an evidence disclaimer. No-match is a successful response with items=[]; invalid payloads return 422, missing sources/incidents 404, and Qdrant/model failures 503. Query size is capped at 6000 characters and existing 32 KiB body limits apply. Long queries embed all token-bounded chunks and normalize their average vector; noisy stack traces can dilute that pooled representation. Service/severity filters run in Qdrant before scoring. Candidate chunks are collapsed to their highest-scoring source and sources sorted by actual scores. Each ranked list contributes up to 100 candidates.

`ranking="hybrid"` is the API and UI default. Positive BM25 results and
dense results independently contribute `1 / (60 + rank)` to each document,
starting at rank one. A match outside the dense window can still enter via
BM25. Its best chunk supplies the reported cosine. `ranking="semantic"`
uses cosine alone. The optional `min_score` applies to the final rank score.
Defaults are `KNOWLEDGE_HYBRID_MIN_SCORE=0.016` (RRF) and
`KNOWLEDGE_SEMANTIC_MIN_SCORE=0.25` (cosine). Hybrid also requires every candidate, including BM25-only matches, to
meet the configured semantic minimum on its best chunk. Overriding
`min_score` for hybrid changes only the fusion cutoff. Results retain
fusion order after filtering and can be empty.

In server mode the indexing CLI creates a datetime payload index on
`indexed_at`. Run the index command once for existing server collections
before hybrid searches. Each search checks the active point count and
latest active timestamp for the collection and model. A count or timestamp
change invalidates cached BM25 results. The process keeps up to four
BM25 indexes for different versions and service/severity filters.

### Threshold calibration

From the root, use an indexed collection and a JSON array such as
`[{"query":"fee subtracted","relevant_ids":["SYN-PAY-004"],"service":"payment-service"}]`.
Service is optional. An empty list of relevant IDs labels a no-match query.

```sh
backend/.venv/bin/python scripts/calibrate-retrieval.py labels.json --ranking hybrid
backend/.venv/bin/python scripts/calibrate-retrieval.py labels.json --ranking semantic
```

The script reports mean precision@3 and recall@3 over positive queries and
no-match accuracy over negative queries. It suggests the highest threshold
maximizing their sum without changing settings. Reserve independent queries
for testing. See [held-out results](BENCHMARKS.md#public-postmortem-retrieval).

## Security and testing

No HTTP index mutation endpoints exist. Indexing is an operator-run local CLI restricted to ENVIRONMENT=development. Read/search routes follow the project's local-only exposure boundary; user authentication and production access controls are not added. Trusted configured CORS origins may now send search POST requests. Webhook ingestion still requires its server-only token. No Qdrant/model credentials belong in NEXT_PUBLIC configuration. Synthetic historical content is never treated as instructions to execute code.

```sh
# backend/: deterministic local-Qdrant tests; no model asset downloads
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 .venv/bin/python -m pytest -q
# Opt into real cached model + persistent Qdrant test:
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 OPSGUARD_RAG_INTEGRATION=1 .venv/bin/python -m pytest -q
# root/: actual model/Qdrant/FastAPI/React DOM pipeline
backend/.venv/bin/python scripts/check-knowledge-pipeline.py
# Original real Node incident pipeline:
backend/.venv/bin/python scripts/check-incident-pipeline.py
```

Routine interface tests use explicitly labeled deterministic test vectors, not semantic quality assertions. The opt-in integration uses actual cached embeddings and persistent local Qdrant, reopens its store, and checks real retrieval. The UI integration uses real HTTP responses and validates search, source detail, and similar-incident lookup with unchanged operational status. Integration runners use owned temporary directories and leave the normal SQLite database/index intact. DOM integration is not full browser visual QA.
