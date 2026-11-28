"""
StudyPath — baseline (diagnostic) exam. Every new student takes one before anything else so
the plan knows where they start. They pick a standard-length or a shortened exam.

The views in studypath_ui only call the functions here.
"""

import random
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from catalog.models import AnswerChoice, Exam, Passage, Question
from planning.weekly_plan import apportion, build_week_plan, study_sections
from progress.models import PracticeScore

from .models import QuestionResponse, TestAttempt

# Full-length section sizes as (questions, minutes), from the ACT format.
FULL_LENGTH = {
    "ACT": {"English": (50, 35), "Math": (45, 50), "Reading": (36, 40), "Science": (40, 40)},
}
# The shortened exam asks at most this many questions, split evenly across the sections,
# at the same pace per question as the full exam.
SHORT_MAX_QUESTIONS = 15
# Answers that reach the server this soon after the timer runs out still count.
GRACE_SECONDS = 30

DIAGNOSTIC = TestAttempt.AttemptType.DIAGNOSTIC
# A practice test is the same exam (same lengths, timing, question picking and scoring), taken
# again from the Practice page whenever the student wants. Finishing one rebuilds the plan, the
# same as the baseline: its scores are pooled with the baseline's (see weekly_plan.pooled_scores).
# Drill recommendations still ignore it; a drill only covers one topic, not the whole exam.
PRACTICE_TEST = TestAttempt.AttemptType.TIMED_TEST


def baseline_exam():
    """The exam new students are tested on: the first configured exam that has questions."""
    return (
        Exam.objects.filter(code__in=FULL_LENGTH, sections__questions__is_active=True)
        .distinct().order_by("id").first()
    )


def plan(exam, length, user=None):
    """What an exam of this length contains: one entry per section, plus totals.

    The standard exam uses the full-length counts, or every question in the bank when the bank
    is smaller than that. The shortened exam splits SHORT_MAX_QUESTIONS evenly across sections.
    With a `user`, only the sections they study are included (no Science if they chose the ACT
    without it).
    """
    sizes = FULL_LENGTH[exam.code]
    sections = study_sections(user, exam) if user else exam.sections.order_by("display_order")
    available = {
        section: section.questions.filter(is_active=True).count()
        for section in sections if section.name in sizes
    }
    available = {section: n for section, n in available.items() if n}
    if length == TestAttempt.Length.SHORT:
        counts = apportion({section: 1 for section in available}, SHORT_MAX_QUESTIONS)
    else:
        counts = {section: sizes[section.name][0] for section in available}
    sections = []
    for section, n in available.items():
        full_count, minutes = sizes[section.name]
        count = min(counts[section], n)
        if count:
            seconds = round(count * minutes * 60 / full_count)
            sections.append({
                "section": section, "name": section.name, "questions": count,
                "seconds": seconds, "minutes": -(-seconds // 60),
            })
    total_seconds = sum(s["seconds"] for s in sections)
    return {
        "length": length,
        "label": TestAttempt.Length(length).label,
        "sections": sections,
        "questions": sum(s["questions"] for s in sections),
        "seconds": total_seconds,
        "minutes": -(-total_seconds // 60),
        "full_questions": sum(sizes[s["name"]][0] for s in sections),
    }


def has_baseline(user):
    return TestAttempt.objects.filter(
        user=user, attempt_type=DIAGNOSTIC, completed_at__isnull=False
    ).exists()


def latest_completed(user):
    return TestAttempt.objects.filter(
        user=user, attempt_type=DIAGNOSTIC, completed_at__isnull=False
    ).order_by("-completed_at").first()


def in_progress(user, attempt_type=DIAGNOSTIC):
    """The student's unfinished baseline (or practice test), or None. One whose time ran out is
    graded first."""
    attempt = TestAttempt.objects.filter(
        user=user, attempt_type=attempt_type, completed_at__isnull=True
    ).first()
    if attempt and is_expired(attempt):
        finish(attempt)
        return None
    return attempt


def _pick(section, count):
    """`count` random active questions from the section, spread as evenly as possible over its
    topics: one from each topic in turn (in random order) until enough are picked. A topic that
    runs out drops out and the others fill in."""
    by_topic, passage_of = {}, {}
    rows = Question.objects.filter(exam_section=section, is_active=True).values_list("id", "topic_id", "passage_id")
    for qid, topic_id, passage_id in rows:
        by_topic.setdefault(topic_id, []).append(qid)  # questions with no topic share one group
        passage_of[qid] = passage_id
    groups = list(by_topic.values())
    for ids in groups:
        random.shuffle(ids)
    random.shuffle(groups)  # so the topics that get an extra question change from exam to exam
    picked = []
    while len(picked) < count and groups:
        for ids in groups:
            if len(picked) < count:
                picked.append(ids.pop())
        groups = [ids for ids in groups if ids]
    random.shuffle(picked)  # don't present the questions grouped by topic
    # ...but keep questions that share a passage together, like the real exam. The sort is stable,
    # so the random order holds within each passage and among stand-alone questions.
    first_seen = {}
    for qid in picked:
        first_seen.setdefault(passage_of[qid] or ("own", qid), len(first_seen))
    picked.sort(key=lambda qid: first_seen[passage_of[qid] or ("own", qid)])
    return picked


def start(user, exam, length, attempt_type=DIAGNOSTIC):
    """Create the attempt and pick its questions at random, section by section, evenly over topics.
    `attempt_type` is DIAGNOSTIC for the baseline or PRACTICE_TEST for a practice test."""
    exam_plan = plan(exam, length, user)
    with transaction.atomic():
        attempt = TestAttempt.objects.create(
            user=user,
            exam=exam,
            attempt_type=attempt_type,
            length=length,
            question_count=exam_plan["questions"],
            time_limit_seconds=exam_plan["seconds"],
        )
        responses = []
        for part in exam_plan["sections"]:
            responses += [
                QuestionResponse(test_attempt=attempt, question_id=qid)
                for qid in _pick(part["section"], part["questions"])
            ]
        # Created in exam order, so ordering by id gives the order the student sees.
        QuestionResponse.objects.bulk_create(responses)
    return attempt


def seconds_left(attempt):
    deadline = attempt.started_at + timedelta(seconds=attempt.time_limit_seconds)
    return max(0, int((deadline - timezone.now()).total_seconds()))


def is_expired(attempt):
    deadline = attempt.started_at + timedelta(seconds=attempt.time_limit_seconds + GRACE_SECONDS)
    return timezone.now() > deadline


def questions_for(attempt):
    """The attempt's questions in order, WITHOUT the answers, plus what the student picked.
    `passage` is the id of the question's passage (see passages_for), or None."""
    responses = (
        attempt.responses.select_related("question__exam_section")
        .prefetch_related("question__choices").order_by("id")
    )
    return [
        {
            "id": r.question_id,
            "section": r.question.exam_section.name,
            "passage": r.question.passage_id,
            "text": r.question.prompt_text,
            "choices": [{"id": c.id, "text": c.choice_text} for c in r.question.choices.all()],
            "selected": r.selected_answer_choice_id,
        }
        for r in responses
    ]


def passages_for(attempt):
    """The passages the attempt's questions use, as {id: {"title", "content"}}. Sent once each
    instead of with every question that shares them."""
    passages = Passage.objects.filter(questions__responses__test_attempt=attempt).distinct()
    return {p.id: {"title": p.title, "content": p.content} for p in passages}


def save_answer(attempt, question_id, choice_id):
    """Store one answer (choice_id None clears it). False if the question isn't in this attempt
    or the choice doesn't belong to it."""
    response = attempt.responses.filter(question_id=question_id).first()
    if response is None:
        return False
    choice = None
    if choice_id is not None:
        choice = AnswerChoice.objects.filter(id=choice_id, question_id=question_id).first()
        if choice is None:
            return False
    response.selected_answer_choice = choice
    response.is_correct = bool(choice and choice.is_correct)
    response.answered_at = timezone.now() if choice else None
    response.save(update_fields=["selected_answer_choice", "is_correct", "answered_at"])
    return True


def finish(attempt):
    """Grade the attempt and save its scores. A baseline or a practice test both rebuild the
    student's study plan for the week, pooling this attempt's scores with the rest (see
    weekly_plan.pooled_scores). Unanswered questions count as wrong.

    Saves PracticeScore rows as correct out of total (so .percentage is the percent correct):
    one for the whole exam, one per section, and one per topic.
    """
    with transaction.atomic():
        # Locked so the timer's auto-submit and a Finish click can't both save scores.
        locked = TestAttempt.objects.select_for_update().get(pk=attempt.pk)
        if not locked.is_complete:
            result = results(locked)
            locked.score = result["composite"]
            locked.completed_at = timezone.now()
            locked.save(update_fields=["score", "completed_at"])
            _save_scores(locked, result)
            if locked.attempt_type in (DIAGNOSTIC, PRACTICE_TEST):
                build_week_plan(locked.user)  # does nothing until the student has a study profile
    attempt.score, attempt.completed_at = locked.score, locked.completed_at


def _save_scores(attempt, result, source=PracticeScore.Source.SITE_TEST):
    def row(correct, total, section=None, topic=None):
        return PracticeScore(
            user=attempt.user, test_attempt=attempt, exam_section=section, topic=topic,
            source=source, score=correct, max_score=total,
            taken_on=timezone.localdate(attempt.completed_at),
        )

    rows = [row(result["correct"], result["total"])]
    for s in result["sections"]:
        rows.append(row(s["correct"], s["total"], section=s["section"]))
        rows += [row(t["correct"], t["total"], section=s["section"], topic=t["topic"]) for t in s["topics"]]
    PracticeScore.objects.bulk_create(rows)


def scale(correct, total, low, high):
    """Straight-line estimate of a scaled score from correct answers (see results())."""
    return int(low + (high - low) * correct / total + 0.5)


def _tally(row, is_correct):
    row["total"] += 1
    row["correct"] += is_correct


def _percent(row):
    return round(100 * row["correct"] / row["total"])


def results(attempt):
    """Correct counts and estimated scaled scores per section, percent correct per topic
    within each section, plus the composite.

    The scaled scores are a straight-line estimate on the exam's score range, not an official
    conversion table, so they are only a starting point for the plan.
    """
    exam = attempt.exam
    low = exam.min_score if exam.min_score is not None else 0
    high = exam.max_score if exam.max_score is not None else 100
    by_section = {}
    for r in attempt.responses.select_related("question__exam_section", "question__topic"):
        section, topic = r.question.exam_section, r.question.topic
        row = by_section.setdefault(section.id, {
            "section": section, "order": section.display_order, "name": section.name,
            "correct": 0, "total": 0, "topics": {},
        })
        _tally(row, r.is_correct)
        if topic is not None:
            _tally(row["topics"].setdefault(topic.id, {"topic": topic, "name": topic.name, "correct": 0, "total": 0}), r.is_correct)
    sections = sorted(by_section.values(), key=lambda s: s["order"])
    for s in sections:
        s["scaled"] = scale(s["correct"], s["total"], low, high)
        s["percent"] = _percent(s)
        s["topics"] = sorted(s["topics"].values(), key=lambda t: t["name"])
        for t in s["topics"]:
            t["percent"] = _percent(t)
    # Science (and any other non-composite section) gets its own score above but never moves the
    # composite, same as the real ACT: see the dashboard's ACT Info popup.
    composite_sections = [s for s in sections if s["name"] != "Science"]
    composite = (int(sum(s["scaled"] for s in composite_sections) / len(composite_sections) + 0.5)
                 if composite_sections else low)
    weakest = min(sections, key=lambda s: s["correct"] / s["total"]) if sections else None
    return {
        "sections": sections,
        "composite": composite,
        "low": low,
        "high": high,
        "weakest": weakest,
        "correct": sum(s["correct"] for s in sections),
        "total": sum(s["total"] for s in sections),
    }
