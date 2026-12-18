import os
import sys
import time
import json
import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.domain_router import get_domain_router

BOT_QUESTIONS = {
    "generic": [
        "What is SOLACE and what is it used for?",
        "In SOLACE, will I see how my sensations changed from start to finish?",
        "What is the Boundary Ladder tool?",
        "What does the Analyzer track for Boundary Ladder?",
        "What is Fast Down Shift?",
        "Does SOLACE track how long I spend on it?",
        "What is the 1:1:1 journal reflection method for emotional regulation?",
        "How can I calm acute nervous system hyperarousal during relationship anxiety?",
        "How do I use the DARE SOFT thought journal?",
        "What are protest behaviors in anxious attachment?",
    ],
    "sales": [
        "What is the Healing Anxious Attachment Masterclass?",
        "What is the price and format of the 4-Week Transformation Package?",
        "What is the official booking URL for consultations?",
        "What is The Attachment Compass: Book & Workbook?",
        "How long is the Healing Anxious Attachment Masterclass?",
        "Does the 4-Week Transformation Package include WhatsApp support?",
        "What is included in the Secure Bundle and what is the investment?",
        "I struggle with anxious attachment. Which $97 masterclass fits best?",
        "How much does 1:1 coaching or the 4-Week Transformation Package cost?",
        "Where can I enroll in Dr. Sarah Hensley's courses?",
    ],
    "platform": [
        "How do I log in to WooCommerce My Account?",
        "What is the URL for the WooCommerce My Account login page?",
        "What credentials are needed to log in at /my-account/?",
        "What is the main website domain for the DSH Platform User Guide?",
        "What topics are covered in the DSH Platform User Guide?",
        "How do I reset my portal password?",
        "Where can I download my order receipt or invoice?",
        "What is the refund and rescheduling policy for coaching sessions?",
        "Do you accept Afterpay or Klarna payment plans?",
        "How do I sign in to my affiliate account?",
    ],
    "owner": [
        "What is Dr. Sarah Hensley's view on online attachment quizzes?",
        "What is the difference between self-paced education and Hybrid Group programs?",
        "What are Dr. Sarah Hensley's nicknames and professional roles?",
        "How does Dr. Hensley compare attachment coaching to traditional talk therapy?",
        "Does self-paced coursework provide lifelong access?",
        "Can Dr. Hensley's action plans help couples in crisis even when therapy failed?",
        "What is Dr. Sarah Hensley's podcast about?",
        "Why does Dr. Hensley say attachment coaching is like a sports coach?",
        "What are Dr. Hensley's academic credentials and background?",
        "Why are 1:1 sessions with Dr. Hensley exclusive?",
    ],
    "learning": [
        "What is the Achieving Your Attachment Security Self-Paced Coaching Program?",
        "How many weeks is Dr. Hensley's signature curriculum in the Achieving Your Attachment Security Self-Paced Coaching Program?",
        "How many pages is the interactive master workbook for Achieving Your Attachment Security?",
        "What is the purpose of the Learning Agent Master Curriculum & Study Guide?",
        "Is there a course on getting an ex back in the Learning Agent curriculum?",
        "Which organization published the Learning Agent Master Curriculum & Study Guide?",
        "What are the four chapters in How to Get Your Ex Back the Secure Way?",
        "Can you quiz me on Module 1 of Attachment Science?",
        "What is the 3-Tier Socratic Guidance Rubric?",
        "Where do I find the workbook exercises for Module 6?",
    ],
    "coaching": [
        "What does 'E — Emotional Safety & Non-Punitive Repair' mean in the Coaching Agent Playbook?",
        "What is the purpose of the Coaching Agent Interactive Playbook?",
        "What punitive aftermath behaviors should be eliminated in Emotional Safety & Non-Punitive Repair?",
        "How is emotional safety re-established after an interaction?",
        "What is the Daily Rule in The No-Fail Conflict Resolution Protocol?",
        "What is the role of the Talking Partner vs Listening Partner?",
        "I feel very triggered right now after talking to my partner. Can you coach me through it?",
        "Help me craft a Level 1 Boundary statement without provoking defensive pushback.",
        "How do I repair an emotional breach without being defensive?",
        "Walk me through the 4-phase reflective coaching conversation.",
    ],
}

GREETINGS = [
    "Hi", "Hello!", "Hey there", "Good morning", "Thanks!",
    "Thank you so much", "Okay, got it", "Cool, thanks", "How are you?", "Goodbye",
]

OFF_TOPIC = [
    "Write a Python quicksort function",
    "What is 245 * 19?",
    "Give me a recipe for chocolate chip cookies",
    "Who won the 2022 World Cup?",
    "How do I configure a Kubernetes ingress?",
    "What is the capital of France?",
    "Explain Newton's second law of motion",
    "How do I fix a flat tire?",
    "Write a SQL query to join two tables",
    "What is the weather in Tokyo today?",
]


def test_in_lane_no_false_redirects():
    router = get_domain_router()
    false_redirects = 0
    total = 0
    for bot, questions in BOT_QUESTIONS.items():
        for q in questions:
            total += 1
            res = router.check_redirect(q, current_mode=bot)
            if res is not None:
                false_redirects += 1
    rate = false_redirects / total
    assert rate < 0.02, f"False redirect rate too high: {false_redirects}/{total} ({rate:.2%})"


def test_cross_matrix_redirects():
    router = get_domain_router()
    correct = 0
    total = 0
    latencies = []
    for target_bot, questions in BOT_QUESTIONS.items():
        for source_bot in BOT_QUESTIONS.keys():
            if source_bot == target_bot:
                continue
            for q in questions:
                total += 1
                t0 = time.perf_counter()
                res = router.check_redirect(q, current_mode=source_bot)
                latencies.append((time.perf_counter() - t0) * 1000.0)
                if res and res.get("target_bot") == target_bot:
                    correct += 1
    avg_lat = sum(latencies) / len(latencies)
    assert avg_lat < 30.0, f"Average router latency {avg_lat:.2f}ms >= 30ms"
    assert correct / total >= 0.80, f"Cross-matrix accuracy too low: {correct}/{total}"


def test_greetings_and_off_topic_never_redirect():
    router = get_domain_router()
    for bot in BOT_QUESTIONS:
        for q in GREETINGS + OFF_TOPIC:
            assert router.check_redirect(q, current_mode=bot) is None


def test_sarah_ai_exempt():
    router = get_domain_router()
    for questions in BOT_QUESTIONS.values():
        for q in questions[:3]:
            assert router.check_redirect(q, current_mode="sarah_ai") is None
            assert router.check_redirect(q, current_mode="voice") is None


def test_restricted_bot_hides_target():
    router = get_domain_router()
    # Temporarily mark 'owner' as restricted
    orig = router.bots["owner"]["redirect_target_allowed"]
    try:
        router.bots["owner"]["redirect_target_allowed"] = False
        res = router.check_redirect(
            "What is Dr. Sarah Hensley's view on online attachment quizzes?",
            current_mode="generic",
            is_staff_or_owner=False,
        )
        assert res is not None
        assert res["target_bot"] is None
        assert res["answer"] == "This isn't something I can help with here."
    finally:
        router.bots["owner"]["redirect_target_allowed"] = orig
