"""Calibrate an existing index with a JSON list of query, relevant_ids and optional service."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.config import get_settings
from app.knowledge_store import KnowledgeStore
from app.retrieval_metrics import calibrate, ranked_queries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("labels", type=Path)
    parser.add_argument("--ranking", choices=["semantic", "hybrid"], default="hybrid")
    args = parser.parse_args()
    queries = json.loads(args.labels.read_text())
    store = KnowledgeStore(get_settings())
    try:
        if not store.status().get("indexed_incidents"):
            parser.error("Index the labelled documents first")
        rows = list(ranked_queries(store, queries, args.ranking))
        print(json.dumps({"ranking": args.ranking, "queries": len(rows), **calibrate(rows)}, indent=2))
    finally:
        store.close()


if __name__ == "__main__":
    main()
