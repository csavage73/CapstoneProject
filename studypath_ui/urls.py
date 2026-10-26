from django.urls import path

from . import views

app_name = "studypath"

urlpatterns = [
    # ---- pages ----
    path("", views.dashboard, name="dashboard"),
    # Not built yet: each shows a "coming soon" page. Replace the view when the page exists.
    path("plan/", views.coming_soon, {"page_title": "Study plan"}, name="plan"),
    path("practice/", views.coming_soon, {"page_title": "Practice"}, name="practice"),
    path("history/", views.coming_soon, {"page_title": "History"}, name="history"),
    path("log/", views.coming_soon, {"page_title": "Log your day"}, name="log"),
    path("chat/", views.coming_soon, {"page_title": "Dewey"}, name="chat"),
    path("profile/", views.coming_soon, {"page_title": "Profile"}, name="profile"),

    # ---- JSON API used by the dashboard (see DATA_CONTRACT.md) ----
    path("api/dashboard/", views.api_dashboard, name="api_dashboard"),
    path("api/sessions/<int:session_id>/start/", views.api_session_start, name="session_start"),
    path("api/sessions/<int:session_id>/answer/", views.api_session_answer, name="session_answer"),
    path("api/sessions/<int:session_id>/complete/", views.api_session_complete, name="session_complete"),

    # ---- demo only (DEBUG): start the mock day over ----
    path("dev/reset/", views.dev_reset, name="dev_reset"),
]
