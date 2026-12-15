"""Offline Semantic Cache V2 pre-warming script.

Usage:
  1. Generate candidate answers offline via the real RAG pipeline for review:
       python scripts/prewarm_cache_v2.py --mode generate --limit 20 --out rag_audit/prewarm_candidates.json
  2. Manually review the JSON (set "reviewed": true on approved entries).
  3. Seed approved entries into SemanticCacheV2:
       python scripts/prewarm_cache_v2.py --mode seed --input rag_audit/prewarm_candidates.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.embeddings import get_embedding_service
from src.semantic_cache_v2 import SemanticCacheV2, get_semantic_cache_v2


DEFAULT_SEED_SOURCES = [
    ROOT.parent / "Test Suit Documents" / "_90q_two_pass_perf.json",
    ROOT / "rag_audit" / "cache_v2_calibration.json",
]


def load_candidate_questions(input_path: str | None, limit: int) -> List[Dict[str, str]]:
    """Load unique frequent questions from a JSON file or the 90Q test suite."""
    items: List[Dict[str, str]] = []
    if input_path:
        data = json.loads(Path(input_path).read_text(encoding="utf-8"))
        rows = data if isinstance(data, list) else data.get("results", data.get("questions", []))
        for row in rows:
            q = (row.get("question") or row.get("query") or "").strip()
            if q:
                items.append({"question": q, "lane": row.get("lane", row.get("mode", "generic"))})
    else:
        for src in DEFAULT_SEED_SOURCES:
            if not src.exists():
                continue
            data = json.loads(src.read_text(encoding="utf-8"))
            rows = data.get("pass1_results", data.get("paraphrases", []))
            counts: Counter = Counter()
            lane_map: Dict[str, str] = {}
            for row in rows:
                q = (row.get("question") or row.get("q1") or "").strip()
                if not q:
                    continue
                counts[q] += 1
                lane_map[q] = row.get("lane", row.get("bot_mode", "generic"))
            for q, _ in counts.most_common(limit):
                items.append({"question": q, "lane": lane_map[q]})
            if items:
                break
    # Deduplicate preserving order
    seen = set()
    unique: List[Dict[str, str]] = []
    for it in items:
        key = (it["question"].lower(), it["lane"])
        if key not in seen:
            seen.add(key)
            unique.append(it)
    return unique[:limit]


def generate_candidates(questions: List[Dict[str, str]], out_path: Path, dry_run: bool = False) -> None:
    """Run questions through execute_rag_pipeline offline and write review JSON."""
    from src.rag_service import execute_rag_pipeline

    os.environ["CACHE_V2_ENABLED"] = "true"
    out_items: List[Dict[str, Any]] = []
    for idx, item in enumerate(questions, start=1):
        q = item["question"]
        lane = item["lane"]
        print(f"[{idx}/{len(questions)}] ({lane}) {q}")
        if dry_run:
            out_items.append({"question": q, "lane": lane, "answer": "", "sources": [], "reviewed": False})
            continue
        res = execute_rag_pipeline(query=q, user_id="prewarm_bot", mode=lane)
        out_items.append(
            {
                "question": q,
                "lane": lane,
                "answer": res.get("answer", ""),
                "sources": res.get("sources", []),
                "reviewed": False,
            }
        )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out_items, indent=2), encoding="utf-8")
    print(f"Wrote {len(out_items)} pre-warm candidates to {out_path} (set reviewed=true before seeding).")


def seed_reviewed(input_path: Path, force_all: bool = False) -> int:
    """Seed reviewed FAQ entries into SemanticCacheV2."""
    entries = json.loads(input_path.read_text(encoding="utf-8"))
    cache: SemanticCacheV2 = get_semantic_cache_v2()
    embedder = get_embedding_service()
    seeded = 0
    for item in entries:
        if not force_all and not item.get("reviewed", False):
            continue
        q = (item.get("question") or "").strip()
        ans = (item.get("answer") or "").strip()
        if not q or not ans:
            continue
        lane = item.get("lane", "generic")
        vec = embedder.embed_query(q)
        ok, info = cache.store(
            query_text=q,
            query_vector=vec,
            user_id="prewarm_bot",
            response={"answer": ans, "sources": item.get("sources", [])},
            lane=lane,
            lang=item.get("lang", "en"),
            tier=item.get("tier", "standard"),
        )
        if ok:
            seeded += 1
        print(f"seed ({lane}) '{q[:50]}' -> ok={ok} ({info})")
    print(f"Seeded {seeded} entries into SemanticCacheV2.")
    return seeded


def main() -> None:
    parser = argparse.ArgumentParser(description="Pre-warm Semantic Cache V2 from frequent questions.")
    parser.add_argument("--mode", choices=["generate", "seed"], default="generate")
    parser.add_argument("--input", help="Input JSON path")
    parser.add_argument("--out", default="rag_audit/prewarm_candidates.json", help="Output review JSON path")
    parser.add_argument("--limit", type=int, default=20, help="Max questions to process")
    parser.add_argument("--dry-run", action="store_true", help="Do not invoke RAG/LLM during generate")
    parser.add_argument("--force-all", action="store_true", help="Seed even if reviewed=false (testing only)")
    args = parser.parse_args()

    if args.mode == "generate":
        questions = load_candidate_questions(args.input, args.limit)
        generate_candidates(questions, Path(args.out), dry_run=args.dry_run)
    else:
        if not args.input:
            raise SystemExit("--input is required for --mode seed")
        seed_reviewed(Path(args.input), force_all=args.force_all)


if __name__ == "__main__":
    main()
