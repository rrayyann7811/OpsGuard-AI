# OpsGuard AI

OpsGuard groups failures across services, ranks likely causes from events and request metrics, and helps responders record what fixed an incident.

[Open the public dashboard](https://ops-guard-ai-fx4l.vercel.app) · [Check the Render API](https://opsguard-ai-api.onrender.com/api/health)

The public dashboard uses a stateless, read-only API. Empty counts say nothing about production traffic. For persistent monitoring, follow the [Docker quick start](docs/DEPLOYMENT.md#first-start). For bundled examples without a backend, use [demo mode](docs/CLOUD_OPTION_A.md).

## Features and verification

| Capability | How to verify it |
| --- | --- |
| [Drain3 grouping](docs/INCIDENT_EVENT_CONTRACT.md#template-grouping-and-recurrence) | Vary IDs in repeated errors from one service and compare signatures and occurrence counts. |
| [Queued batch ingest](docs/INCIDENT_EVENT_CONTRACT.md#admission-and-persistence) | Send counted v2 batches or v1 events. A 202 confirms admission. Use a single event with `?wait=true` to check persistence. |
| [Redaction](docs/INCIDENT_EVENT_CONTRACT.md#redaction-before-grouping-and-storage) | Inspect stored evidence for masked credentials and identifiers before sharing a report. |
| [Hybrid knowledge search](docs/RAG_PIPELINE.md) | Compare BM25 plus vector retrieval with semantic-only search on the same query. |
| [Datagen](docs/DATAGEN.md) | Replay seeded faults and healthy baselines and compare observations with the separate labels. |
| [Root-cause ranker](docs/INCIDENT_EVENT_CONTRACT.md#optional-predicted-root-cause) and [fine-tuned Llama](training/llm/README.md) | Inspect ranked services on incident detail. Evaluate the 3B model separately on evidence and explanations. |
| [Change correlation](docs/INTEGRATIONS.md) | Inspect recent changes on the affected service and its direct dependencies. |
| [Feedback and postmortems](docs/FEEDBACK.md) | Confirm the cause at resolution and download the incident report. |
| [OTLP logs and span metrics](docs/INTEGRATIONS.md#otlp-span-metrics) | Connect a Collector and run the [Astronomy Shop fault campaign](deploy/otel-demo/README.md). |
| [Live metrics](docs/INCIDENT_EVENT_CONTRACT.md#request-metrics) | Check request counts, errors and latency by service and time window. |
| [SLO burn rates and outages](docs/SLOS.md) | Set objectives, inspect error budgets and follow correlated alerts to the outage timeline. |
| [Notifications and inbound integrations](docs/INTEGRATIONS.md#notifications-and-inbound-alerts) | Configure Slack, Teams or PagerDuty and check delivery attempts. Test inbound events with the adapter's credentials. |
| [Login and roles](docs/DEPLOYMENT.md#full-api-access-contract) | Compare viewer, responder and admin permissions. Inspect queue and response metrics in OpsGuard health. |
| [Docker and PostgreSQL](docs/DEPLOYMENT.md) | Start Compose, create the first admin and verify persistence across restarts. |

## Measured results

| Data source | Evaluation | Result |
| --- | --- | --- |
| Generated data | [test_b](docs/BENCHMARKS.md#simple-detector), top-1 | Ranker 55/80 vs BARO 16/80 |
| Public benchmark | [RCAEval Sock Shop](docs/BENCHMARKS.md#frozen-rcaeval-transfer), held-out cases, top-1 | Ranker 10/18 vs BARO 11/18 |
| Public benchmark | [RCAEval Online Boutique](docs/BENCHMARKS.md#frozen-rcaeval-transfer), unseen system, top-1 | Ranker 46/90 vs BARO 46/90 |
| Public benchmark | [RCAEval Train Ticket](docs/BENCHMARKS.md#frozen-rcaeval-transfer), unseen system, top-1 | Ranker 16/90 vs BARO 12/90 |
| Third-party software, injected faults | [Full Astronomy Shop campaign](docs/BENCHMARKS.md#full-astronomy-shop-campaign), new SLO alerts | 16/28 faults, 0/7 baselines |
| Third-party software, injected faults | [Full Astronomy Shop campaign](docs/BENCHMARKS.md#full-astronomy-shop-campaign), all faults, top-1 | Frozen ranker 5/28 vs BARO 6/28 |
| Third-party software, injected faults | [Full Astronomy Shop campaign](docs/BENCHMARKS.md#full-astronomy-shop-campaign), held-out top-1 | History ranker 9/14, frozen ranker 4/14, BARO 4/14 (history vs each p = 0.0625) |
| Third-party software, injected faults | [Original Astronomy Shop smoke](docs/BENCHMARKS.md#opentelemetry-demo-trial), new SLO alerts | 1/2 faults, 3 alerts in 1 baseline |
| Third-party software, injected faults | [Calibrated Astronomy Shop smoke](docs/BENCHMARKS.md#calibrated-astronomy-shop-smoke), new SLO alerts | 2/2 faults, 0 alerts in 1 baseline |
| Third-party software, injected faults | [Original Astronomy Shop smoke](docs/BENCHMARKS.md#opentelemetry-demo-trial), top-1 | Frozen ranker 0/2 vs BARO 1/2 |
| Third-party software, injected faults | [Original Astronomy Shop held-out cart fault](docs/BENCHMARKS.md#opentelemetry-demo-trial), top-1 | History ranker 0/1, frozen ranker 0/1 vs BARO 1/1 |
| Public benchmark | [Loghub](docs/BENCHMARKS.md#loghub-20-grouping-at-scale), mean grouping accuracy on 9 unseen systems, original 2k sample | Legacy 0.229000 vs current 0.812778 |
| Public benchmark | [Loghub template grouping](docs/BENCHMARKS.md#template-grouping), alert reduction | 96.70% |
| Public benchmark | [Public postmortems](docs/BENCHMARKS.md#public-postmortem-retrieval), hybrid macro precision@3 | 0.280 |
| Generated data | [test_b](docs/BENCHMARKS.md#requiring-a-firing-slo-alert-at-outage-opening), faults with exactly one outage after SLO gating | 77/80 |
| Generated data | [test_b](docs/BENCHMARKS.md#requiring-a-firing-slo-alert-at-outage-opening), baselines with an outage | 3/20 |

The ranker's advantage on generated faults did not carry over consistently to the public benchmarks. See [top-3 scores, confidence intervals and paired tests](docs/BENCHMARKS.md#frozen-rcaeval-transfer).

## Checks

Run from the repository root with dependencies installed. See [suite setup](docs/SETUP_GUIDE.md).

```sh
backend/.venv/bin/python -m pytest backend/tests -q
(cd services && npm test)
(cd frontend && npm test && npm run typecheck && npm run lint && npm run format:check)
(cd agent && npm test)
backend/.venv/bin/python -m pytest datagen -q
backend/.venv/bin/python -m pytest benchmarks/feasibility training/llm -q
for suite in anomaly embeddings ranker; do
  backend/.venv/bin/python -m pytest "training/$suite" -q
done
```

Local results (passed / skipped) — backend 580 / 4, services 41 / 0, frontend 70 / 4, agent 3 / 1, datagen 25 / 0, feasibility and LLM 27 / 0, anomaly 3 / 0, embeddings 6 / 0, ranker 8 / 0.

## Current limitations

- Most evaluations use generated data. Detection and ranking accuracy can change with real traffic and dependencies.
- Live Slack and PagerDuty delivery and public HTTPS certificate issuance for the Docker stack remain untested.
- The ranker selects the likely root cause. The fine-tuned 3B model is for explanation and is evaluated separately. Responders confirm the cause.

## License

Released under the [MIT License](LICENSE). Copyright (c) 2026 Syed Rayyan Ali.
