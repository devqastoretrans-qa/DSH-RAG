import os
import re
import time
import threading
from typing import Dict, Any, List, Optional
import numpy as np

_NEGATION_RE = re.compile(
    r"\b(not|no|never|none|nothing|neither|nowhere|hardly|scarcely|barely|without|avoid|stop|"
    r"don't|doesn't|didn't|won't|wouldn't|shouldn't|couldn't|can't|cannot|isn't|aren't|wasn't|weren't)\b",
    re.I,
)


def _negation_parity(text: Optional[str]) -> Optional[int]:
    if not text:
        return None
    return len(_NEGATION_RE.findall(text)) % 2


class SemanticQueryCache:
    """
    High-Performance In-Memory Semantic Query Cache.
    
    Caches query embeddings, user context, and generated answers.
    When a semantically equivalent question is asked (cosine similarity >= threshold),
    returns the cached RAG response in <15ms with 0 token/vector search costs.
    """

    def __init__(self, max_size: int = 500, similarity_threshold: Optional[float] = None, ttl_seconds: Optional[int] = None):
        self.max_size = max_size
        env_threshold = float(os.getenv("SEMANTIC_CACHE_THRESHOLD", "0.95"))
        self.similarity_threshold = similarity_threshold if similarity_threshold is not None else env_threshold
        env_ttl = int(os.getenv("SEMANTIC_CACHE_TTL_SECONDS", "86400"))
        self.ttl_seconds = ttl_seconds if ttl_seconds is not None else env_ttl
        self._lock = threading.RLock()
        # Storage: list of dicts { user_id, vector, response, timestamp }
        self._cache: List[Dict[str, Any]] = []

    def _cosine_similarity(self, v1: List[float], v2: List[float]) -> float:
        a = np.array(v1, dtype=np.float32)
        b = np.array(v2, dtype=np.float32)
        norm_a = np.linalg.norm(a)
        norm_b = np.linalg.norm(b)
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return float(np.dot(a, b) / (norm_a * norm_b))

    def lookup(
        self,
        query_vector: List[float],
        user_id: str,
        threshold: Optional[float] = None,
        mode: str = "generic",
        query_text: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Looks up cached answers for the user_id and mode with cosine similarity >= threshold
        and matching negation polarity.
        Falls back to global non-personalized cache (__global__) if user-specific match is not found.
        """
        thresh = threshold or self.similarity_threshold
        q_parity = _negation_parity(query_text)
        now = time.time()
        with self._lock:
            if self.ttl_seconds and self.ttl_seconds > 0:
                self._cache = [e for e in self._cache if (now - float(e.get("timestamp", 0))) <= self.ttl_seconds]

            best_match = None
            best_score = -1.0
            global_match = None
            global_score = -1.0

            for entry in self._cache:
                entry_mode = entry.get("mode", "generic")
                if entry_mode != mode:
                    continue

                entry_parity = entry.get("negation_parity")
                if q_parity is not None and entry_parity is not None and entry_parity != q_parity:
                    continue

                entry_uid = entry.get("user_id", "")
                sim = self._cosine_similarity(query_vector, entry["vector"])
                if sim < thresh:
                    continue

                # 1. User-specific match priority
                if entry_uid == user_id:
                    if sim > best_score:
                        best_score = sim
                        best_match = entry
                # 2. Global fallback match
                elif entry_uid == "__global__":
                    if sim > global_score:
                        global_score = sim
                        global_match = entry

            match_to_use = best_match or global_match
            score_to_use = best_score if best_match else global_score

            if match_to_use:
                cached_data = dict(match_to_use["response"])
                cached_ans = cached_data.get("answer", "")
                # Security/Privacy Guard: Never serve a global entry containing personal greetings or names across users
                if not best_match and match_to_use.get("user_id") == "__global__":
                    if any(cached_ans.startswith(p) for p in ["Hi ", "Hello ", "Hey ", "Good morning", "Good afternoon", "Good evening"]):
                        return None
                    if any(w in cached_ans.lower() for w in ["enrolled in", "your enrolled", "your coaching cohorts"]):
                        return None

                cached_data["cached"] = True
                cached_data["cache_similarity"] = round(score_to_use, 4)
                cached_data["cache_tier"] = "user" if best_match else "global"
                return cached_data

        return None

    def store(
        self,
        query_vector: List[float],
        user_id: str,
        response: Dict[str, Any],
        mode: str = "generic",
        query_text: Optional[str] = None
    ) -> None:
        """
        Stores an answer in the semantic cache partitioned by user_id and mode.
        If the response is non-personalized (pure psychoeducation), also stores in the __global__ tier.
        """
        ans_text = response.get("answer", "") or ""
        # Never cache chit-chat, greetings, or error states
        if any(ans_text.startswith(p) for p in ["Hi ", "Hello ", "Hey ", "Good morning", "Good afternoon", "Good evening"]):
            return

        with self._lock:
            # Evict oldest if limit reached
            if len(self._cache) >= self.max_size:
                self._cache.pop(0)

            now = time.time()
            q_parity = _negation_parity(query_text)
            self._cache.append({
                "user_id": user_id,
                "mode": mode,
                "vector": query_vector,
                "negation_parity": q_parity,
                "response": response,
                "timestamp": now
            })

            # Two-Tier Promotion: Store in __global__ tier ONLY if truly unpersonalized generic clinical psychoeducation
            is_personalized = bool(response.get("personalized", False))
            cust_name = response.get("customer_name")
            has_personal_mentions = any(w in ans_text.lower() for w in [
                "enrolled in", "your enrolled", "your coaching", "you've already secured", 
                "your active dedication", "cohort starting"
            ])
            
            # Check that answer is completely impersonal
            if not is_personalized and not has_personal_mentions and mode == "generic" and user_id != "__global__":
                if not cust_name and not any(ans_text.startswith(p) for p in ["Hi ", "Hello ", "Hey "]):
                    if len(self._cache) >= self.max_size:
                        self._cache.pop(0)
                    self._cache.append({
                        "user_id": "__global__",
                        "mode": mode,
                        "vector": query_vector,
                        "negation_parity": q_parity,
                        "response": response,
                        "timestamp": now
                    })

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()

    def size(self) -> int:
        with self._lock:
            return len(self._cache)


# Singleton
_cache_instance: Optional[SemanticQueryCache] = None


def get_semantic_cache() -> SemanticQueryCache:
    global _cache_instance
    if _cache_instance is None:
        _cache_instance = SemanticQueryCache()
    return _cache_instance
