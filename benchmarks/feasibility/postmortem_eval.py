"""Hold out half the labelled queries while searching all other documents in KnowledgeStore."""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from statistics import mean


class Tfidf:
    model_key = "benchmark-tfidf-v1"

    def __init__(self, texts):
        from sklearn.feature_extraction.text import TfidfVectorizer
        self.model = TfidfVectorizer(stop_words="english", sublinear_tf=True, ngram_range=(1, 2)).fit(texts)

    def split(self, text):
        return [text]

    def encode(self, texts):
        return self.model.transform(texts).toarray().tolist()


def split(docs):
    # Sort by the hash of the source URL. Alternate within each category,
    # keeping the running parity to balance categories with odd counts.
    labelled = sorted((doc for doc in docs if doc.category != "unknown"),
                      key=lambda doc: (doc.category, doc.id))
    return labelled[::2], labelled[1::2]


def evaluate(docs, mode, model_path=None):
    from qdrant_client import QdrantClient
    from app.config import Settings
    from app.knowledge_documents import prepare
    from app.knowledge_store import KnowledgeStore
    from app.retrieval_metrics import calibrate, metrics, ranked_queries

    # Do not inherit a developer's alternate embedding model or remote database.
    settings = Settings(embedding_model_path=model_path, embedding_local_only=bool(model_path), qdrant_url="", **{
        name: Settings.model_fields[name].default
        for name in ("embedding_model", "embedding_revision", "embedding_dimension", "knowledge_semantic_min_score")
    })
    embedder = None
    if mode == "tfidf":
        embedder = Tfidf([prepare(doc) for doc in docs])
        settings = settings.model_copy(update={"embedding_dimension": len(embedder.model.vocabulary_)})
    store = KnowledgeStore(settings, client=QdrantClient(":memory:"), embedder=embedder)
    ranking = "hybrid" if mode == "hybrid" else "semantic"
    train, test = split(docs)

    def score(group):
        queries = [{"query": doc.summary, "exclude_id": doc.id,
                    "relevant_ids": [d.id for d in docs if d.category == doc.category and d.id != doc.id]}
                   for doc in group]
        return list(ranked_queries(store, queries, ranking))

    try:
        indexed = store.index(docs)
        calibration = calibrate(score(train))
        cutoff = calibration["suggested_threshold"]
        rows = score(test)
        categories = {}
        for category in sorted({doc.category for doc in test}):
            subset = [row for doc, row in zip(test, rows) if doc.category == category]
            categories[category] = {"queries": len(subset),
                                    "random_baseline": len(subset[0][0]) / (len(docs) - 1),
                                    **metrics(subset, cutoff)}
        return {"mode": mode, "indexed": indexed["indexed_incidents"], "train": len(train),
                "test": len(test), "calibration": calibration, "per_category": categories,
                "macro_precision_at_3": mean(row["precision_at_3"] for row in categories.values()),
                "macro_random_baseline": mean(row["random_baseline"] for row in categories.values()),
                "micro_precision_at_3": metrics(rows, cutoff)["precision_at_3"],
                "micro_random_baseline": mean(len(row[0]) / (len(docs) - 1) for row in rows),
                "query_precision_at_3": {doc.id: metrics([row], cutoff)["precision_at_3"]
                                         for doc, row in zip(test, rows)},
                "held_out": metrics(rows, cutoff)}
    finally:
        store.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--readme", type=Path, required=True)
    parser.add_argument("--backend", required=True)
    parser.add_argument("--embedder", choices=["tfidf", "minilm", "hybrid"], default="tfidf")
    parser.add_argument("--model-path", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, args.backend)
    from app.knowledge_import import read_import
    from app.config import get_settings

    docs, validation = read_import(args.readme, "import-list", get_settings().knowledge_max_documents)
    report = {"schema_fit": validation, "by_category": dict(Counter(d.category for d in docs))}
    if not validation["invalid"]:
        report["retrieval"] = evaluate(docs, args.embedder, args.model_path)
    output = json.dumps(report, indent=2)
    args.out.write_text(output)
    print(output)
    if validation["invalid"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
