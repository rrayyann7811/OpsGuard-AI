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

## Held-out root-cause attribution (Prompt 8)

**Prompts 9–11 should beat 15/36 detected top-1 hits (41.7%, Wilson 95%
CI 27.1–57.8%).** Metrics onset and BARO tied. Oracle onset reached 21/36
(58.3%). Compare future results on the same split and evidence. Intervals
are marginal and scenario samples of two or three cases are very uncertain.

### Detection and attribution

Detected mode takes the first complete ten-second window where any service's
5xx rate or p95 exceeds its own earlier mean plus three population standard
deviations. Each signal needs two earlier valid windows. A flat history
requires a strict increase. The detector uses no injection labels or future
samples. It sums explicitly logged HTTP 500–599 occurrences per service
and window, divided by requests, skipping zero-request rates. Datagen's
general error rate includes 4xx and Sock Shop's includes log errors, so
neither substitutes for a 5xx rate here. Sock Shop's counts are estimates
and only explicit status markers can contribute, so coverage is incomplete.

Use the flagged window start as the attribution boundary to include the
triggering measurements. Oracle mode uses the true injection boundary for
comparison with injection-based RCA studies. Both modes score the full
recorded case. This is retrospective attribution, not an online prediction
at alert time. Methods independent of the boundary still run in both modes.
A missing trigger counts as a miss for every detected method. Delays exclude
that case. Negative values mean early triggers. The first flagged window
began early in 34 cases, but only 18 alerts were available before injection.
On Sock Shop, 17/18 alerts preceded injection even at window close. The
short initial history makes this rule susceptible to routine fluctuations.

### Reproduction

Use the backend Python environment with OpsGuard's cached MiniLM revision.
The benchmark dependencies can be installed in a separate target directory.
Run from the repository root with the original indexed batch present.

```sh
PY=backend/.venv/bin/python
"$PY" -m pip install -r datasets/requirements-rca.txt
"$PY" datasets/download.py
"$PY" datasets/convert_rca.py
REDACTION_SALT=public-offline-benchmark-only "$PY" scripts/evaluate-rca.py
"$PY" -m pytest benchmarks/feasibility/test_rca.py -q
"$PY" benchmarks/feasibility/heldout_eval.py --full --loghub datasets/raw --out /tmp/loghub-full.json
```

The public redaction setting is for repeatability on benchmark data only.
Archives are checksum-verified against Zenodo and read in place. No raw
files are extracted. Converted evidence and prediction caches live under
ignored `datasets/generated/`. Cache keys include the split, evaluator,
search and rule code, and training and test inputs. Clear `rca-cache/` there
when changing runtime dependencies or settings. A cold repeat and cache
replay gave identical tables.

### Cases and evidence

[RE2-SS](https://zenodo.org/records/14590730) from
[RCAEval](https://github.com/phamquiluan/RCAEval) contributed 90 cases.
Online Boutique would breach the 15 GB reserve. Train Ticket and LEMMA-RCA
were excluded. The other 100 cases are exactly the batch-1000 index.
[The fixed split](../datasets/splits.json) shuffles sorted IDs within
source and scenario using Python seed 1000, rounding each 20% holdout
independently. The 110/40/40 train/validation/test cases include 12/4/4
baselines. Excluding these unlabelled roots leaves 98 solved training
faults and 36 test faults (18 per source). Validation was unused.
No features use directory names, labels or case IDs. Replicates can share
fault patterns across partitions. This tests new runs of known scenarios.

Each Sock Shop directory produces schema-validated labels, direct v2
`events.jsonl` and datagen-shaped `metrics.jsonl`. The folder identifies
service, component (fault type) and replicate (seed proxy). CPU, memory
and disk map to capacity, delay, loss and socket to network. The recorded
injection is the start and the observation end stands in for an unknown
recovery time. Log levels are often blank. In those rows the converter
uses error markers or HTTP 5xx while suppressing explicit lower levels.
Upstream and connection-refused messages become DependencyError. This
heuristic can miss failures or include unrelated errors.

Full ten-second windows anchored at the first metric sample average one-second Istio
request rates and latency quantiles (seconds to ms). Counts are estimated
from rates. Quantiles are means of reported quantiles. Missing series within
a window default to zero. Without an HTTP error counter, error_rate is the
fraction of service log rows classified as errors (zero without logs).
The seven services with Istio request series supply metrics. Datagen keeps
its original request-based measurements. No traces are needed.

### Scoring conventions

- Each cell gives hits/cases, percent and a Wilson 95% interval in percent.
  An abstention misses. The three leakage_check rules and majority emit one
  service. Report top-3 only on RCAEval because datagen has only three
  services. Random rows are analytical expectations for uniform distinct
  guesses (1/N and 3/N), independent of detection. N counts distinct service
  names observed in each source's training events or metrics, including
  non-root candidates (3 datagen, 9 Sock Shop). No sampling CI applies.
- Each source uses its own training faults for both majority votes.
  Datagen picks payment-service (18/44) and dependency. Sock Shop picks
  carts (13/54, tied with catalogue) and capacity. Ties follow the first
  occurrence in the fixed training order. Only the majority-category rule
  (majority row) and similar cases produce scored category predictions.
- Topology ranks services with logged errors or anomalous p95 by downstream
  depth, then name. Static depths approximate the Sock Shop call paths
  from front-end through orders and shipping to queue-master. Datagen's
  reciprocal order/payment calls collapse to one level with user downstream.
- Onset ranks the first upward deviation of at least three population
  standard deviations from each service's own pre-fault error rate or p95.
  Floors are 0.001 and 1 ms. Require two baseline points, omit nulls and
  windows straddling injection, break ties by larger deviation then name.
  RCAEval 1.12.3 BARO and NSigma rank the same two signals on complete
  timestamps using robust and standard scaling, respectively. The library's
  Sock Shop preprocessing mode removes time only. Deduplicate service ranks.
- Similar cases uses OpsGuard KnowledgeStore hybrid search (BM25 and local
  MiniLM, in-memory Qdrant) over training faults only. Text includes each
  service/error type, count and first message excerpt. Generic document
  fields keep labels out of search. Score gates are relaxed to return five
  neighbors. Vote independently for service and category with ties broken
  by retrieval order.
- The evaluator accepts optional named callables via `run(plugins=...)`.
  Each receives events and metrics and returns ranked services and category.
  Set a unique `cache_version` for repeatable plugins. The `adapters` factory
  exposes Ollama and managed Codex. Use `llm` with an evidence bundle,
  statement parser and any required authorization arguments. No calls are
  enabled by default. Incomplete model runs are omitted from scored rows.

Ollama pending (not run).

Codex pending (not run).

**First flagged window start relative to injection**

|Source|Detected|Early|Never|Median seconds|Range seconds|
|---|---|---|---|---|---|
|All|35/36|34|1|-10.73|-700.00 to 0.00|
|datagen|17/18|17|1|-5.23|-10.73 to -3.02|
|rcaeval|18/18|17|0|-685.00|-700.00 to 0.00|

**Alert availability at window close relative to injection**

|Source|Detected|Early|Never|Median seconds|Range seconds|
|---|---|---|---|---|---|
|All|35/36|18|1|-0.73|-690.00 to 10.00|
|datagen|17/18|1|1|4.77|-0.73 to 6.98|
|rcaeval|18/18|17|0|-675.00|-690.00 to 10.00|

The pooled tables compare each method with BARO in the same mode on
the same 36 test faults. “Method only” and “BARO only” count cases where
just that predictor got the top-1 service right. The exact two-sided
McNemar test conditions on these disagreements. Under the null, each
side wins with probability 0.5. We double the smaller inclusive binomial
tail, capped at 1, and report 1 if there are no disagreements. P-values
are unadjusted for multiple comparisons. Random expectations have no
paired predictions.

#### Detected


##### All

|Method|Top 1|Category|Method only|BARO only|Exact p|
|---|---|---|---|---|---|
|most|5/36 13.9% [6.1, 28.7]|—|3|13|0.0213|
|first|3/36 8.3% [2.9, 21.8]|—|1|13|0.0018|
|non_dependency|5/36 13.9% [6.1, 28.7]|—|3|13|0.0213|
|majority|6/36 16.7% [7.9, 31.9]|13/36 36.1% [22.5, 52.4]|2|11|0.0225|
|topology|7/36 19.4% [9.8, 35.0]|—|6|14|0.1153|
|onset|15/36 41.7% [27.1, 57.8]|—|10|10|1.0000|
|BARO|15/36 41.7% [27.1, 57.8]|—|—|—|—|
|NSigma|13/36 36.1% [22.5, 52.4]|—|0|2|0.5000|
|similar|11/36 30.6% [18.0, 46.9]|16/36 44.4% [29.5, 60.4]|6|10|0.4545|

##### datagen

|Method|Top 1|Category|
|---|---|---|
|Random (N=3)|33.3%|—|
|most|5/18 27.8% [12.5, 50.9]|—|
|first|3/18 16.7% [5.8, 39.2]|—|
|non_dependency|5/18 27.8% [12.5, 50.9]|—|
|majority|3/18 16.7% [5.8, 39.2]|4/18 22.2% [9.0, 45.2]|
|topology|7/18 38.9% [20.3, 61.4]|—|
|onset|9/18 50.0% [29.0, 71.0]|—|
|BARO|4/18 22.2% [9.0, 45.2]|—|
|NSigma|4/18 22.2% [9.0, 45.2]|—|
|similar|6/18 33.3% [16.3, 56.3]|9/18 50.0% [29.0, 71.0]|

##### datagen / bad_config_deploy

|Method|Top 1|Category|
|---|---|---|
|most|0/2 0.0% [0.0, 65.8]|—|
|first|0/2 0.0% [0.0, 65.8]|—|
|non_dependency|0/2 0.0% [0.0, 65.8]|—|
|majority|0/2 0.0% [0.0, 65.8]|0/2 0.0% [0.0, 65.8]|
|topology|1/2 50.0% [9.5, 90.5]|—|
|onset|1/2 50.0% [9.5, 90.5]|—|
|BARO|0/2 0.0% [0.0, 65.8]|—|
|NSigma|0/2 0.0% [0.0, 65.8]|—|
|similar|0/2 0.0% [0.0, 65.8]|2/2 100.0% [34.2, 100.0]|

##### datagen / clock_skew

|Method|Top 1|Category|
|---|---|---|
|most|0/2 0.0% [0.0, 65.8]|—|
|first|0/2 0.0% [0.0, 65.8]|—|
|non_dependency|0/2 0.0% [0.0, 65.8]|—|
|majority|0/2 0.0% [0.0, 65.8]|0/2 0.0% [0.0, 65.8]|
|topology|0/2 0.0% [0.0, 65.8]|—|
|onset|1/2 50.0% [9.5, 90.5]|—|
|BARO|0/2 0.0% [0.0, 65.8]|—|
|NSigma|0/2 0.0% [0.0, 65.8]|—|
|similar|0/2 0.0% [0.0, 65.8]|2/2 100.0% [34.2, 100.0]|

##### datagen / cpu_saturation

|Method|Top 1|Category|
|---|---|---|
|most|0/2 0.0% [0.0, 65.8]|—|
|first|2/2 100.0% [34.2, 100.0]|—|
|non_dependency|0/2 0.0% [0.0, 65.8]|—|
|majority|1/2 50.0% [9.5, 90.5]|0/2 0.0% [0.0, 65.8]|
|topology|1/2 50.0% [9.5, 90.5]|—|
|onset|0/2 0.0% [0.0, 65.8]|—|
|BARO|1/2 50.0% [9.5, 90.5]|—|
|NSigma|1/2 50.0% [9.5, 90.5]|—|
|similar|1/2 50.0% [9.5, 90.5]|1/2 50.0% [9.5, 90.5]|

##### datagen / db_down

|Method|Top 1|Category|
|---|---|---|
|most|1/2 50.0% [9.5, 90.5]|—|
|first|0/2 0.0% [0.0, 65.8]|—|
|non_dependency|1/2 50.0% [9.5, 90.5]|—|
|majority|1/2 50.0% [9.5, 90.5]|0/2 0.0% [0.0, 65.8]|
|topology|1/2 50.0% [9.5, 90.5]|—|
|onset|2/2 100.0% [34.2, 100.0]|—|
|BARO|0/2 0.0% [0.0, 65.8]|—|
|NSigma|0/2 0.0% [0.0, 65.8]|—|
|similar|1/2 50.0% [9.5, 90.5]|1/2 50.0% [9.5, 90.5]|

##### datagen / dependency_5xx

|Method|Top 1|Category|
|---|---|---|
|most|1/2 50.0% [9.5, 90.5]|—|
|first|0/2 0.0% [0.0, 65.8]|—|
|non_dependency|1/2 50.0% [9.5, 90.5]|—|
|majority|0/2 0.0% [0.0, 65.8]|2/2 100.0% [34.2, 100.0]|
|topology|1/2 50.0% [9.5, 90.5]|—|
|onset|2/2 100.0% [34.2, 100.0]|—|
|BARO|0/2 0.0% [0.0, 65.8]|—|
|NSigma|0/2 0.0% [0.0, 65.8]|—|
|similar|0/2 0.0% [0.0, 65.8]|0/2 0.0% [0.0, 65.8]|

##### datagen / expired_credentials

|Method|Top 1|Category|
|---|---|---|
|most|0/2 0.0% [0.0, 65.8]|—|
|first|0/2 0.0% [0.0, 65.8]|—|
|non_dependency|0/2 0.0% [0.0, 65.8]|—|
|majority|1/2 50.0% [9.5, 90.5]|0/2 0.0% [0.0, 65.8]|
|topology|1/2 50.0% [9.5, 90.5]|—|
|onset|1/2 50.0% [9.5, 90.5]|—|
|BARO|0/2 0.0% [0.0, 65.8]|—|
|NSigma|0/2 0.0% [0.0, 65.8]|—|
|similar|1/2 50.0% [9.5, 90.5]|2/2 100.0% [34.2, 100.0]|

##### datagen / memory_leak

|Method|Top 1|Category|
|---|---|---|
|most|0/2 0.0% [0.0, 65.8]|—|
|first|0/2 0.0% [0.0, 65.8]|—|
|non_dependency|0/2 0.0% [0.0, 65.8]|—|
|majority|0/2 0.0% [0.0, 65.8]|0/2 0.0% [0.0, 65.8]|
|topology|1/2 50.0% [9.5, 90.5]|—|
|onset|1/2 50.0% [9.5, 90.5]|—|
|BARO|0/2 0.0% [0.0, 65.8]|—|
|NSigma|0/2 0.0% [0.0, 65.8]|—|
|similar|1/2 50.0% [9.5, 90.5]|0/2 0.0% [0.0, 65.8]|

##### datagen / network_partition

|Method|Top 1|Category|
|---|---|---|
|most|1/2 50.0% [9.5, 90.5]|—|
|first|0/2 0.0% [0.0, 65.8]|—|
|non_dependency|1/2 50.0% [9.5, 90.5]|—|
|majority|0/2 0.0% [0.0, 65.8]|0/2 0.0% [0.0, 65.8]|
|topology|1/2 50.0% [9.5, 90.5]|—|
|onset|0/2 0.0% [0.0, 65.8]|—|
|BARO|1/2 50.0% [9.5, 90.5]|—|
|NSigma|1/2 50.0% [9.5, 90.5]|—|
|similar|1/2 50.0% [9.5, 90.5]|0/2 0.0% [0.0, 65.8]|

##### datagen / slow_dependency

|Method|Top 1|Category|
|---|---|---|
|most|2/2 100.0% [34.2, 100.0]|—|
|first|1/2 50.0% [9.5, 90.5]|—|
|non_dependency|2/2 100.0% [34.2, 100.0]|—|
|majority|0/2 0.0% [0.0, 65.8]|2/2 100.0% [34.2, 100.0]|
|topology|0/2 0.0% [0.0, 65.8]|—|
|onset|1/2 50.0% [9.5, 90.5]|—|
|BARO|2/2 100.0% [34.2, 100.0]|—|
|NSigma|2/2 100.0% [34.2, 100.0]|—|
|similar|1/2 50.0% [9.5, 90.5]|1/2 50.0% [9.5, 90.5]|

##### rcaeval

|Method|Top 1|Top 3|Category|
|---|---|---|---|
|Random (N=9)|11.1%|33.3%|—|
|most|0/18 0.0% [0.0, 17.6]|0/18 0.0% [0.0, 17.6]|—|
|first|0/18 0.0% [0.0, 17.6]|0/18 0.0% [0.0, 17.6]|—|
|non_dependency|0/18 0.0% [0.0, 17.6]|0/18 0.0% [0.0, 17.6]|—|
|majority|3/18 16.7% [5.8, 39.2]|3/18 16.7% [5.8, 39.2]|9/18 50.0% [29.0, 71.0]|
|topology|0/18 0.0% [0.0, 17.6]|10/18 55.6% [33.7, 75.4]|—|
|onset|6/18 33.3% [16.3, 56.3]|15/18 83.3% [60.8, 94.2]|—|
|BARO|11/18 61.1% [38.6, 79.7]|15/18 83.3% [60.8, 94.2]|—|
|NSigma|9/18 50.0% [29.0, 71.0]|15/18 83.3% [60.8, 94.2]|—|
|similar|5/18 27.8% [12.5, 50.9]|12/18 66.7% [43.7, 83.7]|7/18 38.9% [20.3, 61.4]|

##### rcaeval / cpu

|Method|Top 1|Top 3|Category|
|---|---|---|---|
|most|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|first|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|non_dependency|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|majority|1/3 33.3% [6.1, 79.2]|1/3 33.3% [6.1, 79.2]|3/3 100.0% [43.9, 100.0]|
|topology|0/3 0.0% [0.0, 56.1]|3/3 100.0% [43.9, 100.0]|—|
|onset|2/3 66.7% [20.8, 93.9]|3/3 100.0% [43.9, 100.0]|—|
|BARO|3/3 100.0% [43.9, 100.0]|3/3 100.0% [43.9, 100.0]|—|
|NSigma|3/3 100.0% [43.9, 100.0]|3/3 100.0% [43.9, 100.0]|—|
|similar|0/3 0.0% [0.0, 56.1]|1/3 33.3% [6.1, 79.2]|1/3 33.3% [6.1, 79.2]|

##### rcaeval / delay

|Method|Top 1|Top 3|Category|
|---|---|---|---|
|most|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|first|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|non_dependency|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|majority|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|
|topology|0/3 0.0% [0.0, 56.1]|2/3 66.7% [20.8, 93.9]|—|
|onset|1/3 33.3% [6.1, 79.2]|2/3 66.7% [20.8, 93.9]|—|
|BARO|1/3 33.3% [6.1, 79.2]|2/3 66.7% [20.8, 93.9]|—|
|NSigma|1/3 33.3% [6.1, 79.2]|2/3 66.7% [20.8, 93.9]|—|
|similar|0/3 0.0% [0.0, 56.1]|3/3 100.0% [43.9, 100.0]|2/3 66.7% [20.8, 93.9]|

##### rcaeval / disk

|Method|Top 1|Top 3|Category|
|---|---|---|---|
|most|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|first|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|non_dependency|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|majority|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|3/3 100.0% [43.9, 100.0]|
|topology|0/3 0.0% [0.0, 56.1]|2/3 66.7% [20.8, 93.9]|—|
|onset|0/3 0.0% [0.0, 56.1]|2/3 66.7% [20.8, 93.9]|—|
|BARO|2/3 66.7% [20.8, 93.9]|3/3 100.0% [43.9, 100.0]|—|
|NSigma|2/3 66.7% [20.8, 93.9]|3/3 100.0% [43.9, 100.0]|—|
|similar|1/3 33.3% [6.1, 79.2]|2/3 66.7% [20.8, 93.9]|1/3 33.3% [6.1, 79.2]|

##### rcaeval / loss

|Method|Top 1|Top 3|Category|
|---|---|---|---|
|most|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|first|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|non_dependency|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|majority|1/3 33.3% [6.1, 79.2]|1/3 33.3% [6.1, 79.2]|0/3 0.0% [0.0, 56.1]|
|topology|0/3 0.0% [0.0, 56.1]|1/3 33.3% [6.1, 79.2]|—|
|onset|1/3 33.3% [6.1, 79.2]|3/3 100.0% [43.9, 100.0]|—|
|BARO|1/3 33.3% [6.1, 79.2]|2/3 66.7% [20.8, 93.9]|—|
|NSigma|1/3 33.3% [6.1, 79.2]|2/3 66.7% [20.8, 93.9]|—|
|similar|2/3 66.7% [20.8, 93.9]|3/3 100.0% [43.9, 100.0]|1/3 33.3% [6.1, 79.2]|

##### rcaeval / mem

|Method|Top 1|Top 3|Category|
|---|---|---|---|
|most|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|first|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|non_dependency|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|majority|1/3 33.3% [6.1, 79.2]|1/3 33.3% [6.1, 79.2]|3/3 100.0% [43.9, 100.0]|
|topology|0/3 0.0% [0.0, 56.1]|2/3 66.7% [20.8, 93.9]|—|
|onset|1/3 33.3% [6.1, 79.2]|3/3 100.0% [43.9, 100.0]|—|
|BARO|2/3 66.7% [20.8, 93.9]|3/3 100.0% [43.9, 100.0]|—|
|NSigma|0/3 0.0% [0.0, 56.1]|3/3 100.0% [43.9, 100.0]|—|
|similar|1/3 33.3% [6.1, 79.2]|1/3 33.3% [6.1, 79.2]|2/3 66.7% [20.8, 93.9]|

##### rcaeval / socket

|Method|Top 1|Top 3|Category|
|---|---|---|---|
|most|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|first|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|non_dependency|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|majority|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|
|topology|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|onset|1/3 33.3% [6.1, 79.2]|2/3 66.7% [20.8, 93.9]|—|
|BARO|2/3 66.7% [20.8, 93.9]|2/3 66.7% [20.8, 93.9]|—|
|NSigma|2/3 66.7% [20.8, 93.9]|2/3 66.7% [20.8, 93.9]|—|
|similar|1/3 33.3% [6.1, 79.2]|2/3 66.7% [20.8, 93.9]|0/3 0.0% [0.0, 56.1]|

#### Oracle


##### All

|Method|Top 1|Category|Method only|BARO only|Exact p|
|---|---|---|---|---|---|
|most|5/36 13.9% [6.1, 28.7]|—|3|12|0.0352|
|first|3/36 8.3% [2.9, 21.8]|—|2|13|0.0074|
|non_dependency|5/36 13.9% [6.1, 28.7]|—|3|12|0.0352|
|majority|6/36 16.7% [7.9, 31.9]|13/36 36.1% [22.5, 52.4]|6|14|0.1153|
|topology|7/36 19.4% [9.8, 35.0]|—|6|13|0.1671|
|onset|21/36 58.3% [42.2, 72.9]|—|14|7|0.1892|
|BARO|14/36 38.9% [24.8, 55.1]|—|—|—|—|
|NSigma|13/36 36.1% [22.5, 52.4]|—|0|1|1.0000|
|similar|11/36 30.6% [18.0, 46.9]|17/36 47.2% [32.0, 63.0]|4|7|0.5488|

##### datagen

|Method|Top 1|Category|
|---|---|---|
|Random (N=3)|33.3%|—|
|most|5/18 27.8% [12.5, 50.9]|—|
|first|3/18 16.7% [5.8, 39.2]|—|
|non_dependency|5/18 27.8% [12.5, 50.9]|—|
|majority|3/18 16.7% [5.8, 39.2]|4/18 22.2% [9.0, 45.2]|
|topology|7/18 38.9% [20.3, 61.4]|—|
|onset|11/18 61.1% [38.6, 79.7]|—|
|BARO|3/18 16.7% [5.8, 39.2]|—|
|NSigma|3/18 16.7% [5.8, 39.2]|—|
|similar|6/18 33.3% [16.3, 56.3]|10/18 55.6% [33.7, 75.4]|

##### datagen / bad_config_deploy

|Method|Top 1|Category|
|---|---|---|
|most|0/2 0.0% [0.0, 65.8]|—|
|first|0/2 0.0% [0.0, 65.8]|—|
|non_dependency|0/2 0.0% [0.0, 65.8]|—|
|majority|0/2 0.0% [0.0, 65.8]|0/2 0.0% [0.0, 65.8]|
|topology|1/2 50.0% [9.5, 90.5]|—|
|onset|1/2 50.0% [9.5, 90.5]|—|
|BARO|0/2 0.0% [0.0, 65.8]|—|
|NSigma|0/2 0.0% [0.0, 65.8]|—|
|similar|0/2 0.0% [0.0, 65.8]|2/2 100.0% [34.2, 100.0]|

##### datagen / clock_skew

|Method|Top 1|Category|
|---|---|---|
|most|0/2 0.0% [0.0, 65.8]|—|
|first|0/2 0.0% [0.0, 65.8]|—|
|non_dependency|0/2 0.0% [0.0, 65.8]|—|
|majority|0/2 0.0% [0.0, 65.8]|0/2 0.0% [0.0, 65.8]|
|topology|0/2 0.0% [0.0, 65.8]|—|
|onset|0/2 0.0% [0.0, 65.8]|—|
|BARO|0/2 0.0% [0.0, 65.8]|—|
|NSigma|0/2 0.0% [0.0, 65.8]|—|
|similar|0/2 0.0% [0.0, 65.8]|2/2 100.0% [34.2, 100.0]|

##### datagen / cpu_saturation

|Method|Top 1|Category|
|---|---|---|
|most|0/2 0.0% [0.0, 65.8]|—|
|first|2/2 100.0% [34.2, 100.0]|—|
|non_dependency|0/2 0.0% [0.0, 65.8]|—|
|majority|1/2 50.0% [9.5, 90.5]|0/2 0.0% [0.0, 65.8]|
|topology|1/2 50.0% [9.5, 90.5]|—|
|onset|1/2 50.0% [9.5, 90.5]|—|
|BARO|0/2 0.0% [0.0, 65.8]|—|
|NSigma|0/2 0.0% [0.0, 65.8]|—|
|similar|1/2 50.0% [9.5, 90.5]|1/2 50.0% [9.5, 90.5]|

##### datagen / db_down

|Method|Top 1|Category|
|---|---|---|
|most|1/2 50.0% [9.5, 90.5]|—|
|first|0/2 0.0% [0.0, 65.8]|—|
|non_dependency|1/2 50.0% [9.5, 90.5]|—|
|majority|1/2 50.0% [9.5, 90.5]|0/2 0.0% [0.0, 65.8]|
|topology|1/2 50.0% [9.5, 90.5]|—|
|onset|2/2 100.0% [34.2, 100.0]|—|
|BARO|0/2 0.0% [0.0, 65.8]|—|
|NSigma|0/2 0.0% [0.0, 65.8]|—|
|similar|1/2 50.0% [9.5, 90.5]|1/2 50.0% [9.5, 90.5]|

##### datagen / dependency_5xx

|Method|Top 1|Category|
|---|---|---|
|most|1/2 50.0% [9.5, 90.5]|—|
|first|0/2 0.0% [0.0, 65.8]|—|
|non_dependency|1/2 50.0% [9.5, 90.5]|—|
|majority|0/2 0.0% [0.0, 65.8]|2/2 100.0% [34.2, 100.0]|
|topology|1/2 50.0% [9.5, 90.5]|—|
|onset|2/2 100.0% [34.2, 100.0]|—|
|BARO|0/2 0.0% [0.0, 65.8]|—|
|NSigma|0/2 0.0% [0.0, 65.8]|—|
|similar|0/2 0.0% [0.0, 65.8]|0/2 0.0% [0.0, 65.8]|

##### datagen / expired_credentials

|Method|Top 1|Category|
|---|---|---|
|most|0/2 0.0% [0.0, 65.8]|—|
|first|0/2 0.0% [0.0, 65.8]|—|
|non_dependency|0/2 0.0% [0.0, 65.8]|—|
|majority|1/2 50.0% [9.5, 90.5]|0/2 0.0% [0.0, 65.8]|
|topology|1/2 50.0% [9.5, 90.5]|—|
|onset|2/2 100.0% [34.2, 100.0]|—|
|BARO|0/2 0.0% [0.0, 65.8]|—|
|NSigma|0/2 0.0% [0.0, 65.8]|—|
|similar|1/2 50.0% [9.5, 90.5]|2/2 100.0% [34.2, 100.0]|

##### datagen / memory_leak

|Method|Top 1|Category|
|---|---|---|
|most|0/2 0.0% [0.0, 65.8]|—|
|first|0/2 0.0% [0.0, 65.8]|—|
|non_dependency|0/2 0.0% [0.0, 65.8]|—|
|majority|0/2 0.0% [0.0, 65.8]|0/2 0.0% [0.0, 65.8]|
|topology|1/2 50.0% [9.5, 90.5]|—|
|onset|1/2 50.0% [9.5, 90.5]|—|
|BARO|0/2 0.0% [0.0, 65.8]|—|
|NSigma|0/2 0.0% [0.0, 65.8]|—|
|similar|1/2 50.0% [9.5, 90.5]|1/2 50.0% [9.5, 90.5]|

##### datagen / network_partition

|Method|Top 1|Category|
|---|---|---|
|most|1/2 50.0% [9.5, 90.5]|—|
|first|0/2 0.0% [0.0, 65.8]|—|
|non_dependency|1/2 50.0% [9.5, 90.5]|—|
|majority|0/2 0.0% [0.0, 65.8]|0/2 0.0% [0.0, 65.8]|
|topology|1/2 50.0% [9.5, 90.5]|—|
|onset|1/2 50.0% [9.5, 90.5]|—|
|BARO|1/2 50.0% [9.5, 90.5]|—|
|NSigma|1/2 50.0% [9.5, 90.5]|—|
|similar|1/2 50.0% [9.5, 90.5]|0/2 0.0% [0.0, 65.8]|

##### datagen / slow_dependency

|Method|Top 1|Category|
|---|---|---|
|most|2/2 100.0% [34.2, 100.0]|—|
|first|1/2 50.0% [9.5, 90.5]|—|
|non_dependency|2/2 100.0% [34.2, 100.0]|—|
|majority|0/2 0.0% [0.0, 65.8]|2/2 100.0% [34.2, 100.0]|
|topology|0/2 0.0% [0.0, 65.8]|—|
|onset|1/2 50.0% [9.5, 90.5]|—|
|BARO|2/2 100.0% [34.2, 100.0]|—|
|NSigma|2/2 100.0% [34.2, 100.0]|—|
|similar|1/2 50.0% [9.5, 90.5]|1/2 50.0% [9.5, 90.5]|

##### rcaeval

|Method|Top 1|Top 3|Category|
|---|---|---|---|
|Random (N=9)|11.1%|33.3%|—|
|most|0/18 0.0% [0.0, 17.6]|0/18 0.0% [0.0, 17.6]|—|
|first|0/18 0.0% [0.0, 17.6]|0/18 0.0% [0.0, 17.6]|—|
|non_dependency|0/18 0.0% [0.0, 17.6]|0/18 0.0% [0.0, 17.6]|—|
|majority|3/18 16.7% [5.8, 39.2]|3/18 16.7% [5.8, 39.2]|9/18 50.0% [29.0, 71.0]|
|topology|0/18 0.0% [0.0, 17.6]|11/18 61.1% [38.6, 79.7]|—|
|onset|10/18 55.6% [33.7, 75.4]|16/18 88.9% [67.2, 96.9]|—|
|BARO|11/18 61.1% [38.6, 79.7]|16/18 88.9% [67.2, 96.9]|—|
|NSigma|10/18 55.6% [33.7, 75.4]|15/18 83.3% [60.8, 94.2]|—|
|similar|5/18 27.8% [12.5, 50.9]|12/18 66.7% [43.7, 83.7]|7/18 38.9% [20.3, 61.4]|

##### rcaeval / cpu

|Method|Top 1|Top 3|Category|
|---|---|---|---|
|most|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|first|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|non_dependency|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|majority|1/3 33.3% [6.1, 79.2]|1/3 33.3% [6.1, 79.2]|3/3 100.0% [43.9, 100.0]|
|topology|0/3 0.0% [0.0, 56.1]|2/3 66.7% [20.8, 93.9]|—|
|onset|3/3 100.0% [43.9, 100.0]|3/3 100.0% [43.9, 100.0]|—|
|BARO|2/3 66.7% [20.8, 93.9]|3/3 100.0% [43.9, 100.0]|—|
|NSigma|2/3 66.7% [20.8, 93.9]|2/3 66.7% [20.8, 93.9]|—|
|similar|0/3 0.0% [0.0, 56.1]|1/3 33.3% [6.1, 79.2]|1/3 33.3% [6.1, 79.2]|

##### rcaeval / delay

|Method|Top 1|Top 3|Category|
|---|---|---|---|
|most|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|first|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|non_dependency|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|majority|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|
|topology|0/3 0.0% [0.0, 56.1]|2/3 66.7% [20.8, 93.9]|—|
|onset|2/3 66.7% [20.8, 93.9]|2/3 66.7% [20.8, 93.9]|—|
|BARO|1/3 33.3% [6.1, 79.2]|2/3 66.7% [20.8, 93.9]|—|
|NSigma|1/3 33.3% [6.1, 79.2]|2/3 66.7% [20.8, 93.9]|—|
|similar|0/3 0.0% [0.0, 56.1]|3/3 100.0% [43.9, 100.0]|2/3 66.7% [20.8, 93.9]|

##### rcaeval / disk

|Method|Top 1|Top 3|Category|
|---|---|---|---|
|most|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|first|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|non_dependency|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|majority|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|3/3 100.0% [43.9, 100.0]|
|topology|0/3 0.0% [0.0, 56.1]|2/3 66.7% [20.8, 93.9]|—|
|onset|0/3 0.0% [0.0, 56.1]|2/3 66.7% [20.8, 93.9]|—|
|BARO|2/3 66.7% [20.8, 93.9]|3/3 100.0% [43.9, 100.0]|—|
|NSigma|2/3 66.7% [20.8, 93.9]|3/3 100.0% [43.9, 100.0]|—|
|similar|1/3 33.3% [6.1, 79.2]|2/3 66.7% [20.8, 93.9]|1/3 33.3% [6.1, 79.2]|

##### rcaeval / loss

|Method|Top 1|Top 3|Category|
|---|---|---|---|
|most|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|first|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|non_dependency|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|majority|1/3 33.3% [6.1, 79.2]|1/3 33.3% [6.1, 79.2]|0/3 0.0% [0.0, 56.1]|
|topology|0/3 0.0% [0.0, 56.1]|2/3 66.7% [20.8, 93.9]|—|
|onset|2/3 66.7% [20.8, 93.9]|3/3 100.0% [43.9, 100.0]|—|
|BARO|2/3 66.7% [20.8, 93.9]|3/3 100.0% [43.9, 100.0]|—|
|NSigma|1/3 33.3% [6.1, 79.2]|3/3 100.0% [43.9, 100.0]|—|
|similar|2/3 66.7% [20.8, 93.9]|3/3 100.0% [43.9, 100.0]|1/3 33.3% [6.1, 79.2]|

##### rcaeval / mem

|Method|Top 1|Top 3|Category|
|---|---|---|---|
|most|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|first|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|non_dependency|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|majority|1/3 33.3% [6.1, 79.2]|1/3 33.3% [6.1, 79.2]|3/3 100.0% [43.9, 100.0]|
|topology|0/3 0.0% [0.0, 56.1]|2/3 66.7% [20.8, 93.9]|—|
|onset|2/3 66.7% [20.8, 93.9]|3/3 100.0% [43.9, 100.0]|—|
|BARO|2/3 66.7% [20.8, 93.9]|2/3 66.7% [20.8, 93.9]|—|
|NSigma|2/3 66.7% [20.8, 93.9]|3/3 100.0% [43.9, 100.0]|—|
|similar|1/3 33.3% [6.1, 79.2]|1/3 33.3% [6.1, 79.2]|2/3 66.7% [20.8, 93.9]|

##### rcaeval / socket

|Method|Top 1|Top 3|Category|
|---|---|---|---|
|most|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|first|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|non_dependency|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|—|
|majority|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|0/3 0.0% [0.0, 56.1]|
|topology|0/3 0.0% [0.0, 56.1]|1/3 33.3% [6.1, 79.2]|—|
|onset|1/3 33.3% [6.1, 79.2]|3/3 100.0% [43.9, 100.0]|—|
|BARO|2/3 66.7% [20.8, 93.9]|3/3 100.0% [43.9, 100.0]|—|
|NSigma|2/3 66.7% [20.8, 93.9]|2/3 66.7% [20.8, 93.9]|—|
|similar|1/3 33.3% [6.1, 79.2]|2/3 66.7% [20.8, 93.9]|0/3 0.0% [0.0, 56.1]|

### Loghub-2.0 grouping at scale

[Loghub-2.0](https://github.com/logpai/Loghub-2.0) provides 14 ZIPs on
[Zenodo](https://zenodo.org/records/8275861). The full mode streams each
structured CSV in file order, using Content and EventId, stopping at
200,000 records per system. This separate grouping check scored 2,051,799
records. A record counts only when its entire predicted group equals its
reference group within that prefix. These are descriptive grouping scores,
not independent RCA trials. No production grouping or retrieval code changed.

| Sample | Systems | Legacy mean | Template mean |
|---|---:|---:|---:|
| Original 2k tuned | 7 | 0.307071 | 0.867857 |
| Original 2k unseen | 9 | 0.229000 | 0.812778 |
| Full capped tuned | 6 | 0.219517 | 0.883650 |
| Full capped unseen | 8 | 0.164500 | 0.694575 |

Means weight systems equally. Coverage and reference labels differ across
releases, so changes cannot be attributed solely to sample size.

| System | Split | Records | Legacy | Template |
|---|---|---:|---:|---:|
| Apache | tuned | 51,978 | 0.1458 | 0.9965 |
| BGL | tuned | 200,000 | 0.1266 | 0.9995 |
| HDFS | tuned | 200,000 | 0.0000 | 0.9997 |
| HPC | unseen | 200,000 | 0.5508 | 0.8975 |
| Hadoop | tuned | 179,993 | 0.1263 | 0.9149 |
| HealthApp | unseen | 200,000 | 0.0888 | 0.9395 |
| Linux | unseen | 23,921 | 0.1597 | 0.8301 |
| Mac | unseen | 100,314 | 0.2703 | 0.8357 |
| OpenSSH | unseen | 200,000 | 0.0314 | 0.7117 |
| OpenStack | tuned | 200,000 | 0.4495 | 0.3929 |
| Proxifier | unseen | 21,320 | 0.0000 | 0.0153 |
| Spark | unseen | 200,000 | 0.0349 | 0.3953 |
| Thunderbird | unseen | 200,000 | 0.1801 | 0.9315 |
| Zookeeper | tuned | 74,273 | 0.4689 | 0.9984 |

Free space on this Mac (rounded by df) was 12 GiB before downloads, 10 GiB
just after downloads and 11 GiB at completion after removing partial copies.
The verified archives use about 1.2 GiB and converted Sock Shop data 87 MiB.

## OpsGuard MiniLM v1 — fixed held-out evaluation

**Keep pinned MiniLM as the default.** Fine-tuning improved similar-case
top-1 by one fault on each split. Dense MRR, the retrieval selection metric,
improved on validation but slipped on test. Hybrid recall@5 fell on both.
Postmortem precision held steady. The combined method exceeded the prior
detected 15/36 bar by one case. The small sample does not establish a
reliable improvement.

### Root-cause service top-1

| Method | Validation, 36 faults | Test, 36 faults | Method only | BARO only | Exact p |
|---|---:|---:|---:|---:|---:|
| BARO, detected | 16/36 44.4% [29.5, 60.4] | 15/36 41.7% [27.1, 57.8] | — | — | — |
| Similar cases, pinned base | 17/36 47.2% [32.0, 63.0] | 13/36 36.1% [22.5, 52.4] | 8 | 10 | 0.8145 |
| Similar cases, fine-tuned | 18/36 50.0% [34.5, 65.5] | 14/36 38.9% [24.8, 55.1] | 9 | 10 | 1.0000 |
| Fine-tuned vote + BARO | 20/36 55.6% [39.6, 70.5] | 16/36 44.4% [29.5, 60.4] | 10 | 9 | 1.0000 |

**With 36 test cases, the one-case difference between fine-tuned fusion
(16/36) and BARO (15/36) is not statistically significant** (two-sided
exact McNemar p = 1.0000). Fusion alone was correct on 10 faults and
BARO alone on 9. The paired counts and p-values use test predictions
only. None of these three comparisons is significant at the 5% level.

Brackets give marginal 95% Wilson intervals in percent. One test fault
had no trigger and counts as a miss for all methods. Both votes search
the same 178 training faults with OpsGuard hybrid search and vote on the
first five neighbors, breaking ties by retrieval order. The historical
11/36 (30.6%) used 98 training faults and the older text at commit
`09650f6`. The new text and corpus together took the base to 13/36.
Only the 13-to-14 comparison isolates the model change.

For fusion, sum weight / (60 + one-based service rank) over the vote's
top three distinct services and BARO's deduplicated service ranking.
Missing services contribute zero. Break ties by name. Validation correct
counts for vote weights 0.10, 0.25, 0.50, 0.75 and 0.90 were 19, 19, 18,
20 and 18. Freeze 0.75 vote and 0.25 BARO before scoring test cases.

### Retrieval

Each split contains 36 fault queries. A relevant training case matches
source, scenario and root service. Every query has a positive. Retrieval
scores include queries without a trigger, using their observed errors.
Recall@k averages the fraction of each query's relevant documents found.
Hit@k counts queries with at least one positive. Dense MRR averages the
reciprocal first relevant rank across the full cosine ranking. Hybrid
MRR@5 scores zero when no relevant document appears in the five returned.

| Split | Dense model | Recall@1 | Recall@5 | MRR | Hit@1 | Hit@5 |
|---|---|---:|---:|---:|---:|---:|
| Validation | Base | 4.79% | 24.70% | 0.36887 | 7/36 | 19/36 |
| Validation | Fine-tuned | 4.79% | 25.17% | 0.36936 | 7/36 | 19/36 |
| Test | Base | 11.90% | 32.67% | 0.41101 | 10/36 | 21/36 |
| Test | Fine-tuned | 11.90% | 33.13% | 0.41057 | 10/36 | 22/36 |

| Split | Hybrid model | Recall@1 | Recall@5 | MRR@5 | Hit@1 | Hit@5 |
|---|---|---:|---:|---:|---:|---:|
| Validation | Base | 3.80% | 25.86% | 0.27269 | 6/36 | 18/36 |
| Validation | Fine-tuned | 3.80% | 24.40% | 0.27731 | 6/36 | 18/36 |
| Test | Base | 9.95% | 27.41% | 0.30417 | 8/36 | 16/36 |
| Test | Fine-tuned | 9.95% | 27.28% | 0.30417 | 8/36 | 16/36 |

### Data and selection

The [v2 split](../datasets/splits-v2.json) appends only the 100 indexed
batch-3000 IDs to training, preserving all original assignments. The split
is 210/40/40 with 32/4/4 baselines excluded from fault evaluation. The
pair builder also excludes seeds 3031, 3046, 3062 and 3070. These four
remain in the search corpus. The 174 eligible faults give 540 directed
positive pairs from 165 distinct anchors. Nine singleton cases can supply
negatives. Each pair includes one same-scenario different-service case
and one same-service different-scenario case, both within source.

The shared `features(events, metrics)` function uses per-service error
types, occurrence counts, the first 90 characters of first messages and
changes in mean error rate (percentage points) and p95 (ms) across the
label-free boundary defined above. Missing changes are omitted. It takes
no label, ID, seed or scenario input. The model truncates dense training
and cosine inputs to its 256-token limit. The hybrid store splits long
inputs into overlapping chunks as in production.

The starting model was `sentence-transformers/all-MiniLM-L6-v2`, revision
`c9745ed1d9f207416be6d2e6f8de32d1f16199bf`. A preliminary full MPS
trial exhausted GPU memory. Both final trials restarted from the pin on
CPU and trained only the last transformer block. The runner selects MPS
when available with at least 12 GiB recommended memory, CPU otherwise.
Seed 42, AdamW, gradient norm limit 1, MultipleNegativesRankingLoss with
default cosine scale 20, batches up to eight and one sampled pair per
anchor per epoch. Batching excludes other examples whose documents would
be positives for an anchor. Validation dense MRR selected **1e-5, epoch 1**.

| Learning rate | Epoch 1 validation MRR | Epoch 2 validation MRR |
|---|---:|---:|
| 1e-6 | 0.36925 | 0.36925 |
| 1e-5 | 0.36936 | 0.36879 |

### Postmortem regression

The feasibility harness indexed 240 documents, calibrated thresholds on
51 queries and scored the same held-out 51, excluding the query document.
Both modes passed the no-drop check for micro precision@3.

| Search | Base micro | Fine micro | Base macro | Fine macro |
|---|---:|---:|---:|---:|
| Semantic | 33.33% | 33.33% | 27.66% | 27.66% |
| Hybrid | 33.33% | 33.33% | 28.70% | 28.70% |

### Reproduce locally

Use the backend environment with `backend/requirements-rag.lock.txt`,
`datasets/requirements-rca.txt`, the pinned cached model, both original
indexed batches, converted Sock Shop cases and the feasibility postmortem
file. Run from the repository root. Use the public salt only on benchmarks.

```sh
PY=backend/.venv/bin/python
export HF_HUB_OFFLINE=1 REDACTION_SALT=public-offline-benchmark-only
"$PY" training/embeddings/build_pairs.py
"$PY" training/embeddings/train.py
"$PY" scripts/evaluate-rca.py --embeddings --postmortems
```

`training/embeddings/evaluate.py --postmortems` runs the same comparison.
The regression flag reruns both models and modes through postmortem_eval.py
and exits unsuccessfully on a drop. The ignored `models/opsguard-minilm-v1/`
directory contains weights, tokenizer, training.json, results.json and
README.md. For a local trial set `EMBEDDING_MODEL_PATH` to the absolute
model directory, restart the backend and rebuild the knowledge index
in a separate collection. Local loading is offline and uses a content
fingerprint to isolate vectors. Unset the path and restore the original
collection to use the default. No weights are distributed in this PR.

## V3 anomaly detection and root-cause ranking

**The ranker with the simple detector scored 21/36 (58.3%) on the original
test.** It beat BARO's 15/36 numerically, but the difference was not
statistically significant (9 wins, 3 losses, exact p = 0.146). With
Isolation Forest the ranker tied the original bar at 15/36. On test_b,
the ranker significantly outperformed the corresponding BARO with both
detectors. **test_b contains datagen systems only.**

The batch-5000 gate passed (see DATAGEN.md). splits-v3.json preserves
every v2 assignment and adds all 100 indexed runs to test_b. Neither
test set supplied training data, retrieval examples, thresholds or model
selection. The original faults comprise 18 datagen and 18 Sock Shop cases.

### Alert timing

| Set | Detector | Faults with alert | Early | Baselines alerted | Median delay (s) | Range (s) |
|---|---|---|---|---|---|---|
| Original | Simple | 35/36 | 18/36 | 4/4 | −0.73 | −690 to 10 |
| Original | Isolation Forest | 30/36 | 4/36 | 0/4 | 16.13 | −700 to 690 |
| test_b | Simple | 80/80 | 16/80 | 18/20 | 4.02 | −8.18 to 36.06 |
| test_b | Isolation Forest | 77/80 | 7/80 | 8/20 | 13.97 | −15.57 to 56.06 |

Isolation Forest reduced early alerts but **missed the 34/36 coverage
target**. Counts include early alerts. Delay is the first alert's
availability time minus fault start, excluding misses. RCA uses the first
flagged window's start as the change boundary. Alert availability is
10 seconds later for the simple detector and 20 seconds later for two
consecutive flagged windows on the same service. Recorded evidence after
the trigger is available for retrospective RCA.

Each service's 120-tree Isolation Forest (seed 42) learned from complete
10-second training baseline and pre-fault windows only (707 per datagen
service and 3,888 per Sock Shop service). Inputs were 5xx and 4xx counts
per request, p95 latency, requests per second and occurrence counts for
the most frequent normal error types (up to eight, five observed).
Validation searched negative score_samples from 0.300 through 0.800 in
0.002 steps per system. Minimize misses beyond one, then early alerts
plus baseline alerts plus misses, then misses, absolute median delay and
finally prefer higher thresholds. Datagen at 0.550 alerted on 18/18
faults, none early, and 0/4 baselines. Sock Shop at 0.696 alerted on
18/18 faults, seven early. Service names identify the system at inference.

### Model selection and interpretation

Training used Isolation Forest boundaries and 806 candidate rows from
178 training faults. Features include post-boundary mean and peak shifts
from prior mean error rate and p95, error and status counts, first error,
graph depth, BARO rank and score, and vote share among five base hybrid
neighbors excluding the query itself. Missing features use zero.
Standardized logistic regression at C of 0.01, 0.1, 1 and 10 got 21,
21, 20 and 20 correct on 36 validation faults. Gradient boosting at
learning rate 0.05 with 50 and 120 trees respectively got 21 and 21 hits
at depth one, 23 and 24 at depth two and 26 and 26 at depth three (each
count out of 36). The first tied winner used 50 trees at depth three. A
200-tree random forest predicts category from case means and maxima.
All estimators use seed 42. Both detector evaluations use the same models.

All untriggered faults count as misses for every method. Brackets give
95% Wilson intervals in percent. Only RCAEval has meaningful top-3.
Only method and Only BARO count discordant top-1 hits for two-sided exact
McNemar tests against **BARO with the same detector**. At unadjusted
p < 0.05 on the original set, the three error rules lost to simple BARO.
Base retrieval (similar), tuned retrieval (fine) and fine-model
fusion with BARO beat isolation BARO. On test_b, similar,
fine, fusion, ranker and event-only beat BARO under each detector.
These are exploratory comparisons without multiplicity correction.

Fusion keeps the previous 0.75 retrieval weight. Event-only removes
metrics, BARO and votes from the ranker after triggering, retaining the
recorded case events. It approximates missing features in the optional
API, whose shorter evidence window differs. Full offline accuracy should
not be attributed to the UI. Hybrid postmortem held-out precision@3
(51 queries) stayed at 33.33% before and after.

**Interpretation.** With the simple detector on test_b, similar cases alone
reach 54/80 (67.5%) and the ranker reaches 55/80 (68.8%) versus BARO at
16/80. Most of the gain appears to come from recognising recurring failure
patterns in a system with training history. Batch-3000 and batch-5000
come from the same generator. On Sock Shop the ranker does not beat BARO
(10/18 versus 11/18). Event-only predictions, the original live fallback, score 10/36 on the original test and 3/18 on Sock Shop, so
ROOT_CAUSE_RANKER_ENABLED remains off by default. See the live parity check below.
Isolation Forest is better for reducing alert noise, cutting early alerts
from 18 to 4 and false alerts on clean test_b runs from 18/20 to 8/20.
It misses 6/36 faults, so RCA keeps the simple detector for now.

### Reproduction

Use the backend RAG environment with datasets/requirements-rca.txt,
the generated data and the previous local fine-tuned MiniLM. See
training/ranker/MODEL_CARD.md for deployment limits. These commands
regenerate the split, fit local joblib files under models/ and score
both detectors. Use simple or isolation to run only one.

```sh
backend/.venv/bin/python -m training.anomaly.data
backend/.venv/bin/python -m training.anomaly.detector
backend/.venv/bin/python -m training.ranker.train
backend/.venv/bin/python scripts/evaluate-rca.py --detector both
```

### Simple detector


#### Original test

|Method|Top 1|Category|Only method|Only BARO|Exact p|
|---|---|---|---|---|---|
|most|5/36 13.9% [6.1, 28.7]|—|3|13|0.021271|
|first|3/36 8.3% [2.9, 21.8]|—|1|13|0.0018311|
|non_dependency|5/36 13.9% [6.1, 28.7]|—|3|13|0.021271|
|majority|10/36 27.8% [15.8, 44.0]|13/36 36.1% [22.5, 52.4]|5|10|0.30176|
|topology|7/36 19.4% [9.8, 35.0]|—|6|14|0.11532|
|onset|15/36 41.7% [27.1, 57.8]|—|10|10|1|
|BARO|15/36 41.7% [27.1, 57.8]|—|—|—|—|
|NSigma|13/36 36.1% [22.5, 52.4]|—|0|2|0.5|
|similar|13/36 36.1% [22.5, 52.4]|20/36 55.6% [39.6, 70.5]|8|10|0.81453|
|ranker|21/36 58.3% [42.2, 72.9]|26/36 72.2% [56.0, 84.2]|9|3|0.146|
|event-only|10/36 27.8% [15.8, 44.0]|23/36 63.9% [47.6, 77.5]|7|12|0.35928|
|fine|14/36 38.9% [24.8, 55.1]|20/36 55.6% [39.6, 70.5]|9|10|1|
|fusion|16/36 44.4% [29.5, 60.4]|—|10|9|1|

Sock Shop subset

|Method|Top 1|Top 3|Category|Only method|Only BARO|Exact p|
|---|---|---|---|---|---|---|
|most|0/18 0.0% [0.0, 17.6]|0/18 0.0% [0.0, 17.6]|—|0|11|0.00097656|
|first|0/18 0.0% [0.0, 17.6]|0/18 0.0% [0.0, 17.6]|—|0|11|0.00097656|
|non_dependency|0/18 0.0% [0.0, 17.6]|0/18 0.0% [0.0, 17.6]|—|0|11|0.00097656|
|majority|3/18 16.7% [5.8, 39.2]|3/18 16.7% [5.8, 39.2]|9/18 50.0% [29.0, 71.0]|0|8|0.0078125|
|topology|0/18 0.0% [0.0, 17.6]|10/18 55.6% [33.7, 75.4]|—|0|11|0.00097656|
|onset|6/18 33.3% [16.3, 56.3]|15/18 83.3% [60.8, 94.2]|—|2|7|0.17969|
|BARO|11/18 61.1% [38.6, 79.7]|15/18 83.3% [60.8, 94.2]|—|—|—|—|
|NSigma|9/18 50.0% [29.0, 71.0]|15/18 83.3% [60.8, 94.2]|—|0|2|0.5|
|similar|4/18 22.2% [9.0, 45.2]|12/18 66.7% [43.7, 83.7]|11/18 61.1% [38.6, 79.7]|2|9|0.06543|
|ranker|10/18 55.6% [33.7, 75.4]|13/18 72.2% [49.1, 87.5]|13/18 72.2% [49.1, 87.5]|2|3|1|
|event-only|3/18 16.7% [5.8, 39.2]|4/18 22.2% [9.0, 45.2]|12/18 66.7% [43.7, 83.7]|0|8|0.0078125|
|fine|5/18 27.8% [12.5, 50.9]|11/18 61.1% [38.6, 79.7]|10/18 55.6% [33.7, 75.4]|3|9|0.146|
|fusion|7/18 38.9% [20.3, 61.4]|13/18 72.2% [49.1, 87.5]|—|4|8|0.3877|

#### test_b

|Method|Top 1|Category|Only method|Only BARO|Exact p|
|---|---|---|---|---|---|
|most|24/80 30.0% [21.1, 40.8]|—|16|8|0.15159|
|first|24/80 30.0% [21.1, 40.8]|—|14|6|0.11532|
|non_dependency|24/80 30.0% [21.1, 40.8]|—|16|8|0.15159|
|majority|28/80 35.0% [25.5, 45.9]|18/80 22.5% [14.7, 32.8]|24|12|0.065245|
|topology|21/80 26.2% [17.9, 36.8]|—|18|13|0.47313|
|onset|24/80 30.0% [21.1, 40.8]|—|22|14|0.24298|
|BARO|16/80 20.0% [12.7, 30.0]|—|—|—|—|
|NSigma|16/80 20.0% [12.7, 30.0]|—|0|0|1|
|similar|54/80 67.5% [56.6, 76.8]|39/80 48.8% [38.1, 59.5]|43|5|1.368e-08|
|ranker|55/80 68.8% [57.9, 77.8]|58/80 72.5% [61.9, 81.1]|42|3|8.655e-10|
|event-only|41/80 51.2% [40.5, 61.9]|42/80 52.5% [41.7, 63.1]|32|7|7.0255e-05|
|fine|53/80 66.2% [55.4, 75.7]|38/80 47.5% [36.9, 58.3]|42|5|2.458e-08|
|fusion|53/80 66.2% [55.4, 75.7]|—|42|5|2.458e-08|

### Isolation Forest


#### Original test

|Method|Top 1|Category|Only method|Only BARO|Exact p|
|---|---|---|---|---|---|
|most|5/36 13.9% [6.1, 28.7]|—|4|8|0.3877|
|first|3/36 8.3% [2.9, 21.8]|—|1|7|0.070312|
|non_dependency|5/36 13.9% [6.1, 28.7]|—|4|8|0.3877|
|majority|9/36 25.0% [13.8, 41.1]|9/36 25.0% [13.8, 41.1]|8|8|1|
|topology|7/36 19.4% [9.8, 35.0]|—|5|7|0.77441|
|onset|11/36 30.6% [18.0, 46.9]|—|7|5|0.77441|
|BARO|9/36 25.0% [13.8, 41.1]|—|—|—|—|
|NSigma|8/36 22.2% [11.7, 38.1]|—|0|1|1|
|similar|18/36 50.0% [34.5, 65.5]|18/36 50.0% [34.5, 65.5]|10|1|0.011719|
|ranker|15/36 41.7% [27.1, 57.8]|24/36 66.7% [50.3, 79.8]|7|1|0.070312|
|event-only|9/36 25.0% [13.8, 41.1]|18/36 50.0% [34.5, 65.5]|8|8|1|
|fine|17/36 47.2% [32.0, 63.0]|18/36 50.0% [34.5, 65.5]|9|1|0.021484|
|fusion|17/36 47.2% [32.0, 63.0]|—|9|1|0.021484|

Sock Shop subset

|Method|Top 1|Top 3|Category|Only method|Only BARO|Exact p|
|---|---|---|---|---|---|---|
|most|0/18 0.0% [0.0, 17.6]|0/18 0.0% [0.0, 17.6]|—|0|5|0.0625|
|first|0/18 0.0% [0.0, 17.6]|0/18 0.0% [0.0, 17.6]|—|0|5|0.0625|
|non_dependency|0/18 0.0% [0.0, 17.6]|0/18 0.0% [0.0, 17.6]|—|0|5|0.0625|
|majority|2/18 11.1% [3.1, 32.8]|2/18 11.1% [3.1, 32.8]|5/18 27.8% [12.5, 50.9]|2|5|0.45312|
|topology|0/18 0.0% [0.0, 17.6]|6/18 33.3% [16.3, 56.3]|—|0|5|0.0625|
|onset|4/18 22.2% [9.0, 45.2]|5/18 27.8% [12.5, 50.9]|—|0|1|1|
|BARO|5/18 27.8% [12.5, 50.9]|7/18 38.9% [20.3, 61.4]|—|—|—|—|
|NSigma|5/18 27.8% [12.5, 50.9]|6/18 33.3% [16.3, 56.3]|—|0|0|1|
|similar|7/18 38.9% [20.3, 61.4]|11/18 61.1% [38.6, 79.7]|9/18 50.0% [29.0, 71.0]|3|1|0.625|
|ranker|6/18 33.3% [16.3, 56.3]|10/18 55.6% [33.7, 75.4]|11/18 61.1% [38.6, 79.7]|2|1|1|
|event-only|2/18 11.1% [3.1, 32.8]|3/18 16.7% [5.8, 39.2]|7/18 38.9% [20.3, 61.4]|2|5|0.45312|
|fine|7/18 38.9% [20.3, 61.4]|10/18 55.6% [33.7, 75.4]|9/18 50.0% [29.0, 71.0]|3|1|0.625|
|fusion|7/18 38.9% [20.3, 61.4]|10/18 55.6% [33.7, 75.4]|—|3|1|0.625|

#### test_b

|Method|Top 1|Category|Only method|Only BARO|Exact p|
|---|---|---|---|---|---|
|most|24/80 30.0% [21.1, 40.8]|—|15|7|0.1338|
|first|23/80 28.8% [20.0, 39.5]|—|15|8|0.21004|
|non_dependency|24/80 30.0% [21.1, 40.8]|—|15|7|0.1338|
|majority|28/80 35.0% [25.5, 45.9]|18/80 22.5% [14.7, 32.8]|25|13|0.072951|
|topology|20/80 25.0% [16.8, 35.5]|—|17|13|0.58466|
|onset|17/80 21.2% [13.7, 31.4]|—|14|13|1|
|BARO|16/80 20.0% [12.7, 30.0]|—|—|—|—|
|NSigma|17/80 21.2% [13.7, 31.4]|—|1|0|1|
|similar|50/80 62.5% [51.5, 72.3]|38/80 47.5% [36.9, 58.3]|38|4|5.6531e-08|
|ranker|51/80 63.8% [52.8, 73.4]|53/80 66.2% [55.4, 75.7]|38|3|1.0479e-08|
|event-only|40/80 50.0% [39.3, 60.7]|40/80 50.0% [39.3, 60.7]|30|6|6.9602e-05|
|fine|51/80 63.8% [52.8, 73.4]|38/80 47.5% [36.9, 58.3]|38|3|1.0479e-08|
|fusion|51/80 63.8% [52.8, 73.4]|—|38|3|1.0479e-08|

## V3 Colab fine-tuning protocol

The [Colab guide](../training/llm/README.md)
covers the single-command export, training and importing results.json.
The export verified 178 training, 36 validation and 116 held-out fault
targets. Baselines have no root service and are excluded. Plain and hinted
examples represent the same cases. Training hints use three-fold
cross-fitting. Validation and test hints use the frozen ranker.
One verified target per case supplies the service and category. Evidence
is copied from observations and confidence 1.0 denotes target certainty,
so generated confidence should not be treated as calibrated.

The per-case predictions reproduce the simple-detector references.
BARO and the ranker respectively scored 15/36 and 21/36 on the original
test and 16/80 and 55/80 on datagen-only test_b. An undetected case
remains a reference miss. The LLM sees the available observations for
every supplied fault. This measures diagnosis given a case, independently
of whether an alert would have been raised. Hybrid postmortem precision@3
on 51 held-out queries remained 33.33% before and after the export changes.

<!-- llm-v3-start -->
## Colab LoRA evaluation

Base model `unsloth/Llama-3.2-3B-Instruct`. One adapter trained on both prompt variants.
Strict scoring requires the complete response to satisfy the original schema and evidence rules.
Lenient scoring reads the first valid JSON object and checks only its root_cause_service against the candidates.
Invalid answers count as misses in both modes. Brackets show 95% Wilson intervals.
Paired columns and invalid counts are shown on separate lines, strict above lenient.
Paired columns give wins/losses and two-sided exact McNemar p against the simple-detector references.
Tests are unadjusted. Test B contains datagen only.

Best validation checkpoint was epoch 3.

### Original test

| Method | Strict top-1 | Lenient top-1 | Invalid | vs BARO | vs ranker |
|---|---|---|---|---|---|
| base | 0/36 0.0% [0.0, 9.6] | 9/36 25.0% [13.8, 41.1] | 36<br>0 | 0/15, p = 6.1035e-05<br>7/13, p = 0.26318 | 0/21, p = 9.5367e-07<br>5/17, p = 0.016901 |
| base + ranker hints | 0/36 0.0% [0.0, 9.6] | 11/36 30.6% [18.0, 46.9] | 36<br>0 | 0/15, p = 6.1035e-05<br>7/11, p = 0.48068 | 0/21, p = 9.5367e-07<br>4/14, p = 0.030884 |
| tuned | 19/36 52.8% [37.0, 68.0] | 19/36 52.8% [37.0, 68.0] | 1<br>0 | 10/6, p = 0.4545<br>10/6, p = 0.4545 | 7/9, p = 0.80362<br>7/9, p = 0.80362 |
| tuned + ranker hints | 22/36 61.1% [44.9, 75.2] | 22/36 61.1% [44.9, 75.2] | 0<br>0 | 10/3, p = 0.092285<br>10/3, p = 0.092285 | 5/4, p = 1<br>5/4, p = 1 |

### Test B

| Method | Strict top-1 | Lenient top-1 | Invalid | vs BARO | vs ranker |
|---|---|---|---|---|---|
| base | 0/80 0.0% [0.0, 4.6] | 26/80 32.5% [23.2, 43.4] | 80<br>0 | 0/16, p = 3.0518e-05<br>22/12, p = 0.12145 | 0/55, p = 5.5511e-17<br>6/35, p = 4.8736e-06 |
| base + ranker hints | 0/80 0.0% [0.0, 4.6] | 25/80 31.2% [22.2, 42.1] | 80<br>0 | 0/16, p = 3.0518e-05<br>20/11, p = 0.14961 | 0/55, p = 5.5511e-17<br>5/35, p = 1.3826e-06 |
| tuned | 32/80 40.0% [30.0, 51.0] | 33/80 41.2% [31.1, 52.2] | 1<br>0 | 26/10, p = 0.011331<br>27/10, p = 0.0076321 | 7/30, p = 0.00019108<br>7/29, p = 0.00031255 |
| tuned + ranker hints | 41/80 51.2% [40.5, 61.9] | 42/80 52.5% [41.7, 63.1] | 1<br>0 | 30/5, p = 2.2362e-05<br>31/5, p = 1.2913e-05 | 4/18, p = 0.0043435<br>4/17, p = 0.0071974 |

<!-- llm-v3-end -->

**Interpretation.** On the original test the fine-tuned model scored 19/36
alone and 22/36 with hints, against BARO at 15/36 and the ranker at 21/36.
The hinted model's one-case lead over the ranker is not statistically
significant (5 wins, 4 losses, exact p = 1). On datagen-only test_b,
the fine-tuned model scored 32/80 alone and 41/80 with hints under strict
scoring. Both significantly beat BARO (16/80) and lost to the ranker
(55/80). The hinted model gained 4 cases and lost 18 against the ranker.
It correctly overrode 4 wrong choices and incorrectly changed 17 correct
choices. The remaining loss named the right service but repeated an
evidence line. Lenient scoring recovers that answer (42/80) and shows
that the zero-shot base model got 9/36 and 26/80 right despite failing
strict parsing on every case. **The ranker should choose the root cause
and the LLM should explain it.** Explanation quality remains untested.
Every training target had confidence 1.0, so the LLM's confidence field
is meaningless as an estimate of correctness.

## Change correlation

The [seed 7000 check](DATAGEN.md#change-correlation-check) ranked the
injected deploy first for 2/2 bad-config runs. All 3 harmless deploys
also appeared as suspects (3/18 other runs). With one deploy at most per
run and a lookback longer than the entire observation, this is a check
of matching and ordering. It cannot measure how well the system chooses
among competing deployments. No model was retrained.

Ran the Loghub ingest_eval.py command above with load concurrency one
before and after this change. Both runs accepted 3,573/3,573 realistic
events and 32,000/32,000 load events. Grouping stayed at 99.3% accuracy
with 118 groups. The redaction audit was unchanged at zero IP matches,
666 username-like matches and two hostname matches. The change webhook's
author and description redaction is tested separately.

The first measurements were 1,617.0 versus 165.8 realistic events/s
and 1,162.1 versus 92.4 load events/s. These runs were hours apart and
the later load run overlapped local tests. The benchmark uses asynchronous
incident ingest, which does not query changes on admission.

A back-to-back repeat with --skip-load on main (a399cfc) and the new
branch using the same Python environment accepted all 3,573 events in
each run. Throughput was 288.3 and 366.5 events/s respectively, p95
latency 27.40 and 16.74 ms, grouping accuracy 99.3% in both. The large
timing variation prevents a reliable speed comparison.

### Scored suspects on a balanced sample

**10/10 real deploys were both likely and ranked first. All 10 harmless
deploys were also labelled likely on at least one incident.** Applying the
same first-incident criterion to both groups gave 10/10 real and 6/10
harmless. These results do not support treating a likely label as proof
that rolling back will help.

[Reproduction commands](DATAGEN.md#balanced-change-check) use seed 7100,
four parallel stacks and 60 seconds per run. Ten bad_config_deploy runs
and ten other faults each contained one deploy. All control deploys
preceded fault onset by 7.4–16.2 seconds. We used the frozen event-only
ranker on the drained incident database, the default 60-minute lookback
and the [scoring rule](INTEGRATIONS.md#suspect-scores) fixed before
generation. The product's ranker remains disabled by default.

| Check | Runs |
|---|---|
| Real deploy first and likely on the affected service's first new incident during the fault | 10/10 |
| Harmless deploy first and likely under the same rule | 6/10 |
| Harmless deploy likely on any incident, counting each run once | 10/10 |
| Harmless deploy met both rollback-note conditions on any incident | 6/10 |

The last two rows include background incidents. Two controls had no
new incident on the affected service during the fault and stayed in the
denominator. The two 6/10 rows use different criteria and include different
runs. All changes fell inside the highest recency band. A same-service
match within 15 minutes reaches 70 points even without a rank bonus.
No control had three qualifying pre-change errors. There were only
three candidate services and one deploy per stack, so the sample tests
false alarms but cannot assess ordering among competing deploys. The
multi-change API test covers ordering and the prior-error penalty.
No rollback was executed.

The Loghub ingest_eval.py replay with --skip-load before (3d7ed36) and
after scoring accepted 3,573/3,573 in both runs. Grouping accuracy stayed
at 99.3%. The redaction audit again counted zero IP, 666 username-like and
two hostname matches. Throughput was 1,727.7 and 1,646.8 events/s and p95
was 3.48 and 3.90 ms. These numbers cover asynchronous incident ingestion,
not the cost of computing suspect scores on reads.

### Category guard on the same 7100 runs

Replaying the frozen event windows and verifying saved service ranks
with `PYTHONPATH=backend backend/.venv/bin/python datagen/replay_categories.py datasets/generated/balanced-changes-7100`
gave the following counts. A network, hardware or capacity prediction
at probability ≥0.60 caps the label at possible without changing order.

| Runs | Original | Guarded |
|---|---|---|
| Harmless deploy likely on any incident | 10/10 | 9/10 |
| Harmless deploy likely on first affected incident | 6/10 | 6/10 |
| Harmless deploy eligible for rollback note | 6/10 | 5/10 |
| Real deploy likely and first | 10/10 | 9/10 |

The guard lost one true match while removing one false alarm. It did
not improve the first-incident false positive count. This small replay
uses the existing uncalibrated classifier and provides no evidence that
automatic rollback would be safe.

### Resolution feedback and retrieval

Ran the hybrid postmortem_eval.py benchmark before and after adding
resolved documents and excluding the originating incident in incident
search. The frozen corpus has 51 held-out queries.

| Held-out measure | Before | After |
|---|---:|---:|
| Precision@3 | 33.33% | 33.33% |
| Recall@3 | 4.68% | 4.68% |

This checks for regression on the existing corpus. It does not estimate
the benefit of accumulating real feedback. An in-memory Qdrant test
checks that a resolved document is searchable and can be excluded by ID.

### Live request metrics and ranker parity

Using the [local ranker prerequisites](INCIDENT_EVENT_CONTRACT.md#optional-predicted-root-cause)
and both frozen test sets, run

```sh
HF_HUB_OFFLINE=1 backend/.venv/bin/python scripts/check-live-parity.py
RUN_RCA_PARITY=1 HF_HUB_OFFLINE=1 backend/.venv/bin/python -m pytest backend/tests/test_metrics.py -q
backend/.venv/bin/python datagen/check_metrics.py
```

For each case, the script loads historical events and metrics into a
fresh in-memory SQLite database and invokes the live incident predictor
on the complete case interval. Direct fixture loading preserves the
historical estimated rates and timestamps. The live request check below
exercises the HTTP transport separately. Comparison includes the ordered
top three, their probabilities, predicted category, category confidence
and abstention. We also compared against predictions saved before
moving the feature code. No retraining or threshold changes were made.

| Frozen split | Exact matches including baselines | Abstentions | Top-1 on faults |
|---|---:|---:|---:|
| Original test | 40/40 | 1 fault | 21/36 (58.3%) |
| test_b | 100/100 | 2 baselines | 55/80 (68.8%) |

The first pass had one confidence discrepancy on test_b seed 5025.
BARO scored user-service and order-service at 1.0 each. Alphabetical
database order reversed the equal-score ranks relative to datagen.
Using the original service order for feature columns fixed both
probabilities. Final mismatches were zero. Parity covers equal evidence.
An incident viewed mid-run can have less history or fewer completed
windows than the complete replay.

| Scenario | Seed | Requests | Matched service windows |
|---|---:|---:|---:|
| bad_config_deploy | 8000 | 1,238 | 12/12 |
| slow_dependency | 8001 | 1,370 | 12/12 |
| dependency_5xx | 8002 | 2,854 | 12/12 |

The check compared backend rows against independent access-log counts,
rates and nearest-rank p50 and p95 with absolute tolerance 0.000001.
All 36 windows matched. On benchmarks/feasibility/ingest_eval.py
with --skip-load, before and after both accepted 3,573/3,573 events
with 99.3% grouping accuracy. Both redaction audits counted 0 IPs,
666 username-like matches and 2 hostnames.

## Full stack database comparison

[Actions run 50966631649](https://github.com/rrayyann7811/OpsGuard-AI/actions/runs/50966631649)
tested fead4f3 with Loghub dd61d0952749ee7963bde24220d1be5ede023033.
The before column uses the earlier queued SQLite results above. The two
new jobs ran on separate GitHub runners, so timings indicate single-run
performance and include host variation.

| Measurement | SQLite before | SQLite after | Postgres 17 after |
| --- | ---: | ---: | ---: |
| Quick accepted | 3,573/3,573 | 3,573/3,573 | 3,573/3,573 |
| Incidents / labels | 118 / 123 | 118 / 123 | 118 / 123 |
| Exact grouping accuracy | 99.30% | 99.30% | 99.30% |
| Quick events/s | — | 1,111.0 | 812.3 |
| Quick p99 ms | — | 9.76 | 10.75 |
| 300/s stored occurrences | 6,000 | 6,000 | 6,000 |
| 300/s aggregated rows | 659 | 657 | 653 |
| 300/s HTTP 202 p99 ms | 47.79 | 157.97 | 165.10 |
| 1,000/s stored occurrences | 20,000 | 20,000 | 20,000 |
| 1,000/s aggregated rows | 1,665 | 1,670 | 1,667 |
| 1,000/s HTTP 202 p99 ms | 41.54 | 28.59 | 31.34 |

All 20-second storms stored 100% of offered occurrences with zero
publisher or writer drops. HTTP 202 measures admission. The harness
waits for queue drain before checking persisted occurrence counts.
Use the quick and storm commands above with BENCHMARK_POSTGRES_URL set
to a disposable postgresql+psycopg database with schema creation rights.
Each replay creates and drops its own schema. Unset it for SQLite.

## Account and route policy regression check

The SQLite quick replay with `benchmarks/feasibility/run.sh --skip-load`
accepted 3,573/3,573 v1 events before and after the account changes.
Both runs yielded 118 incidents across 123 labels, 99.30% grouping
accuracy and 96.70% alert reduction. The local rerun measured 1,521.6
events/s and 10.30 ms p99. The disposable harness opts out of interactive
login for health polling and retains bearer authentication for ingestion.
The Compose check exercises authenticated reads with Secure cookies.

## SLO and outage replay (2026-12-22)

The frozen splits contain 36 faults and 4 baselines on test and 80 faults
and 20 baselines on test_b (batch-5000). Both detectors see the same
complete ten-second windows via app.observations.request_windows. Where
explicit counts are absent, timestamped 5xx events supply counts. The
existing label-free detector compares against the prior mean plus three
standard deviations. Both decisions are timed at window close.

| Split | Detector | Any fault-run signal | Early first | First at/after injection | Median delay for those hits | Baselines alerted |
|---|---|---:|---:|---:|---:|---:|
| test | Burn | 26/36 | 4 | 22/36 | 6.13 s | 0/4 |
| test | Existing | 35/36 | 18 | 17/36 | 5.00 s | 4/4 |
| test_b | Burn | 80/80 | 17 | 63/80 | 5.96 s | 5/20 |
| test_b | Existing | 80/80 | 16 | 64/80 | 4.88 s | 18/20 |

The stricter first-hit measure excludes early signals even if a later page
fires. Counting any post-start episode gives 24/36 and 79/80 for burn.
The five affected test_b baselines produced seven burn episodes. The
existing detector returns only its first signal.

| Split | Exactly one outage with incidents | Outage origin top-1 | Ranker alone | Baselines with an outage |
|---|---:|---:|---:|---:|
| test | 17/36 (47.2%) | 21/36 (58.3%) | 21/36 | 4/4 |
| test_b | 80/80 (100%) | 55/80 (68.8%) | 55/80 | 20/20 |

Replay uses first occurrences per incident signature plus alert starts,
the datagen service graph, and a 120-second span. Services without known
edges stay isolated. Score the earliest outage, counting missing origins
as misses. Full-run ranker predictions are shared with the standalone
comparison, so this measures attribution after the run. Live predictions
can have less evidence. Every baseline included ordinary error events,
so grouping alone offered no baseline suppression.

Limitations include synthetic traffic, a mixed original split including
Sock Shop, and compressed long/short pairs of 30/10 and 60/20 seconds.
Targets were 99.9% availability and 99% of p95 windows below 500 ms,
minimum 100 requests. The replay evaluates every window, omitting the
production scheduler delay. These figures cannot predict production
paging volume. The separate feasibility replay (`bash benchmarks/feasibility/run.sh --skip-load`)
held grouping accuracy at 0.9930 before and after (118 groups from 3,573 events).

Reproduce from the repository root with the frozen datasets, ranker,
cached embedding model and RCA dependencies installed.

```sh
export PYTHONPATH=backend:. HF_HUB_OFFLINE=1 TZ=UTC
backend/.venv/bin/python scripts/slo_rank.py > /tmp/slo-ranks.jsonl
backend/.venv/bin/python scripts/slo_replay.py /tmp/slo-ranks.jsonl
```

### Direct-neighbour outage replay after PR #24

This rerun supersedes the outage results above. It uses the same frozen
ranker outputs and compressed burn settings. Grouping runs at 30-second
ticks in each recording, starting 30 seconds after the earliest member
start. Affected services are distinct services with incident signatures or
burn episodes. Metrics alone do not count. A direct edge between affected
services is required to open an outage.

| Measure | test | test_b (batch-5000) |
|---|---:|---:|
| Baselines with any outage, before → after | 4/4 → 4/4 | 20/20 → 18/20 |
| Faults with exactly one outage, before → after | 17/36 → 17/36 | 80/80 → 80/80 |
| Faults touching one service | 8/36 | 0/80 |
| Outages on those single-service faults | 0 | 0 |
| Multi-service faults | 28 | 80 |
| Earliest outage origin top-1 on multi-service faults | 11/28 (39.3%) | 55/80 (68.8%) |
| Ranker alone on the same multi-service faults | 16/28 (57.1%) | 55/80 (68.8%) |

Missing outages count as origin misses. The original split includes Sock
Shop services without dependency edges in this replay. A single outage
does not imply that all signatures joined it. Full-run predictions may
use evidence unavailable at opening time.

Ordinary errors, including HTTP 400 events, remain incident inputs. Of
the 20 synthetic test_b baselines, 15 recorded incidents on all three
services and three on order and user. The remaining two touched only
payment and user, which have no direct edge. Grouping still produces
outages on 90% of these baselines. Requiring multiple services cannot
by itself filter routine errors on neighbouring services.

The separate feasibility replay (`bash benchmarks/feasibility/run.sh --skip-load`)
retained 0.9930 grouping accuracy before and after, with 118 groups
from 3,573 events.

### Requiring a firing SLO alert at outage opening

We reran `scripts/slo_replay.py` with the same frozen predictions, incident
signatures, compressed burn windows and 30-second grouping ticks used for
PR #25. The replay checks whether an alert was firing **at the tick**,
including when the recording contains a later resolution. A firing alert
and a directly affected neighbour must coincide within the 120-second
start window. Incidents can precede the alert. An alert that clears before
a qualifying tick cannot open an outage.

| Measure | test | test_b (batch-5000) |
|---|---:|---:|
| Baselines with an outage, PR #25 → gated | 4/4 → 0/4 | 18/20 → 3/20 |
| Faults with exactly one outage, PR #25 → gated | 17/36 → 16/36 | 80/80 → 77/80 |
| Faults with no outage and no burn alert at any point | 10/36 | 0/80 |
| Faults with a burn alert but no qualifying outage | 10/36 | 3/80 |
| Faults with multiple outages | 0/36 | 0/80 |
| Outage origin top-1 on all multi-service faults | 10/28 (35.7%) | 54/80 (67.5%) |
| Standalone ranker on those multi-service faults | 16/28 (57.1%) | 55/80 (68.8%) |
| Origin top-1 among multi-service faults that formed an outage | 10/16 (62.5%) | 54/77 (70.1%) |

The no-alert count includes every run with zero burn episodes. A run with
an early page counts as alerted here. An alert alone is insufficient
without an eligible neighbour at a grouping tick. Three synthetic
test_b baselines still met both conditions, so this signal remains an
imperfect proxy for user impact. Results depend on compressed windows,
synthetic traffic, available dependency edges and full-run predictions.

**Why PR #25 reported 39.3% while the ranker got 21/36.** Replaying the
prior revision showed that five of the ranker's 21 correct predictions
were on the eight single-service faults. That leaves 16 correct predictions
on 28 multi-service faults. Ten of those 28 runs had no outage, including
five that the ranker got right. The end-to-end metric counts missing
outages as misses, leaving 11/28 (39.3%). On the 18 multi-service runs
with an outage, the earliest outage and standalone ranker agreed on all
11 hits and seven misses. Of those 18 runs, 17 formed exactly one outage.
The new gate leaves six correct multi-service ranker predictions without
an outage on test, giving 10/28.

The separate feasibility replay (`bash benchmarks/feasibility/run.sh --skip-load`)
retained 0.9930 grouping accuracy before and after, with 118 predicted
groups from 3,573 events.

## Notification fan-out on test_b (batch-5000)

We replayed the 100 recordings through SQLite outboxes with one Slack,
Teams and PagerDuty channel each, using the compressed burn windows and
30-second outage ticks above. Each tick routed only transitions available
at that time, with the default 15-minute update limit. The replay counts
distinct PagerDuty keys per run. It sends no requests to vendors.
The before column counts the old default of one page per availability
episode plus one per outage, reproduced on the same records.

| PagerDuty opens | Before | After | Before per run | After per run |
|---|---:|---:|---:|---:|
| 80 faults | 268 | 115 | 3.35 | 1.4375 |
| 20 baselines | 10 | 7 | 0.50 | 0.35 |

On faults, 153 availability alerts joined 77 outages. The resulting
115 pages represent those 77 outages and 38 independent alert episodes.
The seven baseline pages represent three outages and four independent
episodes. All 80 fault runs and five of 20 baselines paged. The reduction
is 57.1% on faults and 30% on baselines. One page per outage still allows
several pages during a recording.

**Flapping.** For each service and objective within a recording, count
one flap when a new episode opens within 15 minutes (inclusive) of the
previous resolution. We observed 40 flaps across 31 fault runs and one
flap in one baseline, all availability. This is measured before routing.
We did not merge standalone flaps. Runs are short and synthetic, so we
cannot observe reopenings beyond the end of each recording.

| Routed metric | Faults, total | Per fault | Baselines, total | Per baseline |
|---|---:|---:|---:|---:|
| PagerDuty update triggers | 87 | 1.0875 | 3 | 0.15 |
| PagerDuty resolves | 38 | 0.475 | 4 | 0.20 |
| Slack messages | 682 | 8.525 | 22 | 1.10 |
| Teams messages | 682 | 8.525 | 22 | 1.10 |
| Both chat channels | 1,364 | 17.05 | 44 | 2.20 |

Each chat channel received 272 opens, 224 updates and 186 resolves on
faults, and 10 opens, five updates and seven resolves on baselines.
These totals supersede the checkpoint replay (660 and 21), which did
not evaluate outage updates on ticks with only alert changes. Chat
routing rules are unchanged. No resolution is synthesized at the end of
a recording. Actual human paging depends on downstream policy.

Use the rank output from the SLO replay above and run
`TZ=UTC PYTHONPATH=backend:. backend/.venv/bin/python scripts/notify_replay.py /tmp/slo-ranks.jsonl`.
The feasibility replay (`bash benchmarks/feasibility/run.sh --skip-load`)
accepted 3,573/3,573 events with 118 groups and 0.9930 grouping accuracy
both before and after the ingestion changes.

### Five-minute receiver failure

Run `PYTHONPATH=backend backend/.venv/bin/python scripts/notify_recovery.py`
from the repository root. The fixture uses a disposable SQLite database
and a real local TCP port bound without a listener for 300 seconds. It
routes a standalone availability alert and a separate outage, each with
an open, update and resolve, to all four channel formats. The PagerDuty
endpoint is replaced by the local receiver for this test.

The first poll left eight failed opens pending with 16 dependent
messages queued. After the listener recovered, all 24 requests arrived
with 24 distinct idempotency keys. Four PagerDuty triggers (two opens
and two updates) used two keys and each of the two resolves matched its
trigger. Reopening the database and polling again sent nothing. The
checkpoint drill took 354.1 seconds including backoff. A second drill
with the persistent PagerDuty key migration produced the same 24 unique
deliveries and two matched resolves in 366.3 seconds, including the
300-second outage. The handoff tests also verified that a late join, a
retrying trigger and a process restart preserve the original key. This tests
connection failure and recovery, not a crash after downstream acceptance
before local commit. Receivers must deduplicate ambiguous retries.

### Recovery hold on test_b

Repeat the notification replay above with `--hold-seconds 0` and
`--hold-seconds 30`. Both runs use outage key sharing and default routing.
A flap is a new episode on the same service and objective within 15 minutes
of resolution in the same recording. All observed flaps were availability alerts.

| Split | Flaps before → after | Distinct PagerDuty opens before → after | Opens per run before → after |
| --- | ---: | ---: | ---: |
| 80 faults | 40 → 11 | 115 → 80 | 1.4375 → 1.00 |
| 20 baselines | 1 → 0 | 7 → 5 | 0.35 → 0.25 |

Fault runs with flaps fell from 31 to 10. All 80 faults and the same
number of baselines (5) still paged. One of 81 fault opening requests
reused an existing alert key for an outage. Each chat channel averaged
6.425 messages per fault and 1.30 per baseline with the hold.

The replay compresses the production 300-second hold to three 10-second
windows. Synthetic recordings last only about two minutes. Episodes
still firing at the end are left open, so later resolves and recurrences
can be missed. The results measure page churn within those recordings.

The ingestion check (`bash benchmarks/feasibility/run.sh --skip-load`)
accepted 3,573/3,573 events before and after the batch changes. Both
runs produced 118 groups with 0.9930 grouping accuracy.

## Frozen RCAEval transfer

The existing v3 ranker, BARO and the similar-case vote ran on all 90
numbered RE2-OB cases (Online Boutique) and all 90 numbered RE2-TT cases
(Train Ticket). Neither system contributed training or validation data.
The control uses the original 18 held-out Sock Shop cases. Other Sock Shop
cases were in training, so only OB and TT test transfer to unseen systems.

The simple detector sets the boundary for all three methods. The evaluation
uses the recorded observations, including evidence after the trigger.
A missing alert counts as a miss at both cutoffs. The ranker uses BARO
features and the same five retrieved neighbours as the vote. The index
contains only the 178 frozen v3 training faults. None of their root service
names match the OB or TT targets, so the unmodified vote cannot return a
correct service on either system. No service mapping or retraining was used.

Each cell shows correct cases, accuracy and a 95% Wilson interval in
percent. Paired columns show method-only hits / BARO-only hits and
two-sided exact McNemar p against BARO at the indicated cutoff. These
are unadjusted case-level comparisons. Replicates share fault types and
infrastructure, so the intervals do not measure uncertainty across systems.

| System | Method | Top-1 | vs BARO at 1 | Top-3 | vs BARO at 3 |
|---|---|---|---|---|---|
| Sock Shop | ranker | 10/18 55.6% [33.7, 75.4] | 2/3, p=1 | 13/18 72.2% [49.1, 87.5] | 1/3, p=0.625 |
| Sock Shop | BARO | 11/18 61.1% [38.6, 79.7] | — | 15/18 83.3% [60.8, 94.2] | — |
| Sock Shop | similar-case vote | 4/18 22.2% [9.0, 45.2] | 2/9, p=0.0654297 | 12/18 66.7% [43.7, 83.7] | 2/5, p=0.453125 |
| Online Boutique | ranker | 46/90 51.1% [41.0, 61.2] | 9/9, p=1 | 67/90 74.4% [64.6, 82.3] | 3/5, p=0.726562 |
| Online Boutique | BARO | 46/90 51.1% [41.0, 61.2] | — | 69/90 76.7% [66.9, 84.2] | — |
| Online Boutique | similar-case vote | 0/90 0.0% [0.0, 4.1] | 0/46, p=2.84217e-14 | 0/90 0.0% [0.0, 4.1] | 0/69, p=3.38813e-21 |
| Train Ticket | ranker | 16/90 17.8% [11.2, 26.9] | 7/3, p=0.34375 | 32/90 35.6% [26.4, 45.8] | 6/4, p=0.753906 |
| Train Ticket | BARO | 12/90 13.3% [7.8, 21.9] | — | 30/90 33.3% [24.5, 43.6] | — |
| Train Ticket | similar-case vote | 0/90 0.0% [0.0, 4.1] | 0/12, p=0.000488281 | 0/90 0.0% [0.0, 4.1] | 0/30, p=1.86265e-09 |

The detector fired in all three sets. On Online Boutique the methods tied
at top-1 despite disagreeing on which service was correct in 18 cases.
On Train Ticket the ranker had four more top-1 hits than BARO. Neither
system shows a statistically significant ranker advantage at either cutoff.
The generated test_b gap of 55/80 vs 16/80 should not be extrapolated
to new systems.

### Reproduce the frozen evaluation

Use the v3 training cases, base MiniLM cache, backend RAG environment,
[benchmark dependencies](../datasets/requirements-rca.txt) and existing
trusted model. The SHA-256 of models/root-cause.joblib for this run was
`ed3494ef8906370caa84f1db84357dc252da577a34e5bc6edbc56502f3cad07e`.
Download RE2-OB.zip and RE2-TT.zip from [Zenodo record 14504480](https://zenodo.org/records/14504480)
(version 14590730) into datasets/raw. From the repository root run

```sh
HF_HUB_OFFLINE=1 backend/.venv/bin/python -m training.ranker.unseen OB TT
# Optional control with the existing converted Sock Shop cases
HF_HUB_OFFLINE=1 backend/.venv/bin/python -m training.ranker.unseen SS
```

The evaluator checks the published MD5s and streams numbered replicates
through the Sock Shop converter into datasets/generated/rcaeval-unseen.
It leaves the splits and weights unchanged. The extra OB directory
checkoutservice_cpu/multi-source-data shares the injection time and logs
of replicate 1 and is excluded. Rows without a timestamp cannot enter
a ten-second window. Missing latency columns (including frontend-external
in OB) use the loader's zero fallback for windows without finite values.

## OpenTelemetry Demo trial

### Ingestion regression check

On the same local Loghub checkout, `benchmarks/feasibility/ingest_eval.py --skip-load`
replayed the existing incident endpoint against b92d90d and the OTLP adapter branch.
Both accepted 3,573/3,573 events, produced 118 groups, matched the offline
partition and scored 0.993 grouping accuracy. Throughput was 1,499.2 then
1,246.4 events/s and p95 was 4.44 then 6.63 ms. These are single sequential
runs on a shared machine. They do not measure the new metrics endpoint.

### Astronomy Shop smoke protocol

The [trial guide](../deploy/otel-demo/README.md) describes the full campaign.
This smoke used real third-party software with **injected faults** and
the demo's generated traffic. It does not measure production reliability.
The upstream checkout was 0ebfeb51d756a858415e7dd60781b32c23e5ef74 with
the minimal Compose services, HTTP load generator, browser traffic disabled
and Collector Contrib 0.167.0. Images used the demo's latest service tags.
The local trial used only OTLP receivers and the OpsGuard export pipelines,
without the upstream host monitors or Kafka. The full overlay and extras
configuration also passed the Linux Collector's validation command.

Seed 44 scheduled one no-flag baseline, paymentFailure at 100% and cartFailure
at 100%. Each interval lasted 60 seconds after 60 quiet seconds, with 30
seconds between runs. The expected service is the flag target. The local
SQLite database retained state throughout. The trial used a 99.9% availability
target and a 99% latency target at 500 ms, with the normal minimum of 100
requests and the default burn windows.

A detection is a new SLO alert starting on any monitored service during
the active interval [start, end). Delay is measured from flag activation
to the first such opening, excluding misses. Incident events are reported
separately by event timestamp. Either signal can reflect unrelated traffic.
Outages are counted by stored start time and separately by overlap. An
already open alert can persist across runs without another opening.

RCA uses complete ten-second windows and events from quiet start through
the active period. The simple detector supplies the observation boundary,
which may precede activation. RCA is retrospective and independent of
live SLO alerts. BARO scores each service on its own available timestamps
so that a missing span from one service cannot discard an entire row
for another. Services need samples on both sides of the boundary. The
frozen ranker retains its original feature pipeline and v3 index.
Abstentions count as misses.

The seeded split shuffles faults and baselines separately, putting half
the runs into history (rounded down). Only history faults augment the
178 original training faults. The evaluator refits a clone of the service
estimator using the same hyperparameters and feature vocabulary, simple
detection and leave-one-out retrieval. It rebuilds the neighbour index
from that training corpus and evaluates only the held-out faults. The
original model and splits stay unchanged. Brackets are 95% Wilson intervals
in percent. Paired tests use two-sided exact McNemar.

### Smoke results

| Signal | Fault intervals | Baseline |
| --- | --- | --- |
| Runs with a new SLO alert | 1/2, 50.0% [9.5, 90.5] | 1/1, 100.0% [20.7, 100.0] |
| New SLO alerts | 1 | 3 |
| Runs with incident events | 2/2, 100.0% [34.2, 100.0] | 0/1, 0.0% [0.0, 79.3] |
| New outage starts | 0 | 0 |
| Distinct outages overlapping the intervals | 1 | 1 |

The cart availability alert opened after 58.66 seconds, the only detection
and thus the median alert delay. The median first incident event delay
was 2.96 seconds. Both payment requests in complete active windows recorded
errors, but no new SLO alert opened during paymentFailure. The baseline
alerts were frontend-proxy availability and latency and product-catalog
latency. One outage with a stored start before baseline measurement
overlapped all three intervals. It is counted once across the campaign.

| Sample | Method | Top-1 with Wilson interval | Method-only / BARO-only | Exact p vs BARO |
| --- | --- | --- | --- | --- |
| Both faults | BARO | 1/2, 50.0% [9.5, 90.5] | — | — |
| Both faults | Frozen ranker | 0/2, 0.0% [0.0, 65.8] | 0/1 | 1 |
| Held-out cart | BARO | 1/1, 100.0% [20.7, 100.0] | — | — |
| Held-out cart | Frozen ranker | 0/1, 0.0% [0.0, 79.3] | 0/1 | 1 |
| Held-out cart | Ranker with payment history | 0/1, 0.0% [0.0, 79.3] | 0/1 | 1 |

Seed 44 added the payment run to training and held out cart. No method
abstained. Both rankers missed cart (0/0 discordant pairs, exact p = 1).
One held-out fault cannot establish whether learning from history helps.
See the [full campaign](#full-astronomy-shop-campaign) for results by fault type.

### Calibrated Astronomy Shop smoke

On 22 December 2026 the [trial](../deploy/otel-demo/README.md) ran in
minimal mode with seed 44. Both faults were injected at 100%. The original
payment interval ended with only 15 payment requests in the available
complete windows, including six errors. At 99.9% availability that gives
400× burn, but every window fell below the 100-request gate.

| Measure | Original | Calibrated |
| --- | ---: | ---: |
| New alerts in one baseline | 3 | 0 |
| Faults with a new alert | 1/2 | 2/2 |
| Payment availability delay | missed | 23.86 s |
| Cart first alert | availability, 58.66 s | latency, 119.82 s |
| Median delay among detections | 58.66 s | 71.84 s |
| Distinct outages overlapping measurements | 1 across all runs | 1 during payment |

The rerun increased load from 5 to 25 users and doubled measurement
intervals from 60 to 120 seconds. Cart barely qualified. These changes
prevent attributing the difference solely to calibration. The Wilson
95% interval for 2/2 detections is 34.2–100%. Frozen top-1 was 1/2
[9.5, 90.5]% vs BARO 0/2 [0, 65.8]% (exact McNemar p = 1).
Both and the history ranker missed the single held-out cart fault.

Trial burn pairs were compressed to 120/60 and 240/120 seconds with
a 30-second recovery hold and alert-only outage recovery. After payment,
two telemetry slots were missing and additional alerts fired outside
measurement. Recovery polling waited 322.76 seconds before cart's quiet
period. All six checks finished clear without a timeout.

The shortened no-flag warm-up covered 24/24 ten-second slots from
16:19 to 16:23 UTC, after the last container restart. All three measured
intervals had continuous coverage. The full campaign uses 30 minutes.
These values come from cal-smoke/calibration.json. The p95 estimate
weights window p95s by requests. The latency objective was 95% throughout.

| Service | Requests/s | Errors (%) | p95 (ms) | Availability (%) | Threshold (ms) | Minimum requests |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| ad | 0.400 | 0.000 | 50 | 99 | 63 | 12 |
| cart | 2.825 | 0.000 | 100 | 99 | 125 | 84 |
| checkout | 0.492 | 0.000 | 500 | 99 | 625 | 14 |
| currency | 0.867 | 0.000 | 5 | 99 | 50 | 26 |
| email | 0.292 | 0.000 | 100 | 99 | 125 | 10 |
| flagd | 16.538 | 0.000 | 5 | 99 | 50 | 100 |
| flagd-ui | 0.096 | 0.000 | 10 | 99 | 50 | 10 |
| frontend | 10.517 | 0.000 | 500 | 99 | 625 | 100 |
| frontend-proxy | 5.533 | 0.000 | 500 | 99 | 625 | 100 |
| image-provider | 0.200 | 0.000 | 5 | 99 | 50 | 10 |
| payment | 0.287 | 0.000 | 50 | 99 | 63 | 10 |
| product-catalog | 5.954 | 0.000 | 1000 | 99 | 1250 | 100 |
| quote | 0.296 | 0.000 | 50 | 99 | 63 | 10 |
| recommendation | 0.496 | 0.000 | 250 | 99 | 313 | 14 |
| shipping | 0.592 | 0.000 | 100 | 99 | 125 | 17 |
| telemetry-docs | 0.200 | 0.000 | 5 | 99 | 50 | 10 |

### Full Astronomy Shop campaign

On 23 December 2026 the [trial](../deploy/otel-demo/README.md) ran 35
five-minute intervals with seed 42, including 28 injected faults across
six flags and seven no-flag baselines. Docker had 5.4 GB on an 8 GB Mac.
Minimal mode excluded Kafka, accounting and fraud detection. Locust ran
25 users with browser traffic disabled. Each run had a 120-second quiet
period. The compressed burn windows were 120/60 and 240/120 seconds,
with a 30-second recovery hold and alert-only outage recovery.

**Calibration.** The 30-minute warm-up (03:24–03:54 UTC) covered 100% of
expected telemetry slots. All 16 observed services received 99% availability
and 95% latency objectives. Only flagd recorded errors (6/28,072).
Across services the estimated p95 ranged from 5 to 250 ms, latency limits
from 50 to 313 ms and minimum request counts from 10 to 100. The table
shows the six fault targets. The estimate uses request-weighted window p95s.

| Service | Requests | Estimated p95 (ms) | Latency limit (ms) | Minimum requests |
| --- | ---: | ---: | ---: | ---: |
| ad | 941 | 25 | 50 | 15 |
| cart | 4,831 | 50 | 63 | 80 |
| email | 527 | 100 | 125 | 10 |
| payment | 528 | 10 | 50 | 10 |
| product-catalog | 9,809 | 50 | 63 | 100 |
| recommendation | 773 | 50 | 63 | 12 |

**Detection.** New SLO alerts started in 16/28 fault runs (57.1%, 95%
Wilson interval [39.1%, 73.5%]), with 46 alerts and 17 outages. Incident
events appeared in 25/28 runs. Median time from injection to the first
incident event was 6.51 s and to the first alert was 94.25 s, each among
runs with that signal. Baselines had 0/7 runs with alerts, zero outages
and 1/7 with incident events.

**Root cause ranking.** Across all faults BARO ranked the injected service
first in 6/28 cases and the frozen ranker in 5/28 (3 frozen wins, 4 losses,
exact McNemar p = 1.0). The seed-42 split added 14 labeled faults to the
training corpus. On the other 14, BARO and the frozen ranker each scored
4/14 and the history-trained ranker scored 9/14 (64.3%, 95% Wilson interval
[38.8%, 83.7%]). Against each comparator history had 5 wins and 0 losses.

The evaluator counts any new SLO alert during a run as a detection.
Delay is the median first-alert delay in seconds among detections.
Top-1 denominators include missed detections. The last three columns use
only held-out faults.

| Flag | Detected | Delay (s) | BARO | Frozen | Held BARO | Held frozen | Held history |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| adHighCpu | 1/5 | 130.42 | 1/5 | 0/5 | 1/1 | 0/1 | 1/1 |
| cartFailure | 5/5 | 91.34 | 2/5 | 0/5 | 0/1 | 0/1 | 1/1 |
| emailMemoryLeak | 0/5 | n/a | 1/5 | 0/5 | 1/2 | 0/2 | 1/2 |
| paymentFailure | 5/5 | 31.90 | 1/5 | 4/5 | 1/4 | 3/4 | 4/4 |
| productCatalogFailure | 4/4 | 145.96 | 0/4 | 0/4 | 0/3 | 0/3 | 0/3 |
| recommendationCacheFailure | 1/4 | 212.54 | 1/4 | 1/4 | 1/3 | 1/3 | 2/3 |

**Limitations.** These injected faults repeat a small set of scenarios in
minimal mode without Kafka. Compressed alert windows affect detection and
delay, so production performance remains unknown. Only 14 faults were
held out, with one to four examples per flag. Both exact two-sided paired
tests gave p = 0.0625, which is above 0.05. The observed history advantage
is inconclusive.
