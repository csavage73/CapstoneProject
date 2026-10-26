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

from django.conf import settings
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from . import mock_backend as backend  # TODO(backend): swap for real queries


# TODO(backend): add @login_required to every view in this file, plus a check for an ACTIVE Pro
# subscription (see "Access gate" in DATA_CONTRACT.md). Unpaid students go to the payment screen.

@ensure_csrf_cookie
def dashboard(request):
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
