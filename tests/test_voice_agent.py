"""Tests for Iteration 1 of the Voice Agent (mocked ElevenLabs & LLM)."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.generator import clean_text_for_voice
from src import semantic_cache_v2 as sc_v2


def test_clean_text_for_voice_preserves_helplines():
    raw = "Hi Alice, **Sarah** founded DSH [1]. See https://example.com or call **988** or text HOME to 741741."
    cleaned = clean_text_for_voice(raw)
    assert "[1]" not in cleaned
    assert "**" not in cleaned
    assert "https://" not in cleaned
    assert "988" in cleaned
    assert "741741" in cleaned


def test_voice_ask_auth_and_upload_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("RAG_API_KEY", "voice_test_key")
    monkeypatch.setenv("CACHE_V2_ENABLED", "true")
    monkeypatch.setenv("CACHE_V2_DB_PATH", str(tmp_path / "voice_auth.db"))
    sc_v2._cache_v2_instance = None

    import app as fastapi_app
    client = TestClient(fastapi_app.app)

    r_unauth = client.post("/api/voice/ask", files={"audio": ("v.webm", b"123", "audio/webm")})
    assert r_unauth.status_code == 401

    big_payload = b"x" * (5 * 1024 * 1024 + 10)
    r_big = client.post(
        "/api/voice/ask",
        files={"audio": ("v.webm", big_payload, "audio/webm")},
        headers={"X-API-Key": "voice_test_key"},
    )
    assert r_big.status_code == 413


def test_voice_ask_silence_and_error_fallbacks(tmp_path, monkeypatch):
    monkeypatch.setenv("RAG_API_KEY", "voice_test_key")
    monkeypatch.setenv("CACHE_V2_ENABLED", "true")
    monkeypatch.setenv("CACHE_V2_DB_PATH", str(tmp_path / "voice_fb.db"))
    sc_v2._cache_v2_instance = None

    import app as fastapi_app
    from src import tts_service

    client = TestClient(fastapi_app.app)

    class _DummyTTS:
        def get_fallback_audio(self, kind="error"):
            return b"MP3_FALLBACK_" + kind.encode()

    with patch.object(tts_service, "get_tts_service", return_value=_DummyTTS()), \
         patch.object(tts_service, "transcribe_audio", return_value=""):
        r = client.post(
            "/api/voice/ask",
            files={"audio": ("v.webm", b"silent", "audio/webm")},
            headers={"X-API-Key": "voice_test_key"},
        )
        assert r.status_code == 200
        assert r.headers.get("X-Voice-Fallback") == "silence"
        assert r.content == b"MP3_FALLBACK_silence"

    with patch.object(tts_service, "get_tts_service", return_value=_DummyTTS()), \
         patch.object(tts_service, "transcribe_audio", side_effect=RuntimeError("boom")):
        r2 = client.post(
            "/api/voice/ask",
            files={"audio": ("v.webm", b"err", "audio/webm")},
            headers={"X-API-Key": "voice_test_key"},
        )
        assert r2.status_code == 200
        assert r2.headers.get("X-Voice-Fallback") == "error"
        assert r2.content == b"MP3_FALLBACK_error"


def test_voice_ask_cache_isolation_and_two_user_greeting(tmp_path, monkeypatch):
    monkeypatch.setenv("RAG_API_KEY", "voice_test_key")
    monkeypatch.setenv("CACHE_V2_ENABLED", "true")
    monkeypatch.setenv("CACHE_V2_DB_PATH", str(tmp_path / "voice_cache.db"))
    sc_v2._cache_v2_instance = None

    import app as fastapi_app
    from src import rag_service, tts_service
    from src.generator import OpenAIGeneratorService

    client = TestClient(fastapi_app.app)
    llm_calls = 0

    class _DummyUserDB:
        def get_user_profile(self, uid, *a, **kw):
            return {"first_name": "Alice" if str(uid) == "u1" else "Bob", "tier": "standard"}

    class _DummyTTS:
        def prepare_stream(self, text, mode="voice"):
            return iter([b"MP3:" + text.encode("utf-8")]), False

        def get_fallback_audio(self, kind="error"):
            return b"MP3_ERR"

    def fake_search(*a, **kw):
        return {"results": [{"text": "Sarah founded DSH.", "score": 0.9, "document_name": "About.pdf"}], "metrics": {}}

    def fake_gen(self, query, retrieved_chunks, user_context=None, **kw):
        nonlocal llm_calls
        llm_calls += 1
        fname = (user_context or {}).get("first_name", "there")
        return {"answer": f"Hi {fname}, Sarah founded DSH.", "sources": [], "tokens_used": {"total_tokens": 120}}

    tok1 = client.post("/api/auth/token", json={"user_id": "u1", "mode": "voice"}).json()["token"]
    tok2 = client.post("/api/auth/token", json={"user_id": "u2", "mode": "voice"}).json()["token"]

    with patch.object(fastapi_app, "get_user_db", return_value=_DummyUserDB()), \
         patch.object(tts_service, "get_tts_service", return_value=_DummyTTS()), \
         patch.object(tts_service, "transcribe_audio", return_value="Who is Sarah?"), \
         patch.object(rag_service, "search_similar_chunks", side_effect=fake_search), \
         patch.object(OpenAIGeneratorService, "is_configured", return_value=True), \
         patch.object(OpenAIGeneratorService, "generate_answer", fake_gen):

        r1 = client.post(
            "/api/voice/ask",
            files={"audio": ("v.webm", b"audio1", "audio/webm")},
            headers={"Authorization": f"Bearer {tok1}"},
        )
        assert r1.status_code == 200
        assert b"Hi Alice," in r1.content
        assert llm_calls == 1

        r2 = client.post(
            "/api/voice/ask",
            files={"audio": ("v.webm", b"audio2", "audio/webm")},
            headers={"Authorization": f"Bearer {tok2}"},
        )
        assert r2.status_code == 200
        assert r2.headers.get("X-Voice-Cache") == "exact_hit"
        assert b"Hi Bob," in r2.content
        assert llm_calls == 1

        # Verify lane isolation: 'generic' lane must NOT hit 'voice' cache
        cache = sc_v2.get_semantic_cache_v2()
        hit_generic, _, _ = cache.lookup("Who is Sarah?", user_id="u2", lane="generic")
        assert hit_generic is None
