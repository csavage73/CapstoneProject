"""
StudyPath: the detailed results page for one finished test (the diagnostic or a weekly practice
test). Read-only. It works from the saved QuestionResponse rows, so the same numbers appear
for every kind of test: section scores, topics (weakest first), time spent, and the
questions the student missed.
"""

from assessments.baseline import scale
from assessments.models import QuestionResponse, TestAttempt

from planning.models import StudyProfile

from .score_history import TYPE_LABELS, _range


def _clock(seconds):
    """12 minutes as '12m', 75 minutes as '1h 15m'. None when no time was saved."""
    if not seconds:
        return None
    minutes = round(seconds / 60)
    if minutes < 1:
        return "under 1m"
    hours, mins = divmod(minutes, 60)
    return "%dh %02dm" % (hours, mins) if hours else "%dm" % mins


def _percent(correct, total):
    return round(100 * correct / total) if total else 0


def review(user, attempt):
    low, high = _range(attempt.exam)
    responses = list(
        QuestionResponse.objects.filter(test_attempt=attempt)
        .select_related("question__exam_section", "question__topic", "selected_answer_choice")
        .prefetch_related("question__choices")
    )

    sections, topics = {}, {}
    for r in responses:
        q = r.question
        sec = q.exam_section
        s = sections.setdefault(sec.id, {
            "name": sec.name, "order": sec.display_order,
            "correct": 0, "total": 0, "seconds": 0, "missed": [],
        })
        s["total"] += 1
        s["correct"] += 1 if r.is_correct else 0
        s["seconds"] += r.time_spent_seconds or 0
        if not r.is_correct:
            right = next((c.choice_text for c in q.choices.all() if c.is_correct), "")
            s["missed"].append({
                "topic": q.topic.name if q.topic else "",
                "prompt": q.prompt_text,
                "chosen": r.selected_answer_choice.choice_text if r.selected_answer_choice else "",
                "right": right,
                "explanation": q.explanation,
            })
        if q.topic:
            t = topics.setdefault(q.topic_id, {"name": q.topic.name, "section": sec.name, "correct": 0, "total": 0})
            t["total"] += 1
            t["correct"] += 1 if r.is_correct else 0

    section_list = sorted(sections.values(), key=lambda s: s["order"])
    for s in section_list:
        s["score"] = scale(float(s["correct"]), float(s["total"]), low, high) if s["total"] else None
        s["percent"] = _percent(s["correct"], s["total"])
        s["clock"] = _clock(s["seconds"])
        s["missed_count"] = len(s["missed"])

    topic_list = sorted(topics.values(), key=lambda t: (_percent(t["correct"], t["total"]), t["name"]))
    for t in topic_list:
        t["percent"] = _percent(t["correct"], t["total"])

    previous = (
        TestAttempt.objects.filter(user=user, completed_at__isnull=False, completed_at__lt=attempt.completed_at)
        .exclude(attempt_type=TestAttempt.AttemptType.SAMPLE_SET)
        .order_by("-completed_at").first()
    )
    composite = int(attempt.score) if attempt.score is not None else None
    change = None
    if previous is not None and previous.score is not None and composite is not None:
        change = composite - int(previous.score)

    profile = StudyProfile.objects.filter(user=user).first()
    total_seconds = sum(s["seconds"] for s in section_list)

    return {
        "attempt": attempt,
        "type": TYPE_LABELS.get(attempt.attempt_type, attempt.get_attempt_type_display()),
        "date": attempt.completed_at,
        "low": low, "high": high,
        "composite": composite,
        "change": change,
        "has_previous": previous is not None,
        "target": profile.target_score if profile else None,
        "sections": section_list,
        "section_names": [s["name"] for s in section_list],
        "topics": topic_list,
        "total_clock": _clock(total_seconds),
        "limit_clock": _clock(attempt.time_limit_seconds),
        "missed_total": sum(s["missed_count"] for s in section_list),
        "question_total": sum(s["total"] for s in section_list),
    }
