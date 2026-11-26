"""
StudyPath — practice drills. A drill is a short, untimed set of questions from one topic,
offered weakest topic first. It's saved as a SAMPLE_SET TestAttempt so answers are stored
and graded the same way as the baseline exam's.

The views in studypath_ui only call the functions here.
"""

import random

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from catalog.models import Topic
from planning.weekly_plan import study_sections
from progress.models import PracticeScore

from . import baseline
from .models import QuestionResponse, TestAttempt

DRILL_SIZE = 5
# Questions from this many of the student's latest drills are used only if the topic runs out of others.
RECENT_DRILLS = 3

SAMPLE_SET = TestAttempt.AttemptType.SAMPLE_SET


def drill_menu(user, exam):
    """Each section's topics with the student's accuracy across their baseline and drills, weakest
    first. Practice tests from the Practice page don't count. Topics they've never been tested on
    come last; topics with no active questions are left out, and so is Science for students taking
    the ACT without it."""
    scores = {
        row["topic_id"]: row
        for row in PracticeScore.objects.filter(user=user, topic__isnull=False, exam_section__exam=exam)
        .exclude(test_attempt__attempt_type=baseline.PRACTICE_TEST)
        .values("topic_id").annotate(correct=Sum("score"), total=Sum("max_score"))
    }
    topics = (
        Topic.objects.filter(exam_section__in=study_sections(user, exam))
        .annotate(available=Count("questions", filter=Q(questions__is_active=True)))
        .filter(available__gt=0)
        .select_related("exam_section")
        .order_by("exam_section__display_order", "name")
    )
    menu = {}
    for topic in topics:
        row = scores.get(topic.id)
        tested = bool(row and row["total"])
        menu.setdefault(topic.exam_section.name, []).append({
            "topic_id": topic.id,
            "name": topic.name,
            "correct": int(row["correct"]) if tested else 0,
            "total": int(row["total"]) if tested else 0,
            "percent": round(100 * row["correct"] / row["total"]) if tested else None,
            "available": topic.available,
        })
    for drills in menu.values():
        drills.sort(key=lambda d: (d["percent"] is None, d["percent"] or 0, d["name"]))
    return [{"section": name, "drills": drills} for name, drills in menu.items()]


def start_drill(user, topic, size=DRILL_SIZE):
    """A SAMPLE_SET attempt with up to `size` random active questions from `topic`. Questions
    the student saw in their last few drills are used only if there aren't enough others, and
    questions that share a passage are kept together. None if the topic has no questions, or
    is in a section the student doesn't study (Science, when they skip it)."""
    if not study_sections(user, topic.exam_section.exam).filter(id=topic.exam_section_id).exists():
        return None
    pool = list(topic.questions.filter(is_active=True).values_list("id", "passage_id"))
    if not pool:
        return None
    recent_drills = list(
        TestAttempt.objects.filter(user=user, attempt_type=SAMPLE_SET)
        .order_by("-started_at").values_list("id", flat=True)[:RECENT_DRILLS]
    )
    seen = set(
        QuestionResponse.objects.filter(test_attempt_id__in=recent_drills).values_list("question_id", flat=True)
    )
    fresh = [q for q in pool if q[0] not in seen]
    repeats = [q for q in pool if q[0] in seen]
    random.shuffle(fresh)
    random.shuffle(repeats)
    picked = _keep_passages_together((fresh + repeats)[:size])

    with transaction.atomic():
        attempt = TestAttempt.objects.create(
            user=user,
            exam=topic.exam_section.exam,
            attempt_type=SAMPLE_SET,
            question_count=len(picked),
            time_limit_seconds=None,  # drills are untimed
        )
        # Created in drill order, so ordering by id gives the order the student sees.
        QuestionResponse.objects.bulk_create(
            QuestionResponse(test_attempt=attempt, question_id=qid) for qid, _ in picked
        )
    return attempt


def _keep_passages_together(picked):
    """Reorder (question_id, passage_id) pairs so each passage's questions sit in one block,
    keeping the random order otherwise (same rule as the baseline exam)."""
    first_seen = {}
    for qid, passage_id in picked:
        first_seen.setdefault(passage_id or ("own", qid), len(first_seen))
    return sorted(picked, key=lambda q: first_seen[q[1] or ("own", q[0])])


def recommended(menu):
    """The drill to suggest first: the student's weakest tested topic, or the first topic when
    they haven't been tested on any. None for an empty menu."""
    drills = [d | {"section": s["section"]} for s in menu for d in s["drills"]]
    tested = [d for d in drills if d["percent"] is not None]
    if tested:
        return min(tested, key=lambda d: d["percent"])
    return drills[0] if drills else None


def answer(attempt, question_id, choice_id):
    """Save the student's pick and say whether it was right, with the correct choice and the
    explanation. A drill shows feedback right away, so once a question is answered its answer
    can't be changed: asking again just repeats the first result. None if the question isn't
    in this drill or the choice isn't one of its choices."""
    response = attempt.responses.select_related("question").filter(question_id=question_id).first()
    if response is None:
        return None
    if response.answered_at is None:
        if attempt.is_complete or not baseline.save_answer(attempt, question_id, choice_id):
            return None
        response.refresh_from_db()
    correct = response.question.choices.get(is_correct=True)
    return {
        "correct": response.is_correct,
        "correct_choice_id": correct.id,
        "explanation": response.question.explanation,
    }


def finish(attempt):
    """Grade the drill and save its scores as SAMPLE_SET rows (whole drill, section, topic), so
    they count toward topic accuracy. Unanswered questions count as wrong. Safe to call twice.
    The drill's `score` is its percent correct."""
    with transaction.atomic():
        locked = TestAttempt.objects.select_for_update().get(pk=attempt.pk)
        result = baseline.results(locked)
        if not locked.is_complete:
            locked.score = round(100 * result["correct"] / result["total"]) if result["total"] else 0
            locked.completed_at = timezone.now()
            locked.save(update_fields=["score", "completed_at"])
            baseline._save_scores(locked, result, source=PracticeScore.Source.SAMPLE_SET)
    attempt.score, attempt.completed_at = locked.score, locked.completed_at
    return {"correct": result["correct"], "total": result["total"], "percent": int(locked.score)}

