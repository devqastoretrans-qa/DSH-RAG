"""Spec-compliant Batch 2 chunker, ACL tagger, and Qdrant upserter (Files 1-4, 6, 7; Files 5 & 8 dropped)."""

from __future__ import annotations

import os
import re
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List

import pypdf
import requests

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.embeddings import get_embedding_service
from src.qdrant_service import get_qdrant_service

STAGING_DIR = ROOT / "_split_staging_b2"
QDRANT_URL = os.getenv("QDRANT_URL", "http://127.0.0.1:6333").rstrip("/")


def extract_pages(pdf_path: Path) -> Dict[int, str]:
    reader = pypdf.PdfReader(str(pdf_path))
    return {i + 1: (page.extract_text() or "") for i, page in enumerate(reader.pages)}


def clean(text: str) -> str:
    text = re.sub(r"THE SARAH HENSLEY OPERATING SYSTEM", "", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def join_pages(pages: Dict[int, str], nums: List[int]) -> str:
    return "\n\n".join(clean(pages.get(n, "")) for n in nums if pages.get(n, "").strip())


def make_chunk(
    col: str,
    doc_id: str,
    doc_title: str,
    source_file: str,
    source_pages: str,
    section_id: str,
    bot_lane: str,
    subfolder: str,
    doc_type: str,
    allowed_bots: List[str],
    excluded_bots: List[str],
    text: str,
    role: str = "founder_voice",
    canonical: bool = True,
    retrieval_priority: str = "high",
    model_version: str = "",
    contains_faith_content: bool = False,
    contains_personal_health_narrative: bool = False,
    contains_commercial_disclosure: bool = False,
    safety_guardrail: bool = False,
    qa_flags: List[str] | None = None,
) -> Dict[str, Any]:
    header = f"[Source: {source_file} | Doc: {doc_title} | Section: {section_id} | Pages: {source_pages} | Role: {role}]"
    return {
        "collection": col,
        "text": f"{header}\n{text.strip()}",
        "document_name": doc_title,
        "doc_id": doc_id,
        "source_file": source_file,
        "source_pages": source_pages,
        "section_id": section_id,
        "bot_lane": bot_lane,
        "subfolder": subfolder,
        "doc_type": doc_type,
        "allowed_bots": allowed_bots,
        "excluded_bots": excluded_bots,
        "canonical": canonical,
        "retrieval_priority": retrieval_priority,
        "model_version": model_version,
        "contains_faith_content": contains_faith_content,
        "contains_personal_health_narrative": contains_personal_health_narrative,
        "contains_commercial_disclosure": contains_commercial_disclosure,
        "safety_guardrail": safety_guardrail,
        "qa_flags": qa_flags or [],
    }


def build_batch2_chunks() -> List[Dict[str, Any]]:
    ch1 = extract_pages(STAGING_DIR / "ch1.pdf")
    ch2 = extract_pages(STAGING_DIR / "ch2.pdf")
    ch3 = extract_pages(STAGING_DIR / "ch3.pdf")
    ch4 = extract_pages(STAGING_DIR / "ch4.pdf")
    ch7 = extract_pages(STAGING_DIR / "ch7.pdf")
    wp = extract_pages(STAGING_DIR / "wp.pdf")

    owner_allowed = ["owner_agent", "sarah_ai_voice"]
    owner_excluded = ["clinical_educator", "program_advisor", "platform_help", "learning_agent", "coaching_agent"]
    clin_allowed = ["clinical_educator", "owner_agent", "learning_agent", "coaching_agent", "sarah_ai_voice"]
    clin_excluded = ["program_advisor", "platform_help"]

    chunks: List[Dict[str, Any]] = []

    # File 1: Founder DNA Chapter 1
    chunks.append(make_chunk("owner_voice", "founder_dna_ch1", "Founder DNA Chapter 1", "Hensley_Founder_DNA_Chapter1 (1).pdf", "1", "Ch1_Origin_Question_and_Education", "owner_voice", "other", "founder_narrative", owner_allowed, owner_excluded, join_pages(ch1, [1])))
    chunks.append(make_chunk("owner_voice", "founder_dna_ch1", "Founder DNA Chapter 1", "Hensley_Founder_DNA_Chapter1 (1).pdf", "2", "Ch1_Knowledge_vs_Implementation_Gap", "owner_voice", "other", "founder_narrative", owner_allowed, owner_excluded, join_pages(ch1, [2])))
    chunks.append(make_chunk("owner_voice", "founder_dna_ch1", "Founder DNA Chapter 1", "Hensley_Founder_DNA_Chapter1 (1).pdf", "2-3", "Ch1_Personal_Inflection_and_Mission", "owner_voice", "other", "founder_narrative", owner_allowed, owner_excluded, join_pages(ch1, [2, 3]), contains_personal_health_narrative=True))

    # File 2: Founder DNA Chapter 2 (1 atomic chunk)
    chunks.append(make_chunk("owner_voice", "founder_dna_ch2", "Founder DNA Chapter 2", "Hensley_Founder_DNA_Chapter2 (1).pdf", "1", "Ch2_The_Great_Irony", "owner_voice", "other", "founder_narrative", owner_allowed, owner_excluded, join_pages(ch2, [1]), contains_personal_health_narrative=True))

    # File 3: Founder DNA Chapter 3 (secular vs faith split)
    chunks.append(make_chunk("owner_voice", "founder_dna_ch3", "Founder DNA Chapter 3", "Hensley_Founder_DNA_Full_Chapter3 (1).pdf", "1-2", "Ch3_Theory_Collapsed_and_Vestibular_Migraine", "owner_voice", "other", "founder_narrative", owner_allowed, owner_excluded, join_pages(ch3, [1]), contains_personal_health_narrative=True, qa_flags=["migraine_duration_conflict_with_ch1_ch2"]))
    chunks.append(make_chunk("owner_voice", "founder_dna_ch3", "Founder DNA Chapter 3", "Hensley_Founder_DNA_Full_Chapter3 (1).pdf", "2", "Ch3_The_God_I_Thought_I_Knew_and_Responsibility", "owner_voice", "other", "founder_narrative", owner_allowed, owner_excluded, join_pages(ch3, [2]), contains_faith_content=True))
    chunks.append(make_chunk("owner_voice", "founder_dna_ch3", "Founder DNA Chapter 3", "Hensley_Founder_DNA_Full_Chapter3 (1).pdf", "3", "Ch3_Survival_Tools_and_Origins", "owner_voice", "other", "founder_narrative", owner_allowed, owner_excluded, join_pages(ch3, [3])))

    # File 4: Founder DNA Chapter 4
    chunks.append(make_chunk("owner_voice", "founder_dna_ch4", "Founder DNA Chapter 4", "Hensley_Founder_DNA_Chapter4 (1).pdf", "1", "Ch4_Attachment_Is_Conditioned", "owner_voice", "other", "founder_narrative", owner_allowed, owner_excluded, join_pages(ch4, [1])))
    chunks.append(make_chunk("owner_voice", "founder_dna_ch4", "Founder DNA Chapter 4", "Hensley_Founder_DNA_Chapter4 (1).pdf", "1-2", "Ch4_Problem_With_Understanding_Alone", "owner_voice", "other", "founder_narrative", owner_allowed, owner_excluded, join_pages(ch4, [1, 2])))
    chunks.append(make_chunk("owner_voice", "founder_dna_ch4", "Founder DNA Chapter 4", "Hensley_Founder_DNA_Chapter4 (1).pdf", "2-3", "Ch4_The_Conditioning_Model_7_Step_Sequence", "owner_voice", "other", "founder_narrative", owner_allowed, owner_excluded, join_pages(ch4, [2, 3]), model_version="founder_dna_ch4_7step"))
    chunks.append(make_chunk("owner_voice", "founder_dna_ch4", "Founder DNA Chapter 4", "Hensley_Founder_DNA_Chapter4 (1).pdf", "3-4", "Ch4_Birth_of_Relational_Reconditioning", "owner_voice", "other", "founder_narrative", owner_allowed, owner_excluded, join_pages(ch4, [3, 4])))

    # File 6: Chapter 7 The Secure Generation
    chunks.append(make_chunk("owner_voice", "founder_dna_ch7", "The Secure Generation", "Chapter_7_The_Secure_Generation_Expanded (1).pdf", "1", "Ch7_Secure_Generation_Generational_Vision", "owner_voice", "other", "founder_manifesto", owner_allowed, owner_excluded, join_pages(ch7, [1]), contains_faith_content=False))
    chunks.append(make_chunk("owner_voice", "founder_dna_ch7", "The Secure Generation", "Chapter_7_The_Secure_Generation_Expanded (1).pdf", "1-2", "Ch7_Faith_and_The_Secure_Generation", "owner_voice", "other", "founder_manifesto", owner_allowed, owner_excluded, join_pages(ch7, [1, 2]), contains_faith_content=True))

    # File 7: Relational Reconditioning Model Comprehensive White Paper (13 pp., cross-page merges)
    wp_specs = [
        ("WP_Core_Thesis_and_Terminology", "1", [1], []),
        ("WP_Executive_Summary_and_Table", "2-3", [2, 3], ["verify_ARI_vs_AAI"]),
        ("WP_Scientific_Premises_1_to_6", "4-5", [4, 5], []),
        ("WP_Stage1_and_Stage2_Belief_Reconditioning", "6-7", [6, 7], []),
        ("WP_Stage3_and_Stage4_Capacity_Building", "8-9", [8, 9], []),
        ("WP_Stage5_and_Stage6_Security_Dominates", "10-11", [10, 11], []),
        ("WP_Hensley_Methodology_Mapping_and_Differentiators", "12", [12], []),
        ("WP_References", "13", [13], []),
    ]
    for sec_id, pg_lbl, pg_nums, flags in wp_specs:
        prio = "low" if sec_id == "WP_References" else "high"
        chunks.append(make_chunk(
            "clinical_knowledge_other", "white_paper_rrm_2026", "Relational Reconditioning Model White Paper",
            "Relational_Reconditioning_Model_Comprehensive_White_Paper.pdf", pg_lbl, sec_id,
            "clinical_knowledge", "other", "clinical_theory_whitepaper", clin_allowed, clin_excluded,
            join_pages(wp, pg_nums), role="canonical", canonical=True, retrieval_priority=prio,
            model_version="rrm_6stage", qa_flags=flags,
        ))

    return chunks


def main() -> None:
    chunks = build_batch2_chunks()
    print(f"Built {len(chunks)} Batch 2 spec-compliant chunks.")
    embedder = get_embedding_service()
    qdrant = get_qdrant_service()

    by_col: Dict[str, List[Dict[str, Any]]] = {}
    for c in chunks:
        by_col.setdefault(c["collection"], []).append(c)

    for col, items in by_col.items():
        qdrant.ensure_collection(col)
        vecs = embedder.embed_documents([it["text"] for it in items])
        points = [
            {"id": str(uuid.uuid4()), "vector": vec, "payload": {k: v for k, v in it.items() if k != "collection"}}
            for it, vec in zip(items, vecs)
        ]
        requests.put(f"{QDRANT_URL}/collections/{col}/points", json={"points": points}, timeout=30).raise_for_status()
        print(f"  Upserted {len(points)} Batch 2 chunks -> {col}")


if __name__ == "__main__":
    main()
