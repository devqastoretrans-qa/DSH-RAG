"""
Semantic Cache V2 (CACHE_V2_ENABLED):
- Shared persistent SQLite WAL storage + lightweight in-RAM float32 vector index.
- Tier 1 normalized exact hash match (0 embedding cost) + Tier 2 cosine >= threshold.
- Non-LLM guard: numbers, prices, negations, and proper-noun entity consistency.
- Greeting stripping ({FirstName} placeholder) + dynamic per-user reconstruction.
- Strict personalization detector, LFU+recency eviction, TTL+jitter, Single-Flight,
  event-driven Drive/doc invalidation, and full observability stats.
"""
import hashlib
import json
import os
import random
import re
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

CACHE_V2_VERSION = "v2.1"

_GREETING_PREFIX_RE = re.compile(
    r"^\s*(?:Hi|Hello|Hey|Good\s+(?:morning|afternoon|evening))\s+[^,\n!:]{1,40}[,!:]\s*",
    re.I,
)
_NEGATION_RE = re.compile(
    r"\b(not|no|never|none|nothing|neither|nowhere|hardly|scarcely|barely|without|avoid|stop|"
    r"don't|doesn't|didn't|won't|wouldn't|shouldn't|couldn't|can't|cannot|isn't|aren't|wasn't|weren't)\b",
    re.I,
)
_NUM_PRICE_RE = re.compile(r"\$?\d+(?:[.,]\d+)?%?")
_PROPER_WORD_RE = re.compile(r"\b[A-Z][a-z]{2,}\b")

_COMMON_STARTERS = {
    "Who", "What", "Where", "When", "Why", "How", "Tell", "Explain", "Can", "Could",
    "Should", "Would", "Does", "Did", "Which", "Give", "Write", "Ignore", "Forget",
    "Print", "Help", "Module", "The", "This", "That", "Please",
}

DEFAULT_LANE_TTLS = {
    "sales": 86400,         # 24h for pricing / offer / checkout content
    "platform": 259200,     # 3 days for portal UI / URLs
    "generic": 604800,      # 7 days for stable psychoeducation
    "owner": 604800,
    "learning": 604800,
    "coaching": 604800,
}


def is_cache_v2_enabled() -> bool:
    return os.getenv("CACHE_V2_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")


def normalize_query(text: str) -> str:
    s = (text or "").strip().lower()
    s = re.sub(r"[^\w\s$%]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def query_hash(norm_text: str) -> str:
    return hashlib.sha256(norm_text.encode("utf-8")).hexdigest()


def _extract_guard_features(text: str) -> Dict[str, Any]:
    raw = text or ""
    nums = sorted(_NUM_PRICE_RE.findall(raw.lower()))
    negs = sorted(w.lower() for w in _NEGATION_RE.findall(raw))
    # Proper nouns excluding sentence-starter question words
    entities = sorted({w.lower() for w in _PROPER_WORD_RE.findall(raw) if w not in _COMMON_STARTERS})
    return {"nums": nums, "negs": negs, "entities": entities}


def guard_consistent(q_new: str, q_cached: str) -> Tuple[bool, str]:
    f_new = _extract_guard_features(q_new)
    f_old = _extract_guard_features(q_cached)
    if f_new["nums"] != f_old["nums"]:
        return False, "number_price_mismatch"
    if f_new["negs"] != f_old["negs"]:
        return False, "negation_mismatch"
    if f_new["entities"] != f_old["entities"]:
        return False, "entity_mismatch"
    return True, "ok"


def strip_greeting_to_placeholder(answer_text: str) -> Tuple[str, bool]:
    """Replaces leading 'Hi <Name>, ' with '{FirstName} ' if present."""
    if not answer_text:
        return answer_text, False
    m = _GREETING_PREFIX_RE.match(answer_text)
    if not m:
        return answer_text, False
    rest = answer_text[m.end():].lstrip()
    return f"{{FirstName}}\n\n{rest}", True


def render_greeting(answer_body: str, first_name: Optional[str]) -> str:
    if "{FirstName}" not in answer_body:
        return answer_body
    clean_name = (first_name or "").strip()
    greeting = f"Hi {clean_name}," if clean_name and clean_name.lower() not in ("guest", "unknown") else "Hi there,"
    return answer_body.replace("{FirstName}", greeting, 1)


def detect_personalization(answer_body: str, user_profile: Optional[Dict[str, Any]], response_meta: Dict[str, Any]) -> Tuple[bool, str]:
    """
    Returns (is_personalized, reason).
    Checks if the answer depends on individual user data beyond a replaceable first-name greeting.
    """
    if response_meta.get("personalized"):
        return True, "personalized_flag"
    low = (answer_body or "").lower()
    sensitive_phrases = [
        "enrolled in", "your enrolled", "your coaching", "you've already secured",
        "your active dedication", "cohort starting", "your purchase", "you already own",
        "your order", "your streak",
    ]
    for ph in sensitive_phrases:
        if ph in low:
            return True, f"phrase:{ph}"

    if isinstance(user_profile, dict):
        for key in ("email", "membership_level", "territory", "tier_name", "plan"):
            val = str(user_profile.get(key) or "").strip().lower()
            if len(val) > 3 and val in low:
                return True, f"profile_{key}_leaked"
        for list_key in ("courses_purchased", "books_purchased", "owned_products", "all_purchases"):
            items = user_profile.get(list_key) or []
            for item in items:
                title = item.get("name") or item.get("title") if isinstance(item, dict) else str(item)
                title = (title or "").strip().lower()
                if len(title) > 6 and title in low:
                    return True, f"owned_item:{title[:24]}"
    return False, "shareable"


class SingleFlight:
    """Coalesces identical concurrent misses so only 1 caller executes the LLM."""

    def __init__(self):
        self._lock = threading.Lock()
        self._inflight: Dict[str, Dict[str, Any]] = {}

    def acquire(self, key: str) -> Tuple[bool, Optional[threading.Event]]:
        with self._lock:
            if key in self._inflight:
                return False, self._inflight[key]["event"]
            ev = threading.Event()
            self._inflight[key] = {"event": ev, "result": None, "error": None}
            return True, ev

    def complete(self, key: str, result: Any = None, error: Optional[Exception] = None) -> None:
        with self._lock:
            entry = self._inflight.pop(key, None)
            if entry:
                ev = entry["event"]
                ev._sf_result = result
                ev._sf_error = error
                ev.set()

    def wait_result(self, key: str, ev: threading.Event, timeout: float = 45.0) -> Tuple[Any, Optional[Exception]]:
        ev.wait(timeout=timeout)
        with self._lock:
            entry = self._inflight.get(key)
        # Note: after complete(), result is stored on the event object itself if we attach it
        return getattr(ev, "_sf_result", None), getattr(ev, "_sf_error", None)


class SemanticCacheV2:
    """Persistent, multi-worker-safe, LFU+recency Semantic Cache V2."""

    def __init__(
        self,
        db_path: Optional[str] = None,
        max_entries: Optional[int] = None,
        similarity_threshold: Optional[float] = None,
    ):
        self.db_path = db_path or os.getenv("CACHE_V2_DB_PATH", os.path.join(os.getcwd(), "cache_v2.db"))
        self.max_entries = max_entries or int(os.getenv("CACHE_V2_MAX_ENTRIES", "2000"))
        self.similarity_threshold = (
            similarity_threshold
            if similarity_threshold is not None
            else float(os.getenv("CACHE_V2_THRESHOLD", os.getenv("SEMANTIC_CACHE_THRESHOLD", "0.92")))
        )
        self._lock = threading.RLock()
        self._singleflight = SingleFlight()
        self._sf_results: Dict[str, Tuple[Any, Optional[Exception]]] = {}
        self._local_version = -1
        self._hot_rows: List[Dict[str, Any]] = []
        self._stats = {
            "exact_hits": 0,
            "semantic_hits": 0,
            "misses": 0,
            "bypasses": {},
            "evictions": 0,
            "expirations": 0,
            "invalidations": 0,
            "tokens_saved": 0,
            "cost_saved_usd": 0.0,
        }
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS cache_entries (
                        entry_id TEXT PRIMARY KEY,
                        namespace TEXT NOT NULL,
                        lane TEXT NOT NULL,
                        lang TEXT NOT NULL,
                        tier TEXT NOT NULL,
                        shareable INTEGER NOT NULL,
                        owner_uid TEXT,
                        query_hash TEXT NOT NULL,
                        query_text TEXT NOT NULL,
                        vector_blob BLOB NOT NULL,
                        answer_body TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        doc_ids_json TEXT NOT NULL,
                        drive_ids_json TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        expires_at REAL NOT NULL,
                        last_hit_at REAL NOT NULL,
                        hit_count INTEGER NOT NULL DEFAULT 1,
                        tokens_est INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE INDEX IF NOT EXISTS idx_cache_exact ON cache_entries(namespace, lane, lang, tier, query_hash);
                    CREATE TABLE IF NOT EXISTS cache_meta (
                        k TEXT PRIMARY KEY,
                        v TEXT NOT NULL
                    );
                    INSERT OR IGNORE INTO cache_meta(k, v) VALUES ('version', '1');
                    """
                )
                conn.commit()
            finally:
                conn.close()
            self._sync_hot_index()

    def _get_db_version(self, conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT v FROM cache_meta WHERE k='version'").fetchone()
        return int(row[0]) if row else 1

    def _bump_db_version(self, conn: sqlite3.Connection) -> None:
        conn.execute("UPDATE cache_meta SET v = CAST(CAST(v AS INTEGER) + 1 AS TEXT) WHERE k='version'")

    def _sync_hot_index(self) -> None:
        conn = self._connect()
        try:
            ver = self._get_db_version(conn)
            if ver == self._local_version:
                return
            now = time.time()
            # Purge expired entries on sync
            cur = conn.execute("DELETE FROM cache_entries WHERE expires_at <= ?", (now,))
            if cur.rowcount and cur.rowcount > 0:
                self._stats["expirations"] += cur.rowcount
                conn.commit()
            rows = conn.execute(
                "SELECT entry_id, namespace, lane, lang, tier, shareable, owner_uid, query_hash, query_text, "
                "vector_blob, answer_body, payload_json, doc_ids_json, drive_ids_json, created_at, expires_at, "
                "last_hit_at, hit_count, tokens_est FROM cache_entries"
            ).fetchall()
            hot = []
            for r in rows:
                hot.append({
                    "entry_id": r[0],
                    "namespace": r[1],
                    "lane": r[2],
                    "lang": r[3],
                    "tier": r[4],
                    "shareable": bool(r[5]),
                    "owner_uid": r[6],
                    "query_hash": r[7],
                    "query_text": r[8],
                    "vector": np.frombuffer(r[9], dtype=np.float32),
                    "answer_body": r[10],
                    "payload": json.loads(r[11]),
                    "doc_ids": json.loads(r[12]),
                    "drive_ids": json.loads(r[13]),
                    "created_at": r[14],
                    "expires_at": r[15],
                    "last_hit_at": r[16],
                    "hit_count": r[17],
                    "tokens_est": r[18],
                })
            self._hot_rows = hot
            self._local_version = ver
        finally:
            conn.close()

    def record_bypass(self, reason: str) -> None:
        with self._lock:
            self._stats["bypasses"][reason] = self._stats["bypasses"].get(reason, 0) + 1

    def lookup(
        self,
        query_text: str,
        user_id: str,
        lane: str = "generic",
        first_name: Optional[str] = None,
        lang: str = "en",
        tier: str = "standard",
        embed_fn=None,
        threshold: Optional[float] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[List[float]], Dict[str, Any]]:
        """
        Returns (cached_response_or_None, computed_query_vector_or_None, meta).
        Tier 1 exact hash needs 0 embedding calls. On Tier 1 miss, embeds once and reuses vector on RAG miss!
        """
        t0 = time.time()
        norm_q = normalize_query(query_text)
        qhash = query_hash(norm_q)
        thresh = threshold if threshold is not None else self.similarity_threshold
        now = time.time()

        with self._lock:
            self._sync_hot_index()
            matched_row = None
            match_type = None
            best_sim = 0.0

            # Tier 1: Exact normalized hash (0 embedding cost)
            for row in self._hot_rows:
                if row["expires_at"] <= now or row["lane"] != lane or row["lang"] != lang or row["tier"] != tier:
                    continue
                if not row["shareable"] and row["owner_uid"] != user_id:
                    continue
                if row["query_hash"] == qhash and row["namespace"] == CACHE_V2_VERSION:
                    matched_row = row
                    match_type = "exact_hit"
                    best_sim = 1.0
                    break

            q_vec_list: Optional[List[float]] = None
            if matched_row is None and embed_fn is not None:
                q_vec_list = embed_fn(query_text)
                q_np = np.array(q_vec_list, dtype=np.float32)
                q_norm = float(np.linalg.norm(q_np))
                if q_norm > 0:
                    for row in self._hot_rows:
                        if row["expires_at"] <= now or row["lane"] != lane or row["lang"] != lang or row["tier"] != tier:
                            continue
                        if not row["shareable"] and row["owner_uid"] != user_id:
                            continue
                        if row["namespace"] != CACHE_V2_VERSION:
                            continue
                        v_np = row["vector"]
                        v_norm = float(np.linalg.norm(v_np))
                        if v_norm == 0:
                            continue
                        sim = float(np.dot(q_np, v_np) / (q_norm * v_norm))
                        if sim >= thresh and sim > best_sim:
                            ok_guard, _ = guard_consistent(query_text, row["query_text"])
                            if ok_guard:
                                best_sim = sim
                                matched_row = row
                                match_type = "semantic_hit"

            if matched_row is None:
                self._stats["misses"] += 1
                return None, q_vec_list, {
                    "cache_status": "miss",
                    "lookup_ms": round((time.time() - t0) * 1000, 2),
                }

            # Hit! Update LFU hit_count & last_hit_at
            matched_row["hit_count"] += 1
            matched_row["last_hit_at"] = now
            if match_type == "exact_hit":
                self._stats["exact_hits"] += 1
            else:
                self._stats["semantic_hits"] += 1

            tok_saved = matched_row.get("tokens_est", 0) or 0
            cost_saved = (tok_saved * 0.85 / 1_000_000 * 0.15) + (tok_saved * 0.15 / 1_000_000 * 0.60)
            self._stats["tokens_saved"] += tok_saved
            self._stats["cost_saved_usd"] += cost_saved

            conn = self._connect()
            try:
                conn.execute(
                    "UPDATE cache_entries SET hit_count = hit_count + 1, last_hit_at = ? WHERE entry_id = ?",
                    (now, matched_row["entry_id"]),
                )
                conn.commit()
            finally:
                conn.close()

            resp = dict(matched_row["payload"])
            rendered_ans = render_greeting(matched_row["answer_body"], first_name)
            resp["answer"] = rendered_ans
            resp["question"] = query_text
            resp["cached"] = True
            resp["cache_status"] = match_type
            resp["cache_similarity"] = round(best_sim, 4)
            resp["cache_entry_id"] = matched_row["entry_id"]
            resp["cache_age_sec"] = round(now - matched_row["created_at"], 1)
            resp["tokens_saved"] = tok_saved
            resp["cost_saved_usd"] = round(cost_saved, 6)
            return resp, q_vec_list, {
                "cache_status": match_type,
                "similarity": round(best_sim, 4),
                "entry_id": matched_row["entry_id"],
                "age_sec": round(now - matched_row["created_at"], 1),
                "tokens_saved": tok_saved,
                "cost_saved_usd": round(cost_saved, 6),
                "lookup_ms": round((time.time() - t0) * 1000, 2),
            }

    def store(
        self,
        query_text: str,
        query_vector: List[float],
        user_id: str,
        response: Dict[str, Any],
        lane: str = "generic",
        lang: str = "en",
        tier: str = "standard",
        user_profile: Optional[Dict[str, Any]] = None,
        ttl_seconds: Optional[int] = None,
    ) -> Tuple[bool, str]:
        ans = (response.get("answer") or "").strip()
        if not ans or ans.startswith(("Error", "I’m sorry, but I can't provide", "I'm sorry, but I can't provide")):
            self.record_bypass("error_or_empty")
            return False, "error_or_empty"

        answer_body, _ = strip_greeting_to_placeholder(ans)
        is_pers, pers_reason = detect_personalization(answer_body, user_profile, response)
        if is_pers:
            # Do not share personalized answers across users; bypass for safety
            self.record_bypass(f"personalized:{pers_reason}")
            return False, f"personalized:{pers_reason}"

        norm_q = normalize_query(query_text)
        qhash = query_hash(norm_q)
        base_ttl = ttl_seconds if ttl_seconds is not None else DEFAULT_LANE_TTLS.get(lane, 604800)
        # +/-10% random jitter to prevent mass expiry
        jitter = random.uniform(0.9, 1.1) if base_ttl > 10 else 1.0
        now = time.time()
        expires_at = now + (base_ttl * jitter)

        sources = response.get("sources") or []
        doc_ids = sorted({str(s.get("document_id") or s.get("doc_id")) for s in sources if (s.get("document_id") or s.get("doc_id"))})
        raw_chunks = response.get("raw_chunks") or []
        drive_ids = sorted(
            {
                str(c.get("drive_file_id"))
                for c in (list(raw_chunks) + list(sources))
                if c.get("drive_file_id") and c.get("drive_file_id") != "local"
            }
        )
        usage = response.get("usage") or {}
        tokens_est = int(usage.get("total_tokens", 0) or 0)

        payload_copy = dict(response)
        payload_copy.pop("raw_chunks", None)  # keep entry compact (~3 KB)
        payload_copy.pop("user_profile", None)

        entry_id = f"scv2_{qhash[:16]}_{lane}_{lang}_{tier}"
        vec_blob = np.array(query_vector, dtype=np.float32).tobytes()

        with self._lock:
            conn = self._connect()
            try:
                # LFU + recency eviction when full
                cnt = conn.execute("SELECT COUNT(*) FROM cache_entries").fetchone()[0]
                if cnt >= self.max_entries:
                    # Evict expired first, otherwise lowest LFU/recency score
                    conn.execute("DELETE FROM cache_entries WHERE expires_at <= ?", (now,))
                    cnt2 = conn.execute("SELECT COUNT(*) FROM cache_entries").fetchone()[0]
                    if cnt2 >= self.max_entries:
                        victim = conn.execute(
                            "SELECT entry_id FROM cache_entries "
                            "ORDER BY (CAST(hit_count AS REAL) / MAX(1.0, (? - created_at) / 3600.0)) ASC, last_hit_at ASC LIMIT 1",
                            (now,),
                        ).fetchone()
                        if victim:
                            conn.execute("DELETE FROM cache_entries WHERE entry_id = ?", (victim[0],))
                            self._stats["evictions"] += 1

                conn.execute(
                    """
                    INSERT OR REPLACE INTO cache_entries (
                        entry_id, namespace, lane, lang, tier, shareable, owner_uid,
                        query_hash, query_text, vector_blob, answer_body, payload_json,
                        doc_ids_json, drive_ids_json, created_at, expires_at, last_hit_at, hit_count, tokens_est
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        entry_id, CACHE_V2_VERSION, lane, lang, tier, 1, None,
                        qhash, query_text, vec_blob, answer_body, json.dumps(payload_copy),
                        json.dumps(doc_ids), json.dumps(drive_ids), now, expires_at, now, tokens_est,
                    ),
                )
                self._bump_db_version(conn)
                conn.commit()
            finally:
                conn.close()
            self._sync_hot_index()
        return True, entry_id

    def invalidate_by_drive_file_id(self, drive_file_id: str) -> int:
        if not drive_file_id:
            return 0
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute("SELECT entry_id, drive_ids_json FROM cache_entries").fetchall()
                to_del = [r[0] for r in rows if drive_file_id in json.loads(r[1])]
                if to_del:
                    conn.executemany("DELETE FROM cache_entries WHERE entry_id = ?", [(x,) for x in to_del])
                    self._bump_db_version(conn)
                    conn.commit()
                    self._stats["invalidations"] += len(to_del)
            finally:
                conn.close()
            self._sync_hot_index()
            return len(to_del)

    def invalidate_by_doc_id(self, doc_id: str) -> int:
        if not doc_id:
            return 0
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute("SELECT entry_id, doc_ids_json FROM cache_entries").fetchall()
                to_del = [r[0] for r in rows if doc_id in json.loads(r[1])]
                if to_del:
                    conn.executemany("DELETE FROM cache_entries WHERE entry_id = ?", [(x,) for x in to_del])
                    self._bump_db_version(conn)
                    conn.commit()
                    self._stats["invalidations"] += len(to_del)
            finally:
                conn.close()
            self._sync_hot_index()
            return len(to_del)

    def invalidate_lane(self, lane: str) -> int:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM cache_entries WHERE lane = ?", (lane,))
                self._bump_db_version(conn)
                conn.commit()
                self._stats["invalidations"] += cur.rowcount or 0
                deleted = cur.rowcount or 0
            finally:
                conn.close()
            self._sync_hot_index()
            return deleted

    def clear(self) -> int:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM cache_entries")
                self._bump_db_version(conn)
                conn.commit()
                self._stats["invalidations"] += cur.rowcount or 0
                deleted = cur.rowcount or 0
            finally:
                conn.close()
            self._sync_hot_index()
            return deleted

    def get_stats(self) -> Dict[str, Any]:
        with self._lock:
            self._sync_hot_index()
            total_hits = self._stats["exact_hits"] + self._stats["semantic_hits"]
            total_reqs = total_hits + self._stats["misses"]
            hit_rate = round((total_hits / total_reqs) * 100, 2) if total_reqs > 0 else 0.0
            mem_bytes = sum(len(r["vector"].tobytes()) + len(r["answer_body"].encode("utf-8")) for r in self._hot_rows)
            alert = "LOW_HIT_RATE_ALERT" if (total_reqs >= 20 and hit_rate < 10.0) else "OK"
            return {
                "enabled": is_cache_v2_enabled(),
                "entries": len(self._hot_rows),
                "max_entries": self.max_entries,
                "threshold": self.similarity_threshold,
                "exact_hits": self._stats["exact_hits"],
                "semantic_hits": self._stats["semantic_hits"],
                "misses": self._stats["misses"],
                "hit_rate_pct": hit_rate,
                "bypasses": dict(self._stats["bypasses"]),
                "evictions": self._stats["evictions"],
                "expirations": self._stats["expirations"],
                "invalidations": self._stats["invalidations"],
                "tokens_saved": self._stats["tokens_saved"],
                "cost_saved_usd": round(self._stats["cost_saved_usd"], 6),
                "memory_kb": round(mem_bytes / 1024, 2),
                "alert": alert,
            }

    def sample_entries(self, limit: int = 10) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT entry_id, lane, query_text, answer_body, hit_count, created_at "
                    "FROM cache_entries ORDER BY RANDOM() LIMIT ?",
                    (limit,),
                ).fetchall()
            finally:
                conn.close()
        return [
            {
                "entry_id": r[0], "lane": r[1], "query": r[2],
                "answer_preview": r[3][:200], "hit_count": r[4], "created_at": r[5],
            }
            for r in rows
        ]


_cache_v2_instance: Optional[SemanticCacheV2] = None
_cache_v2_lock = threading.Lock()


def get_semantic_cache_v2() -> SemanticCacheV2:
    global _cache_v2_instance
    if _cache_v2_instance is None:
        with _cache_v2_lock:
            if _cache_v2_instance is None:
                _cache_v2_instance = SemanticCacheV2()
    return _cache_v2_instance
