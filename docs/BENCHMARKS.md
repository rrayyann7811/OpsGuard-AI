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
