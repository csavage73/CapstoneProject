# StudyPath dashboard (front end)

A finished, responsive dashboard that draws itself from JSON. The backend team only has to
produce that JSON; they do not touch HTML, CSS or JS.

## Run it right now (no database, no team repo needed)
    pip install django
    python manage.py runserver
    open http://127.0.0.1:8000/

Click the blue Start circle, answer questions, pause, quit, finish. Watch the goal, streak and
weekly bar update. `http://127.0.0.1:8000/dev/reset/` starts the pretend day over.
The "+5 min (demo)" button only shows while DEBUG = True.

## Put it in the team's Django project
1. Copy the `studypath_ui/` folder next to `manage.py`.
2. `settings.py`: add `"studypath_ui"` to INSTALLED_APPS (needs `django.contrib.staticfiles`
   and `django.contrib.sessions`, which the default project already has).
3. Root `urls.py`: `path("studypath/", include("studypath_ui.urls"))`
4. Open `/studypath/`. Pages that are not built yet (plan, practice, history, log, chat,
   profile) show a "coming soon" screen; replace their views as they get built.

## Where things are
| File | What it is |
|---|---|
| `templates/studypath/dashboard.html` | the page skeleton (empty boxes with ids) |
| `static/studypath/js/dashboard.js` | draws every box from the JSON, runs the session screen |
| `static/studypath/css/studypath.css` | all styling, light and dark mode |
| `views.py` | the page view and 4 JSON endpoints, with `TODO(backend)` markers |
| `mock_backend.py` | pretend student in the Django session; replace with real queries |
| `mock_questions.json` | sample ACT Science questions in the shape the question bank should return |
| `DATA_CONTRACT.md` | the exact JSON the backend must return |

## Backend checklist
- [ ] `@login_required` on the views, and use `request.user` instead of the mock student
- [ ] `get_dashboard`: build the state from the plan, sessions and study-time tables
- [ ] `start_session`: return questions without answers (never send the answer key to the browser)
- [ ] `grade_answer`: store each answer, return correct / explanation
- [ ] `complete_session`: add the time, mark done, run the plan-adjustment rules, return the new state
- [ ] Delete `mock_backend.py` and `demo_project/` when finished
