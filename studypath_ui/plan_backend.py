"""Real dashboard backend: builds the dashboard state (DATA_CONTRACT.md) from the student's
saved study profile, their active weekly StudyPlan and their latest baseline results.

Same functions and JSON shapes as mock_backend.py, so the views, templates and JS are unchanged.

- Today's sessions are today's StudyTasks. Finishing one marks the task COMPLETED in the database.
- Questions come from the real question bank: the task's topic, or its section when it has none.
- A review session at the end of the day replays the questions missed today.
- Per-day play state (questions handed out, answers, seconds, misses) lives in the Django session
  and starts over each day.
"""
import random
from datetime import timedelta

from django.utils import timezone

from assessments import baseline as baseline_exam
from assessments.models import TestAttempt
from catalog.models import Passage, Question
from planning import weekly_plan
from planning.models import StudyPlan, StudyProfile, StudyTask

KEY = "sp_play"
QUESTIONS_PER_SESSION = 5
BONUS_MINUTES = 15
TEST_MINUTES = {"ACT": 175}  # the full ACT with Science; without it, see _test_minutes
# Ids for the two sessions that aren't StudyTasks. Real task ids are far below these.
REVIEW_ID = 900_000_000
BONUS_ID = 800_000_000
LETTERS = "ABCDEFGH"
DAY_NAMES = weekly_plan.DAY_NAMES


# --------------------------------------------------------------------------- loading

def _profile(user):
    return StudyProfile.objects.filter(user=user, is_active=True).select_related("exam").first()


def _plan(user):
    """The active plan, rebuilt when this week's plan has run out (or none exists yet)."""
    return weekly_plan.current_plan(user)


def _play(request):
    today = timezone.localdate().isoformat()
    ps = request.session.get(KEY)
    if not ps or ps.get("date") != today:
        ps = {"date": today, "questions": {}, "answers": {}, "seconds": {}, "missed": [],
              "review_done": False, "bonus": False, "bonus_done": False}
        request.session[KEY] = ps
    return ps


def _save(request, ps):
    request.session[KEY] = ps
    request.session.modified = True


def reset(request):
    request.session.pop(KEY, None)


def _minutes(seconds):
    return int(seconds / 60 + 0.5)


def _slug(section):
    return section.name.lower()


# --------------------------------------------------------------------------- today's sessions

def _today_tasks(plan):
    if plan is None:
        return []
    return list(plan.tasks.filter(scheduled_date=timezone.localdate())
                .select_related("exam_section", "topic").order_by("sequence_order"))


def _sessions(plan, ps):
    """Today's sessions in order, each {"id", "title", "section", "section_label", "minutes",
    "kind", "done", "task"}."""
    tasks = _today_tasks(plan)
    out = []
    for t in tasks:
        out.append({
            "id": t.id, "kind": "main", "task": t,
            "title": f"{t.topic.name} practice" if t.topic else f"{t.exam_section.name} practice",
            "section": _slug(t.exam_section), "section_label": t.exam_section.name,
            "minutes": t.planned_duration_minutes, "done": t.status == StudyTask.Status.COMPLETED,
        })
    if tasks:
        first = tasks[0].exam_section
        out.append({"id": REVIEW_ID + plan.id, "kind": "review", "task": None, "title": "Review missed questions",
                    "section": _slug(first), "section_label": "Mixed", "minutes": 15, "done": ps["review_done"]})
    if ps["bonus"]:
        out.append({"id": BONUS_ID + plan.id, "kind": "extra", "task": None, "title": "Bonus practice set",
                    "section": out[0]["section"] if out else "math", "section_label": "Mixed",
                    "minutes": BONUS_MINUTES, "done": ps["bonus_done"]})
    return out


def _seconds(ps, sid):
    return ps["seconds"].get(str(sid), 0)


# --------------------------------------------------------------------------- dashboard state

def _score(user, profile):
    attempt = baseline_exam.latest_completed(user)
    exam = profile.exam
    low = exam.min_score if exam.min_score is not None else 0
    high = exam.max_score if exam.max_score is not None else 100
    target = int(profile.target_score)
    if attempt is None:
        return {"estimate": low, "scale_min": low, "scale_max": high, "target_low": target, "target_high": target,
                "diagnostic_correct": 0, "diagnostic_total": 0, "weakest_section": None, "label": "Estimated score"}
    r = baseline_exam.results(attempt)
    return {
        "estimate": r["composite"], "scale_min": r["low"], "scale_max": r["high"],
        # Onboarding saves one target (the dream score), so the band is that single score.
        "target_low": target, "target_high": target,
        "diagnostic_correct": r["correct"], "diagnostic_total": r["total"],
        "weakest_section": r["weakest"]["name"] if r["weakest"] else None,
        "label": "Estimated score",
    }


def _test_minutes(profile):
    full = TEST_MINUTES.get(profile.exam.code, 150)
    return full - 40 if profile.exam.code == "ACT" and not profile.include_science else full


def _timed_test_done_this_week(user, plan):
    """Whether the student already has a finished timed practice test within the current plan
    week (started from the dashboard trigger or the unlimited Practice page, either counts), so
    the weekly-test card and trophy stop offering it again until the plan moves to a new week."""
    if plan is None:
        return False
    return TestAttempt.objects.filter(
        user=user, attempt_type=TestAttempt.AttemptType.TIMED_TEST,
        completed_at__date__gte=plan.start_date, completed_at__date__lte=plan.end_date,
    ).exists()


def _next_test(profile, today, done_this_week=False):
    """`is_today` says only whether today is the scheduled weekday; `done` is the separate,
    single source of truth for whether this week's test is already finished. The template and
    JS read both instead of re-deriving either."""
    if profile.practice_test_weekday is None:
        return {"label": "Not scheduled", "duration_minutes": _test_minutes(profile),
                "is_today": False, "done": done_this_week}, None
    ahead = (profile.practice_test_weekday - today.weekday()) % 7
    day = today + timedelta(days=ahead)
    label = "Today" if ahead == 0 else DAY_NAMES[day.weekday()]
    return {"label": f"{label}, {day.strftime('%b')} {day.day}", "duration_minutes": _test_minutes(profile),
            "is_today": ahead == 0, "done": done_this_week}, day


def _focus_section(plan):
    if plan is None:
        return None
    minutes = {}
    for t in plan.tasks.select_related("exam_section"):
        minutes[t.exam_section.name] = minutes.get(t.exam_section.name, 0) + t.planned_duration_minutes
    return max(minutes, key=minutes.get) if minutes else None


def _mascot(plan, sessions, ps, today_goal, done_minutes):
    pending = [s for s in sessions if s["kind"] != "extra" and not s["done"]]
    focus = _focus_section(plan)
    if not sessions:
        return {"mood": "calm", "message": "Rest day today. Recharge and come back ready!"}
    if not pending:
        short = today_goal - done_minutes
        if short > 0 and ps["bonus"] and not ps["bonus_done"]:
            return {"mood": "okay", "message": f"All sessions done! You are {short} minutes short of today's goal. "
                                               "A bonus set can close the gap."}
        return {"mood": "happy", "message": "Goal reached! Your streak is safe. See you tomorrow."}
    if any(s["done"] for s in sessions):
        return {"mood": "confident", "message": "Nice one! Keep going, you are on a roll."}
    today_sections = sorted({s["section_label"] for s in sessions if s["kind"] == "main"})
    msg = f"{focus} is your biggest focus, so it got the most time this week. " if focus else ""
    return {"mood": "happy", "message": msg + f"Today is {', '.join(today_sections)}. You've got this!"}


def _streak(plan, today, all_done_today):
    tasks = list(plan.tasks.all()) if plan else []
    scheduled = {}
    for t in tasks:
        scheduled.setdefault(t.scheduled_date, []).append(t)
    studied = {d for d, ts in scheduled.items() if any(t.status == StudyTask.Status.COMPLETED for t in ts)}

    monday = today - timedelta(days=today.weekday())
    week = []
    for i, letter in enumerate("MTWTFSS"):
        day = monday + timedelta(days=i)
        if day == today:
            state = "done" if all_done_today else "today"
        elif day > today:
            state = "future"
        elif day in studied:
            state = "done"
        else:
            state = "rest"
        week.append({"letter": letter, "day": DAY_NAMES[i], "state": state})

    # Consecutive studied days back from today; days with nothing scheduled don't break it.
    days, day = 0, today
    if all_done_today:
        days, day = 1, today - timedelta(days=1)
    elif today in studied:
        days = 1
        day = today - timedelta(days=1)
    else:
        day = today - timedelta(days=1)
    start = plan.start_date if plan else today
    while day >= start:
        if day in studied:
            days += 1
        elif day in scheduled:
            break
        day -= timedelta(days=1)
    return {"days": days, "week": week}


def _build(request, ps):
    user = request.user
    profile = _profile(user)
    plan = _plan(user)
    today = timezone.localdate()
    sessions = _sessions(plan, ps)
    pending = [s for s in sessions if s["kind"] != "extra" and not s["done"]]
    current_id = pending[0]["id"] if pending else None

    # ---- path
    items = []
    if plan:
        earlier = {}
        for t in plan.tasks.filter(scheduled_date__lt=today):
            row = earlier.setdefault(t.scheduled_date, [0, 0])
            row[1] += 1
            row[0] += t.status == StudyTask.Status.COMPLETED
        for day in sorted(earlier):
            done, total = earlier[day]
            label = f"all {total} session{'s' if total != 1 else ''} done" if done == total else f"{done} of {total} sessions done"
            items.append({"type": "divider", "label": f"{DAY_NAMES[day.weekday()]}: {label}"})
    items.append({"type": "divider", "label": f"{DAY_NAMES[today.weekday()]}, today", "today": True})
    for s in sessions:
        status = "done" if s["done"] else ("current" if s["kind"] == "extra" or s["id"] == current_id else "locked")
        items.append({"type": "session", "id": s["id"], "title": s["title"], "kind": s["kind"],
                      "section": s["section"], "section_label": s["section_label"],
                      "minutes": s["minutes"], "status": status})
    done_this_week = _timed_test_done_this_week(user, plan)
    next_test, test_day = _next_test(profile, today, done_this_week)
    if test_day is not None:
        items.append({"type": "divider", "label": next_test["label"]})
        items.append({"type": "test", "title": "Weekly timed practice test",
                      "subtitle": f"All sections, {weekly_plan.length(next_test['duration_minutes'])}, timed",
                      "status": "done" if done_this_week else "locked"})

    # ---- numbers
    main_today = [s for s in sessions if s["kind"] == "main"]
    today_goal = sum(s["minutes"] for s in main_today)
    planned_secs = sum(_seconds(ps, s["id"]) for s in sessions if s["kind"] != "extra")
    extra_secs = sum(_seconds(ps, s["id"]) for s in sessions if s["kind"] == "extra")
    done_minutes = _minutes(planned_secs + extra_secs)
    week_tasks = list(plan.tasks.all()) if plan else []
    earlier_minutes = sum(t.planned_duration_minutes for t in week_tasks
                          if t.scheduled_date < today and t.status == StudyTask.Status.COMPLETED)
    all_done_today = bool(main_today) and not pending

    exam_date = profile.exam_date
    return {
        "student": {"first_name": (user.display_name or user.email.split("@")[0]).split()[0]},
        "exam": {"name": profile.exam.code, "date": exam_date.isoformat(), "days_left": max(0, (exam_date - today).days)},
        "week": {
            "sessions_done": sum(1 for t in week_tasks if t.status == StudyTask.Status.COMPLETED),
            "sessions_total": len(week_tasks),
            "minutes_planned": earlier_minutes + _minutes(planned_secs),
            "minutes_extra": _minutes(extra_secs),
            "goal_minutes": int(profile.weekly_study_hours * 60),
        },
        "today": {"goal_minutes": today_goal, "minutes_done": done_minutes, "sessions_remaining": len(pending)},
        "streak": _streak(plan, today, all_done_today),
        "mascot": _mascot(plan, sessions, ps, today_goal, done_minutes),
        "next_test": next_test,
        "score": _score(user, profile),
        "path": items,
    }


def get_dashboard(request):
    return _build(request, _play(request))


# ------ sessions

def _find(request, ps, session_id):
    plan = _plan(request.user)
    return next((s for s in _sessions(plan, ps) if s["id"] == session_id), None), plan


def _pick_questions(user, s, plan):
    """Active questions for a session: the task's topic first, then its section."""
    if s["kind"] == "main":
        task = s["task"]
        pool = list(Question.objects.filter(topic=task.topic, is_active=True).values_list("id", flat=True)) if task.topic else []
        if len(pool) < QUESTIONS_PER_SESSION:
            extra = Question.objects.filter(exam_section=task.exam_section, is_active=True).exclude(id__in=pool)
            extra = list(extra.values_list("id", flat=True))
            random.shuffle(extra)
            random.shuffle(pool)
            pool = pool + extra
        else:
            random.shuffle(pool)
        return pool[:QUESTIONS_PER_SESSION]
    # Bonus: questions from the student's sections, weighted to the biggest focus.
    sections = weekly_plan.study_sections(user, plan.study_profile.exam) if plan else []
    pool = list(Question.objects.filter(exam_section__in=sections, is_active=True).values_list("id", flat=True))
    random.shuffle(pool)
    return pool[:QUESTIONS_PER_SESSION]


def _choices(q):
    return list(q.choices.order_by("display_order", "id"))


def _public(q):
    return {"id": q.id, "type": q.topic.name if q.topic else q.exam_section.name, "text": q.prompt_text,
            "passage_id": str(q.passage_id) if q.passage_id else None,
            "choices": [{"label": LETTERS[i], "text": c.choice_text} for i, c in enumerate(_choices(q))]}


def start_session(request, session_id):
    ps = _play(request)
    s, plan = _find(request, ps, session_id)
    if s is None:
        return None
    sessions = _sessions(plan, ps)
    pending = [x for x in sessions if x["kind"] != "extra" and not x["done"]]
    if s["kind"] != "extra" and (not pending or pending[0]["id"] != s["id"]):
        return "locked"

    heading = s["title"]
    kind = s["kind"]
    if s["kind"] == "review":
        if ps["missed"]:
            qids, heading = list(ps["missed"]), "Review: the questions you missed"
        else:
            kind, heading = "bonus", "No misses today, so here are a few more practice questions"
            qids = _pick_questions(request.user, {"kind": "extra"}, plan)
    else:
        qids = ps["questions"].get(str(session_id)) or _pick_questions(request.user, s, plan)

    ps["questions"][str(session_id)] = qids
    ps["answers"][str(session_id)] = []  # starting again wipes the earlier attempt
    _save(request, ps)

    by_id = {q.id: q for q in Question.objects.filter(id__in=qids).select_related("topic", "exam_section", "passage")}
    qs = [by_id[i] for i in qids if i in by_id]
    passages = {str(p.id): p.content for p in Passage.objects.filter(id__in={q.passage_id for q in qs if q.passage_id})}
    return {"id": s["id"], "title": s["title"], "heading": heading, "kind": kind,
            "questions": [_public(q) for q in qs], "passages": passages}


def grade_answer(request, session_id, question_id, choice):
    ps = _play(request)
    s, _ = _find(request, ps, session_id)
    if s is None or question_id not in ps["questions"].get(str(session_id), []):
        return None
    q = Question.objects.filter(id=question_id).first()
    if q is None:
        return None
    choices = _choices(q)
    right = next((LETTERS[i] for i, c in enumerate(choices) if c.is_correct), None)
    correct = choice == right
    ps["answers"].setdefault(str(session_id), []).append({"qid": q.id, "choice": choice, "correct": correct})
    if not correct and s["kind"] == "main" and q.id not in ps["missed"]:
        ps["missed"].append(q.id)
    _save(request, ps)
    return {"correct": correct, "correct_choice": right, "explanation": q.explanation}


def complete_session(request, session_id, seconds, finished):
    ps = _play(request)
    s, plan = _find(request, ps, session_id)
    if s is None:
        return None
    key = str(session_id)
    ps["seconds"][key] = ps["seconds"].get(key, 0) + seconds
    summary = {"session_minutes": max(1, _minutes(ps["seconds"][key]))}

    if finished and not s["done"]:
        if s["kind"] == "main":
            StudyTask.objects.filter(id=s["task"].id).update(status=StudyTask.Status.COMPLETED)
        elif s["kind"] == "review":
            ps["review_done"] = True
            ps["missed"] = []
        else:
            ps["bonus_done"] = True
        # All planned sessions done but short of today's goal: offer a bonus set.
        sessions = _sessions(plan, ps)
        if not [x for x in sessions if x["kind"] != "extra" and not x["done"]] and not ps["bonus"]:
            goal = sum(x["minutes"] for x in sessions if x["kind"] == "main")
            if _minutes(sum(ps["seconds"].values())) < goal:
                ps["bonus"] = True

    _save(request, ps)
    return {"summary": summary, "dashboard": _build(request, ps)}
