"""Views for the StudyPath dashboard.

The dashboard talks to the four JSON endpoints below (shapes in DATA_CONTRACT.md). They are
answered by `plan_backend.py`, which reads the student's study profile, their weekly StudyPlan and
their baseline results. `mock_backend.py` is the old demo student and is no longer used.
"""
import json
from datetime import timedelta
from functools import wraps

from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import PasswordChangeView
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from accounts.models import AVATAR_CHOICES
from assessments import baseline as baseline_exam
from assessments import practice as drills
from assessments.models import TestAttempt
from billing.access import has_active_pro
from billing.models import Plan, Subscription
from catalog.models import Topic
from planning import weekly_plan
from planning.models import StudyProfile, StudyTask
from progress import score_history, test_review
from studypath_ui import real_sessions
from progress.models import StudyLog
from support import dewey
from support.models import SupportMessage

from . import plan_backend as backend  # real data; mock_backend.py is the old demo


# Access gate (see DATA_CONTRACT.md): onboarding and the baseline only need a login; everything
# after them also needs an ACTIVE Pro subscription. Unpaid students go to the payment screen.

def _onboarding_redirect(request):
    """New students do onboarding, then the baseline exam, before they see anything else.
    Returns a redirect if the student isn't ready for the main app yet, else None."""
    if not StudyProfile.objects.filter(user=request.user, is_active=True).exists():
        return redirect("studypath:onboarding")
    if not baseline_exam.has_baseline(request.user):
        return redirect("studypath:baseline")
    return None


def pro_required(view):
    """Pages need onboarding and the baseline done (else they redirect there) and an active Pro
    subscription (else they go to the dashboard, which routes to payment). API calls get a 403."""
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        is_api = request.path.startswith(reverse("studypath:api_dashboard").rsplit("dashboard/", 1)[0])
        if not is_api:
            guard = _onboarding_redirect(request)
            if guard:
                return guard
        if has_active_pro(request.user):
            return view(request, *args, **kwargs)
        if is_api:
            return JsonResponse({"error": "subscription_required"}, status=403)
        return redirect("studypath:dashboard")  # dashboard decides: payment or "about you"
    return login_required(wrapper)

DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
TARGET_BAND = 2  # dashboard shows target +/- this many points until a real range is stored


def _real_week(user, plan, profile):
    """The dashboard's "This week" numbers from the real plan and the student's saved logs
    (Monday to Sunday, Eastern time)."""
    from datetime import timedelta
    from django.db.models import Sum
    today = timezone.localdate()
    monday = today - timedelta(days=today.weekday())
    week = (monday, monday + timedelta(days=6))
    tasks = StudyTask.objects.filter(study_plan=plan, scheduled_date__range=week)
    logs = StudyLog.objects.filter(user=user, completed_at__date__range=week)

    def minutes(qs):
        return qs.aggregate(m=Sum("actual_duration_minutes"))["m"] or 0

    return {
        "goal_minutes": int(profile.weekly_study_hours * 60),
        "sessions_total": tasks.count(),
        "sessions_done": tasks.filter(status="completed").count(),
        "minutes_planned": minutes(logs.filter(study_task__isnull=False)),
        "minutes_extra": minutes(logs.filter(study_task__isnull=True)),
    }


def _real_dashboard(request):
    """The mock dashboard with the student's real account, exam and score data swapped in.
    Study-path sessions are still mock. If the student has no plan yet, the mock is returned as is."""
    data = backend.get_dashboard(request)
    user = request.user
    plan = weekly_plan.active_plan(user)
    if plan is None:
        return data
    profile = plan.study_profile

    name = (user.display_name or "").split()
    data["student"]["first_name"] = name[0] if name else "there"

    data["exam"] = {
        "name": profile.exam.code,
        "date": profile.exam_date.isoformat(),
        "days_left": max(profile.days_until_exam, 0),
    }

    target = int(profile.target_score)
    attempt = baseline_exam.latest_completed(user)
    score = data["score"]
    score["target_low"] = target - TARGET_BAND
    score["target_high"] = target + TARGET_BAND
    if attempt:
        results = baseline_exam.results(attempt)
        score["estimate"] = results["composite"]
        score["scale_min"] = results["low"]
        score["scale_max"] = results["high"]
        score["diagnostic_correct"] = results["correct"]
        score["diagnostic_total"] = results["total"]
        if results["weakest"]:
            score["weakest_section"] = results["weakest"]["name"]
    data["week"].update(_real_week(user, plan, profile))
    today = timezone.localdate()
    sessions = real_sessions.session_items(plan, today)
    data["path"] = real_sessions.path(
        sessions, today, upcoming=real_sessions.upcoming_items(plan, today),
        test_weekday=profile.practice_test_weekday, is_today_test=data["next_test"]["is_today"],
        test_done_this_week=data["next_test"]["done"],
    )
    data["today"] = real_sessions.today_block(user, sessions, today)
    data["mascot"] = real_sessions.mascot(sessions)
    data["streak"] = real_sessions.streak(user, today, profile.practice_test_weekday)
    return data

def profile_required(view):
    """Dashboard and session APIs are built from the student's study profile; without one
    (onboarding not finished) they answer 409 instead of crashing."""
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not StudyProfile.objects.filter(user=request.user, is_active=True).exists():
            return JsonResponse({"error": "onboarding_required"}, status=409)
        return view(request, *args, **kwargs)
    return wrapper


@login_required
@ensure_csrf_cookie
def dashboard(request):
    # New students do onboarding, the baseline exam, payment and "about you", in that order,
    # before they see anything else.
    guard = _onboarding_redirect(request)
    if guard:
        return guard
    if not has_active_pro(request.user):
        url = reverse("studypath:payment")
        if request.GET:  # keep ?checkout=success&session_id=... from the Stripe redirect
            url += "?" + request.GET.urlencode()
        return redirect(url)
    if request.user.about_you_done_at is None:
        return redirect("studypath:about_you")
    exam = baseline_exam.baseline_exam()
    context = {
        "dashboard": _real_dashboard(request),
        # Same lengths/counts the Practice page and baseline start page show; the practice-test
        # confirm popup below reuses this instead of hardcoding question counts.
        "practice_test_options": [baseline_exam.plan(exam, length, request.user) for length in TestAttempt.Length.values] if exam else [],
        "config": {
            # URLs contain a 0 where the session id goes; dashboard.js swaps it for the real id.
            "urls": {
                "start": reverse("studypath:session_start", args=[0]),
                "answer": reverse("studypath:session_answer", args=[0]),
                "complete": reverse("studypath:session_complete", args=[0]),
                "dashboard": reverse("studypath:api_dashboard"),
            },
            "demo": settings.DEBUG,  # shows the "+5 min (demo)" button
        },
    }
    return render(request, "studypath/dashboard.html", context)


@pro_required
def coming_soon(request, page_title):
    return render(request, "studypath/coming_soon.html", {"page_title": page_title})


# --------------------------------------------------------------------------- after the baseline

INTERVALS = {Plan.BillingInterval.MONTHLY: "month", Plan.BillingInterval.YEARLY: "year"}


@login_required
@ensure_csrf_cookie
def payment(request):
    """The paywall. The Pay button gets a Stripe Checkout link from billing's upgrade_pro, and
    the page checks back with it when Stripe sends the student here (see payment.html)."""
    attempt = baseline_exam.latest_completed(request.user)
    if has_active_pro(request.user) or not baseline_exam.has_baseline(request.user):
        if attempt and has_active_pro(request.user) and request.GET.get("checkout") == "success":
            return redirect(reverse("studypath:baseline_results", args=[attempt.id]) + "?welcome=1")
        return redirect("studypath:dashboard")
    plan = Plan.objects.filter(name="StudyPath Pro", is_active=True).first()
    return render(request, "studypath/payment.html", {
        "price": f"${plan.price_cents / 100:.2f}" if plan else None,
        "interval": INTERVALS.get(plan.billing_interval, plan.billing_interval) if plan else None,
        "attempt": attempt,
        "results": baseline_exam.results(attempt) if attempt else None,
        "debug": settings.DEBUG,
    })


@require_POST
def demo_skip_payment(request):
    """DEMO ONLY: grants Pro without paying so the flow can be tested. Does nothing unless DEBUG."""
    if not settings.DEBUG or not request.user.is_authenticated:
        return redirect("studypath:dashboard")
    plan = Plan.objects.filter(name="StudyPath Pro", is_active=True).first() or Plan.objects.first()
    if plan is None:
        return redirect("studypath:payment")  # no Plan row yet; nothing to subscribe to
    now = timezone.now()
    sub = Subscription.objects.filter(user=request.user, status="active").first()
    if sub is None:
        Subscription.objects.create(
            user=request.user, plan=plan, status="active",
            current_period_start=now, current_period_end=now + timedelta(days=30),
        )
    attempt = baseline_exam.latest_completed(request.user)
    if attempt:
        return redirect(reverse("studypath:baseline_results", args=[attempt.id]) + "?welcome=1")
    return redirect("studypath:dashboard")


class AboutYouForm(forms.ModelForm):
    class Meta:
        model = get_user_model()
        fields = ["year_in_school", "school_name"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["year_in_school"].required = True
        self.fields["year_in_school"].error_messages["required"] = "Pick your year in school."


@pro_required
def about_you(request):
    """Asked once after paying. Continue saves the answers; Skip just marks it as asked."""
    form = AboutYouForm(instance=request.user)
    if request.method == "POST":
        user = request.user
        if "skip" not in request.POST:
            form = AboutYouForm(request.POST, instance=user)
            if not form.is_valid():
                return render(request, "studypath/about_you.html", _about_you_context(form), status=400)
            user = form.save(commit=False)
        user.about_you_done_at = timezone.now()
        user.save(update_fields=["year_in_school", "school_name", "about_you_done_at", "updated_at"])
        return redirect("studypath:dashboard")
    return render(request, "studypath/about_you.html", _about_you_context(form))


def _about_you_context(form):
    years = form.fields["year_in_school"].choices
    return {
        "form": form,
        # Chips show "9th" for "9th grade"; the blank "---------" choice is left out.
        "years": [(value, label.replace(" grade", "")) for value, label in years if value],
        "selected": form["year_in_school"].value(),
    }


# Pages built from the wireframes. They still show the wireframes' sample data and save
# nothing; TODO(backend): pass real data in the context and handle their forms.

@login_required
def onboarding(request):
    """GET shows the steps. POST (JSON, sent by the last step) saves the answers as the
    student's study profile, and builds their week if they already took the baseline."""
    if request.method != "POST":
        return render(request, "studypath/onboarding.html")
    try:
        data = _body(request)
    except _BadRequest as e:
        return _bad(str(e))
    profile, error = weekly_plan.save_profile(request.user, data)
    if error:
        return _bad(error)
    plan = weekly_plan.build_week_plan(request.user) if baseline_exam.has_baseline(request.user) else None
    return JsonResponse({"saved": True, "plan_built": plan is not None})


@login_required
def about(request):
    # GET: "Tell us about you" is about_you now (it also saves year and school).
    # POST (JSON) saves the Dewey picture the student picked; the Profile page uses it.
    if request.method != "POST":
        return redirect("studypath:about_you")
    try:
        data = _body(request)
    except _BadRequest as e:
        return _bad(str(e))
    avatar = data.get("avatar")
    if avatar not in dict(AVATAR_CHOICES):
        return _bad("Pick one of the Dewey pictures.")
    request.user.avatar = avatar
    request.user.save(update_fields=["avatar"])
    return JsonResponse({"saved": True})


@login_required
@require_POST
def save_mood_checkin(request):
    """Profile page's "Ask how I'm feeling when I log my day" switch. Just a prompt preference:
    saved on the active StudyProfile, and carried forward whenever "Update my plan" rebuilds it
    (see weekly_plan.save_profile) since this form never asks about it."""
    try:
        data = _body(request)
    except _BadRequest as e:
        return _bad(str(e))
    profile = StudyProfile.objects.filter(user=request.user, is_active=True).first()
    if profile is None:
        return _bad("Finish onboarding first.")
    profile.ask_mood = bool(data.get("ask_mood"))
    profile.save(update_fields=["ask_mood"])
    return JsonResponse({"saved": True, "ask_mood": profile.ask_mood})


SECTION_COLORS = {
    "English": "var(--green)", "Math": "var(--blue)",
    "Reading": "var(--orange)", "Science": "var(--purple)",
}
SHORT_DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _plan_data(study_plan):
    """Everything the Study plan page shows, built from the student's saved plan:
    `header` for the template, `data` for the page script (via json_script)."""
    from datetime import timedelta
    profile = study_plan.study_profile
    today = timezone.localdate()
    start = study_plan.start_date
    last = max(study_plan.end_date, profile.exam_date)
    n_weeks = (last - start).days // 7 + 1
    tasks = list(study_plan.tasks.select_related("exam_section", "topic"))

    def week_of(day):
        return min(max((day - start).days // 7, 0), n_weeks - 1)

    def status_of(task):
        if task.status == "completed":
            return "Done"
        if task.status == "skipped":
            return "Skipped"
        if task.scheduled_date == today:
            return "Today"
        return "Missed" if task.scheduled_date < today else "Upcoming"

    weeks = []
    for i in range(n_weeks):
        ws = start + timedelta(days=7 * i)
        weeks.append({"start": ws.isoformat(), "end": (ws + timedelta(days=6)).isoformat(), "rows": [], "note": ""})

    minutes = {}
    study_weekdays = set()
    task_days = set()
    for t in tasks:
        name = t.exam_section.name
        minutes[name] = minutes.get(name, 0) + t.planned_duration_minutes
        study_weekdays.add(t.scheduled_date.weekday())
        task_days.add(t.scheduled_date)
        weeks[week_of(t.scheduled_date)]["rows"].append({
            "date": t.scheduled_date.isoformat(), "dow": t.scheduled_date.weekday(),
            "label": name + (f": {t.topic.name}" if t.topic else ""),
            "color": SECTION_COLORS.get(name, "var(--blue)"),
            "len": weekly_plan.length(t.planned_duration_minutes),
            "status": status_of(t), "test": False,
        })

    # The weekly timed test has no task row, so add its days (and exam day) here.
    day = start
    while day <= last:
        is_test = (profile.practice_test_weekday is not None and day.weekday() == profile.practice_test_weekday
                   and day not in task_days and day < profile.exam_date)
        if is_test or day == profile.exam_date:
            weeks[week_of(day)]["rows"].append({
                "date": day.isoformat(), "dow": day.weekday(),
                "label": "Timed practice test" if day != profile.exam_date else f"{profile.exam.code} exam day",
                "color": "", "len": "timed" if day != profile.exam_date else "",
                "status": "Done" if day < today else ("Today" if day == today else "Upcoming"), "test": True,
            })
        day += timedelta(days=1)
    for w in weeks:
        w["rows"].sort(key=lambda r: (r["date"], r["test"]))
        if w["start"] <= profile.exam_date.isoformat() <= w["end"]:
            w["note"] = f"Exam week. The {profile.exam.code} is on {profile.exam_date:%A, %B} {profile.exam_date.day}."

    study_weeks = max(sum(1 for w in weeks if any(not r["test"] for r in w["rows"])), 1)
    ordered = sorted(minutes, key=lambda n: (list(SECTION_COLORS).index(n) if n in SECTION_COLORS else 99, n))
    sections = [{"name": n, "color": SECTION_COLORS.get(n, "var(--blue)"),
                 "minutes": round(minutes[n] / study_weeks),
                 "label": weekly_plan.length(round(minutes[n] / study_weeks))} for n in ordered]
    top = max(minutes.values(), default=0)
    leaders = [n for n, m in minutes.items() if m == top]
    focus = leaders[0] if top and len(leaders) == 1 else None

    header = {
        "exam_code": profile.exam.code,
        "exam_date": profile.exam_date,
        "days_left": max(profile.days_until_exam, 0),
        "weeks": n_weeks,
        "weekly": weekly_plan.length(int(profile.weekly_study_hours * 60)),
        "study_days": ", ".join(SHORT_DAYS[d] for d in sorted(study_weekdays)),
        "target": int(profile.target_score),
        "test_day": DAY_NAMES[profile.practice_test_weekday] if profile.practice_test_weekday is not None else "Not set",
        "bubble": (f"{focus} is your biggest focus, so it gets the most time, based on your baseline."
                   if focus else "Each section gets time based on your baseline results and your free times."),
        "science_needs_data": profile.include_science and not weekly_plan.has_science_data(profile.user, profile.exam),
    }
    current = min(max((today - start).days // 7, 0), n_weeks - 1)
    return header, {"weeks": weeks, "sections": sections, "current": current}


@pro_required
def plan(request):
    study_plan = weekly_plan.current_plan(request.user)
    if study_plan is None:
        return redirect("studypath:onboarding")
    header, data = _plan_data(study_plan)
    return render(request, "studypath/plan.html", {"header": header, "plan_json": data})


@pro_required
@ensure_csrf_cookie
def practice(request):
    menu = drills.drill_menu(request.user, baseline_exam.baseline_exam())
    study_plan = weekly_plan.active_plan(request.user)
    week = (_real_week(request.user, study_plan, study_plan.study_profile) if study_plan
            else {"goal_minutes": 360, "minutes_planned": 0})
    return render(request, "studypath/practice.html", {
        "menu": menu,
        "recommended": drills.recommended(menu),
        "week_goal": week["goal_minutes"],
        "week_planned": week["minutes_planned"],
        "week_goal_label": weekly_plan.length(week["goal_minutes"]),
        "week_planned_label": weekly_plan.length(week["minutes_planned"]),
        "config": {"size": drills.DRILL_SIZE, "urls": {
            # URLs contain a 0 where the id goes; the page swaps it for the real drill id.
            "start": reverse("studypath:drill_start"),
            "answer": reverse("studypath:drill_answer", args=[0]),
            "finish": reverse("studypath:drill_finish", args=[0]),
        }},
    })


SECTION_CODES = {"English": "EN", "Math": "MA", "Reading": "RE", "Science": "SC"}
# StudyLog stores mood as 1 (rough) to 5 (great), so the History face is the closest of the eight.
MOOD_NAMES = {1: "discouraged", 2: "stressed", 3: "okay", 4: "calm", 5: "confident"}


@pro_required
def history(request):
    """The History calendar, built from the student's saved study logs."""
    from datetime import date
    today = timezone.localdate()
    logs = (StudyLog.objects.filter(user=request.user)
            .select_related("exam_section", "study_task__topic").order_by("completed_at"))
    days = {}
    for log in logs:
        key = timezone.localtime(log.completed_at).date().isoformat()
        entry = days.setdefault(key, {"mood": None, "sessions": [], "practice": None, "note": "", "mins": 0})
        task = log.study_task
        if task is None:
            title = "Extra study"
        else:
            title = task.topic.name if task.topic else log.exam_section.name
        entry["sessions"].append({
            "id": log.id, "sec": SECTION_CODES.get(log.exam_section.name, "AL"), "title": title,
            "mins": log.actual_duration_minutes,
            "status": "part" if task is not None and task.status == "incomplete" else "done",
        })
        entry["mins"] += log.actual_duration_minutes
        if log.mood_rating and not entry["mood"]:
            entry["mood"] = MOOD_NAMES.get(log.mood_rating)
        if log.notes_text:
            entry["note"] = (entry["note"] + " " + log.notes_text).strip()

    study_plan = weekly_plan.active_plan(request.user)
    start = study_plan.start_date if study_plan else today
    today_open = (sum(1 for s in real_sessions.session_items(study_plan, today) if s["status"] != "done")
                  if study_plan else 0)
    if days and date.fromisoformat(min(days)) < start:
        start = date.fromisoformat(min(days))
    return render(request, "studypath/history.html", {"today": today, "start": start, "history_days": days,
                                                    "today_open": today_open})


@pro_required
@ensure_csrf_cookie
def chat(request):
    """Chat with Dewey (support/dewey.py): the ongoing conversation plus suggested questions."""
    return render(request, "studypath/chat.html", {
        "messages_so_far": dewey.messages(request.user),
        "suggestions": dewey.SUGGESTIONS,
        "max_length": dewey.MAX_MESSAGE_LENGTH,
        "config": {"urls": {"send": reverse("studypath:chat_send"), "new": reverse("studypath:chat_new")}},
    })


@pro_required
def history_scores(request):
    return render(request, "studypath/history_scores.html", {"h": score_history.history(request.user)})


@pro_required
def history_study_time(request):
    """The Study time tab: minutes by subject and over time, for a student-chosen date range
    (default 30 days). Both read from the same range so the bars and the chart always agree."""
    try:
        days = int(request.GET.get("range", score_history.DEFAULT_STUDY_TIME_RANGE))
    except ValueError:
        days = score_history.DEFAULT_STUDY_TIME_RANGE
    if days not in score_history.STUDY_TIME_RANGES:
        days = score_history.DEFAULT_STUDY_TIME_RANGE
    today = timezone.localdate()
    since = today - timedelta(days=days - 1)
    return render(request, "studypath/history_study_time.html", {
        "range_days": days,
        "ranges": score_history.STUDY_TIME_RANGES,
        "study_time": score_history.study_time_by_section(request.user, since=since),
        "timeline": score_history.study_time_timeline(request.user, since, today),
    })


@login_required
def test_results(request, attempt_id):
    """The detailed results for one finished test (diagnostic or weekly practice test)."""
    attempt = get_object_or_404(
        TestAttempt.objects.select_related("exam"), id=attempt_id, user=request.user, completed_at__isnull=False
    )
    if attempt.attempt_type == TestAttempt.AttemptType.SAMPLE_SET:
        raise Http404
    if not has_active_pro(request.user):
        return redirect("studypath:payment")
    return render(request, "studypath/test_results.html", {"r": test_review.review(request.user, attempt)})


# The page has eight named moods; StudyLog.mood_rating is 1 (rough) to 5 (great).
MOOD_RATING = {
    "discouraged": 1, "frustrated": 2, "stressed": 2, "tired": 2,
    "okay": 3, "calm": 4, "focused": 4, "confident": 5,
}
SECTION_DOTS = {"English": "en", "Math": "ma", "Reading": "re", "Science": "sc"}
OFF_PLAN_WEIGHT = 30  # minutes used to size an off-plan session's share of the total


def _split_minutes(weights, minutes):
    """Split `minutes` across sessions in proportion to `weights`, at least 1 each, summing exactly."""
    total, left, out = sum(weights), minutes, []
    for i, w in enumerate(weights):
        rows_after = len(weights) - i - 1
        m = left if rows_after == 0 else min(max(1, round(minutes * w / total)), left - rows_after)
        out.append(m)
        left -= m
    return out


@pro_required
@ensure_csrf_cookie
def log(request):
    study_plan = weekly_plan.active_plan(request.user)
    today = timezone.localdate()
    tasks, sections, today_total = [], [], 0
    profile = StudyProfile.objects.filter(user=request.user, is_active=True).first()
    ask_mood = profile.ask_mood if profile else True
    if study_plan:
        every = list(study_plan.tasks.select_related("exam_section", "topic"))
        sessions = real_sessions.session_items(study_plan, today)
        today_total = len(sessions)
        for i, s in enumerate(sessions):
            if s["status"] == "done":
                continue
            tasks.append({
                "id": s["id"], "title": s["title"], "section": s["section_label"],
                "dot": SECTION_DOTS.get(s["section_label"], "en"), "minutes": s["minutes"],
                "locked": s["status"] == "locked",
                "after": sessions[i - 1]["title"] if i else "",
            })
        seen = {}
        for t in every:
            seen.setdefault(t.exam_section_id, t.exam_section.name)
        sections = [{"id": i, "name": n} for i, n in seen.items()]
    return render(request, "studypath/log.html", {
        "tasks": tasks, "off_sections": sections, "today": today, "today_total": today_total, "ask_mood": ask_mood,
    })


@pro_required
@require_POST
def log_save(request):
    def bad(message):
        return JsonResponse({"error": message}, status=400)

    try:
        data = json.loads(request.body)
    except ValueError:
        return bad("Something went wrong. Please try again.")
    study_plan = weekly_plan.active_plan(request.user)
    if study_plan is None:
        return bad("You don't have a plan yet.")

    status = data.get("status")
    if status not in ("done", "part", "skip"):
        return bad("Pick how it went.")
    try:
        task_ids = [int(i) for i in (data.get("tasks") or [])]
    except (TypeError, ValueError):
        return bad("Something went wrong. Please try again.")
    tasks = list(study_plan.tasks.select_related("exam_section").filter(id__in=task_ids))
    if len(tasks) != len(set(task_ids)):
        return bad("One of those sessions isn't in your plan.")
    open_now = {s["id"] for s in real_sessions.session_items(study_plan, timezone.localdate()) if s["status"] == "current"}
    if any(t.id not in open_now for t in tasks):
        return bad("You can only log the session that is open on your dashboard. Finish the one before it first.")

    if status == "skip":
        if not tasks:
            return bad("Pick a session to skip.")
        for t in tasks:
            t.status = "skipped"
            t.save(update_fields=["status"])
        return JsonResponse({"ok": True})

    section = None
    if data.get("off_plan"):
        wanted = {t.exam_section_id: t.exam_section for t in study_plan.tasks.select_related("exam_section")}
        try:
            section = wanted[int(data.get("section"))]
        except (KeyError, TypeError, ValueError):
            return bad("Pick which section you studied.")
    rows = len(tasks) + (1 if section else 0)
    if not rows:
        return bad("Pick at least one session.")
    try:
        minutes = int(data.get("minutes") or 0)
    except (TypeError, ValueError):
        minutes = 0
    if minutes < rows or minutes > 600:
        return bad("Enter how long you studied.")

    mood = MOOD_RATING.get(data.get("mood"))
    notes = str(data.get("notes") or "")[:2000]
    weights = [t.planned_duration_minutes for t in tasks] + ([OFF_PLAN_WEIGHT] if section else [])
    shares = _split_minutes(weights, minutes)
    now = timezone.now()
    with transaction.atomic():
        for i, t in enumerate(tasks):
            StudyLog.objects.create(
                user=request.user, study_task=t, exam_section=t.exam_section, completed_at=now,
                actual_duration_minutes=shares[i],
                mood_rating=mood if i == 0 else None, notes_text=notes if i == 0 else "",
            )
            t.status = "completed" if status == "done" else "incomplete"
            t.save(update_fields=["status"])
        if section:
            first = not tasks
            StudyLog.objects.create(
                user=request.user, study_task=None, exam_section=section, completed_at=now,
                actual_duration_minutes=shares[-1],
                mood_rating=mood if first else None, notes_text=notes if first else "",
            )
    return JsonResponse({"ok": True})


@pro_required
@require_POST
def log_edit(request):
    """Change what the student logged TODAY: minutes per session, mood and note. Past days are read-only."""
    def bad(message):
        return JsonResponse({"error": message}, status=400)

    try:
        data = json.loads(request.body)
    except ValueError:
        return bad("Something went wrong. Please try again.")
    today = timezone.localdate()
    logs = list(StudyLog.objects.filter(user=request.user, completed_at__date=today).order_by("completed_at", "id"))
    try:
        minutes = {int(row["id"]): int(row["minutes"]) for row in (data.get("logs") or [])}
    except (KeyError, TypeError, ValueError):
        return bad("Something went wrong. Please try again.")
    if not minutes or any(i not in {l.id for l in logs} for i in minutes):
        return bad("You can only edit what you logged today.")
    if any(not 1 <= m <= 600 for m in minutes.values()):
        return bad("Enter how long you studied.")
    if sum(minutes.get(l.id, l.actual_duration_minutes) for l in logs) > 600:
        return bad("That is more than 10 hours for one day. Check the minutes.")

    mood = MOOD_RATING.get(data.get("mood"))  # None = leave the mood as it is
    notes = data.get("notes")
    with transaction.atomic():
        for i, l in enumerate(logs):
            if l.id in minutes:
                l.actual_duration_minutes = minutes[l.id]
            if mood:  # the day's mood and note live on its first log, like when it was first saved
                l.mood_rating = mood if i == 0 else None
            if notes is not None:
                l.notes_text = str(notes)[:2000] if i == 0 else ""
            l.save(update_fields=["actual_duration_minutes", "mood_rating", "notes_text"])
    return JsonResponse({"ok": True})


@login_required  # not paywalled: unpaid or lapsed students manage billing here
def profile(request):
    guard = _onboarding_redirect(request)
    if guard:
        return guard
    sp = StudyProfile.objects.filter(user=request.user, is_active=True).order_by("-id").first()
    ctx = {"plan_exam_date": "", "plan_lo": 20, "plan_hi": 24, "plan_hours": "6", "plan_test_day": None,
           "plan_init": {"exam": "ACT", "hours": 6, "availability": {}, "science": True},
           "ask_mood": True, "science_needs_data": False,
           # Newest first (SupportMessage's own default ordering); strictly this user's own, never anyone else's.
           "past_messages": SupportMessage.objects.filter(user=request.user)}
    if sp:
        target = int(sp.target_score)
        hours = f"{sp.weekly_study_hours.normalize():f}"
        ctx.update({
            "plan_exam_date": sp.exam_date.isoformat(),
            "plan_lo": max(1, target - TARGET_BAND), "plan_hi": min(36, target + TARGET_BAND),
            "plan_hours": hours, "plan_test_day": sp.practice_test_weekday,
            "plan_init": {"exam": sp.exam.code, "hours": float(hours), "availability": sp.weekly_availability or {},
                          "science": sp.include_science},
            "ask_mood": sp.ask_mood,
            "science_needs_data": sp.include_science and not weekly_plan.has_science_data(request.user, sp.exam),
        })
    return render(request, "studypath/profile.html", ctx)


class ProfilePasswordChangeView(PasswordChangeView):
    """Backs the Profile page's "Change password" dialog. Only ever POSTed to (via fetch from
    that dialog, already rendered server-side in profile.html), so there's no template to GET
    and no separate page: success and errors both come back as JSON for the dialog to show."""
    http_method_names = ["post"]
    success_url = reverse_lazy("studypath:profile")  # never actually redirected to; just needs to resolve

    def form_valid(self, form):
        super().form_valid(form)  # saves the new password and keeps the current session logged in
        return JsonResponse({"saved": True})

    def form_invalid(self, form):
        return JsonResponse({"errors": form.errors}, status=400)


FEEDBACK_TOPICS = (
    "Something is not working",
    "A question in the practice bank",
    "Billing or my account",
    "An idea or feedback",
)


@login_required
@require_POST
def feedback_send(request):
    """Body: {"topic": "...", "message": "..."}. Saves a SupportMessage for the Profile page's
    Help and feedback form."""
    try:
        data = _body(request)
    except _BadRequest as e:
        return _bad(str(e))
    topic = data.get("topic")
    message = str(data.get("message") or "").strip()
    if topic not in FEEDBACK_TOPICS:
        return _bad("Pick a topic.")
    if not message:
        return _bad("Write a message first.")
    SupportMessage.objects.create(user=request.user, subject=topic, message=message[:2000])
    return JsonResponse({"saved": True})


# --------------------------------------------------------------------------- baseline exam
# The rules (lengths, timing, scoring) live in assessments/baseline.py.

def _own_attempt(request, attempt_id, attempt_type):
    return get_object_or_404(TestAttempt, id=attempt_id, user=request.user, attempt_type=attempt_type)


def _own_baseline(request, attempt_id):
    return _own_attempt(request, attempt_id, TestAttempt.AttemptType.DIAGNOSTIC)


def _own_practice_test(request, attempt_id):
    return _own_attempt(request, attempt_id, baseline_exam.PRACTICE_TEST)


# What differs between the baseline and a practice test on the shared start and exam pages.
EXAM_PAGES = {
    TestAttempt.AttemptType.DIAGNOSTIC: {
        "name": "baseline exam", "title": "Baseline exam",
        "heading": "Let's find your starting point",
        "intro": "Before we build your plan, take a baseline {exam} exam. Your results show which sections need the most time.",
        "start": "studypath:baseline", "take": "studypath:baseline_exam",
        "answer": "studypath:baseline_answer", "finish": "studypath:baseline_finish",
    },
    baseline_exam.PRACTICE_TEST: {
        "name": "practice test", "title": "Practice test",
        "heading": "Take a practice test",
        "intro": "A full {exam} test like your baseline, with new questions picked at random. Your scores show up in History. Finishing one also updates your study plan.",
        "start": "studypath:practice_test", "take": "studypath:practice_test_exam",
        "answer": "studypath:practice_test_answer", "finish": "studypath:practice_test_finish",
    },
}


def _exam_page(attempt_type, exam):
    page = dict(EXAM_PAGES[attempt_type])
    page["intro"] = page["intro"].format(exam=exam.code if exam else "practice")
    page["is_practice"] = attempt_type == baseline_exam.PRACTICE_TEST
    return page


def _start_page(request, attempt_type, attempt, exam):
    """The shared start page: resume the unfinished test, or pick a length (POST starts it)."""
    page = _exam_page(attempt_type, exam)
    if request.method == "POST":
        length = request.POST.get("length")
        if attempt is None and exam and length in TestAttempt.Length.values:
            attempt = baseline_exam.start(request.user, exam, length, attempt_type)
        if attempt:
            return redirect(page["take"], attempt.id)

    context = {"exam": exam, "attempt": attempt, "page": page}
    if attempt:
        context["answered"] = attempt.responses.filter(selected_answer_choice__isnull=False).count()
        context["minutes_left"] = baseline_exam.seconds_left(attempt) // 60
    elif exam:
        context["options"] = [baseline_exam.plan(exam, length, request.user) for length in TestAttempt.Length.values]
    return render(request, "studypath/baseline_start.html", context)


def _take_page(request, attempt, done_url):
    """The shared exam page, or `done_url` once the attempt is finished (or its time ran out)."""
    if not attempt.is_complete and baseline_exam.is_expired(attempt):
        baseline_exam.finish(attempt)
    if attempt.is_complete:
        return redirect(done_url)
    page = _exam_page(attempt.attempt_type, attempt.exam)
    data = {
        "exam": attempt.exam.code,
        "length": attempt.get_length_display(),
        "questions": baseline_exam.questions_for(attempt),
        "passages": baseline_exam.passages_for(attempt),
        "seconds_left": baseline_exam.seconds_left(attempt),
        "urls": {"answer": reverse(page["answer"], args=[attempt.id])},
    }
    return render(request, "studypath/baseline_exam.html", {"attempt": attempt, "data": data, "page": page})


def _save_one_answer(request, attempt):
    """Save one answer as the student picks it. Body: {"question_id": 3, "choice_id": 12 or null}.
    Never says whether it was right."""
    if attempt.is_complete or baseline_exam.is_expired(attempt):
        return _bad("time_up", 409)
    try:
        data = _body(request)
    except _BadRequest as e:
        return _bad(str(e))
    question_id, choice_id = data.get("question_id"), data.get("choice_id")
    if not isinstance(question_id, int) or not (choice_id is None or isinstance(choice_id, int)):
        return _bad("question_id (int) and choice_id (int or null) are required.")
    if not baseline_exam.save_answer(attempt, question_id, choice_id):
        raise Http404("No such question or choice in this exam.")
    return JsonResponse({"saved": True})


def _finish_from_form(request, attempt):
    """The finish form also carries every answer, in case a save along the way didn't get through."""
    if not attempt.is_complete and not baseline_exam.is_expired(attempt):
        try:
            answers = json.loads(request.POST.get("answers") or "{}")
        except ValueError:
            answers = {}
        if isinstance(answers, dict):
            for question_id, choice_id in answers.items():
                if question_id.isdigit() and (choice_id is None or isinstance(choice_id, int)):
                    baseline_exam.save_answer(attempt, int(question_id), choice_id)
    baseline_exam.finish(attempt)


@login_required
def baseline(request):
    """Pick standard or shortened (POST starts it), or resume one already started."""
    attempt = baseline_exam.in_progress(request.user)  # grades one whose time ran out
    if attempt is None:
        done = baseline_exam.latest_completed(request.user)
        if done:
            return redirect("studypath:baseline_results", done.id)
    return _start_page(request, TestAttempt.AttemptType.DIAGNOSTIC, attempt, baseline_exam.baseline_exam())


@login_required
@ensure_csrf_cookie
def baseline_take(request, attempt_id):
    attempt = _own_baseline(request, attempt_id)
    return _take_page(request, attempt, reverse("studypath:baseline_results", args=[attempt.id]))


@login_required
@require_POST
def baseline_answer(request, attempt_id):
    return _save_one_answer(request, _own_baseline(request, attempt_id))


@login_required
@require_POST
def baseline_finish(request, attempt_id):
    attempt = _own_baseline(request, attempt_id)
    _finish_from_form(request, attempt)
    return redirect("studypath:baseline_results", attempt.id)


@login_required
def baseline_results(request, attempt_id):
    attempt = _own_baseline(request, attempt_id)
    if not attempt.is_complete:
        return redirect("studypath:baseline_exam", attempt.id)
    if not has_active_pro(request.user):
        return redirect("studypath:payment")  # the full results are what Pro unlocks
    results = baseline_exam.results(attempt)
    plan = weekly_plan.active_plan(request.user)
    return render(request, "studypath/baseline_results.html", {
        "attempt": attempt, "results": results, "plan": plan,
        "overview": weekly_plan.plan_overview(plan, results) if plan else None,
        "is_pro": has_active_pro(request.user),
    })


# --------------------------------------------------------------------------- practice test
# The baseline exam again, taken from the Practice page whenever the student wants. Same pages and
# rules (assessments/baseline.py); the results open on the History test results page.

@pro_required
def practice_test(request):
    """Pick standard or shortened (POST starts it), or resume the one already started."""
    attempt = baseline_exam.in_progress(request.user, baseline_exam.PRACTICE_TEST)
    return _start_page(request, baseline_exam.PRACTICE_TEST, attempt, baseline_exam.baseline_exam())


@pro_required
@ensure_csrf_cookie
def practice_test_take(request, attempt_id):
    attempt = _own_practice_test(request, attempt_id)
    return _take_page(request, attempt, reverse("studypath:test_results", args=[attempt.id]))


@pro_required
@require_POST
def practice_test_answer(request, attempt_id):
    return _save_one_answer(request, _own_practice_test(request, attempt_id))


@pro_required
@require_POST
def practice_test_finish(request, attempt_id):
    attempt = _own_practice_test(request, attempt_id)
    _finish_from_form(request, attempt)
    return redirect("studypath:test_results", attempt.id)


# --------------------------------------------------------------------------- API

def _body(request):
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise _BadRequest("Body must be a JSON object.")
    return data


class _BadRequest(Exception):
    pass


def _bad(message, status=400):
    return JsonResponse({"error": message}, status=status)


# ---- Dewey chat (see support/dewey.py) ----

@pro_required
@require_POST
def api_chat_send(request):
    """Body: {"message": "..."}. Returns {"reply": "..."}; errors carry a message to show."""
    try:
        data = _body(request)
    except _BadRequest as e:
        return _bad(str(e))
    message = data.get("message")
    if not isinstance(message, str):
        return _bad("message (string) is required.")
    try:
        return JsonResponse({"reply": dewey.ask(request.user, message)})
    except dewey.DeweyError as e:
        return _bad(str(e), e.status)


@pro_required
@require_POST
def api_chat_new(request):
    """Start a fresh conversation. Earlier chats are kept, just no longer shown."""
    dewey.new_chat(request.user)
    return JsonResponse({"ok": True})


@pro_required
def api_chat_messages(request):
    """What the Dewey pop-up needs when it opens: the ongoing chat, the suggested questions,
    and the longest message allowed."""
    return JsonResponse({
        "messages": dewey.messages(request.user),
        "suggestions": list(dewey.SUGGESTIONS),
        "max_length": dewey.MAX_MESSAGE_LENGTH,
    })


# ---- practice drills (see assessments/practice.py) ----

def _own_drill(request, drill_id):
    return get_object_or_404(
        TestAttempt, id=drill_id, user=request.user, attempt_type=TestAttempt.AttemptType.SAMPLE_SET
    )


@pro_required
@require_POST
def api_drill_start(request):
    """Body: {"topic_id": 7}. Returns the drill's questions WITHOUT the answers."""
    try:
        data = _body(request)
    except _BadRequest as e:
        return _bad(str(e))
    topic_id = data.get("topic_id")
    if not isinstance(topic_id, int) or isinstance(topic_id, bool):
        return _bad("topic_id (int) is required.")
    topic = get_object_or_404(Topic.objects.select_related("exam_section__exam"), id=topic_id)
    attempt = drills.start_drill(request.user, topic)
    if attempt is None:
        raise Http404("That topic has no questions yet.")
    return JsonResponse({
        "drill": attempt.id,
        "topic": topic.name,
        "section": topic.exam_section.name,
        "questions": baseline_exam.questions_for(attempt),
        "passages": baseline_exam.passages_for(attempt),
    })


@pro_required
@require_POST
def api_drill_answer(request, drill_id):
    """Body: {"question_id": 3, "choice_id": 12}. Says whether it was right, with the
    explanation; the first answer to a question is the one that counts."""
    attempt = _own_drill(request, drill_id)
    try:
        data = _body(request)
    except _BadRequest as e:
        return _bad(str(e))
    question_id, choice_id = data.get("question_id"), data.get("choice_id")
    if not all(isinstance(x, int) and not isinstance(x, bool) for x in (question_id, choice_id)):
        return _bad("question_id (int) and choice_id (int) are required.")
    result = drills.answer(attempt, question_id, choice_id)
    if result is None:
        raise Http404("No such question or choice in this drill.")
    return JsonResponse(result)


@pro_required
@require_POST
def api_drill_finish(request, drill_id):
    """Grade the drill and save its scores. Returns {"correct", "total", "percent"}."""
    return JsonResponse(drills.finish(_own_drill(request, drill_id)))


@pro_required
@require_GET
@profile_required
def api_dashboard(request):
    return JsonResponse(_real_dashboard(request))


@pro_required
@require_POST
@profile_required
def api_session_start(request, session_id):
    """Begin (or restart) a session. Returns its questions WITHOUT the answers."""
    plan = weekly_plan.active_plan(request.user)
    session = real_sessions.start(request, plan, session_id) if plan else backend.start_session(request, session_id)
    if session is None:
        raise Http404("No such session.")
    if session == "locked":
        return _bad("That session is not unlocked yet.", 403)
    return JsonResponse({"session": session})


@pro_required
@require_POST
@profile_required
def api_session_answer(request, session_id):
    """Grade one answer. Body: {"question_id": 3, "choice": "A"}."""
    try:
        data = _body(request)
    except _BadRequest as e:
        return _bad(str(e))
    question_id, choice = data.get("question_id"), data.get("choice")
    if not isinstance(question_id, int) or not isinstance(choice, str):
        return _bad("question_id (int) and choice (string) are required.")
    if weekly_plan.active_plan(request.user):
        result = real_sessions.grade_answer(request, session_id, question_id, choice)
    else:
        result = backend.grade_answer(request, session_id, question_id, choice)
    if result is None:
        raise Http404("No such session or question.")
    return JsonResponse(result)


@pro_required
@require_POST
@profile_required
def api_session_complete(request, session_id):
    """Save study time. Body: {"seconds": 1260, "finished": true}.

    finished=false means the student quit early: bank the time, leave the session open.
    Always returns the fresh dashboard state so the page can redraw.
    """
    try:
        data = _body(request)
    except _BadRequest as e:
        return _bad(str(e))
    seconds, finished = data.get("seconds"), data.get("finished")
    if not isinstance(seconds, int) or isinstance(seconds, bool) or not isinstance(finished, bool):
        return _bad("seconds (int) and finished (bool) are required.")
    seconds = max(0, min(seconds, 4 * 60 * 60))  # never trust the client clock fully
    plan = weekly_plan.active_plan(request.user)
    if plan:
        summary = real_sessions.complete(request, plan, session_id, seconds, finished)
        if summary is None:
            raise Http404("No such session.")
        return JsonResponse({"summary": summary, "dashboard": _real_dashboard(request)})
    result = backend.complete_session(request, session_id, seconds, finished)
    if result is None:
        raise Http404("No such session.")
    return JsonResponse(result)


def dev_reset(request):
    if not settings.DEBUG:
        raise Http404()
    backend.reset(request)
    return redirect("studypath:dashboard")
