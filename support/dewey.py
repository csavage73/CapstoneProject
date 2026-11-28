"""
StudyPath — Dewey, the study chat (UC-41). Answers general questions about the student's plan
and progress with an AI model (Gemini), using a short summary of the student's own data.

Dewey can't change anything: it has no tools, only the summary below. The plan still comes
from the rule-based engine in planning/weekly_plan.py. The views in studypath_ui only call
the functions here.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from assessments import baseline, practice
from planning import weekly_plan
from planning.models import StudyProfile

from .models import ChatMessage, ChatSession

log = logging.getLogger(__name__)

MAX_MESSAGE_LENGTH = 1000
DAILY_LIMIT = 50          # questions per student per day, to keep API costs in check
HISTORY_MESSAGES = 20     # earlier messages sent with each question so Dewey remembers the chat
MAX_REPLY_TOKENS = 600
TIMEOUT_MS = 20_000      # per model; the next model is tried after this
# Errors that mean "try another model": overloaded, too many requests, model retired, timed out.
RETRY_ON = {404, 429, 500, 503, 504}

SUGGESTIONS = [
    "Why does my plan give the most time to this section?",
    "How is my composite score calculated?",
    "What should I focus on this week?",
]

NOT_CONFIGURED = "Dewey isn't available right now. Please try again later."
UNAVAILABLE = "Sorry, I couldn't come up with an answer just now. Please try again in a minute."


class DeweyError(Exception):
    """Raised with a message that's safe to show the student."""

    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


# --------------------------------------------------------------------------- conversation

def current_session(user, create=False):
    """The student's ongoing chat (one at a time), or None when there isn't one."""
    session = ChatSession.objects.filter(user=user, ended_at__isnull=True).first()
    if session is None and create:
        session = ChatSession.objects.create(user=user)
    return session


def messages(user):
    """The ongoing chat's messages, oldest first, as {"from": "me"|"dewey", "text"}."""
    session = current_session(user)
    if session is None:
        return []
    return [
        {"from": "me" if m.sender_type == ChatMessage.SenderType.USER else "dewey", "text": m.message}
        for m in session.messages.order_by("sent_at", "id")
    ]


def new_chat(user):
    """End the ongoing chat; the next question starts a fresh one. Old chats are kept."""
    ChatSession.objects.filter(user=user, ended_at__isnull=True).update(ended_at=timezone.now())


def ask(user, text):
    """Answer one question and save both sides. Raises DeweyError (with a message for the
    student) when the question isn't allowed or the AI can't answer; nothing is saved then,
    so the student can simply try again."""
    text = (text or "").strip()
    if not text:
        raise DeweyError("Type a question first.", status=400)
    if len(text) > MAX_MESSAGE_LENGTH:
        raise DeweyError(f"Please keep questions under {MAX_MESSAGE_LENGTH} characters.", status=400)
    since = timezone.now() - timedelta(days=1)
    asked = ChatMessage.objects.filter(
        chat_session__user=user, sender_type=ChatMessage.SenderType.USER, sent_at__gte=since
    ).count()
    if asked >= DAILY_LIMIT:
        raise DeweyError("You've asked Dewey a lot today! Try again tomorrow.", status=429)

    session = current_session(user, create=True)
    history = list(session.messages.order_by("-sent_at", "-id")[:HISTORY_MESSAGES])[::-1]
    reply = _generate(instructions(user), history, text)

    ChatMessage.objects.create(chat_session=session, sender_type=ChatMessage.SenderType.USER, message=text)
    ChatMessage.objects.create(chat_session=session, sender_type=ChatMessage.SenderType.ASSISTANT, message=reply)
    return reply


# --------------------------------------------------------------------------- what Dewey knows

def instructions(user):
    """Dewey's instructions plus the student's data. Only study data goes to the AI: no name,
    email or school."""
    return (
        "You are Dewey, a friendly bookworm study coach inside StudyPath, an app that helps "
        "high school students prepare for their exam. Answer the student's questions about their "
        "study plan, their scores and how to prepare.\n\n"
        "Rules:\n"
        "- Use the student data below. If the answer isn't in it, say you don't know instead of guessing.\n"
        "- You can't change the plan, scores or settings. The plan is built from the baseline, finished "
        "timed practice tests and the student's free times; drills and daily sessions don't change it. "
        "To change free times, exam date or target score, point them to their Profile.\n"
        "- Keep answers short (2 to 5 sentences), warm and in plain language for a teenager.\n"
        "- Helping with a practice question is fine: explain the idea, don't just give the letter.\n"
        "- Write plain text only, because the chat can't show formatting: no LaTeX, no Markdown, no "
        "$, * or # symbols. Write math the way you'd type it, like 3x + 7 = 22, x^2 or sqrt(16).\n"
        "- For things unrelated to studying, say briefly that you can only help with studying.\n"
        "- Never ask for personal information.\n\n"
        "How StudyPath works:\n"
        f"- Plans cover the next 7 days in {weekly_plan.BLOCK_MINUTES}-minute blocks on the student's free days. "
        "Weaker sections on the baseline get more time, but every section keeps at least "
        f"{round(weekly_plan.MIN_SHARE * 100)}% so strong sections don't slip. Within a section, weaker topics come first. "
        "Sections rotate so the same one doesn't repeat back to back.\n"
        "- The weekly timed practice test day is kept free of study sessions.\n"
        "- Section scores are straight-line estimates from percent correct on the exam's score range, "
        "not official conversions. The composite is the average of English, Math and Reading only, "
        "rounded; Science has its own estimate but never changes the composite.\n"
        "- Practice drills (5 questions on one topic) count toward topic accuracy but don't rebuild the plan.\n\n"
        "Student data:\n" + student_summary(user)
    )


def student_summary(user):
    """Plain-text facts about the student's profile, latest baseline, topics and current plan."""
    lines = []
    profile = StudyProfile.objects.filter(user=user, is_active=True).select_related("exam").first()
    if profile is None:
        return "The student hasn't finished onboarding yet."
    days_left = (profile.exam_date - timezone.localdate()).days
    lines.append(
        f"Exam: {profile.exam.code} on {profile.exam_date:%B %d, %Y} ({days_left} days away). "
        f"Target score: {int(profile.target_score)}. Weekly study goal: {weekly_plan.length(profile.weekly_study_hours * 60)}."
    )
    if profile.practice_test_weekday is not None:
        lines.append(f"Weekly timed practice test: {weekly_plan.DAY_NAMES[profile.practice_test_weekday]}.")

    attempt = baseline.latest_completed(user)
    results = baseline.results(attempt) if attempt else None
    if results:
        sections = "; ".join(
            f"{s['name']} about {s['scaled']} ({s['correct']} of {s['total']} correct)" for s in results["sections"]
        )
        lines.append(
            f"Baseline exam ({attempt.completed_at:%B %d}): estimated composite {results['composite']} "
            f"on the {results['low']} to {results['high']} scale. {sections}."
        )
        if results["weakest"]:
            lines.append(f"Weakest section on the baseline: {results['weakest']['name']}.")
    else:
        lines.append("The student hasn't finished the baseline exam yet.")

    topics = [d | {"section": s["section"]} for s in practice.drill_menu(user, profile.exam) for d in s["drills"]]
    tested = sorted((d for d in topics if d["percent"] is not None), key=lambda d: d["percent"])
    if tested:
        lines.append("Topic accuracy across tests and drills, weakest first: " + "; ".join(
            f"{d['section']} / {d['name']} {d['percent']}% ({d['correct']} of {d['total']})" for d in tested[:8]
        ) + ".")

    plan = weekly_plan.active_plan(user)
    if plan and results:
        o = weekly_plan.plan_overview(plan, results)
        lines.append("This week's plan, time per section: " + "; ".join(
            f"{s['name']} {s['length']}" + (" (biggest focus)" if s["focus"] else "") for s in o["sections"]
        ) + ".")
        lines.append("Sessions: " + "; ".join(
            f"{d['date']:%a %b %d}: {', '.join(d['sessions'])}" + (f" ({d['length']})" if d["length"] else "")
            for d in o["days"]
        ) + ".")
    elif not plan:
        lines.append("There is no study plan yet.")
    return "\n".join(lines)


# --------------------------------------------------------------------------- the AI call

def _generate(system, history, question):
    """Ask the AI model. Kept separate so tests can replace it without calling the API."""
    if settings.AI_PROVIDER != "gemini" or not settings.GEMINI_API_KEY:
        raise DeweyError(NOT_CONFIGURED)
    import httpx
    from google import genai
    from google.genai import errors, types

    contents = [
        types.Content(
            role="user" if m.sender_type == ChatMessage.SenderType.USER else "model",
            parts=[types.Part(text=m.message)],
        )
        for m in history
    ]
    contents.append(types.Content(role="user", parts=[types.Part(text=question)]))
    config = types.GenerateContentConfig(
        system_instruction=system, max_output_tokens=MAX_REPLY_TOKENS, temperature=0.4,
        # Short coaching answers don't need long reasoning, and it made replies slow.
        thinking_config=types.ThinkingConfig(thinking_level="LOW"),
    )
    # One attempt per model (no built-in retries), so a busy model hands off quickly.
    client = genai.Client(api_key=settings.GEMINI_API_KEY, http_options=types.HttpOptions(
        timeout=TIMEOUT_MS, retry_options=types.HttpRetryOptions(attempts=1),
    ))
    for model in settings.GEMINI_MODELS:
        try:
            response = client.models.generate_content(model=model, contents=contents, config=config)
        except errors.APIError as error:
            log.warning("Dewey: %s failed with %s %s", model, error.code, error.message)
            if error.code in RETRY_ON:
                continue
            raise DeweyError(UNAVAILABLE) from error  # e.g. a bad API key: other models won't help
        except (httpx.HTTPError, OSError, ValueError, RuntimeError) as error:  # network trouble or a timeout
            log.warning("Dewey: %s failed: %r", model, error)
            continue
        reply = (response.text or "").strip()
        if reply:
            return reply
        log.warning("Dewey: %s returned an empty reply", model)
    raise DeweyError(UNAVAILABLE)
