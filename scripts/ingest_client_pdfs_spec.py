"""Spec-compliant splitter, defect-patcher, and Qdrant ingestor for the 4 Dr. Sarah Hensley client PDFs."""

from __future__ import annotations

import os
import re
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pypdf
import requests

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.embeddings import get_embedding_service
from src.qdrant_service import get_qdrant_service

STAGING_DIR = ROOT / "_split_staging"
QDRANT_URL = os.getenv("QDRANT_URL", "http://127.0.0.1:6333").rstrip("/")

SALES_CONSOLIDATED = """Hybrid Group Coaching Program & Legacy Group — Official Program & Pricing Guide:
- Hybrid Group Coaching Program: 4 weeks of video-based learning, 4 live group coaching calls with Dr. Sarah Hensley, downloadable resources, bonus content, and lifetime access. Supports anonymous participation, optional sharing, no forced vulnerability, and prescriptive, logical tools suited for Dismissive Avoidant (DA) and dismissive-leaning Fearful Avoidant (FA) participants.
- Promo Code PROMO10: 10% off the Hybrid Group Coaching Program.
- Upgrade Code GROUPONLY: Prorates a course-only purchase toward adding live group coaching calls.
- Legacy Group Membership: $97/month (pause or cancel anytime). Includes 1 monthly Q&A/topic call, 1 monthly live podcast filming, a 15% discount on private coaching, access to all future resources, and a private community. Sign up or inquire via support@doctorsarahhensley.com.
- Contact & Website: Text 502-427-6945 or visit www.doctorsarahhensley.com."""

_SALES_LEAK_RE = re.compile(
    r"(PROMO10|GROUPONLY|\$97\s*/?\s*month|502-427-6945|support@doctorsarahhensley\.com|Legacy Group)",
    re.I,
)


def extract_pages(pdf_path: Path) -> Dict[int, str]:
    reader = pypdf.PdfReader(str(pdf_path))
    return {i + 1: (page.extract_text() or "") for i, page in enumerate(reader.pages)}


def clean_text(text: str, is_sales: bool = False) -> str:
    for g in ("☑", "Θ", "سے"):
        text = text.replace(g, " ")
    text = text.replace("VULNERABILITY FEELS SAFE", "VULNERABILITY FEELS UNSAFE")
    text = text.replace("might now come naturally", "might not come naturally")
    text = text.replace("Timeout 232", "Timeout #2")
    text = text.replace("SOLACEM", "SOLACE™")
    text = text.replace("Talkling", "Talking")
    text = text.replace("-Dr. Garat Hastag", "-Dr. Sarah Hensley")
    text = text.replace("Blear, M.C.", "Blehar, M.C.")
    # Strip inline upsells from File 3 p.13 and File 4 p.24
    text = text.replace(
        "For deeper understanding, you will benefit from adding on the hybrid group meetings for coach support if you haven't already.",
        "",
    )
    text = text.replace(
        "Our coaching programs focus on helping participants put different behaviors into practice when relationship triggers arise.",
        "",
    )
    if not is_sales:
        text = _SALES_LEAK_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def join_pages(pages: Dict[int, str], nums: List[int], is_sales: bool = False) -> str:
    return "\n\n".join(clean_text(pages.get(n, ""), is_sales=is_sales) for n in nums if pages.get(n, "").strip())


def chunk_text(text: str, max_chars: int = 1600, overlap: int = 150) -> List[str]:
    if len(text) <= max_chars:
        return [text] if text else []
    chunks = []
    start = 0
    while start < len(text):
        end = min(len(text), start + max_chars)
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(0, end - overlap)
    return [c for c in chunks if c]


def build_records() -> List[Dict[str, Any]]:
    f1 = extract_pages(STAGING_DIR / "file1_blueprint.pdf")
    f2 = extract_pages(STAGING_DIR / "file2_scripts.pdf")
    f3 = extract_pages(STAGING_DIR / "file3_workbook.pdf")
    f4 = extract_pages(STAGING_DIR / "file4_identifying.pdf")

    # Patch File 1 p.9 (drop mis-pasted DA conflict text on AP)
    f1[9] = re.sub(
        r"Withdraws to self-regulate.*?sidesteps the felt experience\.?",
        "",
        f1.get(9, ""),
        flags=re.S | re.I,
    )

    records: List[Dict[str, Any]] = []

    def add(col: str, bot_lane: str, subfolder: str, src_file: str, src_pages: str, text: str,
            style: str = "All", framework: str = "General", canonical: bool = True,
            video_ref: str = "", atomic: bool = False):
        if not text.strip():
            return
        parts = [text.strip()] if atomic else chunk_text(text.strip())
        for part in parts:
            records.append({
                "collection": col,
                "text": part,
                "document_name": src_file,
                "bot_lane": bot_lane,
                "subfolder": subfolder,
                "source_file": src_file,
                "source_pages": src_pages,
                "attachment_style": style,
                "framework": framework,
                "canonical": canonical,
                "video_ref": video_ref,
            })

    # --- File 1: The Attachment Style Blueprint.pdf ---
    add("clinical_knowledge_other", "clinical_knowledge", "other", "The Attachment Style Blueprint.pdf", "2-4", join_pages(f1, [2, 3, 4]), "All", "Attachment Theory", False)
    add("clinical_knowledge_other", "clinical_knowledge", "other", "The Attachment Style Blueprint.pdf", "7-10", join_pages(f1, [7, 8, 9, 10]), "All", "Attachment Profiles", False)
    add("clinical_knowledge_other", "clinical_knowledge", "other", "The Attachment Style Blueprint.pdf", "15-16", join_pages(f1, [15, 16]), "All", "Pairing Table", False)
    add("clinical_knowledge_reflections", "clinical_knowledge", "reflections", "The Attachment Style Blueprint.pdf", "12-14", join_pages(f1, [12, 13, 14]), "All", "Reflections", False)
    add("clinical_knowledge_tools", "clinical_knowledge", "tools", "The Attachment Style Blueprint.pdf", "18-24", join_pages(f1, list(range(18, 25))), "All", "Boundary Ladder / Fast Down-Shift", False)

    # --- File 2: Communication Scripts (1).pdf ---
    add("owner_voice", "owner_voice", "other", "Communication Scripts (1).pdf", "3-4", join_pages(f2, [3, 4]), "All", "Owner Bio", True)
    add("clinical_knowledge_tools", "clinical_knowledge", "tools", "Communication Scripts (1).pdf", "5-11", join_pages(f2, list(range(5, 12))), "AP", "Scripts", True)
    add("clinical_knowledge_tools", "clinical_knowledge", "tools", "Communication Scripts (1).pdf", "12-18", join_pages(f2, list(range(12, 19))), "FA", "Scripts", True)
    add("clinical_knowledge_tools", "clinical_knowledge", "tools", "Communication Scripts (1).pdf", "19-25", join_pages(f2, list(range(19, 26))), "DA", "Scripts", True)
    add("clinical_knowledge_reflections", "clinical_knowledge", "reflections", "Communication Scripts (1).pdf", "26", join_pages(f2, [26]), "All", "Reflections", True)

    # --- File 3: The Science of Secure Connection Workbook.pdf (CANONICAL) ---
    add("owner_voice", "owner_voice", "other", "The Science of Secure Connection Workbook.pdf", "4", join_pages(f3, [4]), "All", "Owner Bio", True)
    add("coaching_playbook", "coaching_playbook", "other", "The Science of Secure Connection Workbook.pdf", "30,45,64,86", join_pages(f3, [30, 45, 64, 86]), "All", "Hybrid Group Coaching", True)
    add("clinical_knowledge_other", "clinical_knowledge", "other", "The Science of Secure Connection Workbook.pdf", "3,5,11-26", join_pages(f3, [3, 5] + list(range(11, 27))), "All", "Hensley Change Model / Attachment Science", True)
    add("clinical_knowledge_other", "clinical_knowledge", "other", "The Science of Secure Connection Workbook.pdf", "32-34,36-37", join_pages(f3, [32, 33, 34, 36, 37]), "All", "Subconscious & Neuroplasticity", True)
    add("clinical_knowledge_other", "clinical_knowledge", "other", "The Science of Secure Connection Workbook.pdf", "47-48,50-54,62-63,89", join_pages(f3, [47, 48, 50, 51, 52, 53, 54, 62, 63, 89]), "All", "Polyvagal / Window of Tolerance / References", True)
    add("clinical_knowledge_tools", "clinical_knowledge", "tools", "The Science of Secure Connection Workbook.pdf", "35", join_pages(f3, [35]), "All", "Trigger Cycle", True, atomic=True)
    add("clinical_knowledge_tools", "clinical_knowledge", "tools", "The Science of Secure Connection Workbook.pdf", "38-40", join_pages(f3, [38, 39, 40]), "All", "SOFT / DARE", True)
    add("clinical_knowledge_tools", "clinical_knowledge", "tools", "The Science of Secure Connection Workbook.pdf", "49", join_pages(f3, [49]), "All", "Feelings Wheel", True)
    add("clinical_knowledge_tools", "clinical_knowledge", "tools", "The Science of Secure Connection Workbook.pdf", "56-57", join_pages(f3, [56, 57]), "All", "SOLACE", True, atomic=True)
    add("clinical_knowledge_tools", "clinical_knowledge", "tools", "The Science of Secure Connection Workbook.pdf", "66-67,69", join_pages(f3, [66, 67, 69]), "All", "Capacity Building", True)
    add("clinical_knowledge_tools", "clinical_knowledge", "tools", "The Science of Secure Connection Workbook.pdf", "70-71", join_pages(f3, [70, 71]), "All", "Boundary Ladder", True, atomic=True)
    add("clinical_knowledge_tools", "clinical_knowledge", "tools", "The Science of Secure Connection Workbook.pdf", "72-78", join_pages(f3, list(range(72, 79))), "All", "No-Fail Conflict Plan", True, atomic=True)
    add("clinical_knowledge_tools", "clinical_knowledge", "tools", "The Science of Secure Connection Workbook.pdf", "84-85", join_pages(f3, [84, 85]), "All", "Earned Secure / Repair", True)
    add("clinical_knowledge_journals", "clinical_knowledge", "journals", "The Science of Secure Connection Workbook.pdf", "41,58", join_pages(f3, [41, 58]), "All", "Thought & SOLACE Journals", True)
    add("clinical_knowledge_reflections", "clinical_knowledge", "reflections", "The Science of Secure Connection Workbook.pdf", "7,27-29,55,68,79", join_pages(f3, [7, 27, 28, 29, 55, 68, 79]), "All", "Reflections", True)

    # --- File 4: Identifying Your Attachment Style Workbook-2.pdf ---
    add("clinical_knowledge_other", "clinical_knowledge", "other", "Identifying Your Attachment Style The Attachment Blueprint Workbook-2.pdf", "3,5-14,24", join_pages(f4, [3] + list(range(5, 15)) + [24]), "All", "Attachment Spectrum", True, video_ref="Video 01-05")
    add("clinical_knowledge_other", "clinical_knowledge", "other", "Identifying Your Attachment Style The Attachment Blueprint Workbook-2.pdf", "15-16", join_pages(f4, [15, 16]), "AP/DA", "Conflict Cycle", True, video_ref="Video 06", atomic=True)
    add("clinical_knowledge_other", "clinical_knowledge", "other", "Identifying Your Attachment Style The Attachment Blueprint Workbook-2.pdf", "17-18", join_pages(f4, [17, 18]), "FA/DA", "Conflict Cycle", True, video_ref="Video 07", atomic=True)
    add("clinical_knowledge_other", "clinical_knowledge", "other", "Identifying Your Attachment Style The Attachment Blueprint Workbook-2.pdf", "19-20", join_pages(f4, [19, 20]), "FA/AP", "Conflict Cycle", True, video_ref="Video 08", atomic=True)
    add("clinical_knowledge_other", "clinical_knowledge", "other", "Identifying Your Attachment Style The Attachment Blueprint Workbook-2.pdf", "21-22", join_pages(f4, [21, 22]), "FA/FA", "Conflict Cycle", True, video_ref="Video 09", atomic=True)
    add("clinical_knowledge_other", "clinical_knowledge", "other", "Identifying Your Attachment Style The Attachment Blueprint Workbook-2.pdf", "23", join_pages(f4, [23]), "All", "Attraction Mechanics", True, video_ref="Video 10", atomic=True)

    # --- Consolidated RAG_Sales (documents collection) ---
    add("documents", "sales", "sales", "DSH Sales & Programs Catalog (Consolidated)", "F1:25-26,F2:28,F3:87-88,F4:25", SALES_CONSOLIDATED, "All", "Hybrid Group & Legacy Group", True, atomic=True)

    return records


def main() -> None:
    records = build_records()
    print(f"Built {len(records)} spec-compliant chunks.")
    embedder = get_embedding_service()
    qdrant = get_qdrant_service()

    # Clear all existing Qdrant collections cleanly
    cols = [c["name"] for c in requests.get(f"{QDRANT_URL}/collections", timeout=10).json()["result"]["collections"]]
    for c in cols:
        requests.post(f"{QDRANT_URL}/collections/{c}/points/delete", json={"filter": {}}, timeout=15)

    # Upsert grouped by collection
    by_col: Dict[str, List[Dict[str, Any]]] = {}
    for r in records:
        by_col.setdefault(r["collection"], []).append(r)

    for col, items in by_col.items():
        qdrant.ensure_collection(col)
        vecs = embedder.embed_documents([it["text"] for it in items])
        points = []
        for it, vec in zip(items, vecs):
            points.append({
                "id": str(uuid.uuid4()),
                "vector": vec,
                "payload": {k: v for k, v in it.items() if k != "collection"},
            })
        requests.put(f"{QDRANT_URL}/collections/{col}/points", json={"points": points}, timeout=30).raise_for_status()
        print(f"  Upserted {len(points)} chunks -> {col}")


if __name__ == "__main__":
    main()
