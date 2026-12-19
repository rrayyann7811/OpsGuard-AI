"""Real public postmortems (danluu/post-mortems) vs OpsGuard's historical-knowledge layer.

1. Schema fit: can real postmortems be loaded through HistoricalIncident as-is?
2. Retrieval: for each categorised postmortem, are the top-3 retrieved incidents from the same
   failure category? --embedder minilm uses the project's pinned model (needs the model cache);
   --embedder tfidf is a lexical stand-in that runs anywhere.
"""
import argparse
import json
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path

import numpy as np

SKIP = {"Table of Contents", "Other lists of postmortems", "Analysis", "Contributors"}
MIN_SCORE = 0.25  # KnowledgeStore.search default


def parse(readme):
    section, out = None, []
    for line in Path(readme).read_text().splitlines():
        m = re.match(r"^## (.+)", line)
        if m:
            section = m.group(1).strip()
            continue
        if section is None or section in SKIP:
            continue
        m = re.match(r"^\[([^\]]+)\]\((http[^)]+)\)\.?\s*(.*)", line.strip())
        if m and len(m.group(3)) > 20:
            text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", m.group(3))
            out.append({"category": section, "company": m.group(1), "url": m.group(2), "text": text})
    return out


def schema_fit(posts, backend):
    sys.path.insert(0, backend)
    from pydantic import ValidationError
    from app.knowledge_documents import HistoricalIncident
    failures, valid = Counter(), 0
    for i, p in enumerate(posts):
        # Best-faith mapping: everything a real postmortem actually provides, nothing invented.
        doc = {"id": f"PM-{i:03d}", "title": f"{p['company']} outage", "service_name": p["company"],
               "symptoms": p["text"], "error_type": "", "error_message": "", "root_cause": "",
               "resolution": "", "technology": [], "severity": "high", "incident_date": str(date.today()),
               "source_ref": p["url"], "runbook": [], "code_context": "", "http_status": None, "synthetic": False}
        try:
            HistoricalIncident.model_validate(doc)
            valid += 1
        except ValidationError as e:
            for err in e.errors():
                failures[str(err["loc"][0])] += 1
    return {"postmortems": len(posts), "valid_as_is": valid, "rejecting_fields": dict(failures.most_common())}


def embed(texts, kind):
    if kind == "tfidf":
        from sklearn.feature_extraction.text import TfidfVectorizer
        m = TfidfVectorizer(stop_words="english", sublinear_tf=True, ngram_range=(1, 2), min_df=1).fit_transform(texts)
        v = m.toarray()
    else:
        from sentence_transformers import SentenceTransformer
        model = SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2",
                                    revision="c9745ed1d9f207416be6d2e6f8de32d1f16199bf", device="cpu")
        v = model.encode(texts, normalize_embeddings=True)
    v = v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-12)
    return v


def retrieval(posts, kind, k=3, min_score=MIN_SCORE):
    labelled = [p for p in posts if p["category"] != "Uncategorized"]
    texts = [p["text"] for p in posts]  # search over the whole corpus, like a real index
    vecs = embed(texts, kind)
    idx = {id(p): i for i, p in enumerate(posts)}
    sims = vecs @ vecs.T
    cats = [p["category"] for p in posts]
    prior = Counter(p["category"] for p in labelled)
    per_cat, empty, rows = {}, 0, []
    for p in labelled:
        i = idx[id(p)]
        order = [j for j in np.argsort(-sims[i]) if j != i and sims[i, j] >= min_score][:k]
        if not order:
            empty += 1
        hits = [cats[j] == p["category"] for j in order]
        rows.append((p["category"], sum(hits) / k, 1.0 if hits and hits[0] else 0.0))
    for c in prior:
        r = [x for x in rows if x[0] == c]
        per_cat[c] = {"queries": len(r), "precision_at_3": round(sum(x[1] for x in r) / len(r), 3),
                      "top1_same_category": round(sum(x[2] for x in r) / len(r), 3),
                      # chance of a random corpus item sharing the category
                      "random_baseline": round((prior[c] - 1) / (len(posts) - 1), 3)}
    macro = lambda key: round(float(np.mean([v[key] for v in per_cat.values()])), 3)
    return {"embedder": kind, "corpus": len(posts), "queries": len(labelled), "min_score": min_score,
            "queries_with_no_result_above_threshold": empty,
            "macro_precision_at_3": macro("precision_at_3"), "macro_top1_same_category": macro("top1_same_category"),
            "macro_random_baseline": macro("random_baseline"), "per_category": per_cat}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--readme", required=True)
    ap.add_argument("--backend", required=True)
    ap.add_argument("--embedder", choices=["tfidf", "minilm"], default="tfidf")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    posts = parse(args.readme)
    report = {"corpus": {"postmortems": len(posts), "by_category": dict(Counter(p["category"] for p in posts)),
                         "median_words": int(np.median([len(p["text"].split()) for p in posts]))},
              "schema_fit": schema_fit(posts, args.backend),
              "retrieval": retrieval(posts, args.embedder),
              "retrieval_no_threshold": retrieval(posts, args.embedder, min_score=-1.0)}
    Path(args.out).write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
