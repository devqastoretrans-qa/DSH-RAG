import os
import re
import math
from typing import List, Dict, Any, Optional
from collections import Counter
from src.embeddings import get_embedding_service
from src.qdrant_service import get_qdrant_service
from src.reranker import get_reranker_service


# Comprehensive Mapping: Colloquial Dating, Relationship Slang & Pop-Psychology -> Dr. Sarah Hensley's Clinical Attachment Framework
SLANG_EXPANSIONS = {
    # 1. Sudden Disconnection, Fade & Withdrawal
    r"\bghost(ing|ed|s)?\b": "avoidant deactivation emotional withdrawal sudden silent cutoff detachment",
    r"\b(slow[-_\s]?fad(e|ing|ed|es)|dry[-_\s]?text(ing|ed|s)?)\b": "passive avoidant emotional withdrawal gradual deactivation conflict avoidance decrease intimacy",
    r"\b(zombie(ing|ed|s)?|submarin(e|ing|ed|es)?)\b": "avoidant post-deactivation reconnection intermittent reinforcement sudden re-engagement hoovering",
    r"\borbit(ing|ed|s)?\b": "avoidant low-investment surveillance boundary ambiguity non-committal engagement",
    r"\bstonewall(ing|ed|s)?\b": "emotional shutdown avoidant overwhelm defensiveness silent treatment flooded nervous system",
    r"\bshutting[-_\s]?down\b": "avoidant deactivation nervous system flooding overwhelm withdrawal",
    
    # 2. Cycle of Inconsistency & Mixed Messages
    r"\bhot[-_\s]+and[-_\s]+cold\b": "intermittent reinforcement anxious avoidant dance ambivalent cycle inconsistent connection",
    r"\bbread[-_\s]?crumb(ing|ed|s)?\b": "intermittent reinforcement minimal effort anxious attachment trap false hope",
    r"\bmixed[-_\s]?signals\b": "inconsistent communication ambivalent attachment intermittent reinforcement boundary confusion",
    r"\bpush[-_\s]?pull\b": "anxious avoidant trap pursue withdraw dynamic polarity intermittent intimacy",
    
    # 3. Flaw Finding, Situationships & Commitment Avoidance
    r"\b(the\s+ick|getting\s+the\s+ick|got\s+the\s+ick)\b": "dismissive avoidant hypercritical flaw magnification deactivation strategy subconscious intimacy avoidance",
    r"\bsituationship(s)?\b": "ambivalent non-committal avoidance relational accountability fear of vulnerability commitment resistance",
    r"\bemotionally[-_\s]?unavailable\b": "dismissive avoidant attachment deactivating strategies emotional suppression intimacy defense",
    r"\b(pocket(ing|ed|s)?)\b": "compartmentalization dismissive avoidant relationship partitioning reluctance integrate partner",
    r"\b(bench(ing|ed|s)?|cushion(ing|ed|s)?)\b": "counter-dependency intimacy hedging backup options attachment insecurity emotional safety net",
    r"\bfuture[-_\s]?fak(e|ing|ed|es)\b": "courtship idealization false relational promises manipulatory pacing over-promising",
    
    # 4. Intensity, Control & Manipulation
    r"\blove[-_\s]?bomb(ing|ed|s)?\b": "narcissistic idealization hyper-attentive courtship fast pacing overwhelming affection",
    r"\bgas[-_\s]?light(ing|ed|s)?\b": "reality distortion psychological manipulation invalidation questioning sanity",
    r"\btrauma[-_\s]?bond(ing|ed|s)?\b": "intermittent reinforcement addictive attachment cycle dysregulation biochemical bond",
    r"\btoxic[-_\s]?(ex|relationship|partner)?\b": "unhealed attachment wounding repetitive trauma bond dysregulation high conflict dynamic",
    r"\bwalking\s+on\s+egg[-_\s]*shells\b": "hypervigilance anxious appeasement emotional volatility fear of conflict walking on eggshells",
    r"\bnarcissis(t|tic|m)\b": "pathological grandiosity emotional invalidation defensive projection lack of empathy relational entitlement",
    
    # 5. Anxious Attachment & Over-Functioning
    r"\bclingy\b": "anxious attachment hyperactivating strategies protest behavior fear of abandonment excessive texting",
    r"\bobsess(ing|ive|ion)?\b": "hyperactivation anxious preoccupation mental rumination threat sensitivity",
    r"\b(people[-_\s]?pleas(ing|er|e|ed)|fawn(ing)?)\b": "anxious appeasement boundary collapse fear of conflict rejection self-abandonment",
    r"\bchasing\b": "anxious pursue dynamic protest behavior seeking urgent reassurance",
    
    # 6. Core Attachment States & Dynamics
    r"\bphantom[-_\s]?ex\b": "dismissive avoidant idealization of past partner defense mechanism against present intimacy",
    r"\bvulnerability[-_\s]?hangover\b": "post-intimacy anxiety emotional exposure avoidant panic or anxious regret after sharing",
    r"\bprotest[-_\s]?behaviors?\b": "anxious hyperactivation demands for reassurance passive aggression emotional dysregulation",
    r"\bdeactivat(ing|ion|e|es)\b": "avoidant shutdown emotional numbness suppressing feelings hyper-independence escape",
    r"\bhyperactivat(ing|ion|e|es)\b": "anxious attachment threat monitoring overthinking hypervigilance nervous system activation",
    r"\bcore[-_\s]?wound(s)?\b": "fear of abandonment fear of engulfment core shame rejection sensitivity defectiveness",
    r"\b(anxious[-_\s]?avoidant\s+trap|anxious[-_\s]?avoidant\s+dynamic)\b": "pursue withdraw cycle intermittent reinforcement polarity trap attachment dysregulation",
    r"\bsecure[-_\s]?attachment\b": "earned secure emotional regulation effective direct communication healthy boundaries safety",

    # 7. Nervous System Regulation, Somatic Grounding & Abandonment Panic
    r"\b(hyper[-_\s]?arousal|nervous[-_\s]?system|flooded|fight[-_\s]?or[-_\s]?flight|flight[-_\s]?or[-_\s]?fight|activated)\b": "fast down shift calm nervous system grounding emotional regulation 1 1 1 protocol somatic soothing trigger",
    r"\b(abandonment|panic(king)?|spiraling|spiral|calm\s+(down|my)|down[-_\s]?regulat(e|ion)|sooth(e|ing)|somatic)\b": "fast down shift trigger regulation anxious attachment fear abandonment reassurance grounding 1 1 1 protocol",
    r"\b(anxious|avoidant|fearful|disorganized|dismissive)\b": "attachment style personal attachment needs triggers patterns emotional regulation",
}


def expand_query_semantics(query: str) -> str:
    """
    Expands dating slang, pop-psychology expressions, and colloquial terms
    into Dr. Sarah Hensley's clinical attachment terminology for hybrid retrieval.
    Tolerates hyphens, compound words, and plural/tense variations, with deduplication.
    """
    if not query:
        return query

    clean_lower = query.lower()
    matched_clinical_terms = []
    seen_words = set(re.findall(r"\w+", clean_lower))

    for pattern, clinical_terms in SLANG_EXPANSIONS.items():
        if re.search(pattern, clean_lower):
            # Deduplicate keywords to prevent diluting the dense vector embedding
            for term in clinical_terms.split():
                if term not in seen_words:
                    matched_clinical_terms.append(term)
                    seen_words.add(term)

    if matched_clinical_terms:
        # Preserve user's original words and append deduplicated clinical expansions
        return f"{query.strip()} " + " ".join(matched_clinical_terms)
    return query.strip()


STOPWORDS = {
    'a', 'about', 'above', 'after', 'again', 'against', 'all', 'am', 'an', 'and', 'any', 'are', 
    'as', 'at', 'be', 'because', 'been', 'before', 'being', 'below', 'between', 'both', 'but', 
    'by', 'could', 'did', 'do', 'does', 'doing', 'down', 'during', 'each', 'few', 'for', 'from', 
    'further', 'had', 'has', 'have', 'having', 'he', 'her', 'here', 'hers', 'herself', 'him', 
    'himself', 'his', 'how', 'i', 'if', 'in', 'into', 'is', 'it', 'its', 'itself', 'let', 'me', 
    'more', 'most', 'my', 'myself', 'no', 'nor', 'not', 'of', 'off', 'on', 'once', 'only', 'or', 
    'other', 'ought', 'our', 'ours', 'ourselves', 'out', 'over', 'own', 'same', 'she', 'should', 
    'so', 'some', 'such', 'than', 'that', 'the', 'their', 'theirs', 'them', 'themselves', 'then', 
    'there', 'these', 'they', 'this', 'those', 'through', 'to', 'too', 'under', 'until', 'up', 
    'very', 'was', 'we', 'were', 'what', 'when', 'where', 'which', 'while', 'who', 'whom', 'why', 
    'with', 'would', 'you', 'your', 'yours', 'yourself', 'yourselves'
}


def compute_bm25_score(query: str, text: str, k1: float = 1.5, b: float = 0.75, avg_doc_len: float = 120.0) -> float:
    """
    Lightweight, fast BM25 sparse keyword relevance scorer with stopword awareness.
    Filters generic stopwords so informative content words carry the true relevance weight.
    """
    query_tokens = [w.lower() for w in re.findall(r'\b\w+\b', query) if len(w) > 1]
    if not query_tokens:
        return 0.0

    content_tokens = [w for w in query_tokens if w not in STOPWORDS]
    target_tokens = content_tokens if content_tokens else query_tokens

    doc_tokens = [w.lower() for w in re.findall(r'\b\w+\b', text)]
    doc_len = len(doc_tokens)
    if doc_len == 0:
        return 0.0

    tf = Counter(doc_tokens)
    score = 0.0
    for q in target_tokens:
        count = tf.get(q, 0)
        if count > 0:
            numerator = count * (k1 + 1)
            denominator = count + k1 * (1 - b + b * (doc_len / avg_doc_len))
            score += (numerator / denominator)

    # Normalize roughly to 0..1 range
    return min(1.0, score / max(1.0, len(target_tokens) * 2.0))


from src.config import (
    CLINICAL_COLLECTIONS,
    PLATFORM_COLLECTION,
    OWNER_COLLECTION,
    LEARNING_COLLECTION,
    COACHING_COLLECTION,
    get_collection_config,
    get_platform_collection_name,
    get_owner_collection_name,
    get_learning_collection_name,
    get_coaching_collection_name,
)


def route_clinical_intent(query: str) -> Optional[List[str]]:
    """
    Multi-category intent router for clinical queries.
    Collects all matching category intents (e.g. asking about Repair Scripts in Reflections
    searches BOTH 'tools' and 'reflections') rather than prematurely truncating.
    """
    if os.getenv("ENABLE_INTENT_ROUTING", "true").lower() in ("0", "false", "no"):
        return None

    q_low = query.lower()
    matched = set()

    tool_keywords = [
        "tool", "tools", "worksheet", "worksheets", "exercise", "exercises",
        "protocol", "fast down shift", "down-shift", "down shift", "boundary ladder",
        "solace", "dare soft", "repair script", "repair scripts"
    ]
    if any(re.search(rf"\b{re.escape(kw)}\b", q_low) for kw in tool_keywords):
        matched.add("tools")

    journal_keywords = ["journal", "prompts", "prompt", "thought log", "log a trigger"]
    if any(re.search(rf"\b{re.escape(kw)}\b", q_low) for kw in journal_keywords):
        matched.add("journals")

    reflection_keywords = ["reflection", "reflections", "pattern reflection"]
    if any(re.search(rf"\b{re.escape(kw)}\b", q_low) for kw in reflection_keywords):
        matched.add("reflections")

    if matched:
        return list(matched)
    return None


def search_similar_chunks(
    query: str,
    top_k: int = 5,
    use_reranker: bool = True,
    dynamic_threshold: bool = True,
    min_confidence_cutoff: float = 0.02,
    query_vector: Optional[List[float]] = None,
    mode: str = "generic",
    folders: Optional[List[str]] = None
) -> Dict[str, Any]:
    """
    Advanced Multi-Stage Hybrid Search Pipeline:
    1. Query Expansion (dating slang -> clinical attachment theory).
    2. Dense Vector Embeddings (Sentence-Transformers MiniLM).
    3. Multi-Collection Retrieval:
       - Mode 'sales': searches sales catalog collection ('documents').
       - Mode 'generic': searches across clinical subfolder collections
         (journals, other, tools, reflections) with optional folder routing.
    4. Merging Candidates + BM25 Sparse Keyword Scoring.
    5. Lane-Aware Rank Fusion (50% Dense + 50% BM25 for sales/platform; 60% Dense + 40% BM25 for clinical/agents) via RRF.
    6. Cross-Encoder Joint Re-Ranking (ms-marco-MiniLM-L-6-v2) on merged candidates.
    7. Dynamic Top-K Thresholding (prunes weak/noisy outliers).
    """
    if not query or not query.strip():
        return {
            "query": query,
            "results": [],
            "query_vector": []
        }

    clean_query = query.strip()
    expanded_query = clean_query if mode == "platform" else expand_query_semantics(clean_query)
    
    # 1. Generate query embedding if not provided (uses expanded query for clinical matching)
    if query_vector is None:
        embedder = get_embedding_service()
        query_vector = embedder.embed_query(expanded_query)

    # 2. Dense Vector Retrieval from Qdrant
    fetch_k = max(top_k * 3, 12) if use_reranker else top_k
    qdrant = get_qdrant_service()

    candidates = []

    if mode == "sales":
        # Sales mode: searches sales collection ('documents')
        candidates = qdrant.search_similar(query_vector, top_k=fetch_k, collection_name=qdrant.collection_name)
    elif mode == "platform":
        # Platform mode: searches Platform & Portal Guide collection + clinical 'tools' for in-app tool locations
        platform_col = get_platform_collection_name()
        candidates = qdrant.search_similar(query_vector, top_k=fetch_k, collection_name=platform_col)
        for c in candidates:
            if not c.get("folder_display"):
                c["folder_display"] = PLATFORM_COLLECTION["display_name"]
            if not c.get("collection_key"):
                c["collection_key"] = "platform"
        tools_candidates = qdrant.search_similar(query_vector, top_k=max(4, fetch_k // 2), collection_name="tools")
        for c in tools_candidates:
            if not c.get("folder_display"):
                c["folder_display"] = "Tools"
            if not c.get("collection_key"):
                c["collection_key"] = "tools"
        candidates.extend(tools_candidates)
    else:
        # Clinical (Generic) mode: determine target collections
        target_keys = []
        if folders:
            # Explicit folders provided by caller
            for f in folders:
                cfg = get_collection_config(f)
                if cfg:
                    target_keys.append(f.lower())
        else:
            # Soft intent routing: search all clinical collections so sibling tools/FAQs are never hard-excluded,
            # while boosting matched intent collections during RRF fusion.
            routed_intent_keys = set(route_clinical_intent(clean_query) or [])
            target_keys = list(CLINICAL_COLLECTIONS.keys())

        if not target_keys:
            target_keys = list(CLINICAL_COLLECTIONS.keys())

        # Retrieve candidates from each target collection and merge (25 per col for full subfolder coverage)
        fetch_per_col = max(top_k * 5, 25) if use_reranker else top_k

        # Owner Agent (Digital Twin) merges Founder Voice / Podcast docs with Clinical Science
        if mode == "owner":
            owner_col = get_owner_collection_name()
            try:
                owner_candidates = qdrant.search_similar(
                    query_vector,
                    top_k=fetch_per_col,
                    collection_name=owner_col
                )
                for c in owner_candidates:
                    if not c.get("folder_display"):
                        c["folder_display"] = OWNER_COLLECTION["display_name"]
                    if not c.get("collection_key"):
                        c["collection_key"] = "owner"
                    if not c.get("category"):
                        c["category"] = "owner"
                candidates.extend(owner_candidates)
            except Exception as e:
                print(f"[Search] Owner voice collection lookup skipped ({owner_col}): {e}")

        # Learning Agent merges Curriculum & Study Guide docs with Clinical Science
        elif mode == "learning":
            learning_col = get_learning_collection_name()
            try:
                learning_candidates = qdrant.search_similar(
                    query_vector,
                    top_k=fetch_per_col,
                    collection_name=learning_col
                )
                for c in learning_candidates:
                    if not c.get("folder_display"):
                        c["folder_display"] = LEARNING_COLLECTION["display_name"]
                    if not c.get("collection_key"):
                        c["collection_key"] = "learning"
                    if not c.get("category"):
                        c["category"] = "learning"
                candidates.extend(learning_candidates)
            except Exception as e:
                print(f"[Search] Learning collection lookup skipped ({learning_col}): {e}")

        elif mode == "voice":
            # Voice Agent searches ALL ingested Drive collections with no lane isolation
            extra_cols = [
                ("sales", qdrant.collection_name, "Sales & Programs"),
                ("platform", get_platform_collection_name(), "Platform Guide"),
                ("owner", get_owner_collection_name(), "Owner Voice"),
                ("learning", get_learning_collection_name(), "Learning Curriculum"),
                ("coaching", get_coaching_collection_name(), "Coaching Playbook"),
            ]
            for c_key, c_name, c_disp in extra_cols:
                try:
                    c_hits = qdrant.search_similar(query_vector, top_k=fetch_per_col, collection_name=c_name)
                    for c in c_hits:
                        if not c.get("folder_display"):
                            c["folder_display"] = c_disp
                        if not c.get("collection_key"):
                            c["collection_key"] = c_key
                        if not c.get("category"):
                            c["category"] = c_key
                    candidates.extend(c_hits)
                except Exception as e:
                    print(f"[Search] Voice collection lookup skipped ({c_name}): {e}")

        # Coaching Agent merges Playbook & SOLACE docs with Clinical Science
        elif mode == "coaching":
            coaching_col = get_coaching_collection_name()
            try:
                coaching_candidates = qdrant.search_similar(
                    query_vector,
                    top_k=fetch_per_col,
                    collection_name=coaching_col
                )
                for c in coaching_candidates:
                    if not c.get("folder_display"):
                        c["folder_display"] = COACHING_COLLECTION["display_name"]
                    if not c.get("collection_key"):
                        c["collection_key"] = "coaching"
                    if not c.get("category"):
                        c["category"] = "coaching"
                candidates.extend(coaching_candidates)
            except Exception as e:
                print(f"[Search] Coaching collection lookup skipped ({coaching_col}): {e}")

        for k in target_keys:
            cfg = CLINICAL_COLLECTIONS.get(k)
            if not cfg:
                continue
            col_name = cfg["collection_name"]
            col_candidates = qdrant.search_similar(
                query_vector,
                top_k=fetch_per_col,
                collection_name=col_name
            )
            for c in col_candidates:
                if not c.get("folder_display"):
                    c["folder_display"] = cfg["display_name"]
                if not c.get("collection_key"):
                    c["collection_key"] = k
            candidates.extend(col_candidates)

    # Strictly filter candidates to only include READY documents
    try:
        from src.ingestion_tracker import get_ingestion_tracker
        tracker = get_ingestion_tracker()
        ready_candidates = [
            c for c in candidates
            if c.get("status") == "READY" or not c.get("document_id") or tracker.is_document_ready(c.get("document_id"))
        ]
        if ready_candidates:
            candidates = ready_candidates
    except Exception:
        pass

    # 2b. Lane Isolation Defense-in-Depth:
    # - Clinical & Agent modes must NEVER retrieve sales catalogs/pricing or platform docs
    # - Platform mode must ONLY retrieve platform docs (never clinical or sales)
    if mode == "platform":
        candidates = [
            c for c in candidates
            if (c.get("category") in ("platform", None) or c.get("collection_key") == "platform")
            and c.get("category") not in ("sales", "clinical")
        ]
    elif mode in ("generic", "owner", "learning", "coaching"):
        excluded_cats = ("sales", "platform") if mode in ("owner", "learning", "coaching") else ("sales", "platform", "owner")
        clinical_candidates = [
            c for c in candidates
            if c.get("category") not in excluded_cats
            and (
                (mode == "owner" and (c.get("category") == "owner" or c.get("collection_key") == "owner"))
                or (mode == "learning" and (c.get("category") == "learning" or c.get("collection_key") == "learning"))
                or (mode == "coaching" and (c.get("category") == "coaching" or c.get("collection_key") == "coaching"))
                or not any(k in (c.get("document_name") or c.get("filename") or "").lower() for k in ("sales", "catalog", "pricing", "checkout"))
            )
        ]
        if clinical_candidates:
            candidates = clinical_candidates

    # 3. Lane-Aware Weights & Reciprocal Rank Fusion (RRF) with Min-Max Normalization
    # Sales & Platform lanes give 50/50 balance for exact product/button/menu names; Generic gives 60/40
    if mode in ("sales", "platform"):
        w_dense = 0.50
        w_sparse = 0.50
    else:
        w_dense = 0.60
        w_sparse = 0.40

    for c in candidates:
        text = c.get("text", "") + " " + c.get("parent_context", "")
        c["bm25_score"] = round(compute_bm25_score(expanded_query, text), 4)
        c["vector_score"] = float(c.get("vector_score", c.get("score", 0.0)))

    # Compute dense and BM25 ranks for Reciprocal Rank Fusion (RRF)
    sorted_by_v = sorted(range(len(candidates)), key=lambda i: candidates[i]["vector_score"], reverse=True)
    sorted_by_b = sorted(range(len(candidates)), key=lambda i: candidates[i]["bm25_score"], reverse=True)
    v_ranks = {orig_idx: rank + 1 for rank, orig_idx in enumerate(sorted_by_v)}
    b_ranks = {orig_idx: rank + 1 for rank, orig_idx in enumerate(sorted_by_b)}

    # Min-max values for score normalization
    v_scores = [c["vector_score"] for c in candidates]
    b_scores = [c["bm25_score"] for c in candidates]
    min_v, max_v = min(v_scores, default=0.0), max(v_scores, default=1.0)
    min_b, max_b = min(b_scores, default=0.0), max(b_scores, default=1.0)
    range_v = max_v - min_v if max_v > min_v else 1.0
    range_b = max_b - min_b if max_b > min_b else 1.0

    RRF_K = 60
    intent_boost_keys = locals().get("routed_intent_keys", set())
    for i, c in enumerate(candidates):
        rank_v = v_ranks[i]
        rank_b = b_ranks[i]
        # RRF score (scale-invariant rank combination) with soft intent boost when clinical sub-intent matches
        base_rrf = (w_dense / (RRF_K + rank_v)) + (w_sparse / (RRF_K + rank_b))
        if intent_boost_keys and c.get("collection_key") in intent_boost_keys:
            base_rrf *= 1.12
        c["rrf_score"] = round(base_rrf, 6)

        # Normalized hybrid score (scaled 0..1 for thresholding and downstream compatibility)
        norm_v = (c["vector_score"] - min_v) / range_v
        norm_b = (c["bm25_score"] - min_b) / range_b
        c["hybrid_score"] = round((w_dense * norm_v) + (w_sparse * norm_b), 4)

    # Sort candidates by RRF score before re-ranking and keep a wide pool (16-20) for Cross-Encoder
    candidates.sort(key=lambda x: x.get("rrf_score", 0.0), reverse=True)
    if candidates and len(candidates) > top_k:
        top_rrf = candidates[0].get("rrf_score", 0.0)
        pruned = [c for c in candidates if c.get("rrf_score", 0.0) >= (top_rrf * 0.35)]
        candidates = pruned[:max(top_k * 4, 20)] if pruned else candidates[:max(top_k * 3, 16)]

    # 4. Cross-Encoder Re-Ranking (Smart / Conditional)
    actually_reranked = False
    if use_reranker and candidates:
        top_v = float(candidates[0].get("vector_score", candidates[0].get("score", 0.0)))
        rerank_threshold = float(os.getenv("RERANK_CONFIDENCE_THRESHOLD", "0.90"))

        # Skip heavy Cross-Encoder ONLY if dense cosine match itself is extraordinarily high (>= 0.90)
        if top_v >= rerank_threshold:
            print(f"[Search] High-confidence dense match (vector_score: {top_v:.3f} >= {rerank_threshold}). Skipping Cross-Encoder to conserve CPU.")
            ranked = candidates[:top_k]
            actually_reranked = False
        else:
            reranker = get_reranker_service()
            ranked = reranker.rerank(query=expanded_query, candidate_chunks=candidates, top_k=top_k)
            actually_reranked = True
    else:
        ranked = candidates[:top_k]

    # 5. Dynamic Top-K Thresholding
    if dynamic_threshold and ranked:
        top_score = float(ranked[0].get("rerank_score", ranked[0].get("score", 0.0)))
        filtered = []
        for r in ranked:
            score = float(r.get("rerank_score", r.get("score", 0.0)))
            # Keep if score meets absolute minimum and is within reasonable relative distance of top score
            if score >= min_confidence_cutoff and (top_score <= 0.1 or score >= top_score * 0.15):
                filtered.append(r)
        final_results = filtered if filtered else ranked[:1]
    else:
        final_results = ranked

    # 6. Multi-Tool Disambiguation Extraction
    from src.chunker import clean_document_title
    disambiguation_options = []
    seen_tools = set()

    # Identify distinct tools in the verified final results
    tools_in_final = []
    for r in final_results:
        doc_raw = r.get("document_name") or r.get("file_name") or r.get("filename") or ""
        t_name = clean_document_title(doc_raw)
        if t_name and t_name.lower() not in ("unknown", "document") and t_name not in tools_in_final:
            tools_in_final.append(t_name)

    # Check if user already explicitly specified a tool in their query (punctuation-insensitive)
    def _norm(s: str) -> str:
        return re.sub(r"[^a-z0-9]", "", (s or "").lower())

    q_norm = _norm(clean_query)
    # Match full normalized tool name or core base name (e.g. "todaysthoughts", "boundaryladder")
    tool_already_named = any(
        _norm(t) in q_norm or (_norm(t).replace("faq", "").strip() and _norm(t).replace("faq", "").strip() in q_norm)
        for t in tools_in_final
    ) or bool(re.search(r"\bfor\s+[A-Za-z0-9]", clean_query, re.I))

    # Only provide disambiguation for clinical mode if:
    # 1. There are at least 2 distinct tools in the top matching results, AND
    # 2. The user did NOT already explicitly name a specific tool in their question
    if mode not in ("sales", "platform") and len(tools_in_final) >= 2 and not tool_already_named:
        # Build options starting with the verified tools in final results
        pool_for_options = list(final_results)
        if 'candidates' in locals() and candidates:
            # Also supplement with other distinct tools from candidates
            pool_for_options.extend(candidates[:15])

        for c in pool_for_options:
            doc_raw = c.get("document_name") or c.get("file_name") or c.get("filename") or ""
            tool_name = clean_document_title(doc_raw)
            folder_disp = c.get("folder_display") or c.get("collection_key") or "Tools"
            clean_folder = folder_disp.replace("Clinical Knowledge > ", "").strip()
            if tool_name and tool_name not in seen_tools and tool_name.lower() not in ("unknown", "document"):
                seen_tools.add(tool_name)
                disambiguation_options.append({
                    "name": tool_name,
                    "folder": clean_folder,
                    "query": f"{clean_query} for {tool_name}"
                })

        disambiguation_options = disambiguation_options[:5]
    else:
        disambiguation_options = []

    return {
        "query": clean_query,
        "expanded_query": expanded_query,
        "query_vector": query_vector,
        "reranked": actually_reranked,
        "hybrid": True,
        "results": final_results,
        "disambiguation_options": disambiguation_options
    }


