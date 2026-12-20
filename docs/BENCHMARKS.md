# Incident grouping baseline

Run `benchmarks/feasibility/run.sh --skip-load` from the repository root after
[setup](../benchmarks/feasibility/README.md). The cached run took **9.42 seconds**
with backend revision `d91cc5c` and Loghub revision `dd61d0952749ee7963bde24220d1be5ede023033`.

The harness mapped warning and error events from seven systems to v1 events,
replayed them against a fresh FastAPI server and read the resulting incident
assignments from SQLite. Each ground-truth label combines the system and its
Loghub template ID. Grouping accuracy is the fraction of events whose entire
incident matches exactly one complete ground-truth group.

| Metric | [Supplied report](../benchmarks/feasibility/results/ingest_results.json) | Local rerun |
| --- | ---: | ---: |
| Accepted events | 3,573 / 3,573 | 3,573 / 3,573 |
| True templates | 123 | 123 |
| Incidents | 739 | 739 |
| Incidents per template | 6.01 | 6.01 |
| Grouping accuracy | 0.1592 | 0.1592 |
| Alert reduction | 79.32% | 79.32% |
| Adjusted Rand index | 0.7163 | 0.7163 |

The offline signature reproduced the server assignments. One Hadoop template
(`Hadoop:E44`) split into 326 incidents. The replay uses current arrival times.
Simulating a 300-second window with original log timestamps yielded 1,056
incidents, a separate measurement from the grouping score.

For future changes, compare `grouping.opsguard_current` in
`benchmarks/feasibility/results/local/ingest_results.json` on the same input
revision. Variable masking and Drain3 are offline comparisons only.

## Template grouping

Run the quick command twice with `GROUPING_MODE=legacy` and
`GROUPING_MODE=template`. The Loghub adapter now removes numeric connection
prefixes from logger names before deriving the error type. This avoids treating
ZooKeeper worker IDs as exception types. The original baseline above retains
those prefixes. Both reruns below used identical mapped inputs from the same
Loghub revision. The offline and server partitions matched in both runs.

| Mode | Accepted | Templates | Incidents | Ratio | Accuracy | Alert reduction |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Legacy | 3,573 | 123 | 723 | 5.88 | 0.3983 | 79.76% |
| Template | 3,573 | 123 | 118 | 0.96 | 0.9930 | 96.70% |

The template run meets both targets. Some distinct labels still share an
incident, so the result does not imply perfect separation.

## Event schema v2

The v2 replay uses lowercase Loghub system names and omits HTTP status, route,
request ID and duration. The service registry starts with only the demo rows.
The seven-system replay auto-registers the real systems. For Android the source
omits the year, so the adapter retains the supplied date and time in attributes
and uses replay time for the required event timestamp.

| Realistic replay | V1 with template grouping | V2 with template grouping |
| --- | ---: | ---: |
| Accepted | 3,573 / 3,573 | 3,573 / 3,573 |
| Real system names used as services | 0 | 7 |
| Events carrying synthetic HTTP fields | 3,573 | 0 |
| Incidents / true templates | 118 / 123 | 118 / 123 |
| Grouping accuracy | 0.9930 | 0.9930 |
| Offline grouping matched server | Yes | Yes |
| IP / username-like / hostname matches after redaction | 765 / 666 / 2 | 765 / 666 / 2 |

The message audit counts regex matches. Template masking leaves the original
redacted evidence available. The separate TF-IDF postmortem benchmark retained
macro precision@3 of 0.011 at the 0.25 threshold and 0.326 without a threshold.

The full v2 load run at concurrency 1 accepted **32,000 / 32,000** lines across
16 systems in 92.953 seconds (344.3 events/s, p95 5.77 ms). The supplied v1
report accepted 32,000 / 32,000 at the same concurrency on a different machine.
This stress workload includes informational records promoted to warning for
load generation. Only the realistic subset is scored for grouping accuracy.

To reproduce after the quick run, start in `benchmarks/feasibility`.

```sh
backend="$(cd ../../backend && pwd)"
"$backend/.venv/bin/python" ingest_eval.py --backend "$backend" --loghub data/loghub \
  --load-concurrency 1 --out results/local/v2-load.json
```

## Grouping hardening

After caching the inputs with the quick run, run from the repository root.

```sh
backend/.venv/bin/python benchmarks/feasibility/heldout_eval.py
```

The report in `benchmarks/feasibility/results/local/heldout_results.json`
scores each 2,000-line system in file order with a fresh in-memory miner,
the lowercased system as service, error type `log` and no endpoint. The means
weight each system equally. The original seven systems are Android, Apache,
BGL, Hadoop, HDFS, OpenStack and Zookeeper. The remaining nine are checks.
The Drain3 similarity threshold stayed at 0.7. The reported Proxifier failure
informed the host masking change, so this is a regression check rather than
a blind evaluation.

| Accuracy | Legacy | Template before | Template after |
| --- | ---: | ---: | ---: |
| Original seven, all lines | 0.305214 | 0.868929 | 0.866643 |
| Other nine, all lines | 0.229000 | 0.759444 | 0.812778 |
| Proxifier | 0.0010 | 0.0010 | 0.5035 |

Proxifier produced 14 incidents after masking versus 410 before, for eight
true templates. The seven-system all-line mean dipped by 0.002286. The
separate error/warning replay retained 0.9930 accuracy, 118 incidents for
123 templates and 3,573/3,573 accepted events. The offline grouping agreed
with the server. This replay uses actual logger types and differs from the
all-line evaluation.

## Queued ingestion and counted publishing

Compared against commit `81823bb` on the same machine with the same Loghub
inputs. Each run used three service identities, a disposable SQLite database
and 20 seconds of open-loop traffic. The original simulator specified an
integer rate per service, so the closest baseline to 1,000 was 999/s.
The updated runner takes the total offered rate and drives the actual Node
publisher. It waits for the writer before reading the database.

| Publisher | Offered errors/s | Emitted | Stored occurrences | Stored % | Stored event rows | HTTP 202 p99 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 300 | 6,000 | 2,065 | 34.42% | 2,065 | N/A |
| Queued | 300 | 6,000 | 6,000 | 100% | 659 | 47.79 ms |
| Original | 999 | 19,980 | 528 | 2.64% | 528 | N/A |
| Queued | 1,000 | 20,000 | 20,000 | 100% | 1,665 | 41.54 ms |

The original endpoint acknowledged commits with HTTP 200 and stored one row
per event. The new metric sums `incidents.occurrence_count`. Each new run
recorded 60 HTTP 202 responses. Nearest-rank p99 for 60 requests is the
maximum. It measures fetch start to receipt of response headers, excluding
the one-second publisher window and subsequent database commits. Both
runs ended with zero publisher drops and zero writer drops. These are
healthy-server burst tests, not a guarantee against process crashes.

The separate unaggregated quick replay retained **0.9930** grouping accuracy
before and after, 118 incidents for 123 labels, 3,573 accepted events and
agreement with offline grouping. The all-line means were unchanged at
0.866643 for the original seven and 0.812778 for the other nine systems.

To reproduce after the [benchmark setup](../benchmarks/feasibility/README.md),
run from the repository root.

```sh
benchmarks/feasibility/run.sh --skip-load
backend/.venv/bin/python benchmarks/feasibility/storm_eval.py \
  --backend backend --loghub benchmarks/feasibility/data/loghub \
  --rates 300,1000 --seconds 20 --out benchmarks/feasibility/results/local/storm_results.json
```

### Temporary database outage

An additional 10-second replay offered 1,000 errors/s while a second SQLite
connection held `BEGIN IMMEDIATE` for the first seven seconds. This exceeded
the five-second SQLite busy timeout. Immediately before rollback, health
reported 534 admitted records, 472 waiting, zero written and zero dropped.
After releasing the lock and draining the queue, SQLite held 851 event rows
representing **10,000 / 10,000 occurrences**. The publisher and writer both
reported zero drops. This exercises write contention with the process alive.

## Batch recovery and hostname masking

Compared merge commit `42df446` with the hardening changes using the same
Loghub data and unchanged Drain3 thresholds.

| Template grouping accuracy | Before | After |
| --- | ---: | ---: |
| Quick error/warning replay | 0.993000 | 0.993000 |
| All lines, mean of 7 tuned systems | 0.866643 | 0.867857 |
| All lines, mean of 9 unseen systems | 0.812778 | 0.812778 |

Both quick runs accepted all 3,573 events and produced 118 incidents for
123 true templates. Reproduce with `benchmarks/feasibility/run.sh --skip-load`
and `backend/.venv/bin/python benchmarks/feasibility/heldout_eval.py`.

## Redaction v2

Compared `9196e1e` with HMAC redaction using the same Loghub 2k datasets
and Drain3 thresholds. Run `benchmarks/feasibility/run.sh --skip-load` and
`backend/.venv/bin/python benchmarks/feasibility/heldout_eval.py`.

| Metric | Before | After |
| --- | ---: | ---: |
| Messages containing raw IPv4 after redaction | 765 / 3,573 (21.4%) | 0 / 3,573 (0%) |
| Quick grouping accuracy | 0.993000 | 0.993000 |
| All lines, mean of 7 tuned systems | 0.867857 | 0.867857 |
| All lines, mean of 9 unseen systems | 0.812778 | 0.812778 |

Both quick runs accepted all 3,573 events and produced 118 incidents for
123 true templates. The offline partition matched the API. The audit in
`ingest_eval.py` searches message text for dotted IPv4 addresses. Separate
tests exercise IPv6, other token formats and redaction across stored fields.

## Card detection and historical redaction

Compared the merged PR #8 baseline (`4e68483`) with issuer and length
checks plus the HDFS block ID exclusion. The full card audit counts each
Loghub Content field once if redaction produces at least one card token.
The quick audit uses the smaller replay sample.

| Metric | Before | After |
| --- | ---: | ---: |
| Lines flagged as cards | 143 / 32,000 | 0 / 32,000 |
| Quick messages with raw IPv4 remaining | 0 / 3,573 | 0 / 3,573 |
| Quick grouping accuracy (target ≥ 0.98) | 0.993000 | 0.993000 |
| Mean accuracy across 7 tuned systems | 0.867857 | 0.867857 |
| Mean accuracy across 9 unseen systems (target ≥ 0.80) | 0.812778 | 0.812778 |

The quick replay accepted all 3,573 events and produced 118 groups for
123 templates. The audit also found 666 username-like matches and 2 hostname
matches. These are heuristic counts. The card audit measures flag frequency
on logs and does not measure recall on real payment data.

Reproduce from the repository root with the cached Loghub datasets.

```sh
benchmarks/feasibility/run.sh --skip-load
backend/.venv/bin/python benchmarks/feasibility/heldout_eval.py
PYTHONPATH=backend:benchmarks/feasibility backend/.venv/bin/python - <<'PY'
from pathlib import Path
from loghub_events import rows
from app.redaction import redact

root = Path("benchmarks/feasibility/data/loghub")
lines = [r["Content"] for p in root.glob("*/*_2k.log_structured.csv")
         for r in rows(root, p.parent.name)]
assert len(lines) == 32000
print(sum("<card:" in redact(line, key=b"audit") for line in lines))
PY
```

## Public postmortem retrieval

All **240/240** danluu/post-mortems entries validated and were indexed in
each run, up from **0/240** under the synthetic-only schema. The previous
keyword baseline scored 0.326 macro precision@3 without a cutoff across
all 102 labelled queries (0.011 at 0.25). The new results use only the
51 held-out queries and independently calibrated cutoffs, so the old number
is historical context. Random selection averages 0.081 under both protocols.

| Held-out category | Queries | Random | TF-IDF | MiniLM | Hybrid |
| --- | ---: | ---: | ---: | ---: | ---: |
| Config | 29 | 0.243 | 0.471 | 0.391 | 0.379 |
| Conflict | 6 | 0.042 | 0.000 | 0.000 | 0.000 |
| Database | 6 | 0.046 | 0.278 | 0.389 | 0.500 |
| Hardware | 7 | 0.059 | 0.190 | 0.381 | 0.333 |
| Time | 3 | 0.017 | 0.222 | 0.222 | 0.222 |
| **Macro precision@3** | **51** | **0.081** | **0.232** | **0.277** | **0.280** |

All three modes used KnowledgeStore and in-memory Qdrant. Each query is
a postmortem summary. The index includes all 138 uncategorised distractors.
Search excludes the query document, including all its chunks. Category and
URL fields are excluded from retrieval text. Random precision is the number
of other documents in that category divided by 239. Missing ranks count as
misses. Category labels are a proxy for relevance. All methods missed every
conflict query, and the time estimate rests on just three examples.

Sort the 102 categorised entries by category and stable URL-derived ID,
then alternate between calibration and test. The same 51 calibration
queries selected the cutoffs for TF-IDF cosine (0.035203), MiniLM cosine
(0.271014) and MiniLM + BM25 reciprocal rank fusion (0.015873, previously 0.027271).
The calibration objective maximizes mean precision@3 plus mean recall@3,
breaking ties in favor of the largest cutoff. Evaluation uses full precision.
Only queries are split. All documents are available to the unsupervised
indexers. The thresholds are specific to this corpus.

Install the RAG and feasibility requirements, cache the list with the quick
benchmark, then run from the repository root. The first MiniLM run can
download the pinned weights from Hugging Face. These measurements used
the cached revision `c9745ed1d9f207416be6d2e6f8de32d1f16199bf`.

```sh
for mode in tfidf minilm hybrid; do
  backend/.venv/bin/python benchmarks/feasibility/postmortem_eval.py \
    --backend backend --readme benchmarks/feasibility/data/post-mortems.md \
    --embedder "$mode" --out "benchmarks/feasibility/results/local/pm-$mode.json"
done
```
