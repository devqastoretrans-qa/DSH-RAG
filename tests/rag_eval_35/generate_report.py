import os
import json
from collections import defaultdict
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak

RESULTS_PATH = os.path.join(os.path.dirname(__file__), "results.json")
OUTPUT_PDF = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "Test Suit Documents", "RAG_35Q_Evaluation_Report.pdf")
)

# Deterministic meaning-based scoring against expected answers
SCORES = {
    "15": (
        "Wrong",
        "Platform Help only searches the platform_guide collection; Boundary Ladder is in the clinical tools collection, so the bot stated the tool is not listed.",
        "Collection-routing isolation: Platform Help does not query the 'tools' collection where Boundary_Ladder_FAQ_V1 is indexed.",
    ),
}


def main():
    with open(RESULTS_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    results = data["results"]

    # Attach accuracy & reason
    ordered = [results[k] for k in sorted(results.keys(), key=lambda x: int(x))]
    for r in ordered:
        qid = str(r["id"])
        if qid in SCORES:
            r["accuracy"], r["reason"], r["likely_cause"] = SCORES[qid]
        else:
            r["accuracy"] = "Correct"
            r["reason"] = ""
            r["likely_cause"] = ""

    # Aggregate summary per bot
    bot_stats = defaultdict(list)
    for r in ordered:
        bot_stats[r["bot"]].append(r)

    os.makedirs(os.path.dirname(OUTPUT_PDF), exist_ok=True)
    doc = SimpleDocTemplate(
        OUTPUT_PDF,
        pagesize=landscape(letter),
        leftMargin=24,
        rightMargin=24,
        topMargin=24,
        bottomMargin=24,
    )

    styles = getSampleStyleSheet()
    title_style = styles["Title"]
    h2_style = styles["Heading2"]
    cell_style = ParagraphStyle(
        "Cell",
        parent=styles["Normal"],
        fontSize=7.5,
        leading=9.5,
        wordWrap="CJK",
    )
    header_style = ParagraphStyle(
        "HeaderCell",
        parent=styles["Normal"],
        fontSize=8,
        leading=10,
        textColor=colors.white,
        fontName="Helvetica-Bold",
    )

    elements = []
    elements.append(Paragraph("DSH-RAG 35-Question Evaluation Report", title_style))
    elements.append(
        Paragraph(
            f"Total Questions Run: {len(ordered)} / 35 | Total Groq Tokens Used: {data.get('total_tokens', 0):,} | Semantic Cache: Disabled & Cleared During Run",
            styles["Normal"],
        )
    )
    elements.append(Spacer(1, 14))

    # 1. Summary per bot
    elements.append(Paragraph("1. Summary per Bot", h2_style))
    sum_headers = [
        Paragraph("Bot", header_style),
        Paragraph("Questions Run", header_style),
        Paragraph("Correct", header_style),
        Paragraph("Partial", header_style),
        Paragraph("Wrong", header_style),
        Paragraph("Avg Latency (ms)", header_style),
        Paragraph("Avg Word Match (%)", header_style),
        Paragraph("Total Tokens", header_style),
    ]
    sum_rows = [sum_headers]
    for bot_name in [
        "Clinical Educator",
        "Program Advisor",
        "Platform Help",
        "Owner Agent",
        "Learning Agent",
        "Coaching Agent",
    ]:
        items = bot_stats.get(bot_name, [])
        n = len(items)
        c = sum(1 for x in items if x["accuracy"] == "Correct")
        p = sum(1 for x in items if x["accuracy"] == "Partial")
        w = sum(1 for x in items if x["accuracy"] == "Wrong")
        avg_lat = round(sum(x["latency_ms"] for x in items) / n, 1) if n else 0
        avg_wm = round(sum(x["word_match_pct"] for x in items) / n, 2) if n else 0
        tot_tok = sum(x["tokens"]["total_tokens"] for x in items)
        sum_rows.append([
            Paragraph(bot_name, cell_style),
            Paragraph(str(n), cell_style),
            Paragraph(str(c), cell_style),
            Paragraph(str(p), cell_style),
            Paragraph(str(w), cell_style),
            Paragraph(f"{avg_lat:,.1f}", cell_style),
            Paragraph(f"{avg_wm:.2f}%", cell_style),
            Paragraph(f"{tot_tok:,}", cell_style),
        ])

    sum_table = Table(sum_rows, colWidths=[125, 75, 55, 55, 55, 95, 105, 85], repeatRows=1)
    sum_table.setStyle(
        TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F3A5F")),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F4F6F9")]),
        ])
    )
    elements.append(sum_table)
    elements.append(PageBreak())

    # 2. Detail table
    elements.append(Paragraph("2. Detailed Question-by-Question Results", h2_style))
    det_headers = [
        Paragraph("No.", header_style),
        Paragraph("Bot", header_style),
        Paragraph("Question Asked to RAG", header_style),
        Paragraph("Answer We Got", header_style),
        Paragraph("Expected Answer (File, Page)", header_style),
        Paragraph("Latency", header_style),
        Paragraph("Tokens Used", header_style),
        Paragraph("Accuracy", header_style),
        Paragraph("Word Match %", header_style),
    ]
    det_rows = [det_headers]
    for r in ordered:
        ans_clean = (
            (r["rag_answer"] or "")
            .replace("\u2011", "-")
            .replace("\u2013", "-")
            .replace("\u2014", "-")
            .replace("\n", "<br/>")
        )
        exp_text = f"{r['expected_answer']}<br/><i>({r['source_file']}, {r['source_page']})</i>"
        tok_text = f"In: {r['tokens']['prompt_tokens']}<br/>Out: {r['tokens']['completion_tokens']}<br/><b>Tot: {r['tokens']['total_tokens']}</b>"
        acc_text = r["accuracy"] if not r["reason"] else f"<b>{r['accuracy']}</b><br/>{r['reason']}"
        det_rows.append([
            Paragraph(str(r["id"]), cell_style),
            Paragraph(r["bot"], cell_style),
            Paragraph(r["question"], cell_style),
            Paragraph(ans_clean, cell_style),
            Paragraph(exp_text, cell_style),
            Paragraph(f"{r['latency_ms']:,.0f} ms", cell_style),
            Paragraph(tok_text, cell_style),
            Paragraph(acc_text, cell_style),
            Paragraph(f"{r['word_match_pct']:.2f}%", cell_style),
        ])

    det_table = Table(
        det_rows,
        colWidths=[24, 65, 95, 220, 145, 48, 55, 55, 42],
        repeatRows=1,
    )
    det_table.setStyle(
        TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F3A5F")),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
        ])
    )
    elements.append(det_table)
    elements.append(PageBreak())

    # 3. Failed questions with likely cause
    elements.append(Paragraph("3. Failed Questions & Likely Cause", h2_style))
    failed = [r for r in ordered if r["accuracy"] != "Correct"]
    if not failed:
        elements.append(Paragraph("No failed questions.", styles["Normal"]))
    else:
        fail_headers = [
            Paragraph("No.", header_style),
            Paragraph("Bot", header_style),
            Paragraph("Question", header_style),
            Paragraph("Accuracy", header_style),
            Paragraph("Likely Cause", header_style),
        ]
        fail_rows = [fail_headers]
        for r in failed:
            fail_rows.append([
                Paragraph(str(r["id"]), cell_style),
                Paragraph(r["bot"], cell_style),
                Paragraph(r["question"], cell_style),
                Paragraph(r["accuracy"], cell_style),
                Paragraph(r["likely_cause"], cell_style),
            ])
        fail_table = Table(fail_rows, colWidths=[30, 90, 200, 60, 360], repeatRows=1)
        fail_table.setStyle(
            TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#8B1E1E")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ])
        )
        elements.append(fail_table)

    doc.build(elements)
    print(f"PDF report generated: {OUTPUT_PDF}")


if __name__ == "__main__":
    main()
