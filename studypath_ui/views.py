"""Views for the StudyPath dashboard.

HOW THIS FILE IS MEANT TO BE USED
---------------------------------
The front end is finished and only talks to the four JSON endpoints below. Right now they
are answered by `mock_backend.py`, which keeps a pretend student in the Django session so the
page works with no database.

Backend team: replace each `mock_backend.*` call with real ORM queries that return the SAME
JSON shapes (documented in DATA_CONTRACT.md). You should not need to touch the templates,
CSS or JS. Look for the TODO(backend) markers.
"""
import json
from itertools import groupby

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from accounts.models import AVATAR_CHOICES
from assessments import baseline as baseline_exam
from assessments.models import TestAttempt
from planning import weekly_plan
from planning.models import StudyProfile

from . import mock_backend as backend  # TODO(backend): swap for real queries


# TODO(backend): add @login_required to every view in this file, plus a check for an ACTIVE Pro
# subscription (see "Access gate" in DATA_CONTRACT.md). Unpaid students go to the payment screen.

def _onboarding_redirect(request):
    """New students do onboarding, then the baseline exam, before they see anything else.
    Returns a redirect if the student isn't ready for the main app yet, else None."""
    if not StudyProfile.objects.filter(user=request.user, is_active=True).exists():
        return redirect("studypath:onboarding")
    if not baseline_exam.has_baseline(request.user):
        return redirect("studypath:baseline")
    return None


@ensure_csrf_cookie
def dashboard(request):
    if request.user.is_authenticated:
        guard = _onboarding_redirect(request)
        if guard:
            return guard
    context = {
        "dashboard": backend.get_dashboard(request),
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


def coming_soon(request, page_title):
    return render(request, "studypath/coming_soon.html", {"page_title": page_title})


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
    # GET shows Tell us about you. POST (JSON) saves the Dewey picture the student picked.
    if request.method != "POST":
        return render(request, "studypath/about.html")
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
def plan(request):
    guard = _onboarding_redirect(request)
    if guard:
        return guard
    return render(request, "studypath/plan.html")


@login_required
def practice(request):
    guard = _onboarding_redirect(request)
    if guard:
        return guard
    return render(request, "studypath/practice.html")


@login_required
def history(request):
    guard = _onboarding_redirect(request)
    if guard:
        return guard
    return render(request, "studypath/history.html")


@login_required
def log(request):
    guard = _onboarding_redirect(request)
    if guard:
        return guard
    return render(request, "studypath/log.html")


@login_required
def profile(request):
    guard = _onboarding_redirect(request)
    if guard:
        return guard
    return render(request, "studypath/profile.html")


# --------------------------------------------------------------------------- baseline exam
# The rules (lengths, timing, scoring) live in assessments/baseline.py.

def _own_baseline(request, attempt_id):
    return get_object_or_404(
        TestAttempt, id=attempt_id, user=request.user, attempt_type=TestAttempt.AttemptType.DIAGNOSTIC
    )


@login_required
def baseline(request):
    """Pick standard or shortened (POST starts it), or resume one already started."""
    attempt = baseline_exam.in_progress(request.user)  # grades one whose time ran out
    if attempt is None:
        done = baseline_exam.latest_completed(request.user)
        if done:
            return redirect("studypath:baseline_results", done.id)
    exam = baseline_exam.baseline_exam()

    if request.method == "POST":
        length = request.POST.get("length")
        if attempt is None and exam and length in TestAttempt.Length.values:
            attempt = baseline_exam.start(request.user, exam, length)
        if attempt:
            return redirect("studypath:baseline_exam", attempt.id)

    context = {"exam": exam, "attempt": attempt}
    if attempt:
        context["answered"] = attempt.responses.filter(selected_answer_choice__isnull=False).count()
        context["minutes_left"] = baseline_exam.seconds_left(attempt) // 60
    elif exam:
        context["options"] = [baseline_exam.plan(exam, length) for length in TestAttempt.Length.values]
    return render(request, "studypath/baseline_start.html", context)


@login_required
@ensure_csrf_cookie
def baseline_take(request, attempt_id):
    attempt = _own_baseline(request, attempt_id)
    if not attempt.is_complete and baseline_exam.is_expired(attempt):
        baseline_exam.finish(attempt)
    if attempt.is_complete:
        return redirect("studypath:baseline_results", attempt.id)
    data = {
        "exam": attempt.exam.code,
        "length": attempt.get_length_display(),
        "questions": baseline_exam.questions_for(attempt),
        "seconds_left": baseline_exam.seconds_left(attempt),
        "urls": {"answer": reverse("studypath:baseline_answer", args=[attempt.id])},
    }
    return render(request, "studypath/baseline_exam.html", {"attempt": attempt, "data": data})


@login_required
@require_POST
def baseline_answer(request, attempt_id):
    """Save one answer as the student picks it. Body: {"question_id": 3, "choice_id": 12 or null}.
    Never says whether it was right."""
    attempt = _own_baseline(request, attempt_id)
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


@login_required
@require_POST
def baseline_finish(request, attempt_id):
    """The finish form also carries every answer, in case a save above didn't get through."""
    attempt = _own_baseline(request, attempt_id)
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
    return redirect("studypath:baseline_results", attempt.id)


@login_required
def baseline_results(request, attempt_id):
    attempt = _own_baseline(request, attempt_id)
    if not attempt.is_complete:
        return redirect("studypath:baseline_exam", attempt.id)
    plan = weekly_plan.active_plan(request.user)
    week = []
    if plan:
        tasks = plan.tasks.select_related("exam_section", "topic").order_by("scheduled_date", "sequence_order")
        week = [{"date": day, "tasks": list(items)} for day, items in groupby(tasks, key=lambda t: t.scheduled_date)]
    return render(request, "studypath/baseline_results.html", {
        "attempt": attempt, "results": baseline_exam.results(attempt), "plan": plan, "week": week,
    })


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


@require_GET
def api_dashboard(request):
    return JsonResponse(backend.get_dashboard(request))


@require_POST
def api_session_start(request, session_id):
    """Begin (or restart) a session. Returns its questions WITHOUT the answers."""
    session = backend.start_session(request, session_id)
    if session is None:
        raise Http404("No such session.")
    if session == "locked":
        return _bad("That session is not unlocked yet.", 403)
    return JsonResponse({"session": session})


@require_POST
def api_session_answer(request, session_id):
    """Grade one answer. Body: {"question_id": 3, "choice": "A"}."""
    try:
        data = _body(request)
    except _BadRequest as e:
        return _bad(str(e))
    question_id, choice = data.get("question_id"), data.get("choice")
    if not isinstance(question_id, int) or not isinstance(choice, str):
        return _bad("question_id (int) and choice (string) are required.")
    result = backend.grade_answer(request, session_id, question_id, choice)
    if result is None:
        raise Http404("No such session or question.")
    return JsonResponse(result)


@require_POST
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
    result = backend.complete_session(request, session_id, seconds, finished)
    if result is None:
        raise Http404("No such session.")
    return JsonResponse(result)


def dev_reset(request):
    if not settings.DEBUG:
        raise Http404()
    backend.reset(request)
    return redirect("studypath:dashboard")
