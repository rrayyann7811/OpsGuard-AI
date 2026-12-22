"""Deterministic interface tests use labelled test vectors, never quality measurements."""
import json
import os
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
pytest.importorskip("qdrant_client", reason="Install optional requirements-rag.lock.txt for knowledge tests")
from qdrant_client import QdrantClient, models
from app.database import build_engine
from sqlalchemy.orm import sessionmaker
from app.config import Settings
from app.database import Base, get_db
from app.main import app
from app.models import Incident, now
from app.knowledge_api import get_store
from app.knowledge_documents import HistoricalIncident, load_dataset, prepare, point_id, document_hash
from app.knowledge_embeddings import LocalEmbedder, KnowledgeUnavailable
from app.knowledge_store import KnowledgeStore

ROOT = Path(__file__).resolve().parents[2]
DOCUMENTS = load_dataset(ROOT / "knowledge/data/incidents.json")


class TestEmbedder:
    __test__ = False
    # Explicit deterministic interface double. Not a semantic embedding model.
    model_key = "unit-test-double-v1"
    model = None
    calls = 0
    def split(self, text): return [text]
    def encode(self, texts):
        self.calls += 1
        return [[1.0, float('payment' in text.lower()), float('user' in text.lower()), 0.1] for text in texts]


@pytest.fixture
def store():
    settings = Settings(embedding_dimension=4)
    result = KnowledgeStore(settings, client=QdrantClient(":memory:"), embedder=TestEmbedder())
    yield result
    result.close()


def test_dataset_validation_preparation_and_identifiers(tmp_path):
    assert len(DOCUMENTS) == 24
    assert {doc.service_name for doc in DOCUMENTS} == {'user-service','order-service','payment-service'}
    document = DOCUMENTS[0]
    text = prepare(document)
    assert document.error_message in text and document.resolution in text
    assert document.id == 'SYN-USR-001' and document.source == 'synthetic'
    assert point_id(document.id, 0) == point_id(document.id, 0)
    assert point_id(document.id, 0) != point_id(document.id, 1)
    assert document_hash(document, 'model-a') != document_hash(document, 'model-b')
    for updates in [{'synthetic':False},{'service_name':' '},{'runbook':[]},{'id':'bad/id'}]:
        with pytest.raises(ValidationError): HistoricalIncident.model_validate({**document.model_dump(), **updates})
    path = tmp_path/'duplicates.json'
    path.write_text(json.dumps([document.model_dump(mode='json')]*2))
    with pytest.raises(ValueError, match='Duplicate'): load_dataset(path)


def test_documents_redact_credentials():
    doc = DOCUMENTS[0].model_copy(update={'error_message':'token=secret-value password=hidden-value'})
    assert 'secret-value' not in prepare(doc) and 'hidden-value' not in prepare(doc)


def test_collection_initialization_and_idempotent_indexing(store):
    assert store.status()['status'] == 'empty'
    first = store.index(DOCUMENTS[:2])
    assert first['indexed'] == 2 and first['indexed_incidents'] == 2
    calls = store.embedder.calls
    repeated = store.index(DOCUMENTS[:2])
    assert repeated['indexed'] == 0 and repeated['unchanged'] == 2
    assert store.embedder.calls == calls
    assert store.status()['source_count'] == 1
    assert store.status()['last_indexed_at']


def test_collection_mismatch_is_not_destroyed(store):
    store.client.create_collection(store.settings.qdrant_collection,
        vectors_config=models.VectorParams(size=2, distance=models.Distance.DOT))
    with pytest.raises(KnowledgeUnavailable): store.index(DOCUMENTS[:1])
    assert store.client.get_collection(store.settings.qdrant_collection).config.params.vectors.size == 2


def test_real_local_qdrant_filtering_and_result_format(store):
    store.index(DOCUMENTS)
    results = store.search('payment amount', service='payment-service', top_k=3, min_score=-1)
    assert len(results) == 3
    assert all(result['incident']['service_name']=='payment-service' for result in results)
    assert all(isinstance(result['similarity_score'], float) and result['source_ref'] for result in results)
    assert store.search('anything', severity='low') == []
    assert len(store.documents(service='user-service')) == 8
    assert store.search('PaymentFailure HTTP 502 payment-service', ranking='hybrid', min_score=-1)[0]['rank_score'] >= 0


def test_reindex_replaces_only_own_document_and_deactivates_stale_chunks(store):
    class Chunker(TestEmbedder):
        long = True
        def split(self, text): return [text, 'extra chunk'] if self.long else [text]
    store.embedder = Chunker()
    store.index(DOCUMENTS[:1])
    assert store.status()['indexed_chunks'] == 2
    store.embedder.long = False
    updated = DOCUMENTS[0].model_copy(update={'resolution':'Updated safe resolution with explicit input validation.'})
    store.index([updated])
    assert store.status()['indexed_chunks'] == 1
    assert store.client.count(store.settings.qdrant_collection).count == 2 # retained, not deleted
    assert store.documents()[0]['resolution'] == updated.resolution


def test_embedding_failure_preserves_prior_searchable_record(store):
    store.index(DOCUMENTS[:1])
    changed = DOCUMENTS[0].model_copy(update={'title':'Changed title for failure test'})
    with patch.object(store.embedder, 'encode', side_effect=KnowledgeUnavailable('offline')):
        with pytest.raises(KnowledgeUnavailable): store.index([changed])
    assert store.documents()[0]['title'] == DOCUMENTS[0].title


def test_partial_upsert_not_exposed_and_retry_recovers(store):
    store.index(DOCUMENTS[:1])
    changed = DOCUMENTS[0].model_copy(update={'title':'Changed historical title'})
    with patch.object(store.client, 'upsert', side_effect=RuntimeError('write failed')):
        with pytest.raises(RuntimeError): store.index([changed])
    assert store.documents() == []
    assert store.index([changed])['indexed'] == 1
    assert store.documents()[0]['title'] == changed.title


@pytest.fixture
def client(store, isolated_database, monkeypatch):
    monkeypatch.setattr("app.main.settings.auth_required", False)
    store.index(DOCUMENTS)
    engine = isolated_database
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    from app.database import seed_services
    seed_services(factory, Settings())
    def session():
        with factory() as db: yield db
    app.dependency_overrides[get_store] = lambda: store
    app.dependency_overrides[get_db] = session
    yield TestClient(app), store, factory
    app.dependency_overrides.clear()
    engine.dispose()


def test_knowledge_api_pagination_metadata_and_detail(client):
    api, _, _ = client
    page = api.get('/api/knowledge/incidents?page_size=3&service=payment-service').json()
    assert page['total'] == 8 and len(page['items']) == 3
    assert api.get('/api/knowledge/incidents/SYN-PAY-001').json()['incident']['source'] == 'synthetic'
    assert api.get('/api/knowledge/incidents/missing').status_code == 404
    assert api.get('/api/knowledge/status').json()['indexed_incidents'] == 24
    assert api.get('/api/knowledge/incidents?page=0').status_code == 422


@pytest.mark.parametrize('body',[{'query':' '},{'query':'ab'},{'query':'x'*6001},{'query':'payment','top_k':11},{'query':'payment','ranking':'unknown'},{'query':'payment','extra':True}])
def test_search_validation(client, body):
    assert client[0].post('/api/knowledge/search',json=body).status_code == 422


def test_search_no_match_and_qdrant_unavailable(client):
    api, store, _ = client
    result = api.post('/api/knowledge/search',json={'query':'payment','service':'payment-service'}).json()
    assert result['total'] == 3 and result['items'][0]['source_ref']
    assert api.post('/api/knowledge/search',json={'query':'payment','severity':'low'}).json()['items'] == []
    with patch.object(store.client, 'collection_exists', side_effect=RuntimeError('secret-address')):
        assert api.get('/api/knowledge/status').json()['status']=='unavailable'
        response = api.post('/api/knowledge/search',json={'query':'payment'})
        assert response.status_code == 503 and 'secret-address' not in response.text
    assert api.post('/api/knowledge/reindex').status_code in (404,405)


def test_similar_incident_uses_sqlite_evidence_without_modifying_status(client):
    api, store, factory = client
    with factory() as db:
        row = Incident(id=str(uuid4()),service_name='payment-service', title='Payment failure', severity='high',status='OPEN',
            error_signature='test',error_type='PaymentFailure',error_message='Processor rejected payment',stack_trace=None,
            endpoint='/payments',http_status=502,first_seen=now(),last_seen=now(),occurrence_count=1)
        db.add(row);db.commit();id=row.id
    with patch.object(store,'search',wraps=store.search) as search:
        result = api.post('/api/knowledge/similar/'+id,json={'top_k':3})
        assert result.status_code == 200
        assert 'Processor rejected payment' in search.call_args.args[0]
    with factory() as db: assert db.get(Incident,id).status == 'OPEN'
    assert api.post('/api/knowledge/similar/'+str(uuid4()),json={}).status_code == 404


def test_embedding_interface_handles_missing_model_and_dimension():
    pytest.importorskip("sentence_transformers", reason="Install the optional MiniLM stack")
    settings=Settings(embedding_model='nonexistent/offline-model')
    # No external download: constructor is mocked and configured offline.
    with patch('sentence_transformers.SentenceTransformer', side_effect=OSError('not cached')):
        with pytest.raises(KnowledgeUnavailable): LocalEmbedder(settings).encode(['text'])
    with patch('sentence_transformers.SentenceTransformer') as constructor:
        constructor.return_value.get_embedding_dimension.return_value = 2
        with pytest.raises(KnowledgeUnavailable): LocalEmbedder(Settings()).load()


@pytest.mark.skipif(os.getenv('OPSGUARD_RAG_INTEGRATION') != '1', reason='Opt-in real cached-model integration; never downloads in routine tests')
def test_real_embeddings_persistent_qdrant_and_semantic_search(tmp_path):
    settings=Settings(qdrant_path=str(tmp_path/'real-qdrant'))
    store=KnowledgeStore(settings)
    try:
        indexed=store.index(DOCUMENTS)
        assert indexed['indexed_incidents']==24
        assert store.index(DOCUMENTS)['unchanged']==24
        hits=store.search('Processing fee subtracted instead of added to the payment amount',service='payment-service')
        assert 'SYN-PAY-004' in [hit['incident']['id'] for hit in hits]
        for mode in ("semantic", "hybrid"):
            assert not store.search("banana smoothie recipe with oat milk", ranking=mode)
            assert store.search("Processing fee subtracted instead of added to the payment amount", ranking=mode)
        model=store.embedder
    finally: store.close()
    reopened=KnowledgeStore(settings, embedder=model)
    try:
        assert reopened.status()['indexed_incidents']==24
        assert reopened.search('Payment total violated fee invariant',service='payment-service')[0]['incident']['id']=='SYN-PAY-004'
    finally: reopened.close()


def test_index_refuses_foreign_point_overwrite(store):
    store.collection(create=True)
    id = point_id(DOCUMENTS[0].id, 0)
    store.client.upsert(store.settings.qdrant_collection, points=[models.PointStruct(id=id, vector=[1.,0.,0.,0.], payload={"owner":"someone-else"})])
    with pytest.raises(KnowledgeUnavailable): store.index(DOCUMENTS[:1])
    assert store.client.retrieve(store.settings.qdrant_collection, ids=[id])[0].payload['owner']=='someone-else'


def test_long_query_embeds_all_chunks(store):
    store.index(DOCUMENTS[:1])
    with patch.object(store.embedder, 'split', return_value=['first error', 'later stack frame']), patch.object(store.embedder,'encode', wraps=store.embedder.encode) as encode:
        store.search('long input', min_score=-1)
        assert encode.call_args.args[0] == ['first error','later stack frame']


def test_evaluation_metric_denominators_and_no_match():
    from app.knowledge_cli import evaluate
    class MetricStore:
        embedder = TestEmbedder()
        def search(self, query, **kwargs):
            return [] if query == 'unrelated' else [{'incident':{'id':'wrong'}}, {'incident':{'id':'B'}}]
    result = evaluate(MetricStore(), [
        {'id':'relevant','query':'failure','service':None,'relevant_ids':['A','B']},
        {'id':'unrelated','query':'unrelated','service':None,'relevant_ids':[]},
    ])
    for method in result['methods'].values():
        assert method['precision_at_3'] == pytest.approx(1/3)
        assert method['recall_at_3'] == .5
        assert method['mrr'] == .5
        assert method['no_match_accuracy'] == 1


def test_rrf_scores_filters_thresholds_and_refresh(store):
    docs = DOCUMENTS[:4]
    store.index(docs)
    query = "uniquelexeme"
    dense = store.search(query, ranking="semantic", top_k=4)
    assert all(hit["similarity_score"] == hit["rank_score"] for hit in dense)
    assert store.search(query)[0]["ranking_signals"] == ["semantic"]
    target = next(doc for doc in docs if doc.id == dense[-1]["incident"]["id"])
    store.index([target.model_copy(update={"summary": query})])
    hit = store.search(query)[0]
    assert hit["incident"]["id"] == target.id
    assert hit["ranking_signals"] == ["semantic", "bm25"]
    assert hit["rank_score"] == pytest.approx(1 / 64 + 1 / 61)
    assert all(h["incident"]["id"] != target.id for h in store.search(query, exclude_id=target.id))
    store.settings.knowledge_hybrid_min_score = .04
    assert store.search(query) == []
    assert store.search(query, ranking="semantic")
    store.settings.knowledge_semantic_min_score = 1
    assert not store.search("payment", ranking="semantic")
    assert not store.search(query, min_score=0)


def test_bm25_recovers_outside_dense_window(store):
    docs = [DOCUMENTS[0].model_copy(update={"id": str(i), "title": "ordinary"}) for i in range(32)]
    docs.append(DOCUMENTS[0].model_copy(update={"id": "rare", "title": "payment rarelexeme"}))
    store.index(docs)
    query = "rarelexeme"
    assert all(h["incident"]["id"] != "rare" for h in store.search(query, ranking="semantic"))
    hits = store.search(query)
    lexical = next(h for h in hits if h["incident"]["id"] == "rare")
    assert lexical["ranking_signals"] == ["bm25"]
    assert lexical["rank_score"] == pytest.approx(1 / 61)
    assert isinstance(lexical["similarity_score"], float)
    store.settings.knowledge_semantic_min_score = lexical["similarity_score"] + .01
    filtered = store.search(query, min_score=-1)
    assert len(filtered) == 3
    assert all(hit["incident"]["id"] != "rare" for hit in filtered)


def test_api_accepts_unregistered_history(client):
    api, store, _ = client
    store.index([HistoricalIncident(id="Example.v1", title="Timeout", service_name="Free Text",
        source="real", source_ref="public", symptoms="timeouts", summary="timeouts")])
    response = api.post("/api/knowledge/search", json={"query": "timeouts", "service": "Free Text"})
    assert response.json()["ranking"] == "hybrid"
    assert response.json()["items"][0]["incident"]["source"] == "real"
    assert api.get("/api/knowledge/incidents", params={"service": "Free Text"}).json()["total"] == 1


@pytest.mark.parametrize("ranking", ["semantic", "hybrid"])
def test_unrelated_query_abstains_and_match_survives(store, ranking):
    store.index(DOCUMENTS[:4])
    with patch.object(store.embedder, "encode", return_value=[[0., 0., 0., 1.]]):
        assert store.search("banana smoothie recipe with oat milk", ranking=ranking) == []
    assert store.search(DOCUMENTS[0].symptoms, ranking=ranking)


def test_server_cache_checks_timestamp_and_count_without_scanning_documents(store):
    store.settings.qdrant_url = "http://localhost:6333"
    with patch.object(store.client, "create_payload_index") as create:
        store.index(DOCUMENTS[:4])
        assert create.call_args.kwargs["field_name"] == "indexed_at"
    writer = KnowledgeStore(Settings(embedding_dimension=4), client=store.client, embedder=TestEmbedder())
    with patch.object(store, "documents", wraps=store.documents) as read:
        store.search("registration")
        store.search("different query")
        assert read.call_count == 1
        writer.index([DOCUMENTS[0].model_copy(update={"summary": "uniquelexeme"})])
        hit = store.search("uniquelexeme")[0]
        assert hit["incident"]["summary"] == "uniquelexeme"
        assert "bm25" in hit["ranking_signals"]
        assert read.call_count == 2
        # Delete an older point, leaving the newest timestamp unchanged.
        store.client.delete(store.settings.qdrant_collection, [point_id(DOCUMENTS[1].id, 0)])
        store.search("registration")
        assert read.call_count == 3
        store.search("registration", service="user-service")
        store.search("registration")
        assert read.call_count == 4


def test_local_embeddings_are_offline_and_isolate_indexes(tmp_path, monkeypatch):
    import sys
    from unittest.mock import Mock

    monkeypatch.setenv("EMBEDDING_MODEL_PATH", str(tmp_path))
    settings = Settings(_env_file=None, embedding_local_only=False)
    assert settings.embedding_model_path == tmp_path
    with pytest.raises(KnowledgeUnavailable):
        LocalEmbedder(settings).load()
    weights = tmp_path / "model.safetensors"
    weights.write_bytes(b"first")
    factory = Mock()
    factory.return_value.get_embedding_dimension.return_value = settings.embedding_dimension
    monkeypatch.setitem(sys.modules, "sentence_transformers", Mock(SentenceTransformer=factory))
    local = LocalEmbedder(settings)
    local.load()
    factory.assert_called_once_with(str(tmp_path.resolve()), revision=None, device="cpu",
                                    local_files_only=True, trust_remote_code=False)
    assert str(tmp_path) not in local.model_key
    assert local.model_key != LocalEmbedder(Settings(embedding_model_path=None)).model_key
    weights.write_bytes(b"second")
    assert local.model_key != LocalEmbedder(settings).model_key
