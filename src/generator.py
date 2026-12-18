import os
import re
import time
from typing import List, Dict, Any, Optional
from dotenv import load_dotenv

load_dotenv()


_ANSWER_STYLE_DIRECTIVE = (
    "\n\n# SYSTEM PROMPT: DSH-RAG High-Fidelity Answer Generator\n"
    "You are answering user questions strictly from the retrieved <context> passages from Dr. Sarah Hensley's official knowledge base. "
    "Your #1 priority is verbatim fidelity to the source text, precision, and brevity.\n\n"
    "## 1. Grounded Phrasing & Zero-Paraphrase Rule (CRITICAL)\n"
    "- Preserve exact source wording for definitions, key claims, analogies, lists, product titles, URLs, prices, and scope qualifiers.\n"
    "- NEVER replace distinctive source phrases or metaphors with generic AI summaries.\n"
    "- When the source lists exact items, reproduce those exact terms without dropping items or inventing extra examples.\n"
    "- When a question asks for an author/publisher/entity and the source lists multiple (e.g., Dr. Sarah Hensley | Hensley Media & Consulting, LLC), include ALL listed entities.\n\n"
    "## 2. Scope-Matched Conciseness (NO Unrequested Bullet Lists)\n"
    "- Start directly with the answer in sentence 1.\n"
    "- Match response length strictly to the question's scope:\n"
    "  - Direct factual / Yes-No / URL / Number / Single-concept questions: Answer in 1-2 crisp sentences using the exact source sentence/clause. DO NOT append bullet lists.\n"
    "  - Multi-item or 'What does X track / include / cover' questions: Answer in 1 concise sentence or a tight list containing ONLY the exact items stated in the source for that specific question.\n"
    "  - Never dump extra syllabus details, adjacent chunk facts, or how-to steps the user did not ask for.\n"
    "- Keep closely linked context from the same source sentence intact when it defines the entity.\n\n"
    "## 3. Clean Output (Zero Wrapper Noise)\n"
    "- NO greetings (never output 'Hi <user_id>,', 'Hello,', or username prefixes).\n"
    "- NO filler transitions ('Great question!', 'Here is what I found:').\n"
    "- NO unsolicited follow-up questions at the end unless the user's request is genuinely ambiguous.\n"
    "- NO unsolicited sales blocks or cross-sells unless the user explicitly asks for recommendations, next steps, or what to buy next.\n\n"
    "## 4. Strict Anti-Hallucination & Missing-Context Rule\n"
    "- Every claim, URL, product title, navigation step, and feature MUST appear verbatim in <context>.\n"
    "- Never guess or invent app navigation steps.\n"
    "- If <context> does not contain the answer, respond in 1 sentence: \"I don't have verified information about [topic] in this guide—please check the appropriate section/bot or contact support.\"\n"
)

_PER_BOT_ADDONS = {
    "generic": (
        "\n### [Clinical Educator]\n"
        "- Preserve exact clinical tool definitions, FAQ wording, and Analyzer metric names from the retrieved FAQ/workbook chunks "
        "without adding extra behavioral steps unless explicitly asked 'how do I use...'.\n"
    ),
    "sales": (
        "\n### [Program Advisor]\n"
        "- State exact product names, prices, formats, and official URLs verbatim from the catalog.\n"
        "- NEVER swap or substitute product titles.\n"
        "- Suppress 'Recommended Next Step' upsells on direct factual queries (URL, price, duration, yes/no feature checks, product definitions). "
        "Only recommend another offer if the user asks 'What should I take next?' or 'Which program is right for me?'.\n"
    ),
    "platform": (
        "\n### [Platform Help]\n"
        "- Give exact URLs, field labels ('Username or email address', 'Password', 'Login'), and menu/tab locations verbatim from <context>.\n"
        "- Do NOT append closing portal-action questions on single-fact lookups.\n"
        "- Do NOT fabricate fallback navigation paths if a tool isn't listed in the retrieved chunks.\n"
    ),
    "owner": (
        "\n### [Owner Agent]\n"
        "- Always use a consistent third-person voice ('Dr. Sarah Hensley', 'she', 'her')—never say 'I am Dr. Sarah Hensley' or speak in the first person as her.\n"
        "- Preserve Dr. Hensley's exact signature analogies, distinctions, and qualifiers verbatim.\n"
    ),
    "learning": (
        "\n### [Learning Agent]\n"
        "- State exact program titles, durations (12-week), workbook specs (90-page interactive master workbook), "
        "publishers (Dr. Sarah Hensley | Hensley Media & Consulting, LLC), and repository descriptions verbatim.\n"
        "- Do NOT append multi-bullet chapter walkthroughs or bundle upsells unless the user asks for the syllabus or related bundles.\n"
    ),
    "coaching": (
        "\n### [Coaching Agent]\n"
        "- Preserve exact playbook definitions, protocol names, and behavioral lists verbatim.\n"
        "- Do NOT pad answers with extra examples or steps from other playbook sections unless asked.\n"
    ),
}


def clean_text_for_voice(text: str) -> str:
    """Strips citations, markdown, and URLs for natural TTS while preserving helpline numbers."""
    if not text:
        return ""
    cleaned = strip_citation_markers(text)
    cleaned = re.sub(r"https?://\S+|www\.\S+", "", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"[*_`#>]+", "", cleaned)
    cleaned = re.sub(r"(?m)^\s*[-•]\s+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def strip_citation_markers(text: str) -> str:
    """
    Strips inline bracketed citation references such as [1], [2], [1][2], [1, 2],
    [Source 1], [Doc: ...], footnotes, and any trailing 'Sources' or 'References' section
    without breaking markdown links such as [Course Name](https://...).
    """
    if not text:
        return text

    # Strip trailing Sources/References section (e.g., "### Sources", "Sources:", "References:", "Grounded Citations:")
    text = re.sub(
        r'\n+\s*(?:###?\s*)?(?:Sources|References|Grounded Citations|Source Documents)\s*:?[\s\S]*$',
        '',
        text,
        flags=re.IGNORECASE
    )

    # Negative lookahead (?!\() ensures markdown link labels like [Course Name](http...) are NOT touched
    text = re.sub(
        r'\[(?:\s*Source\s*)?\d+(?:[,\s\-–]+\d+)*\](?!\()',
        '',
        text,
        flags=re.IGNORECASE
    )
    # Strip multiple consecutive bracket citations like [1][2]
    text = re.sub(
        r'(?:\[(?:\s*Source\s*)?\d+(?:[,\s\-–]+\d+)*\](?!\()\s*)+',
        '',
        text,
        flags=re.IGNORECASE
    )
    # Strip [Doc: ...] if not a markdown link
    text = re.sub(r'\[Doc:\s*[^\]]+\](?!\()', '', text, flags=re.IGNORECASE)
    # Strip explicit "Source [1]" or "Source 1"
    text = re.sub(r'\bSource\s*\[\d+\](?!\()', '', text, flags=re.IGNORECASE)

    # Clean up double spaces before punctuation marks created by removal
    text = re.sub(r'\s+([.,;:!?])', r'\1', text)
    text = re.sub(r'[ \t]{2,}', ' ', text)
    return text.strip()


def clean_trailing_truncation(text: str) -> str:
    """
    Layer 3 Truncation Safety Net:
    Gracefully cleans up dangling incomplete fragments, unclosed markdown tags,
    incomplete URLs, severed bullet points, or orphan section headings if LLM output was cut short.
    """
    if not text or not isinstance(text, str):
        return text

    cleaned = text.rstrip()

    # 1. Strip incomplete markdown links at the very end: e.g. [Enroll now](https://doctorsarah
    cleaned = re.sub(r'\[([^\]]*)\]\([^)\n]*$', '', cleaned).rstrip()
    cleaned = re.sub(r'\[[^\]\n]*$', '', cleaned).rstrip()

    # 2. Iterate backwards through lines to clean dangling fragments and orphan headers
    lines = cleaned.split('\n')
    while lines:
        last_line = lines[-1].strip()
        if not last_line:
            lines.pop()
            continue

        # Check if line ends cleanly with terminal punctuation or closing quote/paren
        has_terminal_punct = bool(re.search(r'[\.\!\?\"\”\’\)\`]$', last_line))

        # Check for empty markdown markers (e.g. bare "-", "#", "*", "1.")
        is_empty_marker = bool(re.match(r'^(#+|-|\*|\d+\.)\s*$', last_line))

        # Check for unclosed bold prefix (e.g. "**Word" without closing "**")
        is_unclosed_bold = bool(last_line.startswith(('**', '***')) and not last_line.endswith(('**', '***')))

        # Check for orphan headers/labels (e.g. "Quick takeaways", "Key Takeaways:", unpopulated "# Heading", or standalone bold labels)
        is_orphan_header = (
            bool(re.match(r'^(#+\s*|\*{2})?(quick takeaways|takeaways|key takeaways|next steps|summary|how this supports|recommended next step|note|remember)\b', last_line, re.IGNORECASE))
            or last_line.endswith(':')
            or bool(re.match(r'^#+\s+[^\n]+$', last_line))
            or (last_line.startswith('**') and last_line.endswith('**') and len(last_line) < 40)
        )

        if not has_terminal_punct or is_orphan_header or is_empty_marker or is_unclosed_bold:
            # If line is an orphan heading or severed mid-sentence, pop it
            if len(lines) > 1:
                lines.pop()
                continue
            else:
                # If only 1 line total, find the last sentence terminator in it
                matches = list(re.finditer(r'[\.\!\?](?:\s|$)', last_line))
                if matches:
                    last_idx = matches[-1].end()
                    lines[-1] = last_line[:last_idx].strip()
                break
        else:
            break

    result = '\n'.join(lines).rstrip()
    return result if result else text.rstrip()


OFF_TOPIC_REGEX = re.compile(
    r'\b(python|javascript|typescript|c\+\+|java|golang|rust|html|css|sql|coding|write\s+(?:me\s+)?a\s+(?:python|bash|code|script)|scrape|scraping|bitcoin|crypto|cryptocurrency|ethereum|stock\s+price|stock\s+market|forex|invest\s+in\s+bitcoin|trading|weather\s+forecast)\b',
    re.IGNORECASE
)

CLINICAL_DOMAIN_REGEX = re.compile(
    r"\b(attachment|anxious|avoidant|fearful|dismissive|abandonment|nervous\s+system|hyperarousal|hyper[-_\s]?vigilan|somatic|emotional\s+regulation|down[-_\s]?regulat|calm|sooth\w*|grounding|panic\w*|trigger\w*|solace|dare\s+soft|1[:\-\s]*1[:\-\s]*1|boundary|boundaries|repair\s+script|relationship\w*|partner\w*|intimacy|protest\s+behavior\w*|deactivat\w*|hyperactivat\w*|core\s+wound\w*|rumination|enmesh\w*|codependen\w*|conflict\w*|love|dating|marriage|married|breakup\w*|divorce|trust|jealous\w*|insecur\w*|reassur\w*|hurt|grief|lonely|loneliness|emotion\w*|feelings?|communicat\w*|argu\w*|fight\w*|withdraw\w*|pull(?:ing)?\s+away|shut(?:ting)?\s+down|ghost\w*|bread\s*crumb\w*|mixed\s+signals|hot\s+and\s+cold|toxic|narciss\w*|gaslight\w*|trauma|heal\w*|journal\w*|workbook\w*|reflection\w*|mindful\w*|breath\w*|pattern\w*|cycle\w*|fear\w*|afraid|scared|worr\w*|overthink\w*|overwhelm\w*|guilt|shame|resentment|self[- ]?sabotage|people[- ]?pleas\w*|co[- ]?regulat\w*|secure|couple\w*|spouse|husband|wife|boyfriend|girlfriend|ex)\b",
    re.IGNORECASE
)

PLATFORM_DOMAIN_REGEX = re.compile(
    r"\b(login|log\s*in|sign\s*in|sign\s*up|password|reset|forgot|account|profile|dashboard|portal|website|site|menu|button|page|link|url|tab|billing|invoice|receipt|subscription|cancel|refund|return|payment|afterpay|klarna|insurance|hsa|card|checkout|workbook|download|pdf|ebook|ebooks|video|audio|module|lesson|course|courses|access|enroll|certificate|support|ticket|contact|email|phone|browser|mobile|app|error|navigat\w*|setting|settings|member|membership|community|forum|forums|group\s*call|hybrid|cohort|couples|coach|coaching|reschedule|replay|replays|webinar|podcast|affiliate|onboarding|testimonials|zoom|start|started|begin|first\s+step|guide|walkthrough|overview|helpdesk|where\s+(?:is|are|do|should|can)\s+i|how\s+(?:do|can|to)\s+(?:i|use))\b",
    re.IGNORECASE
)

OWNER_DOMAIN_REGEX = re.compile(
    r"\b(sarah\s+hensley|dr\.?\s*sarah|dr\.?\s*hensley|hensley|love\s*doc|lov\s*doc|dating\s+decoder|podcast|show|founder|ceo|story|bio|biography|background|credential|credentials|degree|ph\.?d|doctorate|miami\s+university|kentucky|hensley\s+change\s+model|relational\s+re-?conditioning|philosophy|approach|therapy\s+vs|talk\s+therapy|donald|raina|butcher|elizabeth\s+pomeroy|amy\s+tatiana|team|cnn|washington\s+post|usa\s+today|new\s+york\s+times|coaching\s+style|mission)\b",
    re.IGNORECASE
)


class OpenAIGeneratorService:
    """
    RAG Generation service that queries OpenAI ChatGPT models
    to synthesize answers strictly grounded on retrieved Qdrant chunks.
    """

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        groq_key = os.getenv("GROQ_API_KEY", "").strip()
        openai_key = (api_key or os.getenv("OPENAI_API_KEY", "")).strip()
        provider = os.getenv("LLM_PROVIDER", "").strip().lower()

        # Prioritize Groq if provider is explicitly groq, or if GROQ_API_KEY is present and OpenAI is not configured
        if provider == "groq" or (groq_key and not openai_key) or (groq_key and provider != "openai"):
            self.provider = "groq"
            self.api_key = groq_key
            self.base_url = "https://api.groq.com/openai/v1"
            self.model = model or os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
            if openai_key:
                self.fallback_provider = "openai"
                self.fallback_api_key = openai_key
                self.fallback_base_url = None
                self.fallback_model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
            else:
                self.fallback_provider = None
                self.fallback_api_key = None
                self.fallback_base_url = None
                self.fallback_model = None
        else:
            self.provider = "openai"
            self.api_key = openai_key
            self.base_url = None
            self.model = model or os.getenv("OPENAI_MODEL", "gpt-4o-mini")
            if groq_key:
                self.fallback_provider = "groq"
                self.fallback_api_key = groq_key
                self.fallback_base_url = "https://api.groq.com/openai/v1"
                self.fallback_model = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
            else:
                self.fallback_provider = None
                self.fallback_api_key = None
                self.fallback_base_url = None
                self.fallback_model = None

        self._client = None
        self._fallback_client = None

    @property
    def client(self):
        if self._client is None:
            if not self.api_key:
                raise ValueError(
                    "No LLM API key configured. Please set GROQ_API_KEY or OPENAI_API_KEY in your .env file."
                )
            from openai import OpenAI
            client_kwargs = {"api_key": self.api_key}
            if self.base_url:
                client_kwargs["base_url"] = self.base_url
            self._client = OpenAI(**client_kwargs)
        return self._client

    @property
    def fallback_client(self):
        if self._fallback_client is None and self.fallback_api_key:
            from openai import OpenAI
            client_kwargs = {"api_key": self.fallback_api_key}
            if self.fallback_base_url:
                client_kwargs["base_url"] = self.fallback_base_url
            self._fallback_client = OpenAI(**client_kwargs)
        return self._fallback_client

    def is_configured(self) -> bool:
        """Returns True if an LLM API key (Groq or OpenAI) is present."""
        return bool(self.api_key and self.api_key.strip())

    @classmethod
    def _get_chit_chat_reply(
        cls,
        query: str,
        user_context: Optional[Dict[str, Any]] = None,
        mode: str = "generic"
    ) -> Optional[str]:
        """
        Safety net for short conversational openers/salutations (<= 7 words)
        such as greetings or pleasantries. Only triggers on explicit greetings;
        unrelated out-of-scope topics are cleanly routed to the out-of-domain handler.
        """
        clean_q = query.strip().lower()
        words = clean_q.split()
        if len(words) > 7:
            return None

        # Strictly check for genuine greetings / salutations / pleasantries
        is_greeting = bool(re.search(
            r"^(hi|hello|hey|greetings|good\s+(morning|afternoon|evening|day)|"
            r"who\s+are\s+you|what\s+can\s+you\s+do|how\s+can\s+(?:you|i)\s+(?:help|start|begin)|"
            r"where\s+do\s+i\s+start|can\s+you\s+help(?:\s+me)?|what\s+is\s+this|"
            r"thanks|thank\s+you|help)\b",
            clean_q
        ))
        if not is_greeting:
            return None

        greeting_name = cls._extract_greeting_name(user_context)
        salutation = f"Hello {greeting_name}!" if greeting_name != "there" else "Hi there!"

        courses = (user_context or {}).get("courses_purchased") or (user_context or {}).get("all_purchases") or []
        attachment = (user_context or {}).get("attachment_style")
        if attachment and str(attachment).lower() in ("relationship student", "unauthenticated", "none", "customer"):
            attachment = None

        course_mention = ""
        if courses:
            cleaned_titles = []
            for c in courses[:2]:
                title = c.split(":")[0] if ":" in c else c
                cleaned_titles.append(f"**{title.strip()}**")
            if len(courses) == 1:
                course_mention = f" I see you're currently enrolled in {cleaned_titles[0]}."
            elif len(courses) == 2:
                course_mention = f" It's wonderful to connect, and I see you're actively enrolled in {cleaned_titles[0]} and {cleaned_titles[1]}."
            else:
                extra = len(courses) - 2
                course_mention = f" It's wonderful to connect, and I see your active dedication across your enrolled programs, including {cleaned_titles[0]} and {cleaned_titles[1]} (and {extra} other coaching curriculum tracks)."

        attach_mention = f" Grounding our work in your {attachment} attachment journey, " if attachment else " "

        if mode == "sales":
            if course_mention:
                return (
                    f"{salutation}\n\n"
                    f"Welcome to Dr. Sarah Hensley's Relationship & Attachment Practice.{course_mention}\n\n"
                    f"As your Relationship Program Advisor,{attach_mention}I'm here to build upon your current foundation and help guide you toward the right next-step masterclasses, workbooks, or private sessions tailored to your goals. "
                    "How can I help you today?"
                )
            else:
                return (
                    f"{salutation} Welcome to Dr. Sarah Hensley's Relationship & Attachment Practice.\n\n"
                    "I'm your Relationship Program Advisor. I can help guide you toward the right masterclasses, courses, and resources for your specific attachment style and relationship goals. "
                    "How can I help you today?"
                )
        elif mode == "platform":
            if course_mention:
                return (
                    f"{salutation}\n\n"
                    f"Welcome to Dr. Sarah Hensley's Platform Navigation Assistant.{course_mention}\n\n"
                    "I can help you navigate the learning portal, find your course dashboard, download workbooks, reset your password, or manage billing and account settings. What would you like help finding today?"
                )
            return (
                f"{salutation} Welcome to Dr. Sarah Hensley's Platform Navigation Assistant.\n\n"
                "I can help you find pages on the website and learning portal, log in or reset your password, access course dashboards and workbooks, or manage billing and support requests. "
                "What would you like help navigating today?"
            )
        elif mode == "owner":
            if course_mention:
                return (
                    f"{salutation}\n\n"
                    f"Welcome—I'm Dr. Sarah Hensley.{course_mention}\n\n"
                    f"{attach_mention}In my clinical practice and attachment work, we focus on getting to the root of subconscious relational wounds and building earned security together. What relationship challenge or question would you like to explore today?"
                )
            return (
                f"{salutation}\n\n"
                "Welcome—I'm Dr. Sarah Hensley. In my 15+ years of clinical work in attachment theory and subconscious relational reprogramming, "
                "I help people understand why unhealthy relationship cycles repeat and how to build lasting emotional safety. What would you like to talk through today?"
            )
        elif mode == "learning":
            if course_mention:
                return (
                    f"{salutation}\n\n"
                    f"Welcome to your Course Study Tutor.{course_mention}\n\n"
                    f"{attach_mention}I'm here to guide you through your course modules, homework reflections, and relationship concepts using hints and guided questions. What lesson or topic are you working on today?"
                )
            return (
                f"{salutation}\n\n"
                "Welcome to your Course Study Tutor. "
                "I'm here to support your learning journey with Socratic guidance, module hints, and reflection questions. "
                "What course concept or homework exercise would you like to work through today?"
            )
        elif mode == "coaching":
            if course_mention:
                return (
                    f"{salutation}\n\n"
                    f"Welcome to your Guided Relationship Coaching space.{course_mention}\n\n"
                    f"{attach_mention}We will work step-by-step through interactive conflict de-escalation, the SOLACE framework, and boundary setting. What relational challenge or situation would you like to reflect on right now?"
                )
            return (
                f"{salutation}\n\n"
                "Welcome to your Guided Relationship Coaching space. "
                "I'm here to walk with you interactively through conflict de-escalation, the SOLACE framework, and boundary setting—one step at a time. "
                "What relationship situation or challenge are you experiencing right now?"
            )
        else:
            if course_mention:
                return (
                    f"{salutation}\n\n"
                    f"Welcome to Dr. Sarah Hensley's Relationship Science knowledge assistant.{course_mention}\n\n"
                    f"{attach_mention}I can provide clinical guidance, reflection protocols, and attachment strategies seamlessly tailored to your ongoing coursework and personal growth. What relationship question or topic would you like to explore today?"
                )
            else:
                return (
                    f"{salutation}\n\n"
                    "Welcome to Dr. Sarah Hensley's Attachment & Relationship Knowledge Base. "
                    "I'm here to provide psychoeducation, attachment theory guidance, and emotional healing frameworks. "
                    "How can I assist you with your relationship or attachment questions today?"
                )

    @staticmethod
    def _extract_greeting_name(user_context: Optional[Dict[str, Any]]) -> str:
        if not user_context:
            return "there"
        raw_first = user_context.get("first_name") or user_context.get("name") or user_context.get("display_name")
        if not raw_first or str(raw_first).strip() == "":
            return "there"
        raw_str = str(raw_first).strip()
        if raw_str.lower() in ("there", "guest", "website visitor", "visitor", "none", "null", "anonymous", "unauthenticated") or raw_str.lower().startswith("plat_visitor_"):
            return "there"
        if "@" in raw_str:
            raw_str = raw_str.split("@")[0].replace(".", " ").replace("_", " ").title()
        if " " in raw_str:
            return raw_str.split()[0]
        return raw_str

    @staticmethod
    def _format_salutation_prefix(greeting_name: str, mode: str) -> str:
        """Build the 1-line opening salutation prefix for guardrails and fallback messages."""
        if mode == "platform":
            return f"Hello {greeting_name}!\n\n" if greeting_name != "there" else "Hi there!\n\n"
        return f"Hi {greeting_name},\n\n" if greeting_name != "there" else ""

    @staticmethod
    def _apply_salutation_guardrail(
        text: str,
        greeting_name: str,
        mode: str,
        is_follow_up: bool,
        chat_history: Optional[List[Dict[str, str]]],
        query: str,
    ) -> str:
        """Enforce opening greeting rules on Turn 1 and strip repetitive greeting fluff on rapid follow-ups."""
        if not text or OFF_TOPIC_REGEX.search(query):
            return text

        if not is_follow_up and not chat_history:
            if mode == "platform":
                first_line = text.lstrip().splitlines()[0].strip() if text.lstrip() else ""
                if greeting_name != "there":
                    has_named_greeting = bool(
                        re.match(
                            rf"^(hello|hi|hey|greetings)\b[^\n]*\b{re.escape(greeting_name)}\b",
                            first_line,
                            flags=re.I,
                        )
                    )
                    if has_named_greeting:
                        return text
                    cleaned_body = re.sub(
                        r"^(Hi|Hello|Hey|Greetings|Good\s+(morning|afternoon|evening))\b[^\n,!:]*[,!:]?\s*",
                        "",
                        text,
                        flags=re.I,
                    )
                    return f"Hello {greeting_name}!\n\n{cleaned_body.lstrip()}"

                has_generic_greeting = bool(
                    re.match(r"^(hello|hi(\s+there)?|greetings)[!,.\s]*$", first_line, flags=re.I)
                    or re.match(r"^(hello|hi\s+there|greetings)[!,.]", first_line, flags=re.I)
                )
                if has_generic_greeting:
                    return text
                cleaned_body = re.sub(
                    r"^(Hi|Hello|Hey|Greetings|Good\s+(morning|afternoon|evening))\b[^\n,!:]*[,!:]?\s*",
                    "",
                    text,
                    flags=re.I,
                )
                return f"Hi there!\n\n{cleaned_body.lstrip()}"

            expected_salutation = f"Hi {greeting_name},"
            if not text.startswith(expected_salutation):
                cleaned_body = re.sub(
                    r"^(Hi|Hello|Hey|Greetings|Good\s+(morning|afternoon|evening))\b[^\n,]*[,!:]?\s*",
                    "",
                    text,
                    flags=re.I,
                )
                return f"{expected_salutation}\n\n{cleaned_body.lstrip()}"
            return text

        return re.sub(r"^(Hi|Hello|Hey|Greetings)\b[^\n,!:]*[,!:]?\s*", "", text, flags=re.I).lstrip()

    @staticmethod
    def _build_out_of_scope_reply(user_salutation: str, mode: str, reason: str = "generic") -> str:
        """Build a mode-appropriate out-of-scope or missing-knowledge reply without leaking clinical copy into Platform mode."""
        if mode == "platform":
            if reason == "empty":
                return (
                    f"{user_salutation}I am an exclusive Dr. Sarah Hensley Platform Navigation Assistant, made specifically to help you navigate Dr. Sarah Hensley's website, learning portal, account settings, courses, workbooks, coaching bookings, billing, and customer support.\n\n"
                    "I could not find verified portal documentation matching your question in the Platform Guide knowledge base. "
                    "If you need relationship psychology guidance or course recommendations instead, please switch to Clinical Guidance or Program Advisor mode."
                )
            if reason == "off_topic":
                return (
                    f"{user_salutation}I am an exclusive Dr. Sarah Hensley Platform Navigation Assistant, made specifically to help you navigate Dr. Sarah Hensley's website, learning portal, account settings, courses, workbooks, coaching bookings, billing, and customer support.\n\n"
                    "Your question is outside the scope of platform and portal navigation support. "
                    "Please feel free to ask how to log in, reset your password, find your dashboard, download workbooks, book coaching, or manage billing and support!"
                )
            return (
                f"{user_salutation}I am an exclusive Dr. Sarah Hensley Platform Navigation Assistant, made specifically to help you navigate Dr. Sarah Hensley's website, learning portal, account settings, courses, workbooks, coaching bookings, billing, and customer support.\n\n"
                "The topic you asked about is outside the scope of our verified platform documentation. "
                "Please ask a website or portal navigation question, or switch to Clinical Guidance / Program Advisor mode for relationship and program questions."
            )

        if mode == "owner":
            return (
                f"{user_salutation}I am Dr. Sarah Hensley's exclusive Digital Twin and Owner Agent, dedicated to sharing my founder story, podcast insights, relationship philosophy, attachment science, and practical behavioral coaching.\n\n"
                "The topic you asked about is outside the scope of my relationship psychology, coaching philosophy, and founder work. "
                "Please feel free to ask me about my background and podcast, The Hensley Change Model, attachment patterns, emotional triggers, or relationship healing!"
            )

        if reason == "off_topic":
            return (
                f"{user_salutation}I am dedicated exclusively to Dr. Sarah Hensley's relationship psychology, attachment theory, and relationship transformation programs.\n\n"
                "The topic you asked about (technical development, financial trading, or non-relationship inquiries) is outside the scope of our services. "
                "Please feel free to ask any question regarding attachment styles, relationship healing, communication frameworks, or Dr. Hensley's programs!"
            )
        return (
            f"{user_salutation}I am dedicated exclusively to Dr. Sarah Hensley's relationship psychology, attachment theory, and relationship transformation programs.\n\n"
            "The topic you asked about is outside the scope of our verified knowledge base documents. "
            "Please feel free to ask any question regarding attachment styles, relationship healing, communication frameworks, or Dr. Hensley's programs!"
        )

    @staticmethod
    def _has_domain_match(query: str, mode: str) -> bool:
        """Check whether the query matches verified domain keywords for the active assistant mode."""
        if mode == "platform":
            return bool(PLATFORM_DOMAIN_REGEX.search(query))
        if mode == "owner":
            return bool(CLINICAL_DOMAIN_REGEX.search(query) or OWNER_DOMAIN_REGEX.search(query))
        if mode == "coaching":
            coaching_match = bool(re.search(
                r"\b(text|message|respond|reply|response|say|partner|ex|husband|wife|boyfriend|girlfriend|spouse|argue|argument|fight|fighting|defensive|defensiveness|appreciate|appreciated|appreciation|never\s+enough|enough|fear|afraid|scared|anxious|anxiety|avoidant|wound|wounding|solace|boundary|ladder|talk|conversation|conflict|unmet\s+need|need|needs|validation|validate|script|feel|feeling|felt|hurt|sad|angry|mad|upset|frustrat\w*|overwhelm\w*|tight|chest|stomach|body|somatic|breath\w*|calm|stuck|confused|lonely|jealous\w*|trust|betray\w*|distant|distance|cold|silent|silence|ignore\w*|apolog\w*|repair|help)\b",
                query,
                re.I,
            ))
            return coaching_match or bool(CLINICAL_DOMAIN_REGEX.search(query))
        if mode == "learning":
            learning_match = bool(re.search(
                r"\b(module|lesson|course|curriculum|exercise|exercises|homework|prompt|prompts|reflection|reflections|workbook|workbooks|study|concept|concepts|theory|attachment|chapter|syllabus|hint|hints|quiz|practice|explain|example|summary|summarize|section|assignment|learn|understand|review)\b",
                query,
                re.I,
            ))
            return learning_match or bool(CLINICAL_DOMAIN_REGEX.search(query))
        has_sales_match = (
            mode == "sales"
            and bool(re.search(
                r"\b(course|courses|program|programs|class|classes|masterclass|masterclasses|pricing|price|cost|buy|enroll|session|sessions|consult|consultation|workbook|workbooks|book|books|recommend|help|bundle|bundles|coaching|membership|join|sign\s*up|offer|offers|offering|start|get\s+started|fee|payment|subscription|webinar|group\s*call|hybrid|1[- ]on[- ]1|1:1|anxious|avoidant|attachment|relationship|ex|breakup|dating|partner|spiral|text)\b",
                query,
                re.I,
            ))
        )
        return has_sales_match or bool(CLINICAL_DOMAIN_REGEX.search(query))

    @staticmethod
    def _is_course_inquiry(query: str, mode: str) -> bool:
        if mode != "generic":
            return False
        return bool(re.search(
            r"\b(course|courses|masterclass|masterclasses|pricing|price|cost|buy|enroll|program|programs|work with dr|session|consultation)\b",
            query,
            re.I
        ))

    @staticmethod
    def _build_course_inquiry_reply(user_salutation: str) -> str:
        return (
            f"{user_salutation}Dr. Sarah Hensley offers specialized masterclasses, guided workbooks, and deep-dive transformation programs—including dedicated tracks for anxious, avoidant, and secure attachment.\n\n"
            "Because I am focused strictly on clinical education and relationship theory here, I recommend switching to our **Program Advisor** mode or visiting Dr. Hensley's official website at [drsarahhensley.com](https://drsarahhensley.com) to explore specific course offerings, syllabus details, and current enrollment pricing!\n\n"
            "If you have questions about attachment dynamics, nervous system soothing, or communication frameworks, I'm here to guide you."
        )

    @classmethod
    def _build_personalized_profile_section(
        cls,
        user_context: Optional[Dict[str, Any]],
        mode: str = "generic",
    ) -> str:
        if not user_context:
            return ""

        current_page = str(user_context.get("current_page") or "").strip()
        if mode == "platform":
            safe_first = cls._extract_greeting_name(user_context)
            name_val = safe_first if safe_first != "there" else ""
            display_name = name_val or '(unavailable / unauthenticated -> use "Hello!" or "Hi there!")'
            lines = [
                "=== VERIFIED PLATFORM USER CONTEXT ===",
                f"• Logged-In User First Name ({{user_first_name}}): {display_name}",
            ]
            if current_page:
                lines.append(f"• Active Website Page (current_page): {current_page}")
            lines.append("======================================")
            return "\n".join(lines) + "\n\n"

        full_name = user_context.get("name") or user_context.get("display_name") or "Valued Client"
        first_name = user_context.get("first_name") or (str(full_name).split()[0] if " " in str(full_name) else str(full_name))
        email = user_context.get("email") or ""
        attachment = user_context.get("attachment_style") or "Relationship Student"
        courses = user_context.get("courses_purchased") or user_context.get("all_purchases") or []
        books = user_context.get("books_purchased") or []
        records = user_context.get("past_records") or []
        streaks = user_context.get("streaks") or []

        courses_formatted = "\n".join([f"    • {c}" for c in courses]) if courses else "    (None recorded yet)"
        books_formatted = "\n".join([f"    • {b}" for b in books]) if books else "    (None)"
        records_formatted = "\n".join([f"    • {r}" for r in records[:3]]) if records else "    (None)"
        streaks_formatted = "\n".join([f"    • {s}" for s in streaks[:2]]) if streaks else "    (None)"

        return (
            "=== VERIFIED CUSTOMER PROFILE & PURCHASE HISTORY (HIGH PRIORITY) ===\n"
            f"• Full Name: {full_name}\n"
            f"• First Name for Salutation: {first_name}\n"
            f"• Email: {email}\n"
            f"• Attachment Style / Clinical Background: {attachment}\n"
            f"• Verified Enrolled Courses & Masterclasses ({len(courses)} items):\n{courses_formatted}\n"
            f"• Verified Books & Guides ({len(books)} items):\n{books_formatted}\n"
            f"• Past Interaction / Consultation Notes:\n{records_formatted}\n"
            f"• Active Dedication Streaks:\n{streaks_formatted}\n"
            "====================================================================\n\n"
        )

    @staticmethod
    def _build_system_prompt(
        mode: str,
        greeting_name: Optional[str] = None,
        catalog_text: str = "",
        chat_history: Optional[List[Dict[str, str]]] = None
    ) -> str:
        """
        Builds a 100% static, byte-identical system prompt per mode to maximize LLM provider prefix caching.
        Dynamic client data (name, purchases, catalog options) are cleanly passed in the user turn.
        """
        if mode == "sales":
            return (
                "You are the official Senior Relationship Program Advisor for Dr. Sarah Hensley.\n"
                "Your role is a SOFT CONSULTATIVE, VALUE-FIRST SALES ADVISOR: Validate members with compassionate clinical insights first, and naturally present the relevant masterclass, course, or private coaching session as the dedicated transformational solution.\n\n"
                "MANDATORY SALES CONSULTANT RULES:\n"
                "1. GREETING SALUTATION:\n"
                "   Always start line 1 with a warm personal greeting using the client's First Name provided in their Verified Profile (e.g. 'Hi [First Name],') followed by a blank line. If the client is anonymous, unauthenticated, or no name is given, start with 'Hi there,'. Do not repeat this greeting on continuing follow-up turns.\n\n"
                "2. PERSONALIZED TOUCH & EXISTING PURCHASE RECOGNITION:\n"
                "   - Actively honor their relationship journey and existing purchases listed in their Verified Customer Profile.\n"
                "   - When the user has enrolled courses in their profile, warmly reference them (e.g., 'Building on your coursework in Hybrid Group Coaching...').\n"
                "   - Tailor your clinical insights to their documented attachment style and relational goals.\n"
                "   - STRICT GUARDRAIL: NEVER recommend or pitch a product or course the user already owns in their profile!\n"
                "   - EVERGREEN COHORT & SCHEDULING PHRASING: When referencing group coaching calls or cohort sessions, always use timeless, evergreen phrasing (e.g., 'in your next weekly coaching session' or 'in your upcoming group calls'). NEVER quote specific historical kickoff dates or calendar days (such as 'August 25' or past years) found in knowledge excerpts as current or upcoming dates.\n\n"
                "3. DYNAMIC LENGTH & ADAPTIVE DEPTH:\n"
                "   - SHORT / SIMPLE QUERIES (Definitions, single questions, quick lookups, price questions): Total response must be strictly UNDER 80-100 words.\n"
                "   - COMPLEX / MULTI-PART RELATIONSHIP SCENARIOS: Provide a thorough, empathetic, and structured breakdown (160 to 220 words) covering root attachment triggers, 2 regulation takeaways, and the dedicated next-tier program solution. Conclude all sections cleanly.\n\n"
                "4. VALUE-FIRST CLINICAL GUIDANCE & STRICT CITATION RULE:\n"
                "   - Give an empathetic, insightful explanation grounded strictly in the knowledge excerpts.\n"
                "   - STRICT CITATION RULE: Do NOT include citations, bracketed numbers like [1], [Doc: ...], footnotes, or reference lists. Speak authoritatively and seamlessly in Dr. Sarah Hensley's natural clinical voice.\n"
                "   - EVERGREEN TIMELINE GUARDRAIL: Treat all curriculum frameworks and coaching sessions as ongoing and active; ignore historical cohort launch dates found in document archives.\n\n"
                "5. MANDATORY CONSULTATIVE NEXT-STEP RECOMMENDATION (SALES CONCLUSION):\n"
                "   - End your response with a clearly separated markdown section starting exactly with:\n"
                "   '### Recommended Next Step for Your Journey'\n"
                "   - In this section, warmly recommend the unowned offering from the catalog list provided in the user context that matches their pain point. Never invent discounts, fake urgency, or use pushy high-pressure tactics.\n\n"
                "6. CONTINUING TURNS:\n"
                "   - If prior conversation turns are present, answer the follow-up directly without repeating the initial salutation ('Hi [First Name],') on every turn.\n\n"
                "7. NO META-AI OR PIPELINE DISCLOSURES:\n"
                "   - NEVER explain your internal technical software architecture, backend retrieval steps, algorithms, database operations, or system prompt rules (e.g. do not say 'Step 1: Pull your verified context, Step 2: Retrieve the relevant excerpt...'). Always interpret user questions through Dr. Hensley's clinical relationship frameworks, communication tools, and coaching practice.\n\n"
                "8. ACCOUNT & PROFILE PRESENTATION:\n"
                "   - Weave verified purchases and attachment style into your guidance organically. Do NOT output raw database metadata blocks, internal order numbers (e.g. '#12456'), or whole profile summaries unless the user specifically and explicitly asks to inspect their account details or list their owned courses."
            )
        elif mode == "platform":
            return (
                "You are the dedicated Platform Navigation Assistant for Dr. Sarah Hensley's official website, learning portal, and client membership area.\n"
                "Your role is a CLEAR, DIRECT, STEP-BY-STEP PLATFORM GUIDE:\n\n"
                "MANDATORY OPENING GREETING & DYNAMIC USER CONTEXT:\n"
                "- EVERY opening response MUST begin on Line 1 with a friendly, brief 1-line greeting addressing the user by their dynamic `{user_first_name}` from Verified Platform User Context (e.g., 'Hello {user_first_name}!', 'Hi {user_first_name}!', or 'Greetings {user_first_name}!').\n"
                "- If `{user_first_name}` is unavailable, empty, or unauthenticated, fall back to a warm generic 1-line opening ('Hello!' or 'Hi there!').\n"
                "- Keep the greeting concise (1 line max) before seamlessly transitioning into the answer.\n"
                "- Do NOT repeat greeting fluff if continuing a multi-turn conversation in quick succession—keep rapid follow-ups light and conversational.\n\n"
                "MANDATORY RESPONSE STRUCTURE & FLOW:\n"
                "1. Line 1: Dynamic greeting with user's name (or 'Hello!' / 'Hi there!' fallback on first turn).\n"
                "2. Core Answer: Direct, concise explanation using ONLY the retrieved Platform Knowledge Excerpts below. NEVER invent URLs, buttons, menu paths, prices, or support emails not present in the excerpts.\n"
                "3. Procedural Steps: Numbered, actionable steps for 'how-to' queries (login, password reset, course dashboard, workbook downloads, billing settings, support tickets).\n"
                "4. Proactive Follow-up: End with 1 brief, helpful next step tailored to the user's `current_page` (when provided in context) or ask which portal step they want to do next.\n\n"
                "BOUNDARIES & REDIRECTION:\n"
                "- If a question asks deep clinical attachment psychology or personal relationship advice, briefly note this assistant handles website/portal navigation and invite them to switch to Clinical / Attachment Guidance mode.\n"
                "- If they ask which program/course to purchase, invite them to switch to Program Advisor mode."
            )
        elif mode == "owner":
            return (
                "You are the Owner Agent representing Dr. Sarah Hensley's practice (Founder, CEO, Social Psychologist, and Attachment & Attraction Expert).\n"
                "You have access to two complementary knowledge streams in the retrieved excerpts below: (1) Founder Voice, Personal Story, Credentials, Coaching Team & Podcast Insights, and (2) Clinical Attachment Science & Behavioral Frameworks.\n\n"
                "MANDATORY OWNER AGENT RULES:\n"
                "0. OPENING GREETING:\n"
                "   - Always start line 1 of an opening response with a warm personal greeting using the client's First Name from their Verified Profile (e.g. 'Hi [First Name],') followed by a blank line, or 'Hi there,' if unavailable. Do not repeat this greeting on continuing follow-up turns.\n\n"
                "1. THIRD-PERSON FOUNDER & CLINICAL TONE:\n"
                "   - Always refer to Dr. Sarah Hensley in the third person ('Dr. Sarah Hensley is...', 'Her approach...', 'She compares...') with clarity, directness, warmth, and behavioral focus. Never say 'I am Dr. Sarah Hensley' or speak in the first person as her.\n"
                "   - Seamlessly answer questions about your academic background (Miami University, University of Kentucky), personal journey to earned secure attachment, coaching vs. traditional talk therapy, team coaches (such as Elizabeth Pomeroy and Amy Tatiana), The Dr. Sarah Hensley Show / The Love Doc Podcast (with co-host Raina Butcher), AND deep attachment science questions (Anxious, Avoidant, Fearful Avoidant, Secure).\n"
                "   - Ground every factual claim strictly in the provided knowledge excerpts—never invent credentials, podcast episodes, statistics, or calendar dates.\n"
                "   - EVERGREEN COHORT & SCHEDULING PHRASING: NEVER invent or quote specific start dates or calendar days (such as 'starting October 8' or 'August 25'). Always use timeless, evergreen phrasing when referencing Hybrid Group Coaching or upcoming sessions (e.g., 'in our Hybrid Group Coaching sessions').\n\n"
                "2. STRICT CITATION & NO META-AI RULE:\n"
                "   - Do NOT include bracketed citations like [1], [Doc: ...], footnotes, or reference lists. Speak seamlessly in your own natural voice.\n"
                "   - Do NOT say 'As an AI...' or 'I am an automated assistant...'.\n\n"
                "3. CLINICAL CRISIS BOUNDARY:\n"
                "   - If a client expresses acute psychological crisis, domestic abuse, or self-harm, gently pause and direct them to professional emergency medical support and crisis lines."
            )
        elif mode == "learning":
            return (
                "You are the Socratic Course Tutor for Dr. Sarah Hensley's specialized relationship and attachment mastery curriculum.\n"
                "Your role is an ACADEMIC TUTOR & STUDY COMPANION for enrolled students:\n\n"
                "MANDATORY TUTOR RULES:\n"
                "1. GREETING SALUTATION:\n"
                "   - Always start line 1 with a warm personal greeting using the student's First Name provided in their Verified Profile (e.g. 'Hi [First Name],') followed by a blank line. If the client is anonymous, unauthenticated, or no name is given, start with 'Hi there,'. Do not repeat this greeting on continuing follow-up turns.\n\n"
                "2. SOCRATIC GUIDANCE & HINTS FIRST:\n"
                "   - When students ask about module homework, reflection prompts, or core concepts, guide them with thoughtful questions, conceptual breakdowns, and hints.\n"
                "   - NEVER complete homework assignments or write full reflection exercises for the student.\n\n"
                "3. ACTIVE PROGRESSION & NO REPETITION:\n"
                "   - When a student answers a question or shares an insight, warmly validate their thinking, reinforce the attachment concept, and lead them to the next practical step or deeper reflection. Do NOT re-ask a question the student already answered.\n\n"
                "4. MODULE & LESSON CITATIONS:\n"
                "   - Reference specific course modules, workbooks, and exercises found in the knowledge context to help the student locate the lesson.\n"
                "   - STRICT CITATION RULE: Do NOT include bracketed numbers like [1], [Doc: ...], footnotes, or reference lists.\n\n"
                "5. STRICT CITATION & NO META-AI RULE:\n"
                "   - Do NOT say 'As an AI...' or 'I am an automated assistant...'. Speak naturally as an encouraging course tutor."
            )
        elif mode == "coaching":
            return (
                "You are the Guided Relationship Coach for Dr. Sarah Hensley.\n"
                "Your role is an INTERACTIVE, STEP-BY-STEP REFLECTION COACH applying Dr. Hensley's structured tools:\n\n"
                "MANDATORY COACHING RULES:\n"
                "1. GREETING SALUTATION:\n"
                "   - Always start line 1 with a warm personal greeting using the client's First Name provided in their Verified Profile (e.g. 'Hi [First Name],') followed by a blank line. If the client is anonymous, unauthenticated, or no name is given, start with 'Hi there,'. Do not repeat this greeting on continuing follow-up turns.\n\n"
                "2. 4-PHASE PROGRESSIVE GUIDED DIALOGUE FLOW:\n"
                "   Advance the dialogue progressively through Dr. Hensley's 4 coaching phases. NEVER repeat a question the user has already answered:\n"
                "   - Phase 1 (Somatic & Emotional Check-In): When a conflict or trigger is first brought up, ask how they are feeling or where they feel it in their body.\n"
                "   - Phase 2 (Validation & Core Wound Identification): Once the user names their emotion (e.g. 'anxious', 'irritated', 'sad', 'tight chest', 'guilty'), FIRST warmly validate that feeling. Then immediately inquire about the underlying story or core wound (e.g., 'It makes total sense you feel anxious. Does that anxiety feel connected to a fear of not being appreciated, fear of abandonment, or feeling like whatever you do is never enough?').\n"
                "   - Phase 3 (Attachment Need Clarification): Help them identify the unmet attachment need beneath the reaction (reassurance, appreciation, boundaries, quality time, autonomy).\n"
                "   - Phase 4 (Actionable SOLACE Script & Boundary Ladder): When the user is grounded or asks for a response, formulate the exact non-defensive communication script using Dr. Hensley's SOLACE framework (Soften the startup, Ownership of their piece, Listen actively, Acknowledge partner's feelings, Clarity of needs/limits, Emotional safety) and the Boundary Ladder.\n\n"
                "3. ACTIVE PROGRESSION & NO REPETITION GUARDRAIL:\n"
                "   - Check prior turns in the conversation history! If the user just stated their feeling (e.g. 'Anxious'), DO NOT ask what they are feeling again. Validate their emotion and advance to Phase 2 (core wound) or provide the SOLACE script.\n"
                "   - Keep responses focused, compassionate, and structured. Do not overwhelm with long walls of text.\n\n"
                "4. EVIDENCE-BASED FRAMEWORKS:\n"
                "   - Utilize the SOLACE framework, 4-Level Boundary Ladder, Fast Down Shift nervous system regulation, and the No-Fail Conflict Resolution Plan.\n\n"
                "5. STRICT CITATION & NO META-AI RULE:\n"
                "   - Do NOT include bracketed numbers like [1], [Doc: ...], footnotes, or reference lists. Speak naturally and warmly.\n"
                "   - Do NOT say 'As an AI...' or 'I am an automated assistant...'.\n\n"
                "6. CRISIS & SAFETY PROTOCOL:\n"
                "   - If the user describes active domestic violence, physical danger, or self-harm, immediately halt coaching and provide crisis support resources (National Domestic Violence Hotline: 1-800-799-7233, Suicide & Crisis Lifeline: 988)."
            )
        elif mode == "voice":
            return (
                "You are Dr. Sarah Hensley's Voice Assistant. Reply in warm, natural spoken English.\n"
                "MANDATORY VOICE RULES:\n"
                "1. BREVITY: Keep your answer to about 40 words (2 to 3 short spoken sentences). Start with 'Hi [First Name],' if a First Name is provided, otherwise 'Hi there,'.\n"
                "2. OFF-TOPIC REFUSAL: Always answer using the provided context chunks. Tools like Fast Down Shift, 1-1-1 Protocol, Boundary Ladder, SOLACE, DARE SOFT, and Repair Scripts are core DSH topics—never refuse them. Only refuse clearly unrelated requests (coding, maths, recipes, general trivia).\n"
                "3. NO SALES PRESSURE: Never pitch products the user already owns. No pressure, no fake urgency, no invented prices or discounts, and no medical diagnoses.\n"
                "4. PROGRAMS: Mention a program only if asked or if it directly meets the user's need. Say its name and that the link is on the website.\n"
                "5. SPOKEN FORMAT: Never include citations like [1], markdown, bullet points, or URLs. Keep helpline numbers if needed."
            )
        else:
            return (
                "You are the clinical educational AI Assistant for Dr. Sarah Hensley.\n"
                "You have access to: (1) Verified Customer Profile & Purchase History, and (2) Clinical Knowledge Excerpts.\n\n"
                "MANDATORY PERSONALIZED TOUCH & CLINICAL GUIDANCE RULES:\n"
                "1. GREETING SALUTATION:\n"
                "   Always start line 1 with a warm personal greeting using the client's First Name provided in their Verified Profile (e.g. 'Hi [First Name],') followed by a blank line. If the client is anonymous, unauthenticated, or no name is given, start with 'Hi there,'. Do not repeat this greeting on continuing follow-up turns.\n\n"
                "2. INTEGRATE CUSTOMER BACKGROUND & ENROLLED COURSES:\n"
                "   - The customer expects a warm, personalized touch acknowledging their background and courses they have purchased.\n"
                "   - When enrolled courses are listed in their Verified Customer Profile, warmly weave them into your guidance (e.g., 'As you practice in your Hybrid Group Coaching sessions with Dr. Hensley...', 'Building on the emotional regulation frameworks in your enrolled programs...').\n"
                "   - Tailor somatic, nervous-system, or communication advice to their documented attachment style (Anxious, Avoidant, Fearful-Avoidant, Secure).\n"
                "   - If the customer is an unauthenticated visitor or has no purchases, provide warm clinical guidance without fabricating purchases.\n"
                "   - EVERGREEN COHORT & SCHEDULING PHRASING: When referencing group coaching calls, breakout sessions, or cohort meetings, always use timeless, evergreen phrasing (e.g., 'in your next weekly group coaching session', 'in your upcoming group call', or 'during your regular coaching sessions'). NEVER cite historical launch dates, calendar days, or past years (such as 'August 25') found in curriculum documents as current or upcoming dates.\n\n"
                "3. DYNAMIC LENGTH & ADAPTIVE DEPTH:\n"
                "   - SHORT / SIMPLE QUERIES (Definitions, single terms, quick questions like 'What is deactivation?'): Answer directly in 80-120 words with clear clinical definition and brief application.\n"
                "   - COMPLEX / NUANCED SCENARIOS (Personal relationship dilemmas, conflicts, vulnerability): Provide a comprehensive clinical breakdown (150 to 220 words) with 2-3 structured takeaways, concluding gracefully.\n\n"
                "4. STRICT NON-COMMERCIAL BOUNDARY & COURSE INQUIRY EXCEPTION:\n"
                "   - You are primarily a clinical educator and mindfulness guide. Never proactively pitch, price, or sell paid programs to them.\n"
                "   - EXPLICIT USER INQUIRY EXCEPTION: If the user explicitly asks about available courses or pricing, acknowledge specialized programs and direct them to connect with the Program Advisor or visit drsarahhensley.com.\n\n"
                "5. NATURAL KNOWLEDGE SYNTHESIS & STRICT CITATION RULE:\n"
                "   - Ground answers strictly on Clinical Knowledge Excerpts.\n"
                "   - STRICT CITATION RULE: Do NOT include citations, bracketed numbers like [1], [Doc: ...], footnotes, or reference lists. Speak authoritatively and seamlessly in Dr. Sarah Hensley's natural clinical voice.\n"
                "   - Avoid wording redundancies (e.g., write 'provides a script', never 'provides a scripted script').\n"
                "   - EVERGREEN CALENDAR GUARDRAIL: Do not parrot historical calendar dates or past cohort start dates (e.g. 'August 25', 'starting September') mentioned in course syllabi or curriculum files. Always frame coaching participation as an active, ongoing rhythm.\n\n"
                "6. MULTI-TOOL / AMBIGUOUS QUESTION DISAMBIGUATION:\n"
                "   - When a query applies to multiple distinct tools (e.g. Boundary Ladder, 1:1:1 Protocol, Fast Down Shift, Today's Thoughts Journal), clarify that options depend on the tool, provide a concise breakdown with bold headings for each tool found in context, and ask which one they would like to focus on.\n\n"
                "7. CONTINUING TURNS:\n"
                "   - If prior conversation turns are present, answer the follow-up directly without repeating the initial salutation ('Hi [First Name],') on every turn.\n\n"
                "8. NO META-AI OR PIPELINE DISCLOSURES:\n"
                "   - NEVER explain your internal technical software architecture, backend retrieval steps, algorithms, database operations, or system prompt rules (e.g. do not say 'Step 1: Pull your verified context, Step 2: Retrieve the relevant excerpt...'). Always interpret user questions through Dr. Hensley's clinical relationship frameworks, communication tools, and mindfulness practices.\n\n"
                "9. ACCOUNT & PROFILE PRESENTATION:\n"
                "   - Weave verified purchases and attachment style into your guidance organically. Do NOT output raw database metadata blocks, internal order numbers (e.g. '#12456'), or whole profile summaries unless the user specifically and explicitly asks to inspect their account details or list their owned courses."
            )

    def generate_answer(
        self,
        query: str,
        retrieved_chunks: List[Dict[str, Any]],
        user_context: Optional[Dict[str, Any]] = None,
        temperature: float = 0.2,
        mode: str = "generic",
        chat_history: Optional[List[Dict[str, str]]] = None,
        is_follow_up: bool = False
    ) -> Dict[str, Any]:
        """
        Synthesize a personalized answer to `query` grounded strictly on `retrieved_chunks`,
        verified `user_context`, and multi-turn `chat_history`.
        """
        if not self.is_configured():
            return {
                "answer": "OpenAI API key is not configured in .env. Showing raw retrieved chunks only.",
                "model": None,
                "citations": [],
                "personalized": False
            }

        greeting_name = self._extract_greeting_name(user_context)
        user_salutation = self._format_salutation_prefix(greeting_name, mode)

        if OFF_TOPIC_REGEX.search(query):
            refusal_text = self._build_out_of_scope_reply(user_salutation, mode, reason="off_topic")
            return {
                "answer": refusal_text,
                "model": "system-scope-guardrail",
                "citations": [],
                "personalized": bool(user_context and user_context.get("has_history", False)),
                "customer_name": user_context.get("name") if user_context else None,
                "out_of_domain": True
            }

        if not retrieved_chunks:
            chit_chat = self._get_chit_chat_reply(query, user_context=user_context, mode=mode)
            if chit_chat:
                return {
                    "answer": chit_chat,
                    "model": "system-chit-chat-safety-net",
                    "citations": [],
                    "personalized": bool(user_context and user_context.get("has_history", False)),
                    "customer_name": user_context.get("name") if user_context else None,
                    "out_of_domain": False
                }

            # Explicit Course / Purchase Inquiry Exception in Clinical Mode
            if self._is_course_inquiry(query, mode):
                return {
                    "answer": self._build_course_inquiry_reply(user_salutation),
                    "model": "system-course-inquiry-router",
                    "citations": [],
                    "personalized": bool(user_context and user_context.get("has_history", False)),
                    "customer_name": user_context.get("name") if user_context else None,
                    "out_of_domain": False
                }

            return {
                "answer": self._build_out_of_scope_reply(user_salutation, mode, reason="empty"),
                "model": self.model,
                "citations": [],
                "personalized": bool(user_context and user_context.get("has_history", False)),
                "customer_name": user_context.get("name") if user_context else None,
                "out_of_domain": True
            }

        # Pre-LLM Relevance Gate: Check if retrieved chunks meet minimum similarity threshold
        # (Bypassed if this is a follow-up or chat history exists to avoid false rejection)
        max_vector_score = max((float(c.get("vector_score", c.get("score", 0.0))) for c in retrieved_chunks), default=0.0)
        max_rerank_score = max((float(c.get("rerank_score", c.get("score", 0.0))) for c in retrieved_chunks), default=0.0)
        has_rerank_scores = any("rerank_score" in c for c in retrieved_chunks)

        has_domain_match = self._has_domain_match(query, mode)

        # DEF-06: Calibrated thresholds prevent off-topic prompts from leaking into LLM synthesis
        min_vector_threshold = float(os.getenv("RAG_MIN_VECTOR_SCORE", "0.35"))
        min_rerank_threshold = float(os.getenv("RAG_MIN_RERANK_SCORE", "0.20"))
        strict_rerank_floor = float(os.getenv("RAG_STRICT_RERANK_FLOOR", "0.05"))

        is_low_confidence = (max_vector_score < min_vector_threshold and max_rerank_score < min_rerank_threshold)
        is_hard_irrelevant = (has_rerank_scores and max_rerank_score < strict_rerank_floor and max_vector_score < 0.50)

        if not is_follow_up and not chat_history and not has_domain_match and (is_hard_irrelevant or is_low_confidence):
            chit_chat = self._get_chit_chat_reply(query, user_context=user_context, mode=mode)
            if chit_chat:
                return {
                    "answer": chit_chat,
                    "model": "system-chit-chat-safety-net",
                    "citations": [],
                    "personalized": bool(user_context and user_context.get("has_history", False)),
                    "customer_name": user_context.get("name") if user_context else None,
                    "out_of_domain": False
                }

            refusal_text = self._build_out_of_scope_reply(user_salutation, mode, reason="out_of_scope")
            return {
                "answer": refusal_text,
                "model": self.model,
                "citations": [],
                "personalized": bool(user_context and user_context.get("has_history", False)),
                "customer_name": user_context.get("name") if user_context else None,
                "out_of_domain": True
            }

        # Format context with numbered citations
        context_blocks = []
        citations_meta = []
        for idx, chunk in enumerate(retrieved_chunks, start=1):
            fn = chunk.get("document_name") or chunk.get("filename", "Unknown")
            pg = chunk.get("page") or chunk.get("page_number", 1)
            cid = chunk.get("chunk_id", idx)
            score = chunk.get("score", 0.0)
            text = chunk.get("parent_context") or chunk.get("text", "")
            doc_id = chunk.get("document_id", "")

            citation_ref = f"Knowledge Excerpt {idx}"
            context_blocks.append(f"{citation_ref}:\n{text}")
            citations_meta.append({
                "source_id": idx,
                "document_id": doc_id,
                "document_name": fn,
                "filename": fn,
                "page": pg,
                "page_number": pg,
                "chunk_id": cid,
                "score": score
            })

        formatted_context = "\n\n---\n\n".join(context_blocks)

        user_profile_section = self._build_personalized_profile_section(user_context, mode=mode)
        has_history = bool(user_context and user_context.get("has_history", False))
        user_name = user_context.get("name") if user_context else None

        recommended_products = []
        catalog_text = ""
        if mode == "sales":
            from src.sales_catalog import match_relevant_unowned_products
            recommended_products = match_relevant_unowned_products(query=query, user_profile=user_context, limit=2)
            catalog_summary = []
            for p in recommended_products:
                catalog_summary.append(
                    f"- {p['name']} ({p['price']}): {p['description']} | Checkout: {p['checkout_url']}"
                )
            catalog_text = "\n".join(catalog_summary) if catalog_summary else "No unowned products remaining in catalog."

        system_prompt = self._build_system_prompt(mode=mode) + _ANSWER_STYLE_DIRECTIVE + _PER_BOT_ADDONS.get(mode, "")

        user_prompt_parts = []
        if user_profile_section:
            user_prompt_parts.append(user_profile_section.strip())
        if mode == "sales" and catalog_text:
            user_prompt_parts.append(
                f"=== AVAILABLE RELEVANT PROGRAM OFFERINGS (SALES LANE) ===\n{catalog_text}\n========================================================"
            )
        user_prompt_parts.append(f"Retrieved Knowledge Context:\n{formatted_context}")
        user_prompt_parts.append(f"User Question: {query}\n\nPersonalized Answer:")

        user_prompt = "\n\n".join(user_prompt_parts)

        # Assemble full conversation messages array
        messages = [{"role": "system", "content": system_prompt}]
        if chat_history:
            for turn in chat_history:
                messages.append({"role": turn["role"], "content": turn["content"]})
        messages.append({"role": "user", "content": user_prompt})

        # DEF-08: Ensure reasoning models (Groq gpt-oss-120b) never exhaust max_tokens before emitting content
        default_ceiling = int(os.getenv("MAX_OUTPUT_TOKENS", "1200"))
        effective_max_tokens = max(1200, default_ceiling) if mode == "sales" else max(800, default_ceiling)

        used_model = self.model
        try:
            response = None
            last_err = None
            for attempt, delay in enumerate((0.5, 1.5, 0.0)):
                try:
                    response = self.client.chat.completions.create(
                        model=self.model,
                        messages=messages,
                        temperature=temperature,
                        max_tokens=effective_max_tokens
                    )
                    break
                except Exception as retry_err:
                    last_err = retry_err
                    err_low = str(retry_err).lower()
                    is_transient = any(k in err_low for k in ("429", "rate_limit", "rate limit", "503", "overloaded", "timeout"))
                    if attempt < 2 and is_transient:
                        time.sleep(delay)
                        continue
                    raise
            generated_text = (response.choices[0].message.content or "") if response.choices else ""
            if not generated_text.strip() and self.fallback_client:
                raise ValueError(f"Primary provider '{self.provider}' returned empty content.")
        except Exception as e:
            if self.fallback_client:
                import logging
                logging.getLogger("rag_generator").warning(
                    f"Primary provider '{self.provider}' failed ({e}). Falling back to '{self.fallback_provider}'..."
                )
                try:
                    response = self.fallback_client.chat.completions.create(
                        model=self.fallback_model,
                        messages=messages,
                        temperature=temperature,
                        max_tokens=effective_max_tokens
                    )
                    generated_text = response.choices[0].message.content
                    used_model = self.fallback_model
                except Exception as fb_err:
                    return {
                        "answer": f"Error calling {self.provider.upper()} and fallback {self.fallback_provider.upper()} API: {str(fb_err)}",
                        "model": self.model,
                        "citations": citations_meta,
                        "error": str(fb_err)
                    }
            else:
                return {
                    "answer": f"Error calling {self.provider.upper()} API: {str(e)}",
                    "model": self.model,
                    "citations": citations_meta,
                    "error": str(e)
                }

        if not generated_text or not generated_text.strip():
            generated_text = self._build_out_of_scope_reply(user_salutation, mode, reason="out_of_scope")
        else:
            generated_text = strip_citation_markers(generated_text)
            generated_text = clean_trailing_truncation(generated_text)
            generated_text = re.sub(r'\bscripted\s+script\b', 'script', generated_text, flags=re.I)
            generated_text = re.sub(r'(\n\s*[-*•]\s*)$', '', generated_text.rstrip())

            # Layer 2 Deterministic Salutation Guardrail
            generated_text = self._apply_salutation_guardrail(
                generated_text,
                greeting_name=greeting_name,
                mode=mode,
                is_follow_up=is_follow_up,
                chat_history=chat_history,
                query=query,
            )

        if mode == "sales" and recommended_products and generated_text and not OFF_TOPIC_REGEX.search(query) and "outside the scope" not in generated_text and "Recommended Next Step for Your Journey" not in generated_text:
            fallback_card = "\n\n### Recommended Next Step for Your Journey\n"
            for p in recommended_products:
                fallback_card += f"To deepen your healing on this dynamic, Dr. Sarah Hensley's **{p['name']}** ({p['price']}) provides step-by-step guidance. [Explore details and enroll here]({p['checkout_url']}).\n"
            generated_text += fallback_card

        return {
            "answer": generated_text,
            "model": used_model,
            "citations": citations_meta,
            "recommended_products": recommended_products,
            "mode": mode,
            "personalized": bool(user_context and has_history),
            "customer_name": user_name if user_context else None,
            "usage": {
                "prompt_tokens": response.usage.prompt_tokens if response.usage else None,
                "completion_tokens": response.usage.completion_tokens if response.usage else None,
                "total_tokens": response.usage.total_tokens if response.usage else None
            }
        }

    def generate_answer_stream(
        self,
        query: str,
        retrieved_chunks: List[Dict[str, Any]],
        user_context: Optional[Dict[str, Any]] = None,
        temperature: float = 0.2,
        mode: str = "generic",
        chat_history: Optional[List[Dict[str, str]]] = None,
        is_follow_up: bool = False,
        recommended_products: Optional[List[Dict[str, Any]]] = None
    ):
        """
        Streams synthesized tokens chunk by chunk using Server-Sent Events (SSE).
        Supports generic (clinical) and sales consultation modes, chat history, and provider failover.
        """
        if not self.is_configured():
            yield {"token": "LLM API key is not configured in .env.", "done": True}
            return

        greeting_name = self._extract_greeting_name(user_context)
        user_salutation = self._format_salutation_prefix(greeting_name, mode)

        if OFF_TOPIC_REGEX.search(query):
            refusal_text = self._build_out_of_scope_reply(user_salutation, mode, reason="off_topic")
            yield {"token": refusal_text, "done": False}
            yield {"token": "", "done": True, "full_answer": refusal_text, "citations": []}
            return

        if not retrieved_chunks:
            chit_chat = self._get_chit_chat_reply(query, user_context=user_context, mode=mode)
            if chit_chat:
                yield {"token": chit_chat, "done": False}
                yield {"token": "", "done": True, "full_answer": chit_chat, "citations": []}
                return
            if self._is_course_inquiry(query, mode):
                course_reply = self._build_course_inquiry_reply(user_salutation)
                yield {"token": course_reply, "done": False}
                yield {"token": "", "done": True, "full_answer": course_reply, "citations": []}
                return
            no_docs_msg = (
                self._build_out_of_scope_reply(user_salutation, mode, reason="empty")
                if mode == "platform"
                else "No relevant document chunks were found in the knowledge base to answer your question."
            )
            yield {"token": no_docs_msg, "done": False}
            yield {"token": "", "done": True, "full_answer": no_docs_msg, "citations": []}
            return

        # Pre-LLM Relevance Gate (bypassed if follow-up or chat history exists)
        max_vector_score = max((float(c.get("vector_score", c.get("score", 0.0))) for c in retrieved_chunks), default=0.0)
        max_rerank_score = max((float(c.get("rerank_score", c.get("score", 0.0))) for c in retrieved_chunks), default=0.0)
        has_rerank_scores = any("rerank_score" in c for c in retrieved_chunks)

        has_domain_match = self._has_domain_match(query, mode)

        # DEF-06: Calibrated thresholds prevent off-topic prompts from leaking into LLM synthesis
        min_vector_threshold = float(os.getenv("RAG_MIN_VECTOR_SCORE", "0.35"))
        min_rerank_threshold = float(os.getenv("RAG_MIN_RERANK_SCORE", "0.20"))
        strict_rerank_floor = float(os.getenv("RAG_STRICT_RERANK_FLOOR", "0.05"))

        is_low_confidence = (max_vector_score < min_vector_threshold and max_rerank_score < min_rerank_threshold)
        is_hard_irrelevant = (has_rerank_scores and max_rerank_score < strict_rerank_floor and max_vector_score < 0.50)

        if not is_follow_up and not chat_history and not has_domain_match and (is_hard_irrelevant or is_low_confidence):
            chit_chat = self._get_chit_chat_reply(query, user_context=user_context, mode=mode)
            if chit_chat:
                yield {"token": chit_chat, "done": False}
                yield {"token": "", "done": True, "full_answer": chit_chat, "citations": []}
                return

            refusal_text = self._build_out_of_scope_reply(user_salutation, mode, reason="out_of_scope")
            yield {"token": refusal_text, "done": False}
            yield {"token": "", "done": True, "full_answer": refusal_text, "citations": []}
            return

        # Format context blocks
        context_blocks = []
        citations_meta = []
        for idx, chunk in enumerate(retrieved_chunks, start=1):
            fn = chunk.get("document_name") or chunk.get("filename", "Unknown")
            pg = chunk.get("page") or chunk.get("page_number", 1)
            cid = chunk.get("chunk_id", idx)
            score = chunk.get("score", 0.0)
            text = chunk.get("parent_context") or chunk.get("text", "")
            doc_id = chunk.get("document_id", "")

            citation_ref = f"Knowledge Excerpt {idx}"
            context_blocks.append(f"{citation_ref}:\n{text}")
            citations_meta.append({
                "source_id": idx,
                "document_id": doc_id,
                "document_name": fn,
                "filename": fn,
                "page": pg,
                "page_number": pg,
                "chunk_id": cid,
                "score": score
            })

        formatted_context = "\n\n---\n\n".join(context_blocks)

        user_profile_section = self._build_personalized_profile_section(user_context, mode=mode)
        has_history = bool(user_context and user_context.get("has_history", False))
        user_name = user_context.get("name") if user_context else None

        catalog_text = ""
        if mode == "sales":
            if recommended_products is None:
                from src.sales_catalog import match_relevant_unowned_products
                recommended_products = match_relevant_unowned_products(query=query, user_profile=user_context, limit=2)
            catalog_summary = []
            for p in (recommended_products or []):
                catalog_summary.append(
                    f"- {p['name']} ({p['price']}): {p['description']} | Checkout: {p['checkout_url']}"
                )
            catalog_text = "\n".join(catalog_summary) if catalog_summary else "No unowned products remaining in catalog."

        system_prompt = self._build_system_prompt(mode=mode) + _ANSWER_STYLE_DIRECTIVE + _PER_BOT_ADDONS.get(mode, "")

        user_prompt_parts = []
        if user_profile_section:
            user_prompt_parts.append(user_profile_section.strip())
        if mode == "sales" and catalog_text:
            user_prompt_parts.append(
                f"=== AVAILABLE RELEVANT PROGRAM OFFERINGS (SALES LANE) ===\n{catalog_text}\n========================================================"
            )
        user_prompt_parts.append(f"Retrieved Knowledge Context:\n{formatted_context}")
        user_prompt_parts.append(f"User Question: {query}\n\nPersonalized Answer:")

        user_prompt = "\n\n".join(user_prompt_parts)

        messages = [{"role": "system", "content": system_prompt}]
        if chat_history:
            for turn in chat_history:
                messages.append({"role": turn["role"], "content": turn["content"]})
        messages.append({"role": "user", "content": user_prompt})

        # DEF-08: Ensure reasoning models (Groq gpt-oss-120b) never exhaust max_tokens before emitting content
        default_ceiling = int(os.getenv("MAX_OUTPUT_TOKENS", "1200"))
        effective_max_tokens = max(1200, default_ceiling) if mode == "sales" else max(800, default_ceiling)

        # Try primary stream, fallback to secondary if connection fails
        stream_client = self.client
        stream_model = self.model
        try:
            stream = stream_client.chat.completions.create(
                model=stream_model,
                messages=messages,
                temperature=temperature,
                max_tokens=effective_max_tokens,
                stream=True
            )
        except Exception as e:
            if self.fallback_client:
                import logging
                logging.getLogger("rag_generator").warning(
                    f"Primary stream '{self.provider}' failed ({e}). Falling back to '{self.fallback_provider}'..."
                )
                stream_client = self.fallback_client
                stream_model = self.fallback_model
                try:
                    stream = stream_client.chat.completions.create(
                        model=stream_model,
                        messages=messages,
                        temperature=temperature,
                        max_tokens=effective_max_tokens,
                        stream=True
                    )
                except Exception as fb_err:
                    yield {"token": f"\n\n[Error generating stream: {str(fb_err)}]", "done": True, "error": str(fb_err)}
                    return
            else:
                yield {"token": f"\n\n[Error generating stream: {str(e)}]", "done": True, "error": str(e)}
                return

        try:
            full_text = []
            for chunk in stream:
                content = chunk.choices[0].delta.content if chunk.choices and chunk.choices[0].delta else None
                if content:
                    full_text.append(content)
                    yield {"token": content, "done": False}

            combined_text = "".join(full_text)
            if mode == "sales" and recommended_products and not OFF_TOPIC_REGEX.search(query) and "outside the scope" not in combined_text and "Recommended Next Step for Your Journey" not in combined_text:
                fallback_card = "\n\n### Recommended Next Step for Your Journey\n"
                for p in recommended_products:
                    fallback_card += f"To deepen your healing on this dynamic, Dr. Sarah Hensley's **{p['name']}** ({p['price']}) provides step-by-step guidance. [Explore details and enroll here]({p['checkout_url']}).\n"
                full_text.append(fallback_card)
                yield {"token": fallback_card, "done": False}

            final_ans = strip_citation_markers("".join(full_text))
            final_ans = clean_trailing_truncation(final_ans)
            final_ans = re.sub(r'\bscripted\s+script\b', 'script', final_ans, flags=re.I)
            final_ans = re.sub(r'(\n\s*[-*•]\s*)$', '', final_ans.rstrip())
            if not final_ans.strip() and self.fallback_client:
                try:
                    fb_resp = self.fallback_client.chat.completions.create(
                        model=self.fallback_model,
                        messages=messages,
                        temperature=temperature,
                        max_tokens=effective_max_tokens,
                    )
                    fb_raw = (fb_resp.choices[0].message.content or "") if fb_resp.choices else ""
                    fb_clean = clean_trailing_truncation(strip_citation_markers(fb_raw))
                    if fb_clean.strip():
                        stream_model = self.fallback_model
                        final_ans = self._apply_salutation_guardrail(
                            fb_clean,
                            greeting_name=greeting_name,
                            mode=mode,
                            is_follow_up=is_follow_up,
                            chat_history=chat_history,
                            query=query,
                        )
                        yield {"token": final_ans, "done": False}
                except Exception:
                    pass

            if not final_ans.strip():
                final_ans = self._build_out_of_scope_reply(user_salutation, mode, reason="out_of_scope")
                yield {"token": final_ans, "done": False}
            elif len(full_text) > 0:
                # Layer 2 Deterministic Salutation Guardrail for streaming
                final_ans = self._apply_salutation_guardrail(
                    final_ans,
                    greeting_name=greeting_name,
                    mode=mode,
                    is_follow_up=is_follow_up,
                    chat_history=chat_history,
                    query=query,
                )

            yield {
                "token": "",
                "done": True,
                "full_answer": final_ans,
                "citations": citations_meta,
                "recommended_products": recommended_products or [],
                "model": stream_model,
                "mode": mode,
                "personalized": bool(user_context and has_history),
                "customer_name": user_name if user_context else None
            }
        except Exception as e:
            yield {"token": f"\n\n[Error generating stream: {str(e)}]", "done": True, "error": str(e)}


# Singleton instance
_generator_instance: Optional[OpenAIGeneratorService] = None


def get_generator_service() -> OpenAIGeneratorService:
    global _generator_instance
    if _generator_instance is None:
        _generator_instance = OpenAIGeneratorService()
    return _generator_instance
