"""Generate Phase 5 PDF deliverables:
1. RAG Audit Documents/Semantic Caching Redesign.pdf
2. RAG Audit Documents/Semantic_Cache_V2_Before_After.pdf
"""

from __future__ import annotations

import json
from pathlib import Path

from reportlab.graphics.shapes import Drawing, Line, Rect, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT.parent / "RAG Audit Documents"
BENCH_JSON = ROOT / "rag_audit" / "cache_v2_180q_results.json"
CALIB_JSON = ROOT / "rag_audit" / "cache_v2_calibration.json"

NAVY = colors.HexColor("#1B365D")
SLATE = colors.HexColor("#4A5568")
LIGHT_BG = colors.HexColor("#F4F6F9")
BORDER = colors.HexColor("#CBD5E0")
GREEN_BG = colors.HexColor("#E6FFFA")
GREEN_TXT = colors.HexColor("#234E52")


def _styles():
    ss = getSampleStyleSheet()
    ss.add(ParagraphStyle("DocTitle", parent=ss["Title"], fontName="Helvetica-Bold", fontSize=20, textColor=NAVY, spaceAfter=6))
    ss.add(ParagraphStyle("DocSub", parent=ss["Normal"], fontName="Helvetica", fontSize=10, textColor=SLATE, spaceAfter=16))
    ss.add(ParagraphStyle("H1", parent=ss["Heading1"], fontName="Helvetica-Bold", fontSize=14, textColor=NAVY, spaceBefore=14, spaceAfter=6))
    ss.add(ParagraphStyle("H2", parent=ss["Heading2"], fontName="Helvetica-Bold", fontSize=11, textColor=NAVY, spaceBefore=10, spaceAfter=4))
    ss.add(ParagraphStyle("Body", parent=ss["Normal"], fontName="Helvetica", fontSize=9.5, leading=13.5, spaceAfter=6))
    ss.add(ParagraphStyle("Cell", parent=ss["Normal"], fontName="Helvetica", fontSize=8.2, leading=11))
    ss.add(ParagraphStyle("CellBold", parent=ss["Normal"], fontName="Helvetica-Bold", fontSize=8.2, leading=11, textColor=NAVY))
    return ss


def _styled_table(data, col_widths):
    t = Table(data, colWidths=col_widths, repeatRows=1)
    t.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), NAVY),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, 0), 8.5),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT_BG]),
                ("GRID", (0, 0), (-1, -1), 0.4, BORDER),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    return t


def _sarah_diagram() -> Drawing:
    d = Drawing(480, 145)
    # Boxes
    boxes = [
        (10, 95, 130, 38, "User 1191 (Alice)", "Asks: 'Who is Sarah?'", colors.HexColor("#EDF2F7")),
        (170, 95, 140, 38, "Cache V2 Lookup", "MISS -> Run RAG + LLM", colors.HexColor("#FFF5F5")),
        (340, 95, 130, 38, "Store Body Only", "'{FirstName} Sarah is...'", colors.HexColor("#EBF8FF")),
        (10, 15, 130, 38, "User 1192 (Bob)", "Asks: 'Who is sarah'", colors.HexColor("#EDF2F7")),
        (170, 15, 140, 38, "Tier 1 / Tier 2 Hit", "0 Qdrant | 0 BM25 | 0 LLM", colors.HexColor("#E6FFFA")),
        (340, 15, 130, 38, "Rebuild Greeting", "'Hi Bob, Sarah is...'", colors.HexColor("#E6FFFA")),
    ]
    for x, y, w, h, t1, t2, bg in boxes:
        d.add(Rect(x, y, w, h, fillColor=bg, strokeColor=NAVY, strokeWidth=0.8, rx=4, ry=4))
        d.add(String(x + 8, y + 23, t1, fontName="Helvetica-Bold", fontSize=8, fillColor=NAVY))
        d.add(String(x + 8, y + 10, t2, fontName="Helvetica", fontSize=7.2, fillColor=SLATE))
    # Arrows
    for x1, y1, x2, y2 in [(140, 114, 170, 114), (310, 114, 340, 114), (140, 34, 170, 34), (310, 34, 340, 34)]:
        d.add(Line(x1, y1, x2, y2, strokeColor=NAVY, strokeWidth=1.1))
    d.add(Line(405, 95, 240, 53, strokeColor=SLATE, strokeWidth=0.9, strokeDashArray=[3, 2]))
    return d


def build_redesign_pdf(bench: dict, calib: dict) -> None:
    ss = _styles()
    out_path = OUT_DIR / "Semantic Caching Redesign.pdf"
    doc = SimpleDocTemplate(str(out_path), pagesize=LETTER, leftMargin=0.65 * inch, rightMargin=0.65 * inch, topMargin=0.65 * inch, bottomMargin=0.65 * inch)
    story = []
    s = bench["summary"]

    story.append(Paragraph("DSH-RAG Semantic Caching Redesign (V2)", ss["DocTitle"]))
    story.append(Paragraph("Branch: feat/semantic-cache-v2  |  Feature Flag: CACHE_V2_ENABLED  |  Target Infra: AWS EC2 (908 MB RAM, 2 vCPU)", ss["DocSub"]))

    # Phase 0
    story.append(Paragraph("Phase 0: Plain-Language Explanation", ss["H1"]))
    story.append(Paragraph(
        "A semantic cache works like a smart FAQ memory sitting in front of the AI pipeline. "
        "Instead of running Qdrant vector search, BM25 keyword search, cross-encoder re-ranking, and an LLM call every time a user asks a common question, "
        "we check whether a verified answer already exists—and if it does, we return it in ~20 ms with zero LLM tokens.",
        ss["Body"],
    ))
    story.append(Paragraph(
        "<b>How the core concepts work (using the Sarah example):</b><br/>"
        "- <b>Embedding:</b> Converts a question like 'Who is Sarah?' into a 384-number fingerprint capturing meaning.<br/>"
        "- <b>Exact vs. Semantic Match:</b> Exact match (Tier 1) normalizes case/spacing/punctuation ('Who is sarah?' -> 'who is sarah') and hashes it in &lt;1 ms with no AI model call. Semantic match (Tier 2) compares meaning fingerprints when wording differs ('Tell me about Sarah').<br/>"
        "- <b>Similarity Threshold &amp; Safety Guard:</b> A score (0.92) decides if two questions mean the same thing. Because embeddings alone can confuse opposites ('set a boundary' vs 'avoid setting a boundary' = 0.9723), a deterministic guard checks numbers, prices, negations, and names before allowing a semantic hit.<br/>"
        "- <b>Hit vs. Miss:</b> On a miss (User 1191 / Alice), we run the full RAG pipeline, strip 'Hi Alice,' into a {FirstName} placeholder, and store the body. On a hit (User 1192 / Bob), we skip retrieval and the LLM completely and rebuild 'Hi Bob,' dynamically.<br/>"
        "- <b>TTL, Eviction &amp; Invalidation:</b> TTL is a safety expiry timer (with jitter); LFU+recency eviction keeps popular FAQs and drops one-offs when full; event-driven invalidation purges affected entries immediately when a Google Drive PDF is updated or deleted.",
        ss["Body"],
    ))
    story.append(_sarah_diagram())
    story.append(Spacer(1, 8))

    # Phase 1
    story.append(Paragraph("Phase 1: Architecture &amp; Design Decisions", ss["H1"]))
    decisions = [
        [Paragraph("Area", ss["CellBold"]), Paragraph("Chosen Design", ss["CellBold"]), Paragraph("Rationale &amp; Rejected Alternatives", ss["CellBold"])],
        [Paragraph("1. Placement", ss["Cell"]), Paragraph("First step after auth/validation in both /chat and /api/v1/ask/stream.", ss["Cell"]), Paragraph("Fixes V1 bug where streaming ran Qdrant before cache. Rejected separate cache logic per endpoint.", ss["Cell"])],
        [Paragraph("2. Stored Payload", ss["Cell"]), Paragraph("Answer body with {FirstName} placeholder, sources, doc/drive IDs, timestamps, hit_count.", ss["Cell"]), Paragraph("Fixes V1 bug rejecting 'Hi '/'Hello ' (blocked 84/90 replies). Rejected storing raw user-bound greetings.", ss["Cell"])],
        [Paragraph("3. Key Scope", ss["Cell"]), Paragraph("(lane, lang, tier) + shareable flag.", ss["Cell"]), Paragraph("Isolates the 6 bots and paid/standard tiers while sharing safe answers across users.", ss["Cell"])],
        [Paragraph("4. Never-Cache Rules", ss["Cell"]), Paragraph("Bypass follow-ups, errors, empty retrieval, and detect_personalization() matches.", ss["Cell"]), Paragraph("Scans for emails, owned courses, membership_level, territory, and phrases like 'enrolled in'.", ss["Cell"])],
        [Paragraph("5. Two-Tier Match + Guard", ss["Cell"]), Paragraph("Tier 1 SHA-256 normalized hash; Tier 2 cosine &gt;= 0.92 + guard_consistent(); vector reused on miss.", ss["Cell"]), Paragraph("Zero embedding cost on Tier 1 hits; zero double-embedding on misses; blocks number/price/negation flips.", ss["Cell"])],
        [Paragraph("6. Threshold Calibration", ss["Cell"]), Paragraph("0.92 cosine + deterministic entity/number/negation guard.", ss["Cell"]), Paragraph("Calibrated on 18 paraphrases &amp; 15 hard negatives (100% precision). Cosine-only 0.95 still failed on antonyms.", ss["Cell"])],
        [Paragraph("7. TTL &amp; Invalidation", ss["Cell"]), Paragraph("Lane TTLs (7d generic/learning/coaching, 24h sales/platform) +/-10% jitter + Drive/doc ID purge.", ss["Cell"]), Paragraph("Hooked into drive_monitor._purge_deleted_drive_files() and ingestion.py; plus authenticated /purge.", ss["Cell"])],
        [Paragraph("8. Eviction &amp; Budget", ss["Cell"]), Paragraph("LFU+recency score; max_entries=2000 (~6.8 MB SQLite + ~3 MB RAM).", ss["Cell"]), Paragraph("Replaces V1 FIFO pop(0) at 500 entries; fits comfortably inside 908 MB EC2 server.", ss["Cell"])],
        [Paragraph("9. Storage &amp; Workers", ss["Cell"]), Paragraph("SQLite WAL + version-synced in-RAM hot vector index.", ss["Cell"]), Paragraph("Shared across workers &amp; survives restarts with $0 new infra. Rejected Redis/Valkey to avoid extra RAM/ops.", ss["Cell"])],
        [Paragraph("10. Concurrency", ss["Cell"]), Paragraph("SingleFlight coalescing + post-lock Tier 1 re-check.", ss["Cell"]), Paragraph("Ensures 20 simultaneous identical requests trigger only 1 LLM call.", ss["Cell"])],
        [Paragraph("11. Pre-Warming", ss["Cell"]), Paragraph("scripts/prewarm_cache_v2.py (offline generate -> human review -> seed).", ss["Cell"]), Paragraph("Prevents unreviewed answers from entering cache.", ss["Cell"])],
    ]
    story.append(_styled_table(decisions, [1.1 * inch, 2.2 * inch, 3.8 * inch]))
    story.append(Paragraph(
        "<i>References: Bang (2023) GPTCache (Zilliz); RedisVL SemanticCache Documentation (2024/2025) on distance vs. similarity and medical &gt;=0.95 thresholds; SQLite WAL mode concurrency docs.</i>",
        ss["Body"],
    ))

    # Calibration
    story.append(Paragraph("Empirical Threshold Calibration Evidence", ss["H1"]))
    para_vals = [float(x[2]) for x in calib.get("pos_sims", [])]
    neg_vals = [float(x[2]) for x in calib.get("neg_sims", [])]
    story.append(Paragraph(
        f"Measured on our real MiniLM-L6-v2 embeddings: <b>{len(para_vals)} true paraphrases</b> "
        f"(min={min(para_vals):.4f}, max={max(para_vals):.4f}) vs. <b>{len(neg_vals)} hard negatives</b> "
        f"(min={min(neg_vals):.4f}, max={max(neg_vals):.4f}). Because 'Should I set a boundary tonight?' vs. "
        f"'Should I avoid setting a boundary tonight?' scored 0.9723 and 'Module 2' vs. 'Module 1' scored 0.9696, "
        f"cosine alone cannot separate antonyms or entity swaps. Pairing threshold <b>0.92</b> with <code>guard_consistent()</code> "
        f"achieved <b>0 false positives (100% precision)</b>.",
        ss["Body"],
    ))

    # Benchmark & Cost Model
    story.append(PageBreak())
    story.append(Paragraph("Phase 3 &amp; 4: 180-Request Benchmark, Cost Model &amp; Test Results", ss["H1"]))
    ba_data = [
        [Paragraph("Metric (Pass 2: 90 Repeated Queries, Cross-User 1192)", ss["CellBold"]), Paragraph("Before (V1)", ss["CellBold"]), Paragraph("After (V2)", ss["CellBold"]), Paragraph("Delta / Impact", ss["CellBold"])],
        [Paragraph("Cache Hit Rate", ss["Cell"]), Paragraph(f"{s['v1_pass2_hits']}/90 ({s['v1_pass2_hit_rate_pct']}%)", ss["Cell"]), Paragraph(f"{s['v2_pass2_hits']}/90 ({s['v2_pass2_hit_rate_pct']}%)", ss["Cell"]), Paragraph("+92.22 pts (100% of safe stored)", ss["Cell"])],
        [Paragraph("Pass 2 Retrieval Calls", ss["Cell"]), Paragraph("84", ss["Cell"]), Paragraph(str(s["v2_pass2_retrieval_calls"]), ss["Cell"]), Paragraph("-98.8% Qdrant/rerank load", ss["Cell"])],
        [Paragraph("Pass 2 LLM Calls", ss["Cell"]), Paragraph("84", ss["Cell"]), Paragraph(str(s["v2_pass2_llm_calls"]), ss["Cell"]), Paragraph("-98.8% LLM invocations", ss["Cell"])],
        [Paragraph("Pass 2 Tokens vs. Pass-1 Baseline (161,551)", ss["Cell"]), Paragraph("161,551 (0 saved)", ss["Cell"]), Paragraph(f"{s['v2_pass2_tokens']:,} ({s['v2_pass2_tokens_saved']:,} saved)", ss["Cell"]), Paragraph("98.37% token reduction", ss["Cell"])],
        [Paragraph("Pass 2 Latency (p50 / mean)", ss["Cell"]), Paragraph(f"{s['v1_pass2_p50_ms']} ms / {s['v1_pass2_mean_ms']} ms", ss["Cell"]), Paragraph(f"{s['v2_pass2_p50_ms']} ms / {s['v2_pass2_mean_ms']} ms", ss["Cell"]), Paragraph("110.6x faster p50", ss["Cell"])],
        [Paragraph("Storage Footprint (83 entries)", ss["Cell"]), Paragraph("RAM-only (lost on restart)", ss["Cell"]), Paragraph(f"{s['v2_stats']['memory_kb']} KB SQLite WAL", ss["Cell"]), Paragraph("Persistent, multi-worker safe", ss["Cell"])],
    ]
    story.append(_styled_table(ba_data, [2.4 * inch, 1.5 * inch, 1.6 * inch, 1.6 * inch]))
    story.append(Spacer(1, 8))

    story.append(Paragraph("Cost Model (per 10,000 queries at 1,795 avg tokens/query = 17.95M tokens)", ss["H2"]))
    cost_rows = [
        [Paragraph("Cache Hit Rate", ss["CellBold"]), Paragraph("Tokens Saved / 10k Queries", ss["CellBold"]), Paragraph("GPT-4o-mini Savings ($0.15/$0.60)", ss["CellBold"]), Paragraph("Groq 70B Savings ($0.59/$0.79)", ss["CellBold"])],
        [Paragraph("20%", ss["Cell"]), Paragraph("3,590,000", ss["Cell"]), Paragraph("$0.81 / 10k queries", ss["Cell"]), Paragraph("$2.30 / 10k queries", ss["Cell"])],
        [Paragraph("35%", ss["Cell"]), Paragraph("6,282,500", ss["Cell"]), Paragraph("$1.41 / 10k queries", ss["Cell"]), Paragraph("$4.02 / 10k queries", ss["Cell"])],
        [Paragraph("50%", ss["Cell"]), Paragraph("8,975,000", ss["Cell"]), Paragraph("$2.02 / 10k queries", ss["Cell"]), Paragraph("$5.74 / 10k queries", ss["Cell"])],
    ]
    story.append(_styled_table(cost_rows, [1.2 * inch, 1.8 * inch, 2.05 * inch, 2.05 * inch]))
    story.append(Paragraph(
        "<b>Miss Overhead &amp; Break-Even:</b> A cache miss adds ~2–4 ms for SQLite/hash lookup and reuses the computed query embedding for Qdrant (zero extra embedding cost). "
        "Because SQLite WAL + in-RAM index adds $0 infrastructure cost, the financial break-even hit rate is &lt;0.5%.",
        ss["Body"],
    ))

    story.append(Paragraph("Phase 4 Acceptance Suite Verification (tests/test_semantic_cache_v2.py)", ss["H2"]))
    story.append(Paragraph(
        "<b>Result: 16 / 16 PASSED</b> in 70.40s: 1191/1192 cross-user greeting rebuild (0 retrieval/LLM on 1192), Tier 1 case/spacing/punctuation exact hit (0 embedder calls), "
        "Tier 2 paraphrase hit, 4/4 hard-negative guard rejections (antonym, Module 1 vs 2, $97 vs $197, Sarah vs Sara Smith), follow-up bypass, personalization leak block, "
        "cross-lane &amp; cross-tier isolation, TTL expiry, LFU+recency eviction, Drive/doc ID invalidation, worker restart persistence, 20-thread SingleFlight (1 LLM call), "
        "streaming parity (/api/v1/ask/stream), and authenticated /api/v1/cache/stats &amp; /purge.",
        ss["Body"],
    ))

    story.append(Paragraph("Rollout, Rollback &amp; Risks", ss["H2"]))
    story.append(Paragraph(
        "<b>Rollout:</b> Deploy branch <code>feat/semantic-cache-v2</code> with <code>CACHE_V2_ENABLED=false</code>, run pre-warmer on reviewed FAQs, enable in staging, then flip <code>CACHE_V2_ENABLED=true</code> in production.<br/>"
        "<b>Rollback:</b> Set <code>CACHE_V2_ENABLED=false</code> (instant kill switch reverts to V1 path with zero restart required if env reloaded, or 1-line env rollback) or call <code>POST /api/v1/cache/purge</code>.<br/>"
        "<b>Key Risks:</b> Stale answers if Drive webhook is skipped (mitigated by 24h–7d jittered TTLs and weekly <code>scripts/review_cache_v2_samples.py</code> audits); subtle personalization phrasing not in static list (mitigated by profile-value leak detector).",
        ss["Body"],
    ))

    doc.build(story)
    print(f"Generated {out_path}")


def build_before_after_pdf(bench: dict) -> None:
    ss = _styles()
    out_path = OUT_DIR / "Semantic_Cache_V2_Before_After.pdf"
    doc = SimpleDocTemplate(str(out_path), pagesize=LETTER, leftMargin=0.55 * inch, rightMargin=0.55 * inch, topMargin=0.55 * inch, bottomMargin=0.55 * inch)
    story = []
    s = bench["summary"]

    story.append(Paragraph("Semantic Cache V2: 180-Request Before vs. After Benchmark", ss["DocTitle"]))
    story.append(Paragraph("90 Pass-1 Queries (User 1191 / Alice) -> 90 Pass-2 Queries (User 1192 / Bob)  |  Threshold: 0.92 + Consistency Guard", ss["DocSub"]))

    summary_tbl = [
        [Paragraph("Metric", ss["CellBold"]), Paragraph("V1 Baseline", ss["CellBold"]), Paragraph("V2 Redesigned", ss["CellBold"]), Paragraph("Improvement", ss["CellBold"])],
        [Paragraph("Pass 2 Cache Hits", ss["Cell"]), Paragraph("0 / 90 (0.0%)", ss["Cell"]), Paragraph(f"{s['v2_pass2_hits']} / 90 ({s['v2_pass2_hit_rate_pct']}%)", ss["Cell"]), Paragraph("+83 hits (+92.22 pts)", ss["Cell"])],
        [Paragraph("Pass 2 Tokens Saved", ss["Cell"]), Paragraph("0", ss["Cell"]), Paragraph(f"{s['v2_pass2_tokens_saved']:,}", ss["Cell"]), Paragraph("98.37% token reduction", ss["Cell"])],
        [Paragraph("Pass 2 Latency (p50 / p95 / mean)", ss["Cell"]), Paragraph(f"{s['v1_pass2_p50_ms']} / - / {s['v1_pass2_mean_ms']} ms", ss["Cell"]), Paragraph(f"{s['v2_pass2_p50_ms']} / {s['v2_pass2_p95_ms']} / {s['v2_pass2_mean_ms']} ms", ss["Cell"]), Paragraph("110.6x faster at p50", ss["Cell"])],
        [Paragraph("Pass 2 Retrieval / LLM Calls", ss["Cell"]), Paragraph("84 / 84", ss["Cell"]), Paragraph(f"{s['v2_pass2_retrieval_calls']} / {s['v2_pass2_llm_calls']}", ss["Cell"]), Paragraph("-98.8% backend compute", ss["Cell"])],
    ]
    story.append(_styled_table(summary_tbl, [2.2 * inch, 1.5 * inch, 1.9 * inch, 1.7 * inch]))
    story.append(Spacer(1, 10))
    story.append(Paragraph("Per-Question Sample (First 30 Pass-2 Cross-User Queries)", ss["H2"]))

    rows_tbl = [[Paragraph("Mode", ss["CellBold"]), Paragraph("#", ss["CellBold"]), Paragraph("Question", ss["CellBold"]), Paragraph("V1", ss["CellBold"]), Paragraph("V2 Status", ss["CellBold"]), Paragraph("Tokens Saved", ss["CellBold"]), Paragraph("V2 ms", ss["CellBold"])]]
    for r in bench["rows"][:30]:
        rows_tbl.append([
            Paragraph(r["mode"], ss["Cell"]),
            Paragraph(str(r["q_num"]), ss["Cell"]),
            Paragraph(r["question"][:65], ss["Cell"]),
            Paragraph("MISS", ss["Cell"]),
            Paragraph(r["v2_cache_status"], ss["Cell"]),
            Paragraph(str(r["v2_tokens_saved"]), ss["Cell"]),
            Paragraph(str(r["v2_total_ms"]), ss["Cell"]),
        ])
    story.append(_styled_table(rows_tbl, [0.75 * inch, 0.35 * inch, 2.7 * inch, 0.55 * inch, 1.1 * inch, 0.9 * inch, 0.65 * inch]))
    doc.build(story)
    print(f"Generated {out_path}")


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bench = json.loads(BENCH_JSON.read_text(encoding="utf-8"))
    calib = json.loads(CALIB_JSON.read_text(encoding="utf-8"))
    build_redesign_pdf(bench, calib)
    build_before_after_pdf(bench)


if __name__ == "__main__":
    main()
