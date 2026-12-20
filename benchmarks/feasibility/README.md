# OpsGuard AI feasibility benchmarks

Run from the repository root with Python, Node.js 22.18+, Bash, Git and curl installed.

```sh
python3 -m venv backend/.venv
backend/.venv/bin/pip install -r backend/requirements.lock.txt -r benchmarks/feasibility/requirements.txt
benchmarks/feasibility/run.sh --skip-load
```

The first run caches [Loghub](https://github.com/logpai/loghub) and the
[postmortem collection](https://github.com/danluu/post-mortems) in the ignored
`data/` directory next to the scripts. Results go to ignored `results/local/`
so the checked-in reference reports remain intact. Each server uses its own
temporary SQLite database.

- `--skip-load` runs the realistic replay, grouping, deduplication simulation and
  redaction audit. The ingestion report omits the `load` field.
- `benchmarks/feasibility/run.sh` also replays all 32,000 lines at three concurrency
  levels, runs publisher storms at 300 and 1,000 errors/s and evaluates postmortem schema
  fit and TF-IDF retrieval through in-memory Qdrant. Allow several minutes.
- Install `backend/requirements-rag.lock.txt` for MiniLM and hybrid. See [the three-mode commands and held-out protocol](../../docs/BENCHMARKS.md#public-postmortem-retrieval).

See the [grouping baseline](../../docs/BENCHMARKS.md). To test both ingestion
modes without downloading data, run `backend/.venv/bin/python -m pytest benchmarks/feasibility -q`.

## Individual runs after setup

```sh
cd benchmarks/feasibility
backend="$(cd ../../backend && pwd)"
python="$backend/.venv/bin/python"
"$python" ingest_eval.py --loghub data/loghub --backend "$backend" --out results/local/ingest_results.json --skip-load
"$python" storm_eval.py --loghub data/loghub --backend "$backend" --rates 300,1000 --out results/local/storm_results.json
INCIDENT_WEBHOOK_TOKEN=x "$python" postmortem_eval.py --readme data/post-mortems.md --backend "$backend" --embedder tfidf --out results/local/postmortem_results.json
```

The optional `--embedder minilm` needs the [RAG dependencies and model cache](../../docs/RAG_PIPELINE.md).

The storm runner uses the actual JavaScript publisher in three service
instances. Rates are total errors per second. It records fetch-to-202
latency separately from the one-second aggregation window, waits for the
writer and checks the sum of SQLite occurrence counts. Use `--seconds` to
change the default 20-second duration per rate. The ingestion replay also
waits for committed records before scoring grouping.
