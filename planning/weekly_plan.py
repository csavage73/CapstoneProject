"""
StudyPath — weekly study plan algorithm.

Takes a student's pooled scores (their baseline exam plus every finished timed practice test)
and their study profile, and lays out the next 7 days as study sessions.

THE RULES
1. Need. A section's need is its weight on the exam times how much the student still misses.
   Accuracy is smoothed as (correct + 1) / (total + 2), so 1 of 1 right does not count as
   mastered and 0 of 1 does not count as hopeless. No scores yet counts as 50%.
2. Share. Every section keeps at least MIN_SHARE of the week so strong sections don't slip.
   The rest of the week is split in proportion to need.
3. Blocks. The weekly goal is cut into BLOCK_MINUTES blocks. Each section gets its share of
   them, rounded so the total comes out exact, and at least one block when there are enough.
4. Topics. Inside a section, its blocks go to topics the same way, by how much of each topic
   is missed, so the weakest topics get the most time.
5. Days. Study days are the weekdays the student marked free, before the exam date. The
   practice test day is left for the weekly timed test. Each day gets blocks in proportion to
   its free time and never more than it has.
6. Spread. Blocks are placed so each section shows up on as many different days as possible
   instead of bunching up. Within a day the weakest section comes first, and blocks of the
   same topic join into one longer session.

The rules are plain functions over numbers (plan_week and its helpers) so they can be tested
and tuned without a database. build_week_plan() is the part that reads and saves models.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from assessments.models import TestAttempt
from progress.models import PracticeScore

from .models import StudyPlan, StudyProfile, StudyTask

BLOCK_MINUTES = 30
MIN_SHARE = 0.10
PLAN_DAYS = 7
# Used when a profile has no free times saved: Monday to Saturday.
DEFAULT_STUDY_WEEKDAYS = range(6)


# --------------------------------------------------------------------------- inputs / outputs

@dataclass
class TopicInput:
    key: object          # whatever identifies the topic for the caller (a Topic id here)
    correct: int = 0
    total: int = 0


@dataclass
class SectionInput:
    key: object
    weight: float        # share of the exam, any scale (the ACT's four sections are 25 each)
    correct: int = 0
    total: int = 0
    topics: tuple = ()   # TopicInput


@dataclass
class Session:
    day: date
    section: object      # SectionInput.key
    topic: object        # TopicInput.key or None
    minutes: int
    order: int           # 0 = first session of the day


# --------------------------------------------------------------------------- the rules

def accuracy(correct, total):
    """Rule 1's smoothed accuracy."""
    return (correct + 1) / (total + 2)


def section_shares(sections):
    """Rules 1 and 2. Returns {section key: share of the week}, adding up to 1."""
    if not sections:
        return {}
    need = {s.key: s.weight * (1 - accuracy(s.correct, s.total)) for s in sections}
    floor = min(MIN_SHARE, 1 / len(sections))
    rest = 1 - floor * len(sections)
    total_need = sum(need.values())
    if total_need == 0:  # every section weighted 0: split evenly
        return {s.key: 1 / len(sections) for s in sections}
    return {key: floor + rest * n / total_need for key, n in need.items()}


def apportion(weights, count, minimum=0):
    """Split `count` whole units in proportion to `weights` ({key: weight}), largest remainder
    first, giving each key at least `minimum` when there are enough units to go round."""
    keys = list(weights)
    if not keys or count <= 0:
        return {k: 0 for k in keys}
    if count < minimum * len(keys):
        minimum = 0
    if sum(weights.values()) <= 0:
        weights = {k: 1 for k in keys}
    # Keys whose fair share is under the minimum get exactly the minimum; the others split
    # what is left. Repeat, since taking units out can push another key under.
    result, free = {}, list(keys)
    while True:
        left = count - sum(result.values())
        total = sum(weights[k] for k in free)
        under = [k for k in free if left * weights[k] / total < minimum]
        if not under:
            break
        for k in under:
            result[k] = minimum
            free.remove(k)
    exact = {k: left * weights[k] / total for k in free}
    for k in free:
        result[k] = int(exact[k])
    short = count - sum(result.values())
    for k in sorted(free, key=lambda k: (-(exact[k] - int(exact[k])), keys.index(k)))[:short]:
        result[k] += 1
    return {k: result[k] for k in keys}


def topic_sequence(section, blocks):
    """Rule 4. The topic for each of a section's blocks, weakest topic first and interleaved
    (e.g. A, B, A, C). None when the section has no topics."""
    if not section.topics:
        return [None] * blocks
    need = {t.key: 1 - accuracy(t.correct, t.total) for t in section.topics}
    counts = apportion(need, blocks)
    order = sorted(need, key=lambda k: -need[k])
    sequence = []
    while len(sequence) < blocks:
        for key in order:
            if counts[key]:
                sequence.append(key)
                counts[key] -= 1
    return sequence


def study_days(start, availability, practice_test_weekday=None, exam_date=None):
    """Rule 5. [(date, free minutes)] for the PLAN_DAYS days from `start`.
    `availability` is {weekday: minutes}, Monday = 0."""
    days = []
    for offset in range(PLAN_DAYS):
        day = start + timedelta(days=offset)
        if exam_date and day >= exam_date:
            break
        minutes = availability.get(day.weekday(), 0)
        if minutes >= BLOCK_MINUTES:
            days.append((day, minutes))
    others = [d for d in days if d[0].weekday() != practice_test_weekday]
    return others or days  # if the test day is the only free day, study on it anyway


def day_blocks(days, blocks):
    """Rule 5. {date: blocks}, given one at a time to the day that is least full for its free
    time, so busy days get less and no day goes over what it has free."""
    room = {day: minutes // BLOCK_MINUTES for day, minutes in days}
    given = {day: 0 for day in room}
    for _ in range(min(blocks, sum(room.values()))):
        day = min((d for d in room if given[d] < room[d]), key=lambda d: (given[d] / room[d], d))
        given[day] += 1
    return given


def plan_week(sections, weekly_minutes, days):
    """All six rules. `days` comes from study_days(). Returns a list of Session."""
    shares = section_shares(sections)
    per_day = day_blocks(days, max(1, weekly_minutes // BLOCK_MINUTES))
    total = sum(per_day.values())
    per_section = apportion(shares, total, minimum=1)

    # Rule 6: deal each section's blocks onto the days, preferring days that don't have that
    # section yet and then the days with the most room left. Biggest sections go first.
    by_key = {s.key: s for s in sections}
    room = dict(per_day)
    placed = {day: [] for day in per_day}
    for key in sorted(per_section, key=lambda k: -per_section[k]):
        for topic in topic_sequence(by_key[key], per_section[key]):
            day = min(
                (d for d in room if room[d]),
                key=lambda d: (key in [b[0] for b in placed[d]], -room[d], d),
            )
            placed[day].append((key, topic))
            room[day] -= 1

    topic_need = {
        (s.key, t.key): 1 - accuracy(t.correct, t.total) for s in sections for t in s.topics
    }
    sessions = []
    for day in sorted(placed):
        blocks = sorted(placed[day], key=lambda b: (-shares[b[0]], -topic_need.get(b, 0)))
        merged = {}  # (section, topic) -> minutes; the same topic on one day becomes one session
        for key, topic in blocks:
            merged[(key, topic)] = merged.get((key, topic), 0) + BLOCK_MINUTES
        sessions += [Session(day, key, topic, minutes, n)
                     for n, ((key, topic), minutes) in enumerate(merged.items())]
    return sessions


# --------------------------------------------------------------------------- database

@dataclass
class _PooledScore:
    """One row of pooled_scores(): right/asked, summed across every attempt that counts, for
    one section (topic_id is None) or one topic within it."""
    exam_section_id: object
    topic_id: object
    score: object
    max_score: object


def pooled_scores(user, exam):
    """Section and topic right/asked counts, summed across the student's finished baseline
    attempt and every finished timed practice test on this exam (UC-12). Practice drills don't
    count (SAMPLE_SET): they cover a single topic, not the whole exam. Daily study sessions use
    that same SAMPLE_SET type, so they're excluded the same way."""
    counted_attempts = PracticeScore.objects.filter(
        user=user, exam_section__exam=exam, exam_section__isnull=False,
        test_attempt__isnull=False,
        test_attempt__attempt_type__in=(TestAttempt.AttemptType.DIAGNOSTIC, TestAttempt.AttemptType.TIMED_TEST),
    ).exclude(source=PracticeScore.Source.SAMPLE_SET).values(
        "exam_section_id", "topic_id",
    ).annotate(score=Sum("score"), max_score=Sum("max_score"))
    return [_PooledScore(row["exam_section_id"], row["topic_id"], row["score"], row["max_score"])
            for row in counted_attempts]


def has_science_data(user, exam):
    """Whether the student's pooled scores (see pooled_scores) actually include a Science
    result, rather than Science having been turned on after a baseline that didn't cover it.
    The one place that decides this, so templates and views don't each re-derive it."""
    science_id = exam.sections.filter(name="Science").values_list("id", flat=True).first()
    if science_id is None:
        return False
    return any(s.exam_section_id == science_id for s in pooled_scores(user, exam))


def study_sections(user, exam):
    """The sections of `exam` this student studies (StudyProfile.sections): all of them,
    without Science for students taking the ACT without it. Every section when they have no
    profile for that exam yet."""
    profile = StudyProfile.objects.filter(user=user, is_active=True, exam=exam).first()
    return profile.sections() if profile else exam.sections.order_by("display_order")


def _inputs(profile):
    scores = pooled_scores(profile.user, profile.exam)
    section_rows = {s.exam_section_id: s for s in scores if s.topic_id is None}
    topic_rows = {s.topic_id: s for s in scores if s.topic_id is not None}
    sections = []
    for section in profile.sections().prefetch_related("topics"):
        row = section_rows.get(section.id)
        topics = tuple(
            TopicInput(t.id, int(topic_rows[t.id].score), int(topic_rows[t.id].max_score))
            for t in section.topics.all() if t.id in topic_rows
        )
        sections.append(SectionInput(
            key=section.id, weight=float(section.weight_percentage),
            correct=int(row.score) if row else 0, total=int(row.max_score) if row else 0,
            topics=topics,
        ))
    return sections


def _availability(profile):
    saved = {int(k): int(v) for k, v in (profile.weekly_availability or {}).items()}
    if any(saved.values()):
        return saved
    weekly = int(profile.weekly_study_hours * 60)
    return {d: weekly for d in DEFAULT_STUDY_WEEKDAYS}


def build_week_plan(user, start=None):
    """Build and save the student's plan for the 7 days from `start` (default today),
    replacing their current plan. Returns the new StudyPlan, or None without a profile."""
    profile = StudyProfile.objects.filter(user=user, is_active=True).select_related("exam", "user").first()
    if profile is None:
        return None
    start = start or timezone.localdate()
    days = study_days(start, _availability(profile), profile.practice_test_weekday, profile.exam_date)
    sessions = plan_week(_inputs(profile), int(profile.weekly_study_hours * 60), days)
    end = start + timedelta(days=PLAN_DAYS - 1)
    if profile.exam_date <= end:
        end = max(start, profile.exam_date - timedelta(days=1))

    with transaction.atomic():
        StudyPlan.objects.filter(user=user, status=StudyPlan.Status.ACTIVE).update(status=StudyPlan.Status.ARCHIVED)
        plan = StudyPlan.objects.create(study_profile=profile, user=user, start_date=start, end_date=end)
        StudyTask.objects.bulk_create(
            StudyTask(
                study_plan=plan, exam_section_id=s.section, topic_id=s.topic,
                scheduled_date=s.day, planned_duration_minutes=s.minutes, sequence_order=s.order,
            )
            for s in sessions
        )
    return plan


def active_plan(user):
    return StudyPlan.objects.filter(user=user, status=StudyPlan.Status.ACTIVE).first()


def current_plan(user):
    """The active plan, rebuilt (replacing it) when there isn't one yet or this week has
    already ended, so every caller sees a plan that actually covers today. The one place that
    decides this, so pages don't each re-derive it (or forget to)."""
    today = timezone.localdate()
    plan = active_plan(user)
    if plan is None or plan.end_date < today:
        plan = build_week_plan(user) or plan
    return plan


DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
WEAK_TOPICS_SHOWN = 3


def length(minutes):
    """'1h 30m', '45m', '6 hrs' — how the plan screens write a length of time."""
    hours, rest = divmod(int(minutes), 60)
    if not rest:
        return f"{hours} hr" if hours == 1 else f"{hours} hrs"
    return f"{hours}h {rest}m" if hours else f"{rest}m"


def plan_overview(plan, results):
    """What the baseline results page shows under "Your plan is ready": the profile's key
    numbers, weekly time per section next to that section's exam score, why the biggest focus
    was chosen, and the plan's days. `results` is assessments.baseline.results() for the exam
    the plan was built from."""
    profile = plan.study_profile
    tasks = list(plan.tasks.select_related("exam_section", "topic").order_by("scheduled_date", "sequence_order"))

    minutes = {}
    for t in tasks:
        minutes[t.exam_section.name] = minutes.get(t.exam_section.name, 0) + t.planned_duration_minutes
    most = max(minutes.values(), default=0)
    leaders = [name for name, m in minutes.items() if m == most]
    focus = leaders[0] if most and len(leaders) == 1 else None  # a tie has no biggest focus
    sections = [
        {
            "name": s["name"], "minutes": minutes.get(s["name"], 0), "length": length(minutes.get(s["name"], 0)),
            "correct": s["correct"], "total": s["total"],
            "width": round(100 * minutes.get(s["name"], 0) / most) if most else 0,
            "focus": s["name"] == focus,
        }
        for s in results["sections"]
    ]

    weakest = results["weakest"]
    weak_topics = sorted(weakest["topics"], key=lambda t: (t["percent"], t["name"]))[:WEAK_TOPICS_SHOWN] if weakest else []

    days = {}
    for t in tasks:
        day = days.setdefault(t.scheduled_date, {"date": t.scheduled_date, "test": False, "sessions": [], "minutes": 0})
        day["sessions"].append(t.exam_section.name + (f": {t.topic.name}" if t.topic else ""))
        day["minutes"] += t.planned_duration_minutes
    # The weekly timed test isn't a study session, so it has no task; show its day anyway.
    if profile.practice_test_weekday is not None:
        day = plan.start_date
        while day <= plan.end_date:
            if day.weekday() == profile.practice_test_weekday and day not in days:
                days[day] = {"date": day, "test": True, "sessions": ["Timed practice test"], "minutes": 0}
            day += timedelta(days=1)
    for day in days.values():
        day["length"] = length(day["minutes"]) if day["minutes"] else ""

    days_left = (profile.exam_date - timezone.localdate()).days
    return {
        "exam": profile.exam.code,
        "exam_date": profile.exam_date,
        "weeks_left": max(0, -(-days_left // 7)),  # rounded up: 10 days is 2 weeks to go
        "weekly": length(profile.weekly_study_hours * 60),
        "scheduled": length(sum(minutes.values())),
        # the plan only fits the free time the student has, so it can be shorter than their goal
        "short_of_goal": sum(minutes.values()) + BLOCK_MINUTES <= int(profile.weekly_study_hours * 60),
        "study_days": sum(1 for d in days.values() if not d["test"]),
        "target": int(profile.target_score),
        "test_day": DAY_NAMES[profile.practice_test_weekday] if profile.practice_test_weekday is not None else None,
        "sections": sections,
        "focus": focus,
        "weakest": weakest,
        "weak_topics": weak_topics,
        "days": [days[d] for d in sorted(days)],
    }


# --------------------------------------------------------------------------- onboarding

def save_profile(user, data):
    """Save onboarding answers as the student's active StudyProfile.
    Returns (profile, None) or (None, error message)."""
    from catalog.models import Exam

    exam = Exam.objects.filter(code=data.get("exam")).first()
    if exam is None:
        return None, "That exam isn't available yet."
    try:
        hours = Decimal(str(data.get("weekly_hours")))
        exam_date = date.fromisoformat(str(data.get("exam_date")))
        target = int(data.get("target_score"))
        availability = {
            str(int(day)): int(minutes)
            for day, minutes in (data.get("availability") or {}).items()
            if int(minutes) > 0
        }
        test_day = data.get("practice_test_weekday")
        test_day = None if test_day is None else int(test_day)
    except (TypeError, ValueError, ArithmeticError):
        return None, "Some answers are missing or not valid."
    if not (0 < hours <= 40):
        return None, "Weekly study time must be between 0 and 40 hours."
    if exam_date <= timezone.localdate():
        return None, "The exam date must be in the future."
    if exam.min_score is not None and not (exam.min_score <= target <= exam.max_score):
        return None, f"{exam.code} scores run from {exam.min_score} to {exam.max_score}."
    if any(not (0 <= int(d) <= 6 and 0 <= m <= 24 * 60) for d, m in availability.items()):
        return None, "Free times are not valid."
    if test_day is not None and not 0 <= test_day <= 6:
        return None, "Practice test day is not valid."
    science = data.get("include_science", True)  # left out (older callers) means on
    if isinstance(science, str):  # form data sends text: only a clear yes or no counts
        science = {"true": True, "1": True, "false": False, "0": False}.get(science.strip().lower(), science)
    if not isinstance(science, bool):
        return None, "Choose whether to include Science."
    science = science or exam.code != "ACT"  # only the ACT's Science section is optional

    with transaction.atomic():
        previous = StudyProfile.objects.filter(user=user, is_active=True).first()
        StudyProfile.objects.filter(user=user, is_active=True).update(is_active=False)
        profile = StudyProfile.objects.create(
            user=user, exam=exam, target_score=target, exam_date=exam_date,
            weekly_study_hours=hours, weekly_availability=availability,
            # This form doesn't ask about mood: carry the current preference forward instead of
            # letting it quietly reset to the default every time the plan is rebuilt.
            ask_mood=previous.ask_mood if previous else True,
            practice_test_weekday=test_day, include_science=science,
        )
    return profile, None
