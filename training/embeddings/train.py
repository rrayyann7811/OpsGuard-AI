"""Tune only on validation MRR. No test inputs or postmortem labels."""

import json
import random
from collections import defaultdict
from statistics import mean

from build_pairs import MODEL, RCA, SEED, cases, examples, key
from app.config import Settings

BASE = Settings.model_fields["embedding_model"].default
REVISION = Settings.model_fields["embedding_revision"].default


def dense(model, corpus, queries):
    import numpy as np

    texts = [RCA["features"](*RCA["load"](path)) for path, _ in corpus + queries]
    matrix = model.encode(
        texts, batch_size=16, normalize_embeddings=True, show_progress_bar=False
    )
    n = len(corpus)
    orders = np.argsort(-(matrix[n:] @ matrix[:n].T), axis=1, kind="stable")
    labels = [key(label) for _, label in corpus]
    return retrieval(labels, [key(label) for _, label in queries], orders)


def retrieval(labels, targets, orders):
    rows = []
    for target, order in zip(targets, orders, strict=True):
        hits = [rank for rank, i in enumerate(order, 1) if labels[i] == target]
        total = labels.count(target)
        rows.append(
            (
                sum(r <= 1 for r in hits) / max(total, 1),
                sum(r <= 5 for r in hits) / max(total, 1),
                1 / hits[0] if hits else 0,
                int(bool(hits and hits[0] == 1)),
                int(bool(hits and hits[0] <= 5)),
                int(not total),
            )
        )
    return dict(
        zip(
            ("recall1", "recall5", "mrr", "hit1", "hit5", "unanswerable"),
            [mean(col) if i < 5 else sum(col) for i, col in enumerate(zip(*rows))],
        )
    )


def batches(rows, labels, rng):
    # One positive per anchor per epoch. Don't put another anchor's positive
    # class among its in-batch negatives.
    groups = defaultdict(list)
    for row in rows:
        groups[row[0]].append(row)
    todo = [rng.choice(pool) for pool in groups.values()]
    rng.shuffle(todo)
    while todo:
        batch = []
        deferred = []
        anchors = set()
        docs = set()
        for row in todo:
            anchor = key(labels[row[0]])
            classes = {key(labels[i]) for i in row[1:]}
            if len(batch) == 8 or anchor in docs or anchors & classes:
                deferred.append(row)
                continue
            anchors.add(anchor)
            docs.update(classes)
            batch.append(row)
        yield batch
        todo = deferred


def train():
    import torch
    import numpy as np
    from sentence_transformers import SentenceTransformer
    from sentence_transformers.sentence_transformer.losses import (
        MultipleNegativesRankingLoss,
    )

    device = (
        "mps"
        if torch.backends.mps.is_available()
        and torch.mps.recommended_max_memory() >= 12 * 1024**3
        else "cpu"
    )
    torch.set_num_threads(4)
    print(device, flush=True)
    texts, labels, rows = examples()
    corpus = cases("train")
    validation = cases("validation")
    best = -1
    history = []
    for lr in (1e-6, 1e-5):
        random.seed(SEED)
        np.random.seed(SEED)
        torch.manual_seed(SEED)
        rng = random.Random(SEED)
        model = SentenceTransformer(
            BASE, revision=REVISION, local_files_only=True, device=device
        )
        model.requires_grad_(False)
        model[0].auto_model.encoder.layer[-1].requires_grad_(True)
        objective = MultipleNegativesRankingLoss(model)
        optimizer = torch.optim.AdamW(model.parameters(), lr=lr)
        for epoch in (1, 2):
            model.train()
            losses = []
            for batch in batches(rows, labels, rng):
                inputs = [
                    model.tokenizer(
                        [texts[i] for i in col],
                        padding=True,
                        truncation=True,
                        max_length=model.max_seq_length,
                        return_tensors="pt",
                    ).to(device)
                    for col in zip(*batch)
                ]
                optimizer.zero_grad(set_to_none=True)
                loss = objective(inputs, None)
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                optimizer.step()
                losses.append(loss.item())
            model.eval()
            scores = dense(model, corpus, validation)
            record = dict(lr=lr, epoch=epoch, loss=mean(losses), **scores)
            print(record, flush=True)
            history.append(record)
            if scores["mrr"] > best:
                best = scores["mrr"]
                selected = record
                model.save_pretrained(str(MODEL), create_model_card=False)
    report = dict(
        base=BASE,
        revision=REVISION,
        device=device,
        seed=SEED,
        eligible=len(texts),
        pairs=len(rows),
        anchors=len(set(r[0] for r in rows)),
        validation=history,
        selected=selected,
    )
    (MODEL / "training.json").write_text(json.dumps(report, indent=2))
    (MODEL / "README.md").write_text(
        "# OpsGuard MiniLM v1\n\nMultipleNegativesRankingLoss on solved datagen and Sock Shop incidents. Validation selection only.\n\n```json\n"
        + json.dumps(report, indent=2)
        + "\n```\n"
    )


if __name__ == "__main__":
    train()
