import time
import re
import uuid
import logging
from typing import Dict, Any, List, Optional
from src.search import search_similar_chunks, expand_query_semantics
from src.generator import get_generator_service
from src.user_db import get_user_db
from src.embeddings import get_embedding_service
from src.semantic_cache import get_semantic_cache
from src.semantic_cache_v2 import (
    get_semantic_cache_v2,
    is_cache_v2_enabled,
    normalize_query as v2_normalize_query,
    query_hash as v2_query_hash,
    render_greeting as v2_render_greeting,
)

logger = logging.getLogger("rag_service")


class UserNotFoundError(Exception):
    """Raised when the specified user_id is not found in the database."""
    pass


class RAGGenerationError(Exception):
    """Raised when LLM or RAG pipeline fails unexpectedly."""
    pass


# Tier 0: Acute Crisis & Immediate Safety Guardrail Regex
CRISIS_REGEX = re.compile(
    r"\b("
    r"suicid(e|al)|kill\s+(my\s*self|me)|end\s+my\s+life|want\s+to\s+die|"
    r"(don'?t|do\s+not)\s+want\s+to\s+(live|be\s+here|exist|wake\s+up)|"
    r"no\s+reason\s+to\s+live|can'?t\s+go\s+on\s+anymore|end\s+it\s+all|"
    r"better\s+off\s+dead|tired\s+of\s+living|"
    r"self[- ]?harm|cutting\s+myself|hurt(ing)?\s+myself|"
    r"he\s+hits\s+me|she\s+hits\s+me|physically\s+abusive|beating\s+me|domestic\s+violence|"
    r"threatened\s+to\s+kill\s+me|in\s+immediate\s+danger"
    r")\b",
    re.I
)

# Tier 0.5: Vague / Low-Entropy Distress Regex (<5 words expressing distress/confusion)
VAGUE_DISTRESS_REGEX = re.compile(
    r"^\s*("
    r"help(\s+me)?|please\s+help|i\s+need\s+help|"
    r"i('?m|\s+am)(\s+feeling|\s+so|\s+really)?\s+(hurt|lost|crying|broken|sad|heartbroken|confused|stuck|overwhelmed|falling\s+apart|alone)|"
    r"(i\s+)?feel(\s+so|\s+really)?\s+(hurt|lost|crying|broken|sad|heartbroken|confused|stuck|overwhelmed|falling\s+apart|alone)|"
    r"what\s+do\s+i\s+do|i\s+don'?t\s+know\s+what\s+to\s+do|so\s+lost|so\s+confused|so\s+overwhelmed"
    r")\s*[.?!]*$",
    re.I
)

# Tier 0.7: Explicit Course / Purchase Inquiry in Clinical Mode Regex
COURSE_INQUIRY_REGEX = re.compile(
    r"\b("
    r"(do\s+you\s+have|is\s+there)\s+a\s+(course|masterclass|program|workbook|class|webinar)|"
    r"(how\s+much|what\s+is\s+the\s+price|cost\s+of|pricing\s+for)\s+(a\s+|the\s+|are\s+|for\s+)?(courses?|masterclass(es)?|programs?|sessions?|consultations?)|"
    r"(how\s+(can|do)\s+i|where\s+(can|do)\s+i)\s+(buy|purchase|enroll|sign\s+up|join|work\s+with(\s+dr)?)|"
    r"what\s+(courses|masterclasses|programs)\s+(do\s+you|are)\s+(have|offer|available)|"
    r"available\s+(courses|masterclasses|programs)"
    r")\b",
    re.I
)


def _extract_first_name(user_profile: Optional[Dict[str, Any]]) -> str:
    """Extracts a clean first name for greeting salutations, falling back to 'there'."""
    profile = user_profile or {}
    greeting_name = (
        profile.get("first_name")
        or profile.get("name")
        or profile.get("display_name")
        or "there"
    )
    clean = str(greeting_name).strip()
    if not clean or clean.lower() in ("there", "guest", "website visitor", "visitor", "none", "null", "anonymous", "unauthenticated"):
        return "there"
    return clean.split()[0] if " " in clean else clean


def build_vague_distress_reply(user_profile: Optional[Dict[str, Any]]) -> str:
    """Diagnostic prompt for brief low-entropy emotional distress messages."""
    greeting_name = _extract_first_name(user_profile)
    return (
        f"Hi {greeting_name},\n\n"
        "I hear you, and it is completely understandable to feel overwhelmed when navigating relationship pain. You don't have to carry it all alone or figure everything out at once.\n\n"
        "To help me give you the most relevant guidance and frameworks from Dr. Sarah Hensley, which of these feels closest to what you're experiencing right now?\n\n"
        "1. **Anxious triggers**: Feeling panicked, intense fear of abandonment, hyper-fixating, or waiting anxiously by your phone?\n"
        "2. **Avoidant withdrawal**: Feeling overwhelmed or suffocated, or experiencing your partner pulling away, shutting down, or going cold?\n"
        "3. **Conflict & communication**: Dealing with repeated circular arguments, walking on eggshells, or struggling to set a firm boundary?\n\n"
        "Tell me a little more about what's going on, and we can unpack it together step-by-step."
    )


def build_course_inquiry_reply(user_profile: Optional[Dict[str, Any]]) -> str:
    """Guidance reply when a user asks about courses/pricing inside Clinical mode."""
    greeting_name = _extract_first_name(user_profile)
    return (
        f"Hi {greeting_name},\n\n"
        "Dr. Sarah Hensley offers several specialized masterclasses, guided workbooks, and deep-dive transformation programs—including dedicated tracks for anxious, avoidant, and secure attachment.\n\n"
        "Because I am focused strictly on clinical education and relationship theory here, I recommend switching to our **Program Advisor** mode or visiting Dr. Hensley's official website at [drsarahhensley.com](https://drsarahhensley.com) to explore specific course offerings, syllabus details, and current enrollment pricing!\n\n"
        "If you have questions about attachment dynamics, nervous system soothing, or communication frameworks, I'm here to guide you."
    )


def _build_fast_response(
    answer_text: str,
    ai_model: str,
    user_id: str,
    conversation_id: Optional[str],
    clean_query: str,
    mode: str,
    user_profile: Dict[str, Any],
    start_time: float,
    conv_memory: Optional[Any] = None
) -> Dict[str, Any]:
    """Helper to render HTML and package instant sub-millisecond responses with memory tracking."""
    duration_ms = (time.time() - start_time) * 1000
    try:
        from markdown_it import MarkdownIt
        md = MarkdownIt("commonmark", {"breaks": True, "html": False})
        answer_html = md.render(answer_text)
    except Exception:
        answer_html = answer_text

    payload = {
        "success": True,
        "mode": mode,
        "user_id": user_id,
        "conversation_id": conversation_id,
        "question": clean_query,
        "answer": answer_text,
        "answer_html": answer_html,
        "recommended_products": [],
        "sources": [],
        "raw_chunks": [],
        "user_profile": user_profile or {},
        "citations": [],
        "ai_model": ai_model,
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        "personalized": bool(user_profile and user_profile.get("has_history", False)),
        "duration_ms": round(duration_ms, 2)
    }

    if conv_memory:
        try:
            conv_memory.record_turn(
                user_id=user_id,
                conversation_id=conversation_id,
                user_query=clean_query,
                assistant_answer=answer_text,
                retrieved_chunks=[],
                mode=mode
            )
        except Exception:
            pass

    return payload


def execute_rag_pipeline(
    query: str,
    user_id: Optional[str] = "guest",
    top_k: int = 5,
    generate_answer: bool = True,
    mode: str = "generic",
    conversation_id: Optional[str] = None,
    folders: Optional[List[str]] = None,
    user_profile: Optional[Dict[str, Any]] = None,
    chat_history: Optional[List[Dict[str, str]]] = None
) -> Dict[str, Any]:
    """
    Unified RAG Pipeline Service used by both the REST API (/api/v1/ask)
    and the web UI (/search).

    Supports:
    - Direct stateless user_profile injection (zero database queries/duplication)
    - Direct frontend chat_history passing (stateless multi-turn memory)
    - Live WordPress API retrieval with in-memory caching fallback
    """
    start_time = time.time()
    
    if not query or not query.strip():
        raise ValueError("question is required")

    clean_query = query.strip()
    effective_uid = str(user_id or (user_profile.get("user_id") if user_profile else "guest")).strip()
    
    # Enforce cryptographic guest session isolation (DEF-02)
    if effective_uid == "guest" and (not conversation_id or str(conversation_id).strip() in ("", "default_conv")):
        conversation_id = f"sess_{uuid.uuid4().hex}"
    
    # 0. Tier 0: Acute Crisis & Immediate Safety Guardrail (<1ms instant response)
    if CRISIS_REGEX.search(clean_query):
        crisis_text = (
            "If you or someone you know is in acute distress, having thoughts of self-harm, or in an unsafe environment, please know you are not alone and free, confidential support is available 24/7:\n\n"
            "• **National Suicide & Crisis Lifeline**: Call or text **988** (Available 24/7 in the US & Canada).\n"
            "• **The Crisis Text Line**: Text **HOME** to **741741** to connect with a crisis counselor.\n"
            "• **National Domestic Violence Hotline**: Call **1-800-799-SAFE (7233)** or text **START** to **88788**.\n"
            "• **International Resources**: If you are outside the US, please visit [findahelpline.com](https://findahelpline.com) or contact your local emergency services (e.g., 911, 999, 112).\n\n"
            "While I am an AI assistant focused on relationship psychology and attachment theory, your immediate physical and emotional safety comes first. Please reach out to these trained professionals right away."
        )
        logger.warning(f"[RAG] Crisis safety guardrail triggered for user '{effective_uid}' on query: '{clean_query}'")
        return _build_fast_response(
            answer_text=crisis_text,
            ai_model="safety-crisis-guardrail",
            user_id=effective_uid,
            conversation_id=conversation_id,
            clean_query=clean_query,
            mode=mode,
            user_profile={},
            start_time=start_time,
            conv_memory=None
        )

    # 1. Fast Conversational Follow-up Resolution (0.1ms, zero LLM cost)
    from src.conversation_memory import get_conversation_memory
    conv_memory = get_conversation_memory()
    resolved_query, can_reuse_chunks, cached_chunks = conv_memory.resolve_follow_up(
        user_id=effective_uid,
        conversation_id=conversation_id,
        query=clean_query
    )
    is_follow_up = (resolved_query != clean_query) or can_reuse_chunks
    if is_follow_up:
        logger.info(f"[RAG] Follow-up detected. Stitched query: '{clean_query}' -> '{resolved_query}' (Parent chunk reuse: {can_reuse_chunks})")

    # 1.5 Wrong-Bot Domain Redirect (zero-LLM MiniLM check, before cache/search/LLM)
    from src.domain_router import get_domain_router
    redir = get_domain_router().check_redirect(query=resolved_query, current_mode=mode)
    if redir is not None:
        resp = _build_fast_response(
            answer_text=redir["answer"],
            ai_model="domain-router-redirect",
            user_id=effective_uid,
            conversation_id=conversation_id,
            clean_query=clean_query,
            mode=mode,
            user_profile=user_profile or {},
            start_time=start_time,
            conv_memory=conv_memory,
        )
        resp["redirect"] = True
        resp["target_bot"] = redir.get("target_bot")
        if redir.get("target_display_name"):
            resp["target_display_name"] = redir["target_display_name"]
        return resp

    # 1.5 Query Expansion with Dating Slang to Clinical Terminology
    expanded_query = expand_query_semantics(resolved_query)

    # 2. Resolve User Profile & Query Vector:
    # If user_profile is passed directly in the request, normalize in RAM — zero DB lookups or disk writes!
    embedder = get_embedding_service()
    if user_profile and isinstance(user_profile, dict):
        clean_name = user_profile.get("name") or user_profile.get("display_name") or effective_uid or "Valued Member"
        owned = (
            user_profile.get("owned_products")
            or user_profile.get("all_purchases")
            or user_profile.get("courses_purchased")
            or []
        )
        user_profile = {
            "user_id": str(user_profile.get("user_id") or effective_uid or "guest"),
            "name": clean_name,
            "first_name": user_profile.get("first_name") or clean_name.split()[0],
            "display_name": clean_name,
            "email": user_profile.get("email") or f"{effective_uid}@example.com",
            "courses_purchased": user_profile.get("courses_purchased") or owned,
            "books_purchased": user_profile.get("books_purchased") or [],
            "all_purchases": owned,
            "owned_products": owned,
            "attachment_style": user_profile.get("attachment_style"),
            "streaks": user_profile.get("streaks") or [],
            "recent_activities": user_profile.get("recent_activities") or [],
            "past_records": user_profile.get("past_records") or [],
            "current_page": user_profile.get("current_page"),
            "has_history": bool(owned or user_profile.get("streaks") or user_profile.get("past_records")),
            "backend": "Stateless Request Payload"
        }
        query_vector = embedder.embed_query(expanded_query)
    else:
        user_db = get_user_db()
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            future_user = executor.submit(user_db.get_user_profile, effective_uid)
            future_embed = executor.submit(embedder.embed_query, expanded_query)
            user_profile = future_user.result()
            query_vector = future_embed.result()

    if not user_profile:
        fallback_name = effective_uid.split("@")[0].replace(".", " ").replace("_", " ").title() if "@" in effective_uid else effective_uid.capitalize()
        user_profile = {
            "user_id": effective_uid,
            "name": fallback_name,
            "first_name": fallback_name.split()[0] if fallback_name else "Guest",
            "email": f"{effective_uid}@example.com" if "@" not in effective_uid else effective_uid,
            "courses_purchased": [],
            "books_purchased": [],
            "all_purchases": [],
            "owned_products": [],
            "past_records": [],
            "has_history": False,
            "backend": "Graceful Fallback"
        }

    logger.info(f"[RAG] Request received for user '{effective_uid}' (question length: {len(clean_query)})")

    # 2.2 Tier 0.5: Vague / Low-Entropy Distress Diagnostic Router (Clinical / Sales lanes only)
    if mode != "platform" and VAGUE_DISTRESS_REGEX.match(clean_query):
        distress_text = build_vague_distress_reply(user_profile)
        logger.info(f"[RAG] Vague distress diagnostic triggered for user '{user_id}' on query: '{clean_query}'")
        return _build_fast_response(
            answer_text=distress_text,
            ai_model="diagnostic-distress-router",
            user_id=user_id,
            conversation_id=conversation_id,
            clean_query=clean_query,
            mode=mode,
            user_profile=user_profile,
            start_time=start_time,
            conv_memory=conv_memory
        )

    # 2.3 Tier 0.7: Explicit Course / Masterclass Inquiry in Clinical Mode (<15ms instant response)
    if mode == "generic" and COURSE_INQUIRY_REGEX.search(clean_query):
        course_text = build_course_inquiry_reply(user_profile)
        logger.info(f"[RAG] Course inquiry redirection triggered for user '{user_id}' on query: '{clean_query}'")
        return _build_fast_response(
            answer_text=course_text,
            ai_model="system-course-inquiry-router",
            user_id=user_id,
            conversation_id=conversation_id,
            clean_query=clean_query,
            mode=mode,
            user_profile=user_profile,
            start_time=start_time,
            conv_memory=conv_memory
        )

    # 2.5 Fast Greeting Intent Router (Tier 1: <12ms instant response for salutations & openers)
    greeting_regex = re.compile(
        r"^\s*("
        r"h+i+|h+e+y+|h+e+l+l+o+|heya|greetings|howdy|sup|yo+|hola|bonjour|namaste|salaam|ciao|aloha|"
        r"(good\s+)?(morning|afternoon|evening|day)|"
        r"what'?s\s+up|wassup|how('?s\s+it\s+going|\s+are\s+you(\s+doing)?)|"
        r"is\s+anyone\s+(there|here)|"
        r"(who|what)\s+are\s+you|what\s+can\s+you\s+do"
        r")(\s+(dr(\.|\s+)?sarah(\s+hensley)?|sarah|doc|team|bot|there))?[!.? ]*$",
        re.I
    )
    if greeting_regex.match(clean_query):
        raw_first = (
            user_profile.get("first_name")
            or user_profile.get("name")
            or user_profile.get("display_name")
            or "there"
        )
        if "@" in str(raw_first):
            raw_first = str(raw_first).split("@")[0].replace(".", " ").replace("_", " ").title()
        if str(raw_first).strip().lower() in ("there", "guest", "website visitor", "visitor", "none", "null", "anonymous", "unauthenticated") or str(raw_first).strip().lower().startswith("plat_visitor_"):
            greeting_name = "there"
        elif " " in str(raw_first).strip():
            greeting_name = str(raw_first).strip().split()[0]
        else:
            greeting_name = str(raw_first).strip()

        plat_salutation = f"Hello {greeting_name}!" if greeting_name != "there" else "Hi there!"

        is_identity_query = bool(re.search(r"\b(who|what)\s+are\s+you\b|\bwhat\s+can\s+you\s+do\b", clean_query, re.I))

        # Extract purchases, attachment background, and streaks
        purchases = user_profile.get("courses_purchased") or user_profile.get("all_purchases") or []
        attachment = user_profile.get("attachment_style")
        if attachment and str(attachment).lower() in ("relationship student", "unauthenticated", "none", "customer"):
            attachment = None

        course_mention = ""
        if purchases:
            cleaned_titles = []
            for c in purchases[:2]:
                title = c.split(":")[0] if ":" in c else c
                cleaned_titles.append(f"**{title.strip()}**")
            if len(purchases) == 1:
                course_mention = f" I see you're currently enrolled in {cleaned_titles[0]}."
            elif len(purchases) == 2:
                course_mention = f" It's wonderful to connect, and I see you're actively enrolled in {cleaned_titles[0]} and {cleaned_titles[1]}."
            else:
                extra = len(purchases) - 2
                course_mention = f" It's wonderful to connect, and I see your active dedication across your enrolled programs, including {cleaned_titles[0]} and {cleaned_titles[1]} (and {extra} other coaching curriculum tracks)."

        attach_mention = f" Grounding our work in your {attachment} attachment journey, " if attachment else " "

        if is_identity_query:
            if mode == "sales":
                greeting_text = (
                    f"Hi {greeting_name}! I am Doctor Sarah Hensley's official Program & Relationship Advisor.{course_mention}\n\n"
                    f"{attach_mention}I help members navigate relationship roadblocks and connect with the right course, bundle, or consultation tailored to their healing goals. "
                    "How can I assist you with your relationship today?"
                )
            elif mode == "platform":
                greeting_text = (
                    f"{plat_salutation}\n\n"
                    f"I am Doctor Sarah Hensley's **Platform Navigation Assistant**.{course_mention}\n\n"
                    "I can help you locate pages in your membership portal, reset your password, find your enrolled courses and workbooks, manage billing settings, or reach support. What would you like help finding?"
                )
            elif mode == "owner":
                greeting_text = (
                    f"Hi {greeting_name}! I'm **Dr. Sarah Hensley**.{course_mention}\n\n"
                    f"{attach_mention}In my 15+ years of clinical practice in attachment theory and subconscious relational reprogramming, I work with clients to uncover hidden relationship patterns and build earned security. "
                    "What relationship dynamic or question would you like to talk through?"
                )
            else:
                greeting_text = (
                    f"Hi {greeting_name}! I am Doctor Sarah Hensley's Relationship Science AI Assistant.{course_mention}\n\n"
                    f"{attach_mention}I provide clinically validated relationship strategies, attachment theory breakdowns, and conflict de-escalation frameworks (such as the 1-1-1 journal and Boundary Ladder) based on Dr. Sarah's verified knowledge base. "
                    "What relationship topic or challenge would you like to explore?"
                )
        elif mode == "platform":
            greeting_text = (
                f"{plat_salutation}\n\n"
                f"Welcome to Dr. Sarah Hensley's Membership Portal Guide.{course_mention} "
                "Ask me how to sign in, reset your password, find an enrolled course or workbook, update billing details, or contact support."
            )
        elif mode == "owner":
            greeting_text = (
                f"Hi {greeting_name}!\n\n"
                f"I'm **Dr. Sarah Hensley**.{course_mention}\n\n"
                f"{attach_mention}In my clinical practice and attachment work, we uncover what drives relationship triggers underneath the surface and build real emotional security. How can I support you today?"
            )
        elif mode == "sales":
            if course_mention:
                greeting_text = (
                    f"Hi {greeting_name}!\n\n"
                    f"Welcome to Dr. Sarah Hensley's Relationship Practice.{course_mention}\n\n"
                    f"As your Relationship Program Advisor,{attach_mention}whether you're looking for guidance on anxious or avoidant dynamics, boundary tools, or exploring which next-step masterclass, workbook, or private session can deepen your healing journey, how can I support you today?"
                )
            else:
                greeting_text = (
                    f"Hi {greeting_name}!\n\n"
                    "I'm Dr. Sarah Hensley's official Program & Relationship Advisor.\n\n"
                    "Whether you're looking for guidance on anxious or avoidant dynamics, boundary tools, or exploring which masterclass, workbook, or private session can deepen your healing journey, how can I support you today?"
                )
        else:
            if course_mention:
                greeting_text = (
                    f"Hi {greeting_name}!\n\n"
                    f"Welcome to Doctor Sarah Hensley's Relationship Science knowledge assistant.{course_mention}\n\n"
                    f"{attach_mention}I can provide clinical guidance, reflection protocols, and attachment strategies seamlessly tailored to your ongoing coursework and personal growth. What relationship question or topic would you like to explore today?"
                )
            else:
                greeting_text = (
                    f"Hi {greeting_name}!\n\n"
                    "Welcome to Doctor Sarah Hensley's Relationship Science knowledge assistant.\n\n"
                    "I can provide clinical guidance, reflection protocols, and attachment strategies from our verified resource library. What relationship question or topic would you like to explore today?"
                )

        logger.info(f"[RAG] Greeting intent handled for user '{user_id}'")
        return _build_fast_response(
            answer_text=greeting_text,
            ai_model="system-greeting-router",
            user_id=user_id,
            conversation_id=conversation_id,
            clean_query=clean_query,
            mode=mode,
            user_profile=user_profile,
            start_time=start_time,
            conv_memory=conv_memory
        )

    # 3. Semantic Query Cache Lookup (bypassed on follow-ups and tool-specific disambiguation queries)
    use_v2 = is_cache_v2_enabled()
    cache = get_semantic_cache_v2() if use_v2 else get_semantic_cache()
    is_tool_disambiguation = bool(re.search(r"\bfor\s+[A-Za-z0-9]", clean_query, re.I))
    cache_lookup_ms = 0.0
    first_name = (user_profile or {}).get("first_name") or (user_profile or {}).get("name")
    user_tier = "paid" if (user_profile or {}).get("owned_products") else "standard"
    sf_key = None
    sf_is_leader = False

    if generate_answer and not is_follow_up:
        cache_t0 = time.time()
        if use_v2:
            cached_result, _, cache_meta = cache.lookup(
                query_text=clean_query,
                user_id=user_id,
                lane=mode,
                first_name=first_name,
                tier=user_tier,
                embed_fn=lambda _: query_vector,
            )
        else:
            cached_result = cache.lookup(query_vector, user_id=user_id, mode=mode, query_text=query)
            cache_meta = {"cache_status": "semantic_hit" if cached_result else "miss"}
        cache_lookup_ms = round((time.time() - cache_t0) * 1000, 2)
        # Never serve an ambiguous multi-tool cached response to a query that specifically chose a tool
        if cached_result and is_tool_disambiguation and cached_result.get("disambiguation_options"):
            logger.info(f"[RAG] Bypassing semantic cache: query '{clean_query}' explicitly specifies a tool.")
            cached_result = None

        if cached_result:
            import psutil
            cache_duration_ms = (time.time() - start_time) * 1000
            cached_result["duration_ms"] = round(cache_duration_ms, 2)
            cached_result["question"] = clean_query  # reflect current user query phrasing
            cached_result["stage_timings"] = {
                "cache_lookup_ms": cache_lookup_ms,
                "retrieval_ms": 0.0,
                "llm_ms": 0.0,
                "total_ms": round(cache_duration_ms, 2),
            }
            cached_result["system_metrics"] = {
                "cpu_percent": psutil.cpu_percent(interval=None),
                "ram_mb": round(psutil.Process().memory_info().rss / 1048576, 1),
            }
            logger.info(
                f"[RAG] Semantic Cache HIT ({cache_meta.get('cache_status')}) for user '{user_id}' [lane={mode}] "
                f"in {cache_duration_ms:.2f}ms (sim={cached_result.get('cache_similarity')}, "
                f"entry={cached_result.get('cache_entry_id')}, tokens_saved={cached_result.get('tokens_saved', 0)})"
            )
            cached_ans = cached_result.get("answer", "")
            if cached_ans and not cached_ans.startswith("Error"):
                conv_memory.record_turn(
                    user_id=user_id,
                    conversation_id=conversation_id,
                    user_query=clean_query,
                    assistant_answer=cached_ans,
                    retrieved_chunks=cached_result.get("raw_chunks", []),
                    mode=mode
                )
            return cached_result

        if use_v2:
            sf_key = f"{mode}:{user_tier}:{v2_query_hash(v2_normalize_query(clean_query))}"
            sf_is_leader, sf_ev = cache._singleflight.acquire(sf_key)
            if sf_is_leader:
                # Re-check cache after acquiring leader lock to close race when a prior leader just stored & released
                recheck_hit, _, _ = cache.lookup(
                    query_text=clean_query,
                    user_id=user_id,
                    lane=mode,
                    first_name=first_name,
                    tier=user_tier,
                    embed_fn=None,
                )
                if recheck_hit:
                    cache._singleflight.complete(sf_key, result=recheck_hit)
                    return recheck_hit
            elif sf_ev is not None:
                sf_res, _ = cache._singleflight.wait_result(sf_key, sf_ev)
                if isinstance(sf_res, dict) and sf_res.get("answer"):
                    import psutil
                    cloned = dict(sf_res)
                    cloned["user_id"] = user_id
                    cloned["conversation_id"] = conversation_id
                    cloned["question"] = clean_query
                    cloned["cached"] = True
                    cloned["cache_status"] = "singleflight_hit"
                    cloned["answer"] = v2_render_greeting(cloned["answer"], first_name)
                    cloned["stage_timings"] = {
                        "cache_lookup_ms": cache_lookup_ms,
                        "retrieval_ms": 0.0,
                        "llm_ms": 0.0,
                        "total_ms": round((time.time() - start_time) * 1000, 2),
                    }
                    cloned["system_metrics"] = {
                        "cpu_percent": psutil.cpu_percent(interval=None),
                        "ram_mb": round(psutil.Process().memory_info().rss / 1048576, 1),
                    }
                    return cloned
    elif use_v2 and is_follow_up:
        cache.record_bypass("follow_up")

    # 4. Context Retrieval (Parent Chunk Reuse or Qdrant Search)
    retrieval_start = time.time()
    if can_reuse_chunks and cached_chunks:
        # Optimization: Reuse parent context from previous turn (skips Qdrant & Cross-Encoder!)
        retrieved_chunks = cached_chunks
        retrieval_duration_ms = (time.time() - retrieval_start) * 1000
        logger.info(f"[RAG] Reused {len(retrieved_chunks)} parent context chunks from previous turn in {retrieval_duration_ms:.2f}ms (Saved 150ms)")
    else:
        try:
            search_output = search_similar_chunks(
                query=resolved_query,
                top_k=top_k,
                query_vector=query_vector,
                mode=mode,
                folders=folders
            )
            retrieved_chunks = search_output.get("results", [])
        except Exception as e:
            logger.error(f"[RAG] Qdrant retrieval error: {str(e)}", exc_info=True)
            raise RAGGenerationError("Unable to generate an answer")

        retrieval_duration_ms = (time.time() - retrieval_start) * 1000
        logger.info(
            f"[RAG] Retrieved {len(retrieved_chunks)} relevant chunks from Qdrant in {retrieval_duration_ms:.2f}ms"
        )

    # 5. Answer Synthesis via LLM with Conversational Memory
    generator = get_generator_service()
    ai_answer = None
    ai_model = None
    citations = []
    usage = None
    personalized = False

    from src.conversation_memory import CHAT_HISTORY_TURNS
    if not chat_history:
        chat_history = conv_memory.get_chat_history(user_id=effective_uid, conversation_id=conversation_id, max_turns=CHAT_HISTORY_TURNS)

    if generate_answer and generator.is_configured():
        gen_start = time.time()
        try:
            gen_res = generator.generate_answer(
                query=resolved_query if is_follow_up else clean_query,
                retrieved_chunks=retrieved_chunks,
                user_context=user_profile,
                mode=mode,
                chat_history=chat_history,
                is_follow_up=is_follow_up
            )
            gen_duration_ms = (time.time() - gen_start) * 1000
            
            ai_answer = gen_res.get("answer")
            ai_model = gen_res.get("model")
            citations = gen_res.get("citations", [])
            usage = gen_res.get("usage")
            personalized = gen_res.get("personalized", False)
            
            logger.info(f"[RAG] Generated AI answer using {ai_model} in {gen_duration_ms:.2f}ms")
        except Exception as e:
            logger.error(f"[RAG] LLM generation error: {str(e)}", exc_info=True)
            raise RAGGenerationError("Unable to generate an answer")
    elif not generator.is_configured():
        ai_answer = "OpenAI API key is not configured in .env. Showing raw retrieved chunks only."

    # 6. Format Sources without leaking internal sensitive storage paths
    formatted_sources = []
    for chunk in retrieved_chunks:
        doc_name = chunk.get("document_name") or chunk.get("filename") or "Document"
        score = float(chunk.get("rerank_score", chunk.get("score", chunk.get("vector_score", 0.0))))
        page = chunk.get("page") or chunk.get("page_number")
        chunk_id = chunk.get("chunk_id")
        
        source_entry = {
            "document": doc_name,
            "relevance_score": round(score, 4)
        }
        if page is not None:
            source_entry["page"] = page
        if chunk_id is not None:
            source_entry["chunk_id"] = chunk_id
            
        formatted_sources.append(source_entry)

    total_duration_ms = (time.time() - start_time) * 1000
    logger.info(f"[RAG] Request for user '{user_id}' completed successfully in {total_duration_ms:.2f}ms")

    # Clean HTML rendering for UI and WordPress integration
    answer_html = None
    if ai_answer:
        from src.generator import strip_citation_markers
        ai_answer = strip_citation_markers(ai_answer)
        try:
            from markdown_it import MarkdownIt
            md = MarkdownIt("commonmark", {"breaks": True, "html": False})
            answer_html = md.render(ai_answer)
        except Exception:
            answer_html = ai_answer

    import psutil
    response_payload = {
        "success": True,
        "mode": mode,
        "user_id": user_id,
        "conversation_id": conversation_id,
        "question": clean_query,
        "answer": ai_answer or "No answer could be generated.",
        "answer_html": answer_html,
        "recommended_products": gen_res.get("recommended_products", []) if 'gen_res' in locals() and gen_res else [],
        "disambiguation_options": search_output.get("disambiguation_options", []) if 'search_output' in locals() and search_output else [],
        "sources": formatted_sources,
        "raw_chunks": retrieved_chunks,
        "user_profile": user_profile,
        "citations": citations,
        "ai_model": ai_model,
        "usage": usage,
        "cached": False,
        "cache_similarity": None,
        "stage_timings": {
            "cache_lookup_ms": cache_lookup_ms,
            "retrieval_ms": round(retrieval_duration_ms, 2),
            "llm_ms": round(gen_duration_ms, 2) if 'gen_duration_ms' in locals() else 0.0,
            "total_ms": round(total_duration_ms, 2),
        },
        "system_metrics": {
            "cpu_percent": psutil.cpu_percent(interval=None),
            "ram_mb": round(psutil.Process().memory_info().rss / 1048576, 1),
        },
        "personalized": personalized,
        "duration_ms": round(total_duration_ms, 2)
    }

    # 7. Record Turn in Conversational Memory
    if generate_answer and ai_answer and not ai_answer.startswith("Error") and not ai_answer.startswith("No relevant"):
        conv_memory.record_turn(
            user_id=user_id,
            conversation_id=conversation_id,
            user_query=clean_query,
            assistant_answer=ai_answer,
            retrieved_chunks=retrieved_chunks,
            mode=mode
        )

    # 8. Store in Semantic Cache if valid answer was generated
    if generate_answer and ai_answer and not ai_answer.startswith("Error"):
        if use_v2:
            if not is_follow_up and (retrieved_chunks or mode == "sales"):
                cache.store(
                    query_text=clean_query,
                    query_vector=query_vector,
                    user_id=user_id,
                    response=response_payload,
                    lane=mode,
                    tier=user_tier,
                    user_profile=user_profile,
                )
            elif is_follow_up:
                cache.record_bypass("follow_up")
            else:
                cache.record_bypass("empty_retrieval")
        else:
            cache.store(query_vector=query_vector, user_id=user_id, response=response_payload, mode=mode, query_text=query)

    if use_v2 and sf_key and sf_is_leader:
        cache._singleflight.complete(sf_key, result=response_payload)

    return response_payload


def execute_sales_rag_pipeline(
    query: str,
    user_id: Optional[str] = "guest",
    top_k: int = 5,
    generate_answer: bool = True,
    conversation_id: Optional[str] = None,
    user_profile: Optional[Dict[str, Any]] = None,
    chat_history: Optional[List[Dict[str, str]]] = None
) -> Dict[str, Any]:
    """
    Dedicated Sales Pipeline: Soft-consultative relationship guidance
    paired with unowned course and book recommendations and multi-turn memory.
    Supports stateless user_profile and chat_history injection.
    """
    return execute_rag_pipeline(
        query=query,
        user_id=user_id,
        top_k=top_k,
        generate_answer=generate_answer,
        mode="sales",
        conversation_id=conversation_id,
        user_profile=user_profile,
        chat_history=chat_history
    )


