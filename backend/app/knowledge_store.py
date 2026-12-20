"""A disposable search index, with attributed documents and real Qdrant scores."""
import re
import math
import threading
from datetime import datetime, timezone
from app.knowledge_documents import prepare, prepare_from_data, safe_document, document_hash, point_id
from app.knowledge_embeddings import LocalEmbedder, KnowledgeUnavailable

OWNER = "opsguard-history-v1"


def terms(text):
    return re.findall(r"\w+", text.casefold())


class KnowledgeStore:
    def __init__(self, settings, client=None, embedder=None):
        self.settings = settings
        self.client = client
        self.embedder = embedder or LocalEmbedder(settings)
        self.lock = threading.RLock()
        self.lexical = None

    def connect(self):
        if self.client is None:
            try:
                from qdrant_client import QdrantClient
                self.client = (QdrantClient(url=self.settings.qdrant_url, api_key=self.settings.qdrant_api_key or None, timeout=3)
                    if self.settings.qdrant_url else QdrantClient(path=self.settings.qdrant_path, force_disable_check_same_thread=True))
            except Exception:
                raise KnowledgeUnavailable("Qdrant unavailable or local storage is locked by another process") from None
        return self.client

    def close(self):
        self.lexical = None
        if self.client is not None:
            self.client.close()
            self.client = None

    def collection(self, create=False):
        from qdrant_client import models
        client = self.connect()
        name = self.settings.qdrant_collection
        if not client.collection_exists(name):
            if not create:
                return False
            client.create_collection(name, vectors_config=models.VectorParams(size=self.settings.embedding_dimension, distance=models.Distance.COSINE))
        info = client.get_collection(name)
        vector = info.config.params.vectors
        if not isinstance(vector, models.VectorParams) or vector.size != self.settings.embedding_dimension or vector.distance != models.Distance.COSINE:
            raise KnowledgeUnavailable("Collection dimension/distance mismatch; use a new collection name. No collection was replaced.")
        return True

    def filters(self, service=None, severity=None, document_id=None, active=True):
        from qdrant_client import models
        values = {"owner": OWNER, "active": active, "model_key": self.embedder.model_key}
        if service: values["service_name"] = service
        if severity: values["severity"] = severity
        if document_id: values["document_id"] = document_id
        return models.Filter(must=[models.FieldCondition(key=key, match=models.MatchValue(value=value)) for key, value in values.items()])

    def points(self, service=None, severity=None, document_id=None):
        if not self.collection():
            return []
        result, offset = [], None
        while True:
            batch, offset = self.client.scroll(self.settings.qdrant_collection,
                scroll_filter=self.filters(service, severity, document_id), offset=offset, limit=128,
                with_payload=True, with_vectors=False)
            result.extend(batch)
            if offset is None: return result

    def documents(self, service=None, severity=None):
        with self.lock:
            unique = {}
            for point in self.points(service, severity):
                unique[point.payload["document_id"]] = point.payload["document"]
            return sorted(unique.values(), key=lambda doc: (doc["incident_date"] or "", doc["id"]), reverse=True)

    def status(self):
        with self.lock:
            try:
                exists = self.collection()
                points = self.points() if exists else []
                docs = {point.payload["document_id"] for point in points}
                return {"status": "ready" if points else "empty", "collection_exists": exists,
                    "mode": "server" if self.settings.qdrant_url else "embedded-local",
                    "collection": self.settings.qdrant_collection, "indexed_incidents": len(docs), "indexed_chunks": len(points),
                    "source_count": len({p.payload['document']['source_ref'] for p in points}),
                    "last_indexed_at": max((p.payload["indexed_at"] for p in points), default=None),
                    "embedding_model": self.settings.embedding_model, "embedding_revision": self.settings.embedding_revision,
                    "dimension": self.settings.embedding_dimension, "embedding_loaded": self.embedder.model is not None,
                    "default_ranking": "hybrid",
                    "message": ("Search index and local model available." if self.embedder.model is not None else "Search index available; the model loads on first search.") if points else "Run the authorized local indexing command."}
            except Exception:
                return {"status": "unavailable", "mode": "server" if self.settings.qdrant_url else "embedded-local",
                        "collection": self.settings.qdrant_collection, "embedding_model": self.settings.embedding_model,
                        "dimension": self.settings.embedding_dimension, "indexed_incidents": None, "indexed_chunks": None,
                        "source_count": None, "last_indexed_at": None, "embedding_loaded": False,
                        "message": "Knowledge index unavailable, incompatible, or locked. Incident monitoring remains available."}

    def index(self, documents):
        from qdrant_client import models
        with self.lock:
            if len(documents) > self.settings.knowledge_max_documents:
                raise ValueError("Document limit exceeded")
            self.lexical = None
            self.collection(create=True)
            changed, skipped = 0, 0
            # Validate and embed each source before changing its currently searchable chunks.
            for document in documents:
                data = safe_document(document)
                if data["id"] != document.id:
                    raise ValueError("Sensitive document ID")
                digest = document_hash(document, self.embedder.model_key)
                old = self.points(document_id=document.id)
                if old and len(old) == old[0].payload.get("chunk_count") and all(point.payload.get("content_hash") == digest for point in old):
                    skipped += 1
                    continue
                text = prepare(document)
                chunks = self.embedder.split(text)
                vectors = self.embedder.encode(chunks)
                if len(vectors) != len(chunks) or any(len(v) != self.settings.embedding_dimension or not all(math.isfinite(x) for x in v) for v in vectors):
                    raise KnowledgeUnavailable("Embedding output dimension mismatch")
                destinations = self.client.retrieve(self.settings.qdrant_collection,
                    ids=[point_id(document.id, index) for index in range(len(chunks))], with_payload=True)
                if any(point.payload.get("owner") != OWNER for point in destinations):
                    raise KnowledgeUnavailable("Destination point is not owned by OpsGuard. Use a dedicated collection.")
                # Keep old points stored but inactive; no deletes, recreations or collection drops.
                self.client.set_payload(self.settings.qdrant_collection, payload={"active": False},
                    points=self.filters(document_id=document.id))
                indexed = datetime.now(timezone.utc).isoformat()
                self.client.upsert(self.settings.qdrant_collection, wait=True, points=[
                    models.PointStruct(id=point_id(document.id, index), vector=vector,
                        payload={"owner":OWNER, "active":False, "chunk_count":len(chunks), "model_key":self.embedder.model_key,
                            "document_id":document.id, "chunk_index":index, "content_hash":digest,
                            "service_name":data["service_name"], "severity":document.severity,
                            "indexed_at":indexed, "text":chunk, "document":data})
                    for index, (chunk, vector) in enumerate(zip(chunks, vectors))])
                self.client.set_payload(self.settings.qdrant_collection, payload={"active": True},
                    points=[point_id(document.id, index) for index in range(len(chunks))], wait=True)
                changed += 1
            return {"indexed": changed, "unchanged": skipped, **self.status()}

    def lexical_hits(self, query, service, severity, limit, exclude_id):
        from rank_bm25 import BM25Okapi

        # Keep one filtered corpus, invalidated on every index mutation.
        key = (service, severity, self.embedder.model_key)
        if self.settings.qdrant_url or self.lexical is None or self.lexical[0] != key:
            docs = self.documents(service, severity)
            tokens = [terms(prepare_from_data(doc)) for doc in docs]
            self.lexical = key, {doc["id"]: doc for doc in docs}, BM25Okapi(tokens) if any(tokens) else None
        _, docs, bm25 = self.lexical
        if bm25 is None:
            return []
        scores = bm25.get_scores(terms(query))
        ranked = sorted(((score, id) for id, score in zip(docs, scores)
                         if score > 0 and id != exclude_id), key=lambda pair: (-pair[0], pair[1]))
        return [docs[id] for _, id in ranked[:limit]]

    def search(self, query, top_k=3, service=None, severity=None, min_score=None,
               ranking="hybrid", exclude_id=None):
        if ranking not in ("hybrid", "semantic"):
            raise ValueError("Unknown ranking")
        if min_score is None:
            min_score = (self.settings.knowledge_hybrid_min_score if ranking == "hybrid"
                         else self.settings.knowledge_semantic_min_score)
        with self.lock:
            if not self.collection():
                return []
            filters = self.filters(service, severity)
            if exclude_id:
                from qdrant_client import models
                filters.must_not = [models.FieldCondition(key="document_id", match=models.MatchValue(value=exclude_id))]
            if not self.client.count(self.settings.qdrant_collection, count_filter=filters, exact=True).count:
                return []
            encoded = self.embedder.encode(self.embedder.split(query))
            vector = [sum(column) / len(encoded) for column in zip(*encoded)]
            norm = math.sqrt(sum(value * value for value in vector))
            if norm == 0 or len(vector) != self.settings.embedding_dimension or not all(math.isfinite(value) for value in vector):
                raise KnowledgeUnavailable("Invalid query embedding")
            vector = [value / norm for value in vector]
            limit = min(100, max(30, top_k * 5))
            hits = self.client.query_points(self.settings.qdrant_collection, query=vector,
                query_filter=filters, limit=limit, with_payload=True).points
            matches = {}
            for hit in sorted(hits, key=lambda h: (-h.score, h.payload["document_id"])):
                doc = hit.payload["document"]
                if doc["id"] in matches:
                    continue
                cosine = float(hit.score)
                matches[doc["id"]] = {
                    "incident": doc, "similarity_score": cosine, "matched_chunk": hit.payload["text"],
                    "rank_score": cosine if ranking == "semantic" else 1 / (61 + len(matches)),
                    "source_ref": doc["source_ref"], "ranking_signals": ["semantic"]}
            if ranking == "hybrid":
                lexical = self.lexical_hits(query, service, severity, limit, exclude_id)
                for rank, doc in enumerate(lexical, 1):
                    result = matches.setdefault(doc["id"], {
                        "incident": doc, "similarity_score": None, "matched_chunk": None,
                        "rank_score": 0., "source_ref": doc["source_ref"], "ranking_signals": []})
                    result["rank_score"] += 1 / (60 + rank)
                    result["ranking_signals"].append("bm25")
            eligible = (item for item in matches.values() if item["rank_score"] >= min_score)
            results = sorted(eligible, key=lambda item: (-item["rank_score"], item["incident"]["id"]))[:top_k]
            # BM25 can surface a document outside the dense candidate window.
            # Fetch its true best chunk for consumers that require cosine evidence.
            for item in results:
                if item["similarity_score"] is None:
                    best = self.client.query_points(self.settings.qdrant_collection, query=vector,
                        query_filter=self.filters(service, severity, item["incident"]["id"]),
                        limit=1, with_payload=True).points[0]
                    item["similarity_score"] = float(best.score)
                    item["matched_chunk"] = best.payload["text"]
            return results
