"""Evaluate previously ranked top-three results without repeating model inference."""
from statistics import mean


def ranked_queries(store, queries, ranking):
    for row in queries:
        hits = store.search(row["query"], service=row.get("service"), ranking=ranking,
                            min_score=-1, top_k=3, exclude_id=row.get("exclude_id"))
        yield (set(row["relevant_ids"]), [(hit["rank_score"], hit["incident"]["id"]) for hit in hits])


def metrics(rows, threshold):
    precision, recall, negatives = [], [], []
    for relevant, results in rows:
        returned = {id for score, id in results if score >= threshold}
        if relevant:
            hits = len(relevant & returned)
            precision.append(hits / 3)
            recall.append(hits / len(relevant))
        else:
            negatives.append(int(not returned))
    if not precision:
        raise ValueError("At least one labelled positive query is required")
    return {"precision_at_3": mean(precision), "recall_at_3": mean(recall),
            "no_match_accuracy": mean(negatives) if negatives else None}


def calibrate(rows):
    # Prefer the strictest cutoff retaining the best combined positive and negative metrics.
    def objective(value):
        report = metrics(rows, value)
        return sum(metric or 0 for metric in report.values()), value

    candidates = {score for _, results in rows for score, _ in results}
    best = max(candidates | {0., 1.}, key=objective)
    return {"suggested_threshold": best, **metrics(rows, best)}
