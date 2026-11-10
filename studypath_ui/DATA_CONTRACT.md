# Dashboard data contract

All times are minutes unless a field says seconds. Every endpoint is JSON. POSTs need the
Django CSRF token (the page already sends it from the `csrftoken` cookie).

## The dashboard state
Returned by `GET api/dashboard/`, embedded in the page on first load, and returned inside
every `complete` response. The page redraws everything from it.

```
{
  "student": {"first_name": "Kendra"},
  "exam":    {"name": "ACT", "date": "2026-12-05", "days_left": 52},
  "week": {
    "sessions_done": 3, "sessions_total": 7,
    "minutes_planned": 105,      # study time from planned sessions this week
    "minutes_extra": 0,          # drills + bonus sets this week (counts toward the goal)
    "goal_minutes": 360
  },
  "today": {
    "goal_minutes": 105,         # 0 = rest day
    "minutes_done": 0,           # planned + extra, today
    "sessions_remaining": 3      # planned sessions not finished (bonus sets do not count)
  },
  "streak": {
    "days": 1,
    "week": [                    # always 7 entries, Monday first
      {"letter": "M", "day": "Monday", "state": "done"}   # done | rest | today | future
    ]
  },
  "mascot": {"mood": "happy", "message": "..."},   # mood: happy confident focused calm okay tired stressed frustrated discouraged
  "next_test": {"label": "Saturday, 9:00 AM", "duration_minutes": 150},
  "score": {
    "estimate": 24, "scale_min": 1, "scale_max": 36,
    "target_low": 28, "target_high": 32,
    "diagnostic_correct": 112, "diagnostic_total": 171,
    "weakest_section": "Math", "label": "Estimated score"
  },
  "path": [ ...ordered list, top to bottom... ]
}
```
(The `#` notes are explanations, not part of the JSON.)

`days_left`, `streak`, rest days and every number are decided by the server so the browser
clock and timezone never matter.

### `path` items
```
{"type": "divider", "label": "Wednesday, today", "today": true}
{"type": "session", "id": 101, "title": "Table reading set", "section": "science",
 "section_label": "Science", "minutes": 40, "kind": "main", "status": "current"}
{"type": "test", "title": "Weekly timed practice test", "subtitle": "All sections, 2h 30m, timed", "status": "locked"}
```
- `section`: `english | math | reading | science` (sets the colored dot)
- `kind`: `main` (planned), `review` (missed questions), `extra` (optional bonus set)
- `status`: `done | current | locked`. Only ONE planned session is `current`; later ones are
  `locked`. `extra` sessions are `current` until done. The server enforces this (403 below).
- No `session` items in `path` at all = rest day.

## Endpoints

### `POST api/sessions/<id>/start/`  body `{}`
Returns `{"session": {...}}`. 403 if the session is locked, 404 if unknown. Restarting wipes
the earlier attempt.
```
{"session": {
  "id": 101, "title": "Table reading set", "heading": "Table reading set",
  "kind": "main",
  "questions": [{"id": 1, "type": "Table reading", "text": "...", "passage_id": "p1",
                 "choices": [{"label": "A", "text": "Iron"}, {"label": "B", "text": "Silver"}]}],
  "passages": {"p1": "<p>...HTML from our own question bank...</p>"}
}}
```
**Never include the correct answer or explanation here.** `passage_id` may be null. Passages
are inserted as HTML, so they must only come from our own question bank.

### `POST api/sessions/<id>/answer/`  body `{"question_id": 1, "choice": "D"}`
```
{"correct": true, "correct_choice": "D", "explanation": "Gold's density of 19.3 ..."}
```
Store the answer here. Wrong answers in `main` sessions feed the `review` session.

### `POST api/sessions/<id>/complete/`  body `{"seconds": 1260, "finished": true}`
- `finished: false`: student quit early. Add the seconds, keep the session open.
- `finished: true`: add the seconds, mark done, run the adjustment rules (unlock next session,
  offer a bonus set if under today's goal, update streak and mascot).
```
{"summary": {"session_minutes": 21}, "dashboard": { ...fresh state... }}
```
`session_minutes` = total banked minutes for that session (used in the "Session logged" toast).
`seconds` is for THIS attempt only; clamp it server-side (the mock caps at 4 hours).

### `GET api/dashboard/`
Returns the dashboard state.

## Access gate (who can see the dashboard)
Only paying students use the app. The flow is: sign up, onboarding questions, diagnostic,
scores, payment (`/studypath/payment/`), "Tell us about you" (`/studypath/about-you/`, asked
once, can be skipped), then the site. So every page and API in this app (dashboard, sessions,
history and the rest) requires an ACTIVE Pro subscription. The profile page only needs a login,
so a student whose subscription lapsed can still manage billing there.

- A student who has a diagnostic result but no active subscription should be sent to the
  payment screen, not the dashboard. Their results page links there too.
- A student with no diagnostic yet should be sent back into onboarding and the diagnostic.
- API calls from an unpaid student should return `403` with `{"error": "subscription_required"}`.
  The page will treat that as "send them to the payment screen".
- When a subscription ends, the student keeps their results and history (they are not
  deleted), but loses access until they subscribe again.
- The dashboard state has no "free plan" case, so nothing about the plan tier needs to be in the JSON.

## Errors
Return `{"error": "message"}` with 400 / 403 / 404. The page shows a friendly "try again"
message for any failure and never loses the student's timer.
