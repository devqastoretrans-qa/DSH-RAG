"""Comprehensive Phase 4 acceptance & unit tests for Semantic Cache V2."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.embeddings import get_embedding_service
from src import semantic_cache_v2 as sc_v2
from src.semantic_cache_v2 import SemanticCacheV2


def reset_semantic_cache_v2_for_tests():
    sc_v2._cache_v2_instance = None


@pytest.fixture(scope="module")
def embedder():
    return get_embedding_service()


@pytest.fixture()
def isolated_cache(tmp_path, monkeypatch):
    db_file = tmp_path / "cache_v2_test.db"
    monkeypatch.setenv("CACHE_V2_ENABLED", "true")
    monkeypatch.setenv("CACHE_V2_DB_PATH", str(db_file))
    monkeypatch.setenv("LANE_REDIRECT_ENABLED", "false")
    monkeypatch.setenv("CACHE_V2_THRESHOLD", "0.92")
    monkeypatch.setenv("CACHE_V2_MAX_ENTRIES", "100")
    reset_semantic_cache_v2_for_tests()
    cache = SemanticCacheV2(db_path=str(db_file), max_entries=100, similarity_threshold=0.92)
    yield cache
    reset_semantic_cache_v2_for_tests()


def test_1191_1192_cross_user_acceptance(tmp_path, monkeypatch):
    """User 1191 misses -> full RAG+LLM; User 1192 hits -> 0 retrieval, 0 LLM, greeting rebuilt."""
    db_file = tmp_path / "cache_1191_1192.db"
    monkeypatch.setenv("CACHE_V2_ENABLED", "true")
    monkeypatch.setenv("CACHE_V2_DB_PATH", str(db_file))
    monkeypatch.setenv("LANE_REDIRECT_ENABLED", "false")
    reset_semantic_cache_v2_for_tests()

    from src import rag_service
    from src.generator import OpenAIGeneratorService
    from src.semantic_cache_v2 import get_semantic_cache_v2

    get_semantic_cache_v2()

    retrieval_calls = 0
    llm_calls = 0

    def fake_search(*args, **kwargs):
        nonlocal retrieval_calls
        retrieval_calls += 1
        return {
            "results": [
                {
                    "text": "Sarah is the founder of DSH and lead relationship coach.",
                    "score": 0.91,
                    "source": "About_Sarah.pdf",
                    "document_id": "doc_sarah_1",
                    "drive_file_id": "drv_sarah_1",
                }
            ],
            "metrics": {},
        }

    def fake_generate(self, query, retrieved_chunks, user_context=None, **kwargs):
        nonlocal llm_calls
        llm_calls += 1
        fname = (user_context or {}).get("first_name", "there")
        return {
            "answer": f"Hi {fname}, Sarah is the founder of DSH and lead relationship coach.",
            "sources": [{"source": "About_Sarah.pdf", "doc_id": "doc_sarah_1", "drive_file_id": "drv_sarah_1"}],
            "tokens_used": {"prompt_tokens": 420, "completion_tokens": 45, "total_tokens": 465},
            "model_used": "llama-3.3-70b-versatile",
        }

    with patch.object(rag_service, "search_similar_chunks", side_effect=fake_search), \
         patch.object(OpenAIGeneratorService, "is_configured", return_value=True), \
         patch.object(OpenAIGeneratorService, "generate_answer", fake_generate):
        res_1191 = rag_service.execute_rag_pipeline(
            query="Who is Sarah",
            user_id="1191",
            mode="generic",
            user_profile={"first_name": "Alice", "tier": "standard"},
        )
        assert res_1191["answer"].startswith("Hi Alice,")
        assert retrieval_calls == 1
        assert llm_calls == 1
        assert not res_1191.get("cache_hit")

        res_1192 = rag_service.execute_rag_pipeline(
            query="Who is sarah",
            user_id="1192",
            mode="generic",
            user_profile={"first_name": "Bob", "tier": "standard"},
        )
        assert res_1192["answer"].startswith("Hi Bob,")
        assert "Sarah is the founder of DSH" in res_1192["answer"]
        assert retrieval_calls == 1, "Retrieval must NOT be called on 1192 cache hit"
        assert llm_calls == 1, "LLM must NOT be called on 1192 cache hit"
        assert res_1192.get("cached") is True
        assert res_1192.get("stage_timings", {}).get("llm_ms", 0.0) == 0.0


def test_case_spacing_punctuation_tier1_exact(isolated_cache, embedder):
    vec = embedder.embed_query("Who is Sarah?")
    ok, _ = isolated_cache.store(
        query_text="Who is Sarah?",
        query_vector=vec,
        user_id="1191",
        response={"answer": "Hi Alice, Sarah is the founder.", "sources": [], "tokens_used": {"total_tokens": 300}},
        lane="generic",
    )
    assert ok is True

    embed_called = False

    def fail_if_called(q):
        nonlocal embed_called
        embed_called = True
        return embedder.embed_query(q)

    hit, _, meta = isolated_cache.lookup(
        query_text="  who   is sarah?! ",
        user_id="1192",
        lane="generic",
        first_name="Bob",
        embed_fn=fail_if_called,
    )
    assert hit is not None
    assert meta["cache_status"] == "exact_hit"
    assert embed_called is False
    assert hit["answer"].startswith("Hi Bob,")


def test_true_paraphrases_tier2_semantic(isolated_cache, embedder):
    q_seed = "Who is Sarah and what is her role in DSH?"
    vec = embedder.embed_query(q_seed)
    ok, _ = isolated_cache.store(
        query_text=q_seed,
        query_vector=vec,
        user_id="1191",
        response={"answer": "Hi Alice, Sarah leads DSH.", "sources": [], "tokens_used": {"total_tokens": 350}},
        lane="generic",
    )
    assert ok is True

    hit, _, meta = isolated_cache.lookup(
        query_text="Tell me about Sarah and her role in DSH",
        user_id="1192",
        lane="generic",
        first_name="Bob",
        embed_fn=embedder.embed_query,
    )
    assert hit is not None
    assert meta["cache_status"] == "semantic_hit"
    assert meta["similarity"] >= 0.92
    assert hit["answer"].startswith("Hi Bob,")


@pytest.mark.parametrize(
    "stored_q, probe_q",
    [
        ("Should I set a boundary tonight?", "Should I avoid setting a boundary tonight?"),
        ("What is covered in Module 2?", "What is covered in Module 1?"),
        ("Does the program cost $97?", "Does the program cost $197?"),
        ("Who is Sarah?", "Who is Sara Smith?"),
    ],
)
def test_hard_negatives_and_entity_number_guards(isolated_cache, embedder, stored_q, probe_q):
    vec = embedder.embed_query(stored_q)
    ok, _ = isolated_cache.store(
        query_text=stored_q,
        query_vector=vec,
        user_id="1191",
        response={"answer": "Hi Alice, test answer.", "sources": []},
        lane="generic",
    )
    assert ok is True

    hit, _, meta = isolated_cache.lookup(
        query_text=probe_q,
        user_id="1192",
        lane="generic",
        first_name="Bob",
        embed_fn=embedder.embed_query,
    )
    assert hit is None, f"False positive hit for '{stored_q}' vs '{probe_q}': {meta}"


def test_follow_up_bypassed(tmp_path, monkeypatch):
    monkeypatch.setenv("CACHE_V2_ENABLED", "true")
    monkeypatch.setenv("CACHE_V2_DB_PATH", str(tmp_path / "followup.db"))
    monkeypatch.setenv("LANE_REDIRECT_ENABLED", "false")
    reset_semantic_cache_v2_for_tests()
    from src import rag_service
    from src.generator import OpenAIGeneratorService
    from src.semantic_cache_v2 import get_semantic_cache_v2

    get_semantic_cache_v2()

    calls = 0

    def fake_search(*args, **kwargs):
        return {"results": [{"text": "More context", "score": 0.9, "source": "Doc.pdf"}], "metrics": {}}

    def fake_generate(self, query, retrieved_chunks, **kwargs):
        nonlocal calls
        calls += 1
        return {"answer": "Hi Bob, here is more detail.", "sources": [], "tokens_used": {"total_tokens": 100}}

    with patch.object(rag_service, "search_similar_chunks", side_effect=fake_search), \
         patch.object(OpenAIGeneratorService, "is_configured", return_value=True), \
         patch.object(OpenAIGeneratorService, "generate_answer", fake_generate):
        rag_service.execute_rag_pipeline(
            "Who is Sarah",
            user_id="1191",
            mode="generic",
            user_profile={"first_name": "Alice", "tier": "standard"},
        )
        res = rag_service.execute_rag_pipeline(
            "Tell me more",
            user_id="1192",
            mode="generic",
            user_profile={"first_name": "Bob", "tier": "standard"},
            chat_history=[{"role": "user", "content": "Who is Sarah"}],
        )
        assert calls == 2
        assert not res.get("cache_hit")


def test_personalized_answers_never_shared(isolated_cache, embedder):
    q = "What is my membership status?"
    vec = embedder.embed_query(q)
    ok, reason = isolated_cache.store(
        query_text=q,
        query_vector=vec,
        user_id="1191",
        response={"answer": "Hi Alice, your VIP Gold membership in Texas has a 14-day streak.", "sources": []},
        lane="platform",
        user_profile={"first_name": "Alice", "membership_level": "VIP Gold", "territory": "Texas"},
    )
    assert ok is False
    assert "personalized" in reason


def test_cross_lane_and_cross_tier_isolation(isolated_cache, embedder):
    q = "What is included in the offer?"
    vec = embedder.embed_query(q)
    ok, _ = isolated_cache.store(
        query_text=q,
        query_vector=vec,
        user_id="1191",
        response={"answer": "Hi Alice, VIP sales offer details.", "sources": []},
        lane="sales",
        tier="vip",
    )
    assert ok is True

    hit_other_lane, _, _ = isolated_cache.lookup(q, user_id="1192", lane="generic", tier="vip", embed_fn=embedder.embed_query)
    hit_other_tier, _, _ = isolated_cache.lookup(q, user_id="1192", lane="sales", tier="standard", embed_fn=embedder.embed_query)
    hit_same, _, _ = isolated_cache.lookup(q, user_id="1192", lane="sales", tier="vip", first_name="Bob", embed_fn=embedder.embed_query)

    assert hit_other_lane is None
    assert hit_other_tier is None
    assert hit_same is not None


def test_ttl_expiry(tmp_path, embedder):
    cache = SemanticCacheV2(db_path=str(tmp_path / "ttl.db"), max_entries=50, similarity_threshold=0.92)
    q = "What is the 1-1-1 protocol?"
    vec = embedder.embed_query(q)
    ok, _ = cache.store(q, vec, "1191", {"answer": "Hi Alice, it is a daily check-in.", "sources": []}, ttl_seconds=1)
    assert ok is True
    hit1, _, _ = cache.lookup(q, "1192", first_name="Bob", embed_fn=embedder.embed_query)
    assert hit1 is not None
    time.sleep(1.25)
    hit2, _, _ = cache.lookup(q, "1192", first_name="Bob", embed_fn=embedder.embed_query)
    assert hit2 is None


def test_lfu_recency_eviction(tmp_path, embedder):
    cache = SemanticCacheV2(db_path=str(tmp_path / "lfu.db"), max_entries=3, similarity_threshold=0.92)
    queries = [
        "Alpha question about boundaries",
        "Beta question about triggers",
        "Gamma question about repair",
    ]
    for q in queries:
        cache.store(q, embedder.embed_query(q), "1191", {"answer": f"Answer for {q}", "sources": []})

    # Boost hit count on Alpha so it survives eviction
    for _ in range(5):
        hit, _, _ = cache.lookup(queries[0], "1192", embed_fn=embedder.embed_query)
        assert hit is not None

    q4 = "Delta question about attachment"
    cache.store(q4, embedder.embed_query(q4), "1191", {"answer": f"Answer for {q4}", "sources": []})

    stats = cache.get_stats()
    assert stats["entries"] == 3
    assert stats["evictions"] >= 1
    hit_alpha, _, _ = cache.lookup(queries[0], "1193", embed_fn=embedder.embed_query)
    assert hit_alpha is not None


def test_drive_delete_and_update_invalidation(isolated_cache, embedder):
    q = "What are the repair steps?"
    vec = embedder.embed_query(q)
    isolated_cache.store(
        q,
        vec,
        "1191",
        {
            "answer": "Hi Alice, follow the 4 repair steps.",
            "sources": [{"source": "Repair.pdf", "drive_file_id": "drv_999", "doc_id": "doc_888"}],
        },
    )
    assert isolated_cache.lookup(q, "1192", embed_fn=embedder.embed_query)[0] is not None

    removed = isolated_cache.invalidate_by_drive_file_id("drv_999")
    assert removed == 1
    assert isolated_cache.lookup(q, "1192", embed_fn=embedder.embed_query)[0] is None

    isolated_cache.store(
        q,
        vec,
        "1191",
        {
            "answer": "Hi Alice, updated repair steps.",
            "sources": [{"source": "Repair.pdf", "drive_file_id": "drv_999", "doc_id": "doc_888"}],
        },
    )
    removed_doc = isolated_cache.invalidate_by_doc_id("doc_888")
    assert removed_doc == 1
    assert isolated_cache.lookup(q, "1192", embed_fn=embedder.embed_query)[0] is None


def test_worker_restart_and_multiworker_consistency(tmp_path, embedder):
    db_path = str(tmp_path / "shared_workers.db")
    worker1 = SemanticCacheV2(db_path=db_path, max_entries=100, similarity_threshold=0.92)
    q = "How do I practice active listening?"
    worker1.store(q, embedder.embed_query(q), "1191", {"answer": "Hi Alice, pause and reflect.", "sources": []})

    # Worker 2 starts fresh from disk (simulates restart or separate worker process)
    worker2 = SemanticCacheV2(db_path=db_path, max_entries=100, similarity_threshold=0.92)
    hit, _, meta = worker2.lookup(q, "1192", first_name="Bob", embed_fn=embedder.embed_query)
    assert hit is not None
    assert meta["cache_status"] == "exact_hit"
    assert hit["answer"].startswith("Hi Bob,")


def test_singleflight_20_concurrent_requests(tmp_path, monkeypatch):
    monkeypatch.setenv("CACHE_V2_ENABLED", "true")
    monkeypatch.setenv("CACHE_V2_DB_PATH", str(tmp_path / "singleflight.db"))
    reset_semantic_cache_v2_for_tests()
    from src import rag_service
    from src.generator import OpenAIGeneratorService
    from src.semantic_cache_v2 import get_semantic_cache_v2

    get_semantic_cache_v2()

    llm_calls = 0
    lock = threading.Lock()

    def slow_search(*args, **kwargs):
        return {"results": [{"text": "1-1-1 protocol guide", "score": 0.9, "source": "Guide.pdf"}], "metrics": {}}

    def slow_generate(self, query, retrieved_chunks, **kwargs):
        nonlocal llm_calls
        time.sleep(0.2)
        with lock:
            llm_calls += 1
        return {"answer": "Hi there, the 1-1-1 protocol is a 3-minute check-in.", "sources": [], "tokens_used": {"total_tokens": 250}}

    results: List[Dict[str, Any]] = []
    barrier = threading.Barrier(20)

    import uuid
    run_tag = uuid.uuid4().hex[:6]

    def worker(idx: int):
        barrier.wait(timeout=5)
        res = rag_service.execute_rag_pipeline(
            query="What is the 1-1-1 protocol?",
            user_id=f"sf_{run_tag}_{idx}",
            conversation_id=f"conv_{run_tag}_{idx}",
            mode="generic",
            user_profile={"first_name": f"User{idx}", "tier": "standard"},
        )
        results.append(res)

    with patch.object(rag_service, "search_similar_chunks", side_effect=slow_search), \
         patch.object(OpenAIGeneratorService, "is_configured", return_value=True), \
         patch.object(OpenAIGeneratorService, "generate_answer", slow_generate):
        threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)

    assert len(results) == 20
    assert llm_calls == 1, f"Expected exactly 1 LLM call under SingleFlight, got {llm_calls}"


def test_streaming_parity_and_admin_auth(tmp_path, monkeypatch):
    monkeypatch.setenv("CACHE_V2_ENABLED", "true")
    monkeypatch.setenv("CACHE_V2_DB_PATH", str(tmp_path / "api_test.db"))
    monkeypatch.setenv("RAG_API_KEY", "test_secret_key_123")
    reset_semantic_cache_v2_for_tests()

    from fastapi.testclient import TestClient
    import app as fastapi_app
    from src.generator import OpenAIGeneratorService

    client = TestClient(fastapi_app.app)

    # Admin auth checks
    r_unauth = client.get("/api/v1/cache/stats")
    assert r_unauth.status_code == 401
    r_auth = client.get("/api/v1/cache/stats", headers={"X-API-Key": "test_secret_key_123"})
    assert r_auth.status_code == 200
    assert r_auth.json()["success"] is True

    search_calls = 0

    def fake_search(*args, **kwargs):
        nonlocal search_calls
        search_calls += 1
        return {"results": [{"text": "Sarah founded DSH.", "score": 0.9, "source": "About.pdf", "document_id": "d1"}], "metrics": {}}

    def fake_stream(self, *args, **kwargs):
        yield {"token": "Hi Alice, ", "done": False}
        yield {"token": "Sarah founded DSH.", "done": False}
        yield {
            "done": True,
            "full_answer": "Hi Alice, Sarah founded DSH.",
            "sources": [{"source": "About.pdf", "document_id": "d1"}],
            "usage": {"total_tokens": 200},
        }

    class _DummyUserDB:
        def get_user_profile(self, uid, *args, **kwargs):
            return {"first_name": "Alice" if str(uid) == "1191" else "Bob", "tier": "standard"}

    with patch.object(fastapi_app, "get_user_db", return_value=_DummyUserDB()), \
         patch.object(fastapi_app, "search_similar_chunks", side_effect=fake_search), \
         patch.object(OpenAIGeneratorService, "generate_answer_stream", fake_stream):
        # First streaming request -> miss
        with client.stream(
            "POST",
            "/api/v1/ask/stream",
            json={"question": "Who is Sarah?", "user_id": "1191", "mode": "generic"},
            headers={"X-API-Key": "test_secret_key_123"},
        ) as resp1:
            assert resp1.status_code == 200
            body1 = "".join(resp1.iter_text())
            assert "Sarah founded DSH" in body1
        assert search_calls == 1

        # Second streaming request -> cache hit (NO search_similar_chunks call)
        with client.stream(
            "POST",
            "/api/v1/ask/stream",
            json={"question": "Who is sarah?", "user_id": "1192", "mode": "generic"},
            headers={"X-API-Key": "test_secret_key_123"},
        ) as resp2:
            assert resp2.status_code == 200
            body2 = "".join(resp2.iter_text())
            assert "Sarah founded DSH" in body2
            assert "Hi Bob," in body2
        assert search_calls == 1, "Streaming cache hit must skip retrieval"

    r_purge_unauth = client.post("/api/v1/cache/purge", json={"lane": "generic"})
    assert r_purge_unauth.status_code == 401
    r_purge_ok = client.post(
        "/api/v1/cache/purge",
        json={"lane": "generic"},
        headers={"X-API-Key": "test_secret_key_123"},
    )
    assert r_purge_ok.status_code == 200
