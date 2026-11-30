"""
StudyPath: today's study path from the student's REAL plan.

Replaces the demo sessions in mock_backend.py for any student who has a plan. A session is
one StudyTask. The first unfinished task of the day is open ("current"), the ones after it are
locked, finished ones show a check. Practice questions come from the real catalog (the same
questions the drills use) for the task's topic.

Starting a session creates a drill-style SAMPLE_SET attempt, so answers are saved and graded
the same way as the practice drills. Finishing it saves the score, marks the task completed
and writes a StudyLog row with the time, exactly like the Log page does.
"""

from datetime import timedelta

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from assessments import practice as drills
from assessments.models import QuestionResponse, TestAttempt
from catalog.models import Topic
from planning.models import StudyTask
from planning.weekly_plan import BLOCK_MINUTES
from progress.models import StudyLog

KEY = "sp_real"          # Django-session key: which attempt belongs to which task, banked seconds
LABELS = "ABCDEFGH"      # choices are shown in their saved order, lettered A, B, C ...
OPEN = ("scheduled", "incomplete")


# ------------------------------------------------------------------ today's path

def _todays_tasks(plan, today):
    return list(
        plan.tasks.filter(scheduled_date=today).exclude(status="skipped")
        .select_related("exam_section", "topic").order_by("sequence_order", "id")
    )


def session_items(plan, today):
    """Today's sessions in plan order, each with status done / current / locked."""
    tasks = _todays_tasks(plan, today)
    current = next((t.id for t in tasks if t.status in OPEN), None)
    items = []
    for t in tasks:
        status = "done" if t.status == "completed" else ("current" if t.id == current else "locked")
        section = t.exam_section.name
        items.append({
            "type": "session", "id": t.id, "title": t.topic.name if t.topic else section,
            "kind": "main", "section": section.lower(), "section_label": section,
            "minutes": t.planned_duration_minutes, "status": status,
        })
    return items


def upcoming_items(plan, today):
    """Sessions on the days after today, as [(date, [session, ...]), ...] in date order.
    They are always locked: each one opens on its own day."""
    tasks = (
        plan.tasks.filter(scheduled_date__gt=today).exclude(status="skipped")
        .select_related("exam_section", "topic").order_by("scheduled_date", "sequence_order", "id")
    )
    days = {}
    for t in tasks:
        section = t.exam_section.name
        days.setdefault(t.scheduled_date, []).append({
            "type": "session", "id": t.id, "title": t.topic.name if t.topic else section,
            "kind": "main", "section": section.lower(), "section_label": section,
            "minutes": t.planned_duration_minutes, "status": "locked",
        })
    return sorted(days.items())


TEST_ITEM = {"type": "test", "title": "Weekly timed practice test",
             "subtitle": "All sections, 2h 30m, timed", "status": "locked"}


def path(sessions, today, upcoming=None, test_weekday=None, is_today_test=False, test_done_this_week=False):
    """Today's sessions, then each coming day's sessions, with the weekly test on its day.

    `is_today_test` is the dashboard's own next_test.is_today (see plan_backend._next_test):
    passed in rather than re-derived here, so there is one place that decides "is the test
    today". When it's True, today's header shows even if the test day has no study sessions
    (it's excluded from study days), with an unlocked, clickable trophy node under it, instead
    of the trophy being pushed out to the end of the path after every later day.

    `test_done_this_week` is the same next_test.done: whenever it's True, the trophy shows as
    done (a check, like a finished session) instead of active or locked, wherever it would
    otherwise appear, regardless of which day the finished attempt was actually taken on.
    """
    items = []
    if sessions or is_today_test:
        items.append({"type": "divider", "label": today.strftime("%A") + ", today", "today": True})
        items.extend(sessions)
        if is_today_test:
            items.append({**TEST_ITEM, "status": "done" if test_done_this_week else "active"})

    days = dict(upcoming or [])
    test_date = None
    if test_weekday is not None and not is_today_test:
        test_date = today + timedelta(days=(test_weekday - today.weekday()) % 7)
        days.setdefault(test_date, [])
    for day in sorted(days):
        items.append({"type": "divider", "label": day.strftime("%A")})
        items.extend(days[day])
        if day == test_date:
            # a future test day: still locked/display-only, unless this week's test is already done
            items.append({**TEST_ITEM, "status": "done" if test_done_this_week else "locked"})
    return items


def today_block(user, sessions, today):
    done = (
        StudyLog.objects.filter(user=user, completed_at__date=today)
        .aggregate(total=Sum("actual_duration_minutes"))["total"] or 0
    )
    return {
        "goal_minutes": sum(s["minutes"] for s in sessions),
        "minutes_done": int(done),
        "sessions_remaining": sum(1 for s in sessions if s["status"] != "done"),
    }


def mascot(sessions):
    if not sessions:
        return {"mood": "calm", "message": "No sessions today. Rest up!"}
    if all(s["status"] == "done" for s in sessions):
        return {"mood": "happy", "message": "All sessions done for today. Nice work!"}
    names = ", ".join(dict.fromkeys(s["section_label"] for s in sessions))
    return {"mood": "happy", "message": "Today: %s. You've got this!" % names}


# ------------------------------------------------------------------ doing a session

def _choices(question):
    return sorted(question.choices.all(), key=lambda c: (c.display_order, c.id))


def start(request, plan, task_id):
    """Questions for a session, without the answers. None if it isn't today's session or has no
    questions; "locked" if an earlier session isn't finished (or this one already is)."""
    today = timezone.localdate()
    mine = next((s for s in session_items(plan, today) if s["id"] == task_id), None)
    if mine is None:
        return None
    if mine["status"] != "current":
        return "locked"
    task = plan.tasks.select_related("exam_section", "topic").get(id=task_id)

    topics = Topic.objects.select_related("exam_section__exam")
    topic = topics.filter(id=task.topic_id, questions__is_active=True).first() if task.topic_id else None
    if topic is None:  # no topic on the task, or it has no questions: any topic from the section
        topic = topics.filter(exam_section=task.exam_section, questions__is_active=True).order_by("?").first()
    if topic is None:
        return None

    # weekly_plan merges same-topic blocks into one longer session, so a 60 or 90 minute
    # session gets proportionally more questions than the drills.DRILL_SIZE default (its
    # rate for one BLOCK_MINUTES block), instead of the same handful either way.
    size = max(1, round(task.planned_duration_minutes / BLOCK_MINUTES * drills.DRILL_SIZE))
    attempt = drills.start_drill(request.user, topic, size=size)
    if attempt is None:
        return None

    state = request.session.get(KEY) or {}
    old = state.setdefault("attempts", {}).get(str(task_id))
    if old:  # starting again wipes the earlier unfinished try
        TestAttempt.objects.filter(id=old, user=request.user, completed_at__isnull=True).delete()
    state["attempts"][str(task_id)] = attempt.id
    request.session[KEY] = state
    request.session.modified = True

    rows = list(
        QuestionResponse.objects.filter(test_attempt=attempt).order_by("id")
        .select_related("question__topic", "question__exam_section", "question__passage")
        .prefetch_related("question__choices")
    )
    questions, passages = [], {}
    for r in rows:
        q = r.question
        if q.passage_id and q.passage_id not in passages:
            passages[q.passage_id] = q.passage.content
        questions.append({
            "id": q.id, "type": q.topic.name if q.topic else q.exam_section.name,
            "text": q.prompt_text, "passage_id": q.passage_id,
            "choices": [{"label": LABELS[i], "text": c.choice_text} for i, c in enumerate(_choices(q))],
        })
    return {"id": task.id, "title": mine["title"], "heading": topic.name, "kind": "main",
            "questions": questions, "passages": passages}


def grade_answer(request, task_id, question_id, label):
    attempt_id = ((request.session.get(KEY) or {}).get("attempts") or {}).get(str(task_id))
    if not attempt_id:
        return None
    resp = (
        QuestionResponse.objects.filter(test_attempt_id=attempt_id, test_attempt__user=request.user, question_id=question_id)
        .select_related("question").prefetch_related("question__choices").first()
    )
    if resp is None:
        return None
    choices = _choices(resp.question)
    right = next((i for i, c in enumerate(choices) if c.is_correct), None)
    idx = LABELS.find(label) if isinstance(label, str) and len(label) == 1 else -1
    picked = choices[idx] if 0 <= idx < len(choices) else None
    if resp.selected_answer_choice_id is None and picked is not None:  # the first answer is the one that counts
        resp.selected_answer_choice = picked
        resp.is_correct = picked.is_correct
        resp.answered_at = timezone.now()
        resp.save(update_fields=["selected_answer_choice", "is_correct", "answered_at"])
    return {"correct": resp.is_correct, "correct_choice": LABELS[right] if right is not None else "",
            "explanation": resp.question.explanation}


def complete(request, plan, task_id, seconds, finished):
    """Bank the time; if finished, grade the drill, mark the task completed and log it.
    Returns {"session_minutes": n}, or None if it isn't a session in this plan."""
    today = timezone.localdate()
    task = plan.tasks.select_related("exam_section").filter(id=task_id).first()
    if task is None:
        return None
    state = request.session.get(KEY) or {}
    banked = state.setdefault("seconds", {})
    total = banked.get(str(task_id), 0) + seconds
    banked[str(task_id)] = total
    minutes = max(1, round(total / 60))

    if finished and task.status != "completed":
        mine = next((s for s in session_items(plan, today) if s["id"] == task_id), None)
        if mine is not None and mine["status"] == "current":  # a locked session can't be finished
            attempt_id = (state.get("attempts") or {}).get(str(task_id))
            with transaction.atomic():
                attempt = TestAttempt.objects.filter(id=attempt_id, user=request.user).first() if attempt_id else None
                if attempt is not None and attempt.completed_at is None:
                    drills.finish(attempt)
                StudyLog.objects.create(
                    user=request.user, study_task=task, exam_section=task.exam_section,
                    completed_at=timezone.now(), actual_duration_minutes=minutes,
                )
                task.status = "completed"
                task.save(update_fields=["status"])
            banked.pop(str(task_id), None)
    request.session[KEY] = state
    request.session.modified = True
    return {"session_minutes": minutes}


# ------------------------------------------------------------------ streak

WEEK = [("M", "Monday"), ("T", "Tuesday"), ("W", "Wednesday"), ("T", "Thursday"),
        ("F", "Friday"), ("S", "Saturday"), ("S", "Sunday")]


def streak_from(planned, studied, today, test_weekday=None):
    """The streak from plain dates. `planned` = days with something on the plan, `studied` =
    days the student studied (a logged session, extra study, or a finished test).
    A planned day with no studying breaks the streak; a day with nothing planned is a rest
    day (skipped); today never breaks it while it is still in progress."""
    start = min(planned) if planned else today
    days = 1 if today in studied else 0
    d = today - timedelta(days=1)
    while d >= start and (today - d).days <= 365:
        if d in studied:
            days += 1
        elif d in planned:
            break
        d -= timedelta(days=1)

    monday = today - timedelta(days=today.weekday())
    row = []
    for i, (letter, name) in enumerate(WEEK):
        day = monday + timedelta(days=i)
        if day > today:
            is_test = test_weekday is not None and day.weekday() == test_weekday
            state = "planned" if (day in planned or is_test) else "future"
        elif day in studied:
            state = "done"
        elif day == today:
            state = "today"
        elif day < start:
            state = "future"      # before the plan began: nothing to show
        elif day in planned:
            state = "missed"
        else:
            state = "rest"
        row.append({"letter": letter, "day": name, "state": state})
    return {"days": days, "week": row}


def streak(user, today, test_weekday=None):
    planned = set(
        StudyTask.objects.filter(study_plan__study_profile__user=user).values_list("scheduled_date", flat=True)
    )
    since = min(planned) if planned else today
    studied = {
        timezone.localtime(dt).date()
        for dt in StudyLog.objects.filter(user=user, completed_at__date__gte=since).values_list("completed_at", flat=True)
    }
    studied |= {
        timezone.localtime(dt).date()
        for dt in TestAttempt.objects.filter(user=user, completed_at__date__gte=since)
        .exclude(attempt_type=TestAttempt.AttemptType.SAMPLE_SET).values_list("completed_at", flat=True)
    }
    return streak_from(planned, studied, today, test_weekday)
