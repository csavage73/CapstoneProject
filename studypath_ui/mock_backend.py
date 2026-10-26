"""MOCK backend: a pretend student stored in the Django session. No database needed.

This file exists so the dashboard works end to end today. It is ALSO the specification the
real backend has to match: every function returns exactly the JSON the front end expects.
Delete this file once the real queries are in place.

Pretend student: Wednesday, three sessions planned (105 minutes), Monday already finished.
"""
import json
import os

_HERE = os.path.dirname(__file__)
with open(os.path.join(_HERE, "mock_questions.json"), encoding="utf-8") as _f:
    BANK = json.load(_f)

KEY = "sp_mock"
TODAY_GOAL = 105          # minutes planned for today
WEEK_GOAL = 360           # minutes planned for the week (6 hours)
MONDAY_MINUTES = 105      # already studied earlier this week
WEEK_SESSIONS = 7
EARLIER_SESSIONS = 3
SECTION_LABELS = {"english": "English", "math": "Math", "reading": "Reading", "science": "Science"}


def _fresh():
    def s(id_, title, minutes, kind, pool):
        return {"id": id_, "title": title, "section": "science", "minutes": minutes,
                "kind": kind, "pool": pool, "seconds": 0, "done": False}
    return {
        "sessions": [
            s(101, "Table reading set", 40, "main", "s1"),
            s(102, "Conflicting viewpoints passage", 35, "main", "s2"),
            s(103, "Review missed questions", 30, "review", None),
        ],
        "missed": [],        # question ids missed in main sessions today
        "answers": {},       # str(session id) -> [{"qid", "choice", "correct", "type"}]
        "next_id": 900,
        "bumped": False,     # streak already counted for today
        "mascot": {"mood": "happy", "message": "Math is your biggest focus, so it got the most time this week. "
                                               "Today is Science. You've got this!"},
    }


def _load(request):
    ms = request.session.get(KEY)
    if ms is None:
        ms = _fresh()
        request.session[KEY] = ms
    return ms


def _save(request, ms):
    request.session[KEY] = ms
    request.session.modified = True


def reset(request):
    request.session.pop(KEY, None)


# ------------------------------------------------------------------ dashboard state

def _minutes(seconds):
    return int(seconds / 60 + 0.5)


def _build(ms):
    sessions = ms["sessions"]
    pending = [s for s in sessions if s["kind"] != "extra" and not s["done"]]
    current_id = pending[0]["id"] if pending else None

    items = [
        {"type": "divider", "label": "Monday: all 3 sessions done"},
        {"type": "divider", "label": "Wednesday, today", "today": True},
    ]
    for s in sessions:
        if s["done"]:
            status = "done"
        elif s["kind"] == "extra" or s["id"] == current_id:
            status = "current"
        else:
            status = "locked"
        items.append({"type": "session", "id": s["id"], "title": s["title"], "kind": s["kind"],
                      "section": s["section"], "section_label": SECTION_LABELS[s["section"]],
                      "minutes": s["minutes"], "status": status})
    items.append({"type": "divider", "label": "Saturday, 9:00 AM"})
    items.append({"type": "test", "title": "Weekly timed practice test",
                  "subtitle": "All sections, 2h 30m, timed", "status": "locked"})

    planned_secs = sum(s["seconds"] for s in sessions if s["kind"] != "extra")
    extra_secs = sum(s["seconds"] for s in sessions if s["kind"] == "extra")
    done_main = sum(1 for s in sessions if s["kind"] != "extra" and s["done"])

    return {
        "student": {"first_name": "Tester"},
        "exam": {"name": "ACT", "date": "2026-12-05", "days_left": 52},
        "week": {
            "sessions_done": EARLIER_SESSIONS + done_main,
            "sessions_total": WEEK_SESSIONS,
            "minutes_planned": MONDAY_MINUTES + _minutes(planned_secs),
            "minutes_extra": _minutes(extra_secs),
            "goal_minutes": WEEK_GOAL,
        },
        "today": {
            "goal_minutes": TODAY_GOAL,
            "minutes_done": _minutes(planned_secs + extra_secs),
            "sessions_remaining": len(pending),
        },
        "streak": {
            "days": 2 if ms["bumped"] else 1,
            "week": [
                {"letter": "M", "day": "Monday", "state": "done"},
                {"letter": "T", "day": "Tuesday", "state": "rest"},
                {"letter": "W", "day": "Wednesday", "state": "done" if ms["bumped"] else "today"},
                {"letter": "T", "day": "Thursday", "state": "future"},
                {"letter": "F", "day": "Friday", "state": "future"},
                {"letter": "S", "day": "Saturday", "state": "future"},
                {"letter": "S", "day": "Sunday", "state": "future"},
            ],
        },
        "mascot": ms["mascot"],
        "next_test": {"label": "Saturday, 9:00 AM", "duration_minutes": 150},
        "score": {
            "estimate": 24, "scale_min": 1, "scale_max": 36,
            "target_low": 28, "target_high": 32,
            "diagnostic_correct": 112, "diagnostic_total": 171,
            "weakest_section": "Math",
            "label": "Estimated score",
        },
        "path": items,
    }


def get_dashboard(request):
    return _build(_load(request))


# ------------------------------------------------------------------------ sessions

def _find(ms, session_id):
    return next((s for s in ms["sessions"] if s["id"] == session_id), None)


def _question(qid):
    for pool in ("s1", "s2", "bonus", "extra"):
        for q in BANK[pool]:
            if q["id"] == qid:
                return q
    return None


def _public_question(q):
    """A question as the browser sees it: no answer key, no explanation."""
    return {"id": q["id"], "type": q["type"], "text": q["q"], "passage_id": q["p"],
            "choices": [{"label": c["l"], "text": c["t"]} for c in q["c"]]}


def start_session(request, session_id):
    ms = _load(request)
    s = _find(ms, session_id)
    if s is None:
        return None
    pending = [x for x in ms["sessions"] if x["kind"] != "extra" and not x["done"]]
    if s["kind"] != "extra" and (not pending or pending[0]["id"] != s["id"]):
        return "locked"

    if s["kind"] == "extra":
        qs, kind, heading = BANK["extra"], "extra", s["title"]
    elif s["kind"] == "main":
        qs, kind, heading = BANK[s["pool"]], "main", s["title"]
    elif ms["missed"]:
        qs, kind, heading = [_question(i) for i in ms["missed"]], "review", "Review: the questions you missed"
    else:
        qs, kind, heading = BANK["bonus"], "bonus", "No misses today, so here are two challenge questions"

    ms["answers"][str(session_id)] = []     # starting again wipes the earlier attempt
    _save(request, ms)
    passages = {q["p"]: BANK["passages"][q["p"]] for q in qs}
    return {"id": s["id"], "title": s["title"], "heading": heading, "kind": kind,
            "questions": [_public_question(q) for q in qs], "passages": passages}


def grade_answer(request, session_id, question_id, choice):
    ms = _load(request)
    s, q = _find(ms, session_id), _question(question_id)
    if s is None or q is None:
        return None
    correct = choice == q["a"]
    ms["answers"].setdefault(str(session_id), []).append(
        {"qid": q["id"], "choice": choice, "correct": correct, "type": q["type"]})
    if not correct and s["kind"] == "main" and q["id"] not in ms["missed"]:
        ms["missed"].append(q["id"])
    _save(request, ms)
    return {"correct": correct, "correct_choice": q["a"], "explanation": q["exp"]}


def complete_session(request, session_id, seconds, finished):
    ms = _load(request)
    s = _find(ms, session_id)
    if s is None:
        return None
    s["seconds"] += seconds
    summary = {"session_minutes": max(1, _minutes(s["seconds"]))}

    if finished and not s["done"]:
        s["done"] = True
        if s["kind"] == "review":
            ms["missed"] = []
        _advance(ms)

    _save(request, ms)
    return {"summary": summary, "dashboard": _build(ms)}


def _advance(ms):
    """Rules that run after a session is finished (the real algorithm lives here)."""
    sessions = ms["sessions"]
    pending = [s for s in sessions if s["kind"] != "extra" and not s["done"]]
    if pending:
        ms["mascot"] = {"mood": "confident", "message": "Nice one! Keep going, you are on a roll."}
        return
    ms["bumped"] = True
    total = sum(s["seconds"] for s in sessions)
    short = TODAY_GOAL - _minutes(total)
    if short > 0:
        if not any(s["kind"] == "extra" and not s["done"] for s in sessions):
            sessions.append({"id": ms["next_id"], "title": "Bonus practice set", "section": "science",
                             "minutes": 15, "kind": "extra", "pool": "extra", "seconds": 0, "done": False})
            ms["next_id"] += 1
        ms["mascot"] = {"mood": "okay", "message": "All sessions done! You are %d minutes short of today's goal. "
                                                   "A bonus set can close the gap." % short}
    else:
        ms["mascot"] = {"mood": "happy", "message": "Goal reached! Your streak is safe. "
                                                    "See you Saturday for the timed test!"}
