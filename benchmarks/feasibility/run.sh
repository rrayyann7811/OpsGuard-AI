#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
backend="$(cd ../../backend && pwd)"
python="$backend/.venv/bin/python"
usage="Usage: $0 [--skip-load]"
case "${1:-}" in
  -h|--help) echo "$usage"; exit 0 ;;
  --skip-load|'') ;;
  *) echo "$usage" >&2; exit 2 ;;
esac
if (( $# > 1 )); then echo "$usage" >&2; exit 2; fi

mkdir -p data results/local
if [[ ! -d data/loghub ]]; then
  git clone --depth 1 https://github.com/logpai/loghub.git data/loghub
fi
if [[ ! -s data/post-mortems.md ]]; then
  curl -fsSL https://raw.githubusercontent.com/danluu/post-mortems/master/README.md -o data/post-mortems.tmp
  mv data/post-mortems.tmp data/post-mortems.md
fi
"$python" ingest_eval.py --backend "$backend" --loghub data/loghub --out results/local/ingest_results.json "$@"
if [[ ${1:-} == --skip-load ]]; then exit 0; fi
"$python" storm_eval.py --backend "$backend" --loghub data/loghub --rates 10,33,67,80,90,100,133,333 --out results/local/storm_results.json
INCIDENT_WEBHOOK_TOKEN=feasibility-test "$python" postmortem_eval.py --backend "$backend" --readme data/post-mortems.md --embedder tfidf --out results/local/postmortem_results.json
