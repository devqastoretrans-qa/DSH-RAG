import os
import json
import pandas as pd

DATASET_35_PATH = os.path.join(os.path.dirname(__file__), "dataset.json")
OUT_XLSX = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "Test Suit Documents", "Manual_Test_Sheet_66Q.xlsx")
)

EXTRA_QUESTIONS = [
    # Clinical Educator (+5 -> 11 total)
    {
        "bot": "Clinical Educator",
        "question": "How does the SOLACE tool work?",
        "expected_answer": "You move through about five screens. On each one, you either pick a sensation from a preset list and rate its intensity from 1 (doc_204a84ce_SOLACE_FAQ_V1.docx.pdf, Page 1)",
    },
    {
        "bot": "Clinical Educator",
        "question": "Where do I find the Boundary Ladder tool?",
        "expected_answer": "Under the Tools tab. (doc_2599e10e_Boundary_Ladder_FAQ_V1.docx.pdf, Page 1)",
    },
    {
        "bot": "Clinical Educator",
        "question": "What happens when I first open Fast Down Shift?",
        "expected_answer": "You'll see an instruction screen first. It nudges you to try other (doc_2fe9a351_Fast_Down_Shift_FAQ_V1.docx.pdf, Page 1)",
    },
    {
        "bot": "Clinical Educator",
        "question": "What is the point of SOLACE if it doesn't compare before and after?",
        "expected_answer": "No, SOLACE isn't designed to compare before and after, since the point is noticing, not necessarily changing the sensation. (doc_204a84ce_SOLACE_FAQ_V1.docx.pdf, Page 2)",
    },
    {
        "bot": "Clinical Educator",
        "question": "What is Boundary Ladder used for when starting out?",
        "expected_answer": "Setting a boundary with your partner and escalating your approach (doc_2599e10e_Boundary_Ladder_FAQ_V1.docx.pdf, Page 2)",
    },
    # Program Advisor (+5 -> 11 total)
    {
        "bot": "Program Advisor",
        "question": "What is included in the 4-Week Transformation Package?",
        "expected_answer": "Four 60-minute weekly sessions + direct WhatsApp voice-note support. (doc_1a75c3a3_Sales_Programs_and_Masterclasses_Catalog.pdf, Page 2)",
    },
    {
        "bot": "Program Advisor",
        "question": "How much does the 4-Week Transformation Package cost?",
        "expected_answer": "$1,200 (doc_1a75c3a3_Sales_Programs_and_Masterclasses_Catalog.pdf, Page 2)",
    },
    {
        "bot": "Program Advisor",
        "question": "Who is the Healing Anxious Attachment Masterclass engineered for?",
        "expected_answer": "specifically engineered for anxious attachers (doc_1a75c3a3_Sales_Programs_and_Masterclasses_Catalog.pdf, Page 1)",
    },
    {
        "bot": "Program Advisor",
        "question": "What does The Attachment Compass: Book & Workbook cover?",
        "expected_answer": "Dr. Sarah Hensley's bestselling definitive guide to understanding attachment styles, somatic triggers, (doc_1a75c3a3_Sales_Programs_and_Masterclasses_Catalog.pdf, Page 2)",
    },
    {
        "bot": "Program Advisor",
        "question": "Where can I book a consultation?",
        "expected_answer": "https://doctorsarahhensley.com/book-consultation (doc_1a75c3a3_Sales_Programs_and_Masterclasses_Catalog.pdf, Page 2)",
    },
    # Platform Help (+5 -> 11 total)
    {
        "bot": "Platform Help",
        "question": "Where do I enter my username or email for WooCommerce My Account?",
        "expected_answer": "Go to https://dshstaging.doctorsarahhensley.com/my-account/, enter your Username or email address and Password, and click the Login button. (doc_520ca4f7_DSH_PLATFORM_USER_GUIDE.pdf, Page 2)",
    },
    {
        "bot": "Platform Help",
        "question": "What button do I click to sign in on /my-account/?",
        "expected_answer": "click the Login button. (doc_520ca4f7_DSH_PLATFORM_USER_GUIDE.pdf, Page 2)",
    },
    {
        "bot": "Platform Help",
        "question": "What is the verified portal URL in the DSH Platform User Guide?",
        "expected_answer": "https://dshstaging.doctorsarahhensley.com/ (doc_520ca4f7_DSH_PLATFORM_USER_GUIDE.pdf, Page 1)",
    },
    {
        "bot": "Platform Help",
        "question": "Does the DSH Platform User Guide cover Billing and Policies?",
        "expected_answer": "Verified Platform Navigation, Account Access, Courses, Coaching Booking, Billing, Policies, and Support Reference (doc_520ca4f7_DSH_PLATFORM_USER_GUIDE.pdf, Page 1)",
    },
    {
        "bot": "Platform Help",
        "question": "Is there an Affiliate Account Sign In option mentioned in the guide?",
        "expected_answer": "Affiliate Account Sign In: If you are logging in specifically as an aff (doc_520ca4f7_DSH_PLATFORM_USER_GUIDE.pdf, Page 2)",
    },
    # Owner Agent (+5 -> 11 total)
    {
        "bot": "Owner Agent",
        "question": "Are online attachment quizzes scientifically valid according to Dr. Sarah Hensley?",
        "expected_answer": "Online attachment quizzes are not credible and offer no scientific validity around proper attachment style assessment. (doc_b3b22c3e_DSH_OWNER_FAQS_AND_PHILOSOPHY.pdf, Page 1)",
    },
    {
        "bot": "Owner Agent",
        "question": "What does Hybrid Group coaching add on top of self-paced coursework?",
        "expected_answer": "Hybrid Group programs add live coaching calls, community accountability, real-time attunement, and Q&A tailored to your situation. (doc_b3b22c3e_DSH_OWNER_FAQS_AND_PHILOSOPHY.pdf, Page 2)",
    },
    {
        "bot": "Owner Agent",
        "question": "Who is Dr. Sarah Hensley?",
        "expected_answer": "Dr. Sarah Hensley, widely known as \"The Love Doc\" and \"The Dating Decoder,\" is a social psychologist, researcher, educator, podcaster, (doc_cdcfd2d0_DSH_OWNER_VOICE_GUIDE.pdf, Page 1)",
    },
    {
        "bot": "Owner Agent",
        "question": "Why does Dr. Hensley compare attachment coaching to a sports coach?",
        "expected_answer": "Rather than spending years simply dissecting past history, Dr. Hensley compares attachment coaching to a sports coach providing immediate, play-by-play winning strategies for the current game. (doc_cdcfd2d0_DSH_OWNER_VOICE_GUIDE.pdf, Page 2)",
    },
    {
        "bot": "Owner Agent",
        "question": "Can Dr. Hensley's action plans help if divorce has already been filed?",
        "expected_answer": "Her action plans help both couples in crisis (even when therapy previously failed or divorce has been filed) (doc_cdcfd2d0_DSH_OWNER_VOICE_GUIDE.pdf, Page 2)",
    },
    # Learning Agent (+5 -> 11 total)
    {
        "bot": "Learning Agent",
        "question": "What accompanies the 12-week signature curriculum in Achieving Your Attachment Security?",
        "expected_answer": "accompanied by the 90-page interactive master workbook. (doc_baeeeb83_Learning_Agent_Curriculum_and_Study_Guide.pdf, Page 2)",
    },
    {
        "bot": "Learning Agent",
        "question": "What is the exact title of the ex-back program in the Learning Agent curriculum?",
        "expected_answer": "How to Get Your Ex Back the Secure Way with Dr. Sarah Hensley (doc_baeeeb83_Learning_Agent_Curriculum_and_Study_Guide.pdf, Page 2)",
    },
    {
        "bot": "Learning Agent",
        "question": "Who is the author/publisher of the Learning Agent Master Curriculum & Study Guide?",
        "expected_answer": "Dr. Sarah Hensley | Hensley Media & Consulting, LLC (doc_baeeeb83_Learning_Agent_Curriculum_and_Study_Guide.pdf, Page 1)",
    },
    {
        "bot": "Learning Agent",
        "question": "What is the pedagogical mandate of the Learning Agent Master Curriculum & Study Guide?",
        "expected_answer": "This document serves as the authoritative academic repository and instructional guide for the DSH Learning Agent (doc_baeeeb83_Learning_Agent_Curriculum_and_Study_Guide.pdf, Page 1)",
    },
    {
        "bot": "Learning Agent",
        "question": "Is Achieving Your Attachment Security available as a self-paced coaching program?",
        "expected_answer": "Comprehensive self-paced version of Dr. Hensley's 12-week signature curriculum accompanied by the 90-page interactive master workbook. (doc_baeeeb83_Learning_Agent_Curriculum_and_Study_Guide.pdf, Page 2)",
    },
    # Coaching Agent (+6 -> 11 total)
    {
        "bot": "Coaching Agent",
        "question": "How should an interaction be completed in Emotional Safety & Non-Punitive Repair?",
        "expected_answer": "Complete the interaction with reassurance and affectionate connection. (doc_94de6183_Coaching_Agent_Interactive_Playbook.pdf, Page 2)",
    },
    {
        "bot": "Coaching Agent",
        "question": "What does the Coaching Agent Interactive Playbook establish?",
        "expected_answer": "This playbook establishes the operational standards, clinical frameworks, and interactive dialogue flows for the DSH Coaching Agent (doc_94de6183_Coaching_Agent_Interactive_Playbook.pdf, Page 1)",
    },
    {
        "bot": "Coaching Agent",
        "question": "Name three punitive aftermath behaviors to eliminate.",
        "expected_answer": "cold shoulder, passive aggression, or withholding intimacy. (doc_94de6183_Coaching_Agent_Interactive_Playbook.pdf, Page 2)",
    },
    {
        "bot": "Coaching Agent",
        "question": "What is the goal of consistent warmth after a conflict?",
        "expected_answer": "Re-establish emotional safety through consistent warmth. (doc_94de6183_Coaching_Agent_Interactive_Playbook.pdf, Page 2)",
    },
    {
        "bot": "Coaching Agent",
        "question": "Who published the Coaching Agent Interactive Playbook?",
        "expected_answer": "Dr. Sarah Hensley | Hensley Media & Consulting, LLC (doc_94de6183_Coaching_Agent_Interactive_Playbook.pdf, Page 1)",
    },
    {
        "bot": "Coaching Agent",
        "question": "What is the Daily Rule in The No-Fail Conflict Resolution Protocol?",
        "expected_answer": "Daily Rule: Only ONE (doc_94de6183_Coaching_Agent_Interactive_Playbook.pdf, Page 2)",
    },
]


def main():
    with open(DATASET_35_PATH, "r", encoding="utf-8") as f:
        base = json.load(f)

    rows = []
    for item in base:
        rows.append({
            "Bot Name": item["bot"],
            "Question": item["question"],
            "Expected Output": f"{item['expected_answer']} ({item['source_file']}, {item['source_page']})",
        })
    for item in EXTRA_QUESTIONS:
        rows.append({
            "Bot Name": item["bot"],
            "Question": item["question"],
            "Expected Output": item["expected_answer"],
        })

    # Sort by bot order and number 1..66
    bot_order = [
        "Clinical Educator",
        "Program Advisor",
        "Platform Help",
        "Owner Agent",
        "Learning Agent",
        "Coaching Agent",
    ]
    rows.sort(key=lambda r: bot_order.index(r["Bot Name"]))
    for idx, r in enumerate(rows, 1):
        r["No."] = idx

    df = pd.DataFrame(rows, columns=["No.", "Bot Name", "Question", "Expected Output"])
    os.makedirs(os.path.dirname(OUT_XLSX), exist_ok=True)
    df.to_excel(OUT_XLSX, index=False)
    print(f"Created {OUT_XLSX} with {len(df)} questions.")


if __name__ == "__main__":
    main()
