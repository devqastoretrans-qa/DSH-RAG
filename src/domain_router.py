import os
import re
import logging
from typing import Dict, Any, List, Optional
import numpy as np
import yaml

from src.embeddings import get_embedding_service

logger = logging.getLogger("domain_router")

REGISTRY_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "config", "bots_registry.yaml")
)

_SMALL_TALK_RE = re.compile(
    r"^\s*(hi|hello|hey|good morning|good afternoon|good evening|thanks|thank you|thx|ok|okay|cool|great|bye|goodbye|how are you)[!?. ]*$",
    re.IGNORECASE,
)


class DomainRouter:
    """Zero-LLM MiniLM + keyword domain router for wrong-bot redirect."""

    def __init__(self, registry_path: str = REGISTRY_PATH):
        self.registry_path = registry_path
        self.bots: Dict[str, Dict[str, Any]] = {}
        self.bot_embeddings: Dict[str, np.ndarray] = {}
        self._loaded = False

    def _ensure_loaded(self):
        if self._loaded:
            return
        with open(self.registry_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}

        svc = get_embedding_service()
        for bot in data.get("bots", []):
            bid = bot["id"]
            self.bots[bid] = bot
            texts = [bot.get("purpose", "")] + list(bot.get("examples", []))
            texts = [t for t in texts if t]
            if texts:
                embs = np.asarray(svc.embed_batch(texts), dtype=np.float32)
                norms = np.linalg.norm(embs, axis=1, keepdims=True)
                norms[norms == 0] = 1.0
                self.bot_embeddings[bid] = embs / norms
        self._loaded = True

    def score_query(self, query: str) -> Dict[str, float]:
        self._ensure_loaded()
        svc = get_embedding_service()
        q_emb = np.asarray(svc.embed_query(query), dtype=np.float32)
        q_norm = np.linalg.norm(q_emb)
        if q_norm > 0:
            q_emb = q_emb / q_norm
        q_low = query.lower()

        scores: Dict[str, float] = {}
        for bid, embs in self.bot_embeddings.items():
            # Max cosine similarity across purpose + examples
            cos_sim = float(np.max(embs @ q_emb))
            # Optional unambiguous keyword boost
            kw_list = self.bots[bid].get("keywords", [])
            kw_hits = sum(1 for kw in kw_list if kw.lower() in q_low)
            boost = min(0.10, kw_hits * 0.06)
            scores[bid] = round(min(1.0, cos_sim + boost), 4)
        return scores

    def check_redirect(
        self,
        query: str,
        current_mode: str,
        is_staff_or_owner: bool = False,
    ) -> Optional[Dict[str, Any]]:
        if os.getenv("LANE_REDIRECT_ENABLED", "true").strip().lower() not in ("1", "true", "yes"):
            return None

        # Sarah AI (voice agent) and unknown modes are exempt
        if current_mode in ("sarah_ai", "voice") or not query or not query.strip():
            return None

        if _SMALL_TALK_RE.match(query.strip()):
            return None

        self._ensure_loaded()
        if current_mode not in self.bots:
            return None

        min_score = float(os.getenv("REDIRECT_MIN_SCORE", "0.52"))
        margin = float(os.getenv("REDIRECT_MARGIN", "0.08"))

        scores = self.score_query(query)
        if not scores:
            return None

        best_bot = max(scores, key=lambda k: scores[k])
        best_score = scores[best_bot]
        current_score = scores.get(current_mode, 0.0)

        if best_bot == current_mode:
            return None
        if best_score < min_score:
            return None
        if (best_score - current_score) < margin:
            return None

        target_cfg = self.bots[best_bot]
        target_allowed = bool(target_cfg.get("redirect_target_allowed", True))

        # Observability log (no question text or PII)
        logger.info(
            f"[DomainRouter] Redirect triggered: source={current_mode} ({current_score:.3f}) "
            f"-> target={best_bot} ({best_score:.3f}) | allowed={target_allowed}"
        )

        if not target_allowed and not is_staff_or_owner:
            return {
                "redirect": True,
                "target_bot": None,
                "answer": "This isn't something I can help with here.",
                "scores": scores,
            }

        template = target_cfg.get(
            "redirect_text_template",
            "That kind of question is answered by the {display_name}, which helps with {purpose} Please ask it there.",
        )
        answer_text = template.format(
            display_name=target_cfg["display_name"],
            purpose=target_cfg["purpose"].rstrip(".") + ".",
        )
        return {
            "redirect": True,
            "target_bot": best_bot,
            "target_display_name": target_cfg["display_name"],
            "answer": answer_text,
            "scores": scores,
        }


_router_instance: Optional[DomainRouter] = None


def get_domain_router() -> DomainRouter:
    global _router_instance
    if _router_instance is None:
        _router_instance = DomainRouter()
    return _router_instance
