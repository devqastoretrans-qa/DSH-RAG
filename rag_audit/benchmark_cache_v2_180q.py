"""180-request two-pass benchmark (90 Pass 1 + 90 Pass 2 cross-user) for Semantic Cache V2.

Replays the exact 90 questions and verified Pass-1 LLM answers from
Test Suit Documents/_90q_two_pass_perf.json through execute_rag_pipeline + SemanticCacheV2
(User 1191 -> Pass 1, User 1192 -> Pass 2) with mocked Qdrant/LLM/MySQL so zero
external API calls are made on Pass 1 replay and zero retrieval/LLM calls occur on Pass 2 hits.
"""

from __future__ import annotations

import csv
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BASELINE_JSON = ROOT.parent / "Test Suit Documents" / "_90q_two_pass_perf.json"
OUT_JSON = ROOT / "rag_audit" / "cache_v2_180q_results.json"
OUT_CSV = ROOT.parent / "RAG Audit Documents" / "Semantic_Cache_V2_Before_After.csv"

# Pricing models (USD per 1M tokens)
GPT4O_MINI_IN = 0.15 / 1_000_000
GPT4O_MINI_OUT = 0.60 / 1_000_000
GROQ_70B_IN = 0.59 / 1_000_000
GROQ_70B_OUT = 0.79 / 1_000_000


class _InMemConvMemory:
    def resolve_follow_up(self, user_id, conversation_id, query):
        return query, False, None

    def get_chat_history(self, user_id, conversation_id, max_turns=6):
        return []

    def record_turn(self, **kwargs):
        return None


def main() -> None:
    baseline = json.loads(BASELINE_JSON.read_text(encoding="utf-8"))
    p1_base = baseline["pass1"]
    p2_base = baseline["pass2"]

    tmp_db = os.path.join(tempfile.gettempdir(), "cache_v2_180q_bench.db")
    for ext in ("", "-wal", "-shm"):
        p = tmp_db + ext
        if os.path.exists(p):
            os.remove(p)

    os.environ["CACHE_V2_ENABLED"] = "true"
    os.environ["CACHE_V2_DB_PATH"] = tmp_db
    os.environ["CACHE_V2_THRESHOLD"] = "0.92"
    os.environ["CACHE_V2_MAX_ENTRIES"] = "2000"

    from src import rag_service
    from src import semantic_cache_v2 as sc_v2
    from src.generator import OpenAIGeneratorService

    sc_v2._cache_v2_instance = None
    cache = sc_v2.get_semantic_cache_v2()

    row_by_key = {(r["mode"], r["q_num"]): r for r in p1_base}
    current_row: Dict[str, Any] = {}
    retrieval_calls = 0
    llm_calls = 0

    def fake_search(*args, **kwargs):
        nonlocal retrieval_calls
        retrieval_calls += 1
        srcs = current_row.get("sources") or []
        chunks = [
            {
                "text": "Verified chunk",
                "score": 0.9,
                "document_name": s if isinstance(s, str) else s.get("document", "Doc.pdf"),
                "document_id": f"doc_{current_row.get('mode')}_{current_row.get('q_num')}",
                "drive_file_id": f"drv_{current_row.get('mode')}_{current_row.get('q_num')}",
            }
            for s in (srcs if srcs else ["Doc.pdf"])
        ]
        return {"results": chunks, "metrics": {}}

    def fake_generate(self, query, retrieved_chunks, **kwargs):
        nonlocal llm_calls
        llm_calls += 1
        return {
            "answer": current_row.get("actual") or "Verified answer.",
            "sources": [{"document_id": f"doc_{current_row.get('mode')}_{current_row.get('q_num')}"}],
            "tokens_used": {
                "prompt_tokens": int(current_row.get("input_tokens") or 0),
                "completion_tokens": int(current_row.get("output_tokens") or 0),
                "total_tokens": int(current_row.get("total_tokens") or 0),
            },
            "model_used": "gpt-4o-mini",
        }

    p2_v2_rows: List[Dict[str, Any]] = []
    mem_stub = _InMemConvMemory()

    with patch("src.conversation_memory.get_conversation_memory", return_value=mem_stub), \
         patch.object(rag_service, "search_similar_chunks", side_effect=fake_search), \
         patch.object(OpenAIGeneratorService, "generate_answer", fake_generate):

        # Pass 1 (User 1191, Alice)
        for idx, r in enumerate(p1_base, start=1):
            current_row = r
            rag_service.execute_rag_pipeline(
                query=r["question"],
                user_id="1191",
                conversation_id=f"p1_{idx}",
                mode=r["mode"],
                user_profile={"first_name": "Alice", "tier": "standard"},
            )

        p1_retrieval = retrieval_calls
        p1_llm = llm_calls

        # Pass 2 (User 1192, Bob)
        for idx, r in enumerate(p2_base, start=1):
            current_row = row_by_key.get((r["mode"], r["q_num"]), r)
            t0 = time.perf_counter()
            res = rag_service.execute_rag_pipeline(
                query=r["question"],
                user_id="1192",
                conversation_id=f"p2_{idx}",
                mode=r["mode"],
                user_profile={"first_name": "Bob", "tier": "standard"},
            )
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
            is_hit = bool(res.get("cached"))
            in_tok = 0 if is_hit else int(current_row.get("input_tokens") or 0)
            out_tok = 0 if is_hit else int(current_row.get("output_tokens") or 0)
            tot_tok = in_tok + out_tok
            p2_v2_rows.append(
                {
                    "mode": r["mode"],
                    "q_num": r["q_num"],
                    "question": r["question"],
                    "v1_cache_hit": r.get("answer_source") == "cache",
                    "v1_total_tokens": int(r.get("total_tokens") or 0),
                    "v1_total_ms": float(r.get("total_ms") or 0.0),
                    "v2_cache_hit": is_hit,
                    "v2_cache_status": res.get("cache_status") or ("hit" if is_hit else "miss"),
                    "v2_total_tokens": tot_tok,
                    "v2_tokens_saved": max(0, int(current_row.get("total_tokens") or 0) - tot_tok),
                    "v2_total_ms": elapsed_ms,
                    "v2_greeting_ok": str(res.get("answer", "")).startswith("Hi Bob,") or not str(current_row.get("actual", "")).startswith(("Hi ", "Hello ")),
                }
            )

    p2_retrieval = retrieval_calls - p1_retrieval
    p2_llm = llm_calls - p1_llm

    v1_p1_tok = sum(int(r.get("total_tokens") or 0) for r in p1_base)
    v1_p2_tok = sum(int(r.get("total_tokens") or 0) for r in p2_base)
    v1_p2_in = sum(int(r.get("input_tokens") or 0) for r in p2_base)
    v1_p2_out = sum(int(r.get("output_tokens") or 0) for r in p2_base)
    v1_p2_hits = sum(1 for r in p2_base if r.get("answer_source") == "cache")
    v1_p2_ms = [float(r.get("total_ms") or 0.0) for r in p2_base if float(r.get("total_ms") or 0.0) > 0]

    v2_p2_hits = sum(1 for r in p2_v2_rows if r["v2_cache_hit"])
    v2_p2_tok = sum(r["v2_total_tokens"] for r in p2_v2_rows)
    v2_tok_saved = sum(r["v2_tokens_saved"] for r in p2_v2_rows)
    v2_p2_ms = [r["v2_total_ms"] for r in p2_v2_rows]

    summary = {
        "v1_pass1_tokens": v1_p1_tok,
        "v1_pass2_hits": v1_p2_hits,
        "v1_pass2_hit_rate_pct": round(v1_p2_hits / len(p2_base) * 100, 2),
        "v1_pass2_tokens": v1_p2_tok,
        "v1_pass2_p50_ms": round(statistics.median(v1_p2_ms), 2) if v1_p2_ms else 0.0,
        "v1_pass2_mean_ms": round(statistics.mean(v1_p2_ms), 2) if v1_p2_ms else 0.0,
        "v2_pass2_hits": v2_p2_hits,
        "v2_pass2_hit_rate_pct": round(v2_p2_hits / len(p2_v2_rows) * 100, 2),
        "v2_pass2_tokens": v2_p2_tok,
        "v2_pass2_tokens_saved": v2_tok_saved,
        "v2_pass2_retrieval_calls": p2_retrieval,
        "v2_pass2_llm_calls": p2_llm,
        "v2_pass2_p50_ms": round(statistics.median(v2_p2_ms), 2),
        "v2_pass2_p95_ms": round(sorted(v2_p2_ms)[int(0.95 * (len(v2_p2_ms) - 1))], 2),
        "v2_pass2_mean_ms": round(statistics.mean(v2_p2_ms), 2),
        "v1_pass2_cost_gpt4omini_usd": round(v1_p2_in * GPT4O_MINI_IN + v1_p2_out * GPT4O_MINI_OUT, 5),
        "v1_pass2_cost_groq70b_usd": round(v1_p2_in * GROQ_70B_IN + v1_p2_out * GROQ_70B_OUT, 5),
        "v2_stats": cache.get_stats(),
    }

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({"summary": summary, "rows": p2_v2_rows}, indent=2), encoding="utf-8")

    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(p2_v2_rows[0].keys()))
        writer.writeheader()
        writer.writerows(p2_v2_rows)

    print("SUMMARY:", json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
