import os
import sys
import re
import time
import json
import argparse
from collections import deque

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from dotenv import load_dotenv
load_dotenv(os.path.join(PROJECT_ROOT, ".env"))

# Use local embedded Qdrant (./qdrant_db) if no Qdrant server is running
os.environ["QDRANT_URL"] = ""

from src.rag_service import execute_rag_pipeline
from src.semantic_cache import get_semantic_cache

DATASET_PATH = os.path.join(os.path.dirname(__file__), "dataset.json")
RESULTS_PATH = os.path.join(os.path.dirname(__file__), "results.json")

MAX_TPM = 7000
MAX_DAILY_TOKENS = 160000


def normalize_words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def compute_word_match_pct(expected: str, actual: str) -> float:
    exp_words = normalize_words(expected)
    if not exp_words:
        return 0.0
    act_set = set(normalize_words(actual))
    matched = sum(1 for w in exp_words if w in act_set)
    return round((matched / len(exp_words)) * 100.0, 2)


def load_results() -> dict:
    if os.path.exists(RESULTS_PATH):
        with open(RESULTS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"total_tokens": 0, "results": {}}


def save_results(data: dict):
    with open(RESULTS_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pilot", action="store_true", help="Run only 2 pilot questions")
    args = parser.parse_args()

    with open(DATASET_PATH, "r", encoding="utf-8") as f:
        dataset = json.load(f)

    state = load_results()
    total_tokens = state.get("total_tokens", 0)
    results_map = state.get("results", {})

    cache = get_semantic_cache()

    # Clear and disable semantic cache during the run
    prev_cache_enabled = getattr(cache, "enabled", True)
    try:
        if hasattr(cache, "clear"):
            cache.clear()
        cache.enabled = False
        print("[Cache] Cleared and disabled semantic cache for evaluation.")

        # Sliding 60s window of (timestamp, tokens)
        tpm_window = deque()

        items_to_run = dataset[:2] if args.pilot else dataset
        for item in items_to_run:
            qid = str(item["id"])
            if qid in results_map:
                print(f"[Skip] Q{qid} already in results.json")
                continue

            if total_tokens >= MAX_DAILY_TOKENS:
                print(f"[Stop] Reached daily token cap ({total_tokens} >= {MAX_DAILY_TOKENS}).")
                break

            # Enforce < 7,000 tokens/minute
            now = time.time()
            while tpm_window and now - tpm_window[0][0] >= 60.0:
                tpm_window.popleft()
            recent_tokens = sum(t for _, t in tpm_window)
            if recent_tokens >= MAX_TPM:
                wait_s = 60.0 - (now - tpm_window[0][0]) + 1.0
                if wait_s > 0:
                    print(f"[RateLimit] {recent_tokens} tokens in last 60s; sleeping {wait_s:.1f}s...")
                    time.sleep(wait_s)

            # Query RAG with 429 retry-after handling (excluding rate-limit waits from latency)
            answer = ""
            usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            latency_ms = 0.0
            error_msg = None

            for attempt in range(3):
                t0 = time.perf_counter()
                try:
                    resp = execute_rag_pipeline(
                        query=item["question"],
                        mode=item["mode"],
                        user_id=f"eval_35_q{qid}",
                    )
                    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                    answer = resp.get("answer", "")
                    u = resp.get("usage") or {}
                    usage = {
                        "prompt_tokens": int(u.get("prompt_tokens", 0)),
                        "completion_tokens": int(u.get("completion_tokens", 0)),
                        "total_tokens": int(u.get("total_tokens", 0)),
                    }
                    break
                except Exception as e:
                    err_str = str(e)
                    if "429" in err_str or "rate_limit" in err_str.lower():
                        m = re.search(r"retry[- ]after[:\s]+([0-9.]+)", err_str, re.I)
                        wait_s = float(m.group(1)) + 1.0 if m else 30.0
                        print(f"[429] Q{qid} hit rate limit; waiting {wait_s:.1f}s before retry...")
                        time.sleep(wait_s)
                        continue
                    error_msg = err_str
                    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                    break

            q_tokens = usage["total_tokens"]
            total_tokens += q_tokens
            tpm_window.append((time.time(), q_tokens))

            word_match = compute_word_match_pct(item["expected_answer"], answer)

            results_map[qid] = {
                **item,
                "rag_answer": answer,
                "latency_ms": latency_ms,
                "tokens": usage,
                "word_match_pct": word_match,
                "error": error_msg,
            }
            state["total_tokens"] = total_tokens
            state["results"] = results_map
            save_results(state)

            print(
                f"[Q{qid} | {item['bot']}] {latency_ms:.0f}ms | "
                f"tokens={q_tokens} (total={total_tokens}) | word_match={word_match}%"
            )
    finally:
        cache.enabled = prev_cache_enabled
        print(f"[Cache] Restored semantic cache enabled={prev_cache_enabled}.")


if __name__ == "__main__":
    main()
