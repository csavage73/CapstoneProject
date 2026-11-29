"""
StudyPath — the History page's "Test scores" tab (every finished test, its section scores, the
composite trend and the weakest topics) and its "Study time" tab (minutes studied by subject and
over time, from StudyLog). Read-only; the views in studypath_ui call these.

Section and topic results come from PracticeScore rows (saved as correct out of total when a
test is finished), turned into scaled scores the same way the baseline results page does.
"""

from datetime import timedelta

from django.db.models import Sum

from assessments.baseline import scale
from assessments.models import TestAttempt
from planning.models import StudyProfile
from planning.weekly_plan import length

from .models import PracticeScore, StudyLog

WEAKEST_TOPICS = 3
# The chart is drawn on a 320 x 140 SVG: x from 30 to 290, y from 120 (lowest score) to 10 (highest).
CHART_LEFT, CHART_RIGHT, CHART_BOTTOM, CHART_TOP = 30, 290, 120, 10

TYPE_LABELS = {
    TestAttempt.AttemptType.DIAGNOSTIC: "Diagnostic",
    TestAttempt.AttemptType.TIMED_TEST: "Practice test",
    TestAttempt.AttemptType.SAMPLE_SET: "Sample set",
}


def _range(exam):
    low = exam.min_score if exam.min_score is not None else 0
    high = exam.max_score if exam.max_score is not None else 100
    return low, high


def _y(score, low, high):
    return round(CHART_BOTTOM - (score - low) / (high - low) * (CHART_BOTTOM - CHART_TOP), 1)


def history(user):
    """Everything the Test scores tab shows, oldest test first. `tests` is empty when the
    student hasn't finished one yet. Practice drills aren't listed as tests (they cover one
    topic), but their results do count toward the weakest topics."""
    attempts = list(
        TestAttempt.objects.filter(user=user, completed_at__isnull=False)
        .exclude(attempt_type=TestAttempt.AttemptType.SAMPLE_SET)
        .select_related("exam").order_by("completed_at")
    )
    if not attempts:
        return {"tests": []}
    exam = attempts[-1].exam
    low, high = _range(exam)

    rows = (
        PracticeScore.objects.filter(test_attempt__in=attempts, exam_section__isnull=False, topic__isnull=True)
        .select_related("exam_section")
    )
    by_attempt, sections = {}, {}
    for row in rows:
        section = row.exam_section
        sections[section.name] = section.display_order
        # Saved as Decimal correct-out-of-total counts; scale() works on plain numbers.
        by_attempt.setdefault(row.test_attempt_id, {})[section.name] = scale(float(row.score), float(row.max_score), low, high)
    columns = sorted(sections, key=sections.get)

    tests = []
    for attempt in attempts:
        scores = by_attempt.get(attempt.id, {})
        tests.append({
            "id": attempt.id,
            "diagnostic": attempt.attempt_type == TestAttempt.AttemptType.DIAGNOSTIC,
            "date": attempt.completed_at,
            "type": TYPE_LABELS.get(attempt.attempt_type, attempt.get_attempt_type_display()),
            "composite": int(attempt.score) if attempt.score is not None else None,
            "sections": [scores.get(name) for name in columns],
        })

    latest, first = tests[-1], tests[0]
    latest_sections = [
        {"name": name, "score": score, "percent": round(100 * (score - low) / (high - low))}
        for name, score in zip(columns, latest["sections"]) if score is not None
    ]

    topics = (
        PracticeScore.objects.filter(user=user, test_attempt__exam=exam, topic__isnull=False)
        .values("topic__name").annotate(correct=Sum("score"), total=Sum("max_score"))
    )
    weakest = sorted(
        ({"name": t["topic__name"], "percent": round(100 * t["correct"] / t["total"])} for t in topics if t["total"]),
        key=lambda t: (t["percent"], t["name"]),
    )[:WEAKEST_TOPICS]

    return {
        "tests": tests[::-1],  # newest first for the table
        "columns": columns,
        "low": low,
        "high": high,
        "latest": latest["composite"],
        "change": latest["composite"] - first["composite"]
        if len(tests) > 1 and None not in (latest["composite"], first["composite"]) else None,
        "latest_sections": latest_sections,
        "weakest": weakest,
        "chart": _chart(tests, user, exam, low, high),
    }


def _chart(tests, user, exam, low, high):
    scored = [t for t in tests if t["composite"] is not None]
    step = (CHART_RIGHT - CHART_LEFT) / (len(scored) - 1) if len(scored) > 1 else 0
    points = [
        {
            "x": round(CHART_LEFT + i * step, 1) if step else (CHART_LEFT + CHART_RIGHT) / 2,
            "y": _y(t["composite"], low, high),
            "score": t["composite"],
            "date": t["date"],
        }
        for i, t in enumerate(scored)
    ]
    profile = StudyProfile.objects.filter(user=user, is_active=True, exam=exam).first()
    target = int(profile.target_score) if profile else None
    return {
        "points": points,
        "polyline": " ".join(f"{p['x']},{p['y']}" for p in points),
        "target": target,
        "target_y": _y(target, low, high) if target is not None else None,
        "label": f"Composite went from {points[0]['score']} to {points[-1]['score']} over {len(points)} tests"
        if len(points) > 1 else (f"Composite {points[0]['score']}" if points else "No scores yet"),
    }


STUDY_TIME_RANGES = {7: "Last 7 days", 30: "Last 30 days", 60: "Last 60 days"}
DEFAULT_STUDY_TIME_RANGE = 30
TIMELINE_DAILY_LIMIT = 14  # at or under this many days, one bar per day; above it, one per week


def study_time_by_section(user, since=None):
    """Total minutes studied per exam section, in exam order, for the Study time tab's "by
    subject" bars. `since` limits it to logs on or after that date (None: all time). Empty when
    the student has no matching study logs. Hides Science when the student's active profile has
    turned it off, same as the plan and drills already do."""
    profile = StudyProfile.objects.filter(user=user, is_active=True).first()
    rows = (
        StudyLog.objects.filter(user=user)
        .values("exam_section__name", "exam_section__display_order")
        .annotate(minutes=Sum("actual_duration_minutes"))
    )
    if since is not None:
        rows = rows.filter(completed_at__date__gte=since)
    if profile and not profile.include_science:
        rows = rows.exclude(exam_section__name=StudyProfile.OPTIONAL_SECTION)
    rows = sorted(rows, key=lambda r: r["exam_section__display_order"])
    total = sum(r["minutes"] for r in rows)
    return [
        {"name": r["exam_section__name"], "label": length(r["minutes"]),
         "percent": round(100 * r["minutes"] / total) if total else 0}
        for r in rows
    ]


def study_time_timeline(user, since, today):
    """Study minutes from `since` to `today` inclusive, bucketed by day when the range is short
    (TIMELINE_DAILY_LIMIT or fewer days) or by week when it's longer, for the Study time tab's
    bar chart. Each bucket's `percent` is relative to the busiest bucket, for a plain-CSS bar
    height. Empty when the range has no study logs at all."""
    rows = (
        StudyLog.objects.filter(user=user, completed_at__date__gte=since, completed_at__date__lte=today)
        .values("completed_at__date").annotate(minutes=Sum("actual_duration_minutes"))
    )
    by_date = {r["completed_at__date"]: r["minutes"] for r in rows}
    total_days = (today - since).days + 1

    buckets = []
    if total_days <= TIMELINE_DAILY_LIMIT:
        for i in range(total_days):
            day = since + timedelta(days=i)
            buckets.append({"start": day, "minutes": by_date.get(day, 0), "label": f"{day:%b} {day.day}"})
    else:
        start = since
        while start <= today:
            end = min(start + timedelta(days=6), today)
            minutes = sum(by_date.get(start + timedelta(days=i), 0) for i in range((end - start).days + 1))
            buckets.append({"start": start, "minutes": minutes, "label": f"{start:%b} {start.day}"})
            start = end + timedelta(days=1)

    if not any(b["minutes"] for b in buckets):
        return []
    busiest = max(b["minutes"] for b in buckets)
    for b in buckets:
        b["percent"] = round(100 * b["minutes"] / busiest) if busiest else 0
    return buckets
