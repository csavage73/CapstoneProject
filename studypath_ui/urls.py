from django.urls import path

from . import views

app_name = "studypath"

urlpatterns = [
    # ---- pages ----
    path("", views.dashboard, name="dashboard"),
    path("onboarding/", views.onboarding, name="onboarding"),
    path("baseline/", views.baseline, name="baseline"),
    path("baseline/<int:attempt_id>/", views.baseline_take, name="baseline_exam"),
    path("baseline/<int:attempt_id>/answer/", views.baseline_answer, name="baseline_answer"),
    path("baseline/<int:attempt_id>/finish/", views.baseline_finish, name="baseline_finish"),
    path("baseline/<int:attempt_id>/results/", views.baseline_results, name="baseline_results"),
    path("payment/", views.payment, name="payment"),
    path("payment/skip/", views.demo_skip_payment, name="demo_skip_payment"),
    path("about-you/", views.about_you, name="about_you"),
    path("about/", views.about, name="about"),
    path("plan/", views.plan, name="plan"),
    path("practice/", views.practice, name="practice"),
    path("practice/test/", views.practice_test, name="practice_test"),
    path("practice/test/<int:attempt_id>/", views.practice_test_take, name="practice_test_exam"),
    path("practice/test/<int:attempt_id>/answer/", views.practice_test_answer, name="practice_test_answer"),
    path("practice/test/<int:attempt_id>/finish/", views.practice_test_finish, name="practice_test_finish"),
    path("history/", views.history, name="history"),
    path("history/scores/", views.history_scores, name="history_scores"),
    path("history/study-time/", views.history_study_time, name="history_study_time"),
    path("history/test/<int:attempt_id>/", views.test_results, name="test_results"),
    path("log/", views.log, name="log"),
    path("log/save/", views.log_save, name="log_save"),
    path("log/edit/", views.log_edit, name="log_edit"),
    path("profile/", views.profile, name="profile"),
    path("profile/mood-checkin/", views.save_mood_checkin, name="save_mood_checkin"),
    path("profile/password/", views.ProfilePasswordChangeView.as_view(), name="change_password"),
    path("chat/", views.chat, name="chat"),

    # ---- JSON API used by the dashboard (see DATA_CONTRACT.md) ----
    path("api/dashboard/", views.api_dashboard, name="api_dashboard"),
    path("api/sessions/<int:session_id>/start/", views.api_session_start, name="session_start"),
    path("api/sessions/<int:session_id>/answer/", views.api_session_answer, name="session_answer"),
    path("api/sessions/<int:session_id>/complete/", views.api_session_complete, name="session_complete"),
    path("api/chat/send/", views.api_chat_send, name="chat_send"),
    path("api/chat/new/", views.api_chat_new, name="chat_new"),
    path("api/chat/messages/", views.api_chat_messages, name="chat_messages"),
    path("api/feedback/", views.feedback_send, name="feedback_send"),
    path("api/drills/start/", views.api_drill_start, name="drill_start"),
    path("api/drills/<int:drill_id>/answer/", views.api_drill_answer, name="drill_answer"),
    path("api/drills/<int:drill_id>/finish/", views.api_drill_finish, name="drill_finish"),

    # ---- demo only (DEBUG): start the mock day over ----
    path("dev/reset/", views.dev_reset, name="dev_reset"),
]
