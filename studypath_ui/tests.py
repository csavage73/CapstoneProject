import io
import json
import pathlib
import re
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from assessments import baseline
from assessments import practice as drills
from assessments.models import TestAttempt
from billing.models import Plan, Subscription
from catalog.models import Question, Topic
from planning import weekly_plan
from planning.models import StudyPlan, StudyProfile, StudyTask
from progress import score_history
from progress.models import PracticeScore, StudyLog
from support import dewey
from support.models import SupportMessage

from . import real_sessions

User = get_user_model()


def give_pro(user, status=Subscription.Status.ACTIVE, ends_in=timedelta(days=30)):
    plan, _ = Plan.objects.get_or_create(name="StudyPath Pro", defaults={"price_cents": 2999})
    now = timezone.now()
    return Subscription.objects.create(
        user=user, plan=plan, status=status,
        current_period_start=now - timedelta(days=60), current_period_end=now + ends_in,
    )


class AfterBaselineTestCase(TestCase):
    """A student who has done onboarding and finished a (blank) baseline, but hasn't paid."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_act", stdout=io.StringIO())
        cls.user = User.objects.create_user(email="paywall@example.com", password="studypath123")
        StudyProfile.objects.create(
            user=cls.user, exam=baseline.baseline_exam(), target_score=30, weekly_study_hours=6,
            exam_date=timezone.localdate() + timedelta(days=60),
            weekly_availability={"0": 120, "2": 120, "4": 60, "5": 120},
        )
        cls.attempt = baseline.start(cls.user, baseline.baseline_exam(), "short")
        baseline.finish(cls.attempt)
        cls.results = reverse("studypath:baseline_results", args=[cls.attempt.id])

    def setUp(self):
        self.client.force_login(self.user)

    def finish_signup(self):
        """Paid and past "Tell us about you": the dashboard opens."""
        give_pro(self.user)
        self.user.about_you_done_at = timezone.now()
        self.user.save(update_fields=["about_you_done_at"])


class PaywallTests(AfterBaselineTestCase):
    def test_unpaid_student_goes_to_payment_after_baseline(self):
        self.assertRedirects(self.client.get(reverse("studypath:dashboard")), reverse("studypath:payment"))

    def test_unpaid_results_redirect_to_payment_page(self):
        # The full results are what Pro unlocks, so unpaid students are sent to the Pro page.
        self.assertRedirects(self.client.get(self.results), reverse("studypath:payment"))
        page = self.client.get(reverse("studypath:payment"))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Continue to my dashboard")

    def test_paid_student_sees_dashboard_and_results_link(self):
        self.finish_signup()
        self.assertEqual(self.client.get(reverse("studypath:dashboard")).status_code, 200)
        page = self.client.get(self.results)
        self.assertContains(page, 'href="%s"' % reverse("studypath:dashboard"))
        self.assertNotContains(page, "Unlock my plan")

    def test_lapsed_subscriptions_are_blocked(self):
        for status, ends_in in [(Subscription.Status.CANCELED, timedelta(days=30)),
                                (Subscription.Status.PAST_DUE, timedelta(days=30)),
                                (Subscription.Status.ACTIVE, timedelta(days=-1))]:
            sub = give_pro(self.user, status=status, ends_in=ends_in)
            self.assertRedirects(self.client.get(reverse("studypath:dashboard")), reverse("studypath:payment"),
                                 msg_prefix=status)
            sub.delete()

    def test_other_pages_redirect_when_unpaid(self):
        for name in ["plan", "practice", "history", "history_scores", "log", "about_you", "chat"]:
            self.assertRedirects(self.client.get(reverse(f"studypath:{name}")), reverse("studypath:dashboard"),
                                 fetch_redirect_response=False, msg_prefix=name)

    def test_api_returns_403_subscription_required(self):
        r = self.client.get(reverse("studypath:api_dashboard"))
        self.assertEqual((r.status_code, r.json()), (403, {"error": "subscription_required"}))
        for name in ["session_start", "session_answer", "session_complete"]:
            r = self.client.post(reverse(f"studypath:{name}", args=[1]), {}, content_type="application/json")
            self.assertEqual((r.status_code, r.json()), (403, {"error": "subscription_required"}), name)

    def test_paid_student_can_use_pages_and_api(self):
        self.finish_signup()
        for name in ["plan", "practice", "history", "history_scores", "log", "chat"]:
            self.assertEqual(self.client.get(reverse(f"studypath:{name}")).status_code, 200, name)
        self.assertEqual(self.client.get(reverse("studypath:api_dashboard")).status_code, 200)

    def test_profile_reachable_but_results_need_pro_when_unpaid(self):
        self.assertEqual(self.client.get(reverse("studypath:profile")).status_code, 200)
        self.assertRedirects(self.client.get(self.results), reverse("studypath:payment"),
                             fetch_redirect_response=False)

    def test_stripe_return_query_is_kept(self):
        r = self.client.get(reverse("studypath:dashboard"), {"checkout": "success", "session_id": "cs_test_1"})
        self.assertRedirects(r, reverse("studypath:payment") + "?checkout=success&session_id=cs_test_1")

    def test_login_required(self):
        self.client.logout()
        for name in ["dashboard", "payment", "about_you", "plan", "history_scores", "api_dashboard"]:
            url = reverse(f"studypath:{name}")
            self.assertRedirects(self.client.get(url), reverse("login") + "?next=" + url, fetch_redirect_response=False)

    @override_settings(DEBUG=False)
    def test_demo_skip_does_nothing_when_debug_is_off(self):
        self.client.post(reverse("studypath:demo_skip_payment"))
        self.assertFalse(Subscription.objects.filter(user=self.user).exists())

    @override_settings(DEBUG=True)
    def test_demo_skip_grants_pro_in_debug(self):
        Plan.objects.get_or_create(name="StudyPath Pro", defaults={"price_cents": 2999})
        r = self.client.post(reverse("studypath:demo_skip_payment"))
        self.assertRedirects(r, self.results + "?welcome=1", fetch_redirect_response=False)
        self.assertTrue(Subscription.objects.filter(user=self.user, status="active").exists())

    @override_settings(DEBUG=True)
    def test_demo_skip_bails_out_with_no_plan(self):
        r = self.client.post(reverse("studypath:demo_skip_payment"))
        self.assertRedirects(r, reverse("studypath:payment"), fetch_redirect_response=False)
        self.assertFalse(Subscription.objects.filter(user=self.user).exists())


class PaymentPageTests(AfterBaselineTestCase):
    def test_shows_plan_price_and_stripe_button_without_card_fields(self):
        Plan.objects.create(name="StudyPath Pro", price_cents=2999)
        page = self.client.get(reverse("studypath:payment"))
        self.assertContains(page, "$29.99")
        self.assertContains(page, reverse("upgrade_pro"))
        self.assertContains(page, 'id="age"')
        for card_field in ["cc-number", "cc-csc", "cc-exp"]:
            self.assertNotContains(page, card_field)
        self.assertNotContains(page, "{#")  # a template comment leaking onto the page

    def test_works_before_the_plan_is_configured(self):
        page = self.client.get(reverse("studypath:payment"))
        self.assertContains(page, "Continue to payment")

    def test_paid_student_is_sent_on(self):
        give_pro(self.user)
        self.assertRedirects(self.client.get(reverse("studypath:payment")), reverse("studypath:dashboard"),
                             fetch_redirect_response=False)

    def test_student_without_baseline_is_sent_back(self):
        other = User.objects.create_user(email="early@example.com", password="studypath123")
        self.client.force_login(other)
        self.assertRedirects(self.client.get(reverse("studypath:payment")), reverse("studypath:dashboard"),
                             fetch_redirect_response=False)


class AboutYouTests(AfterBaselineTestCase):
    def setUp(self):
        super().setUp()
        give_pro(self.user)

    def test_paid_student_is_asked_once(self):
        self.assertRedirects(self.client.get(reverse("studypath:dashboard")), reverse("studypath:about_you"))
        page = self.client.get(reverse("studypath:about_you"))
        self.assertContains(page, "Tell us about you")
        self.assertContains(page, 'value="11th grade"')

    def test_continue_saves_answers_and_opens_dashboard(self):
        r = self.client.post(reverse("studypath:about_you"), {"year_in_school": "11th grade", "school_name": "Central High"})
        self.assertRedirects(r, reverse("studypath:dashboard"))
        self.user.refresh_from_db()
        self.assertEqual((self.user.year_in_school, self.user.school_name), ("11th grade", "Central High"))
        self.assertIsNotNone(self.user.about_you_done_at)

    def test_skip_saves_nothing_but_is_not_asked_again(self):
        r = self.client.post(reverse("studypath:about_you"), {"skip": "1", "year_in_school": "College"})
        self.assertRedirects(r, reverse("studypath:dashboard"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.year_in_school, "")
        self.assertIsNotNone(self.user.about_you_done_at)

    def test_year_is_required_and_must_be_a_listed_choice(self):
        for data in [{"school_name": "Central High"}, {"year_in_school": "8th grade"}, {"year_in_school": "12th grade", "school_name": "x" * 81}]:
            r = self.client.post(reverse("studypath:about_you"), data)
            self.assertEqual(r.status_code, 400, data)
        self.user.refresh_from_db()
        self.assertIsNone(self.user.about_you_done_at)
        self.assertEqual(self.user.school_name, "")


class HistoryScoresTests(AfterBaselineTestCase):
    def setUp(self):
        super().setUp()
        self.finish_signup()

    def test_shows_each_finished_test_with_section_scores(self):
        second = baseline.start(self.user, baseline.baseline_exam(), "short")
        for q in baseline.questions_for(second):
            correct = second.responses.get(question_id=q["id"]).question.choices.get(is_correct=True)
            baseline.save_answer(second, q["id"], correct.id)
        baseline.finish(second)

        page = self.client.get(reverse("studypath:history_scores"))
        h = page.context["h"]
        self.assertEqual(len(h["tests"]), 2)
        self.assertEqual(h["columns"], ["English", "Math", "Reading", "Science"])
        newest, oldest = h["tests"]
        self.assertEqual((newest["composite"], oldest["composite"]), (36, 1))  # all right, then all blank
        self.assertEqual(newest["sections"], [36, 36, 36, 36])
        self.assertEqual((h["latest"], h["change"]), (36, 35))
        self.assertEqual(len(h["chart"]["points"]), 2)
        self.assertEqual(h["chart"]["target"], 30)
        self.assertLessEqual(len(h["weakest"]), 3)
        self.assertContains(page, "Past tests")
        self.assertContains(page, "+35")

    def test_no_tests_yet(self):
        other = User.objects.create_user(email="fresh@example.com", password="studypath123")
        self.assertEqual(score_history.history(other), {"tests": []})
        # The page itself needs onboarding and the baseline first, so a fresh student is sent there.
        give_pro(other)
        self.client.force_login(other)
        self.assertRedirects(self.client.get(reverse("studypath:history_scores")), reverse("studypath:onboarding"),
                             fetch_redirect_response=False)

    def test_only_own_scores_are_shown(self):
        other = User.objects.create_user(email="other@example.com", password="studypath123")
        attempt = baseline.start(other, baseline.baseline_exam(), "short")
        baseline.finish(attempt)
        h = self.client.get(reverse("studypath:history_scores")).context["h"]
        self.assertEqual(len(h["tests"]), 1)

    def test_calendar_and_scores_tabs_link_to_each_other(self):
        self.assertContains(self.client.get(reverse("studypath:history")), reverse("studypath:history_scores"))
        self.assertContains(self.client.get(reverse("studypath:history_scores")), reverse("studypath:history"))


class HistoryStudyTimeTests(AfterBaselineTestCase):
    """The History page's "Study time" tab: minutes by subject and over time (studypath_ui/
    views.py:history_study_time, progress/score_history.py)."""

    def setUp(self):
        super().setUp()
        self.finish_signup()

    def test_all_three_tabs_link_to_each_other(self):
        urls = [reverse(f"studypath:{n}") for n in ("history", "history_scores", "history_study_time")]
        for name in ("history", "history_scores", "history_study_time"):
            page = self.client.get(reverse(f"studypath:{name}"))
            for url in urls:
                self.assertContains(page, url)

    def test_study_time_by_subject_totals(self):
        profile = StudyProfile.objects.get(user=self.user, is_active=True)
        exam = profile.exam
        math, reading, science = (exam.sections.get(name=n) for n in ("Math", "Reading", "Science"))
        StudyLog.objects.create(user=self.user, exam_section=math, actual_duration_minutes=90)
        StudyLog.objects.create(user=self.user, exam_section=math, actual_duration_minutes=30)
        StudyLog.objects.create(user=self.user, exam_section=reading, actual_duration_minutes=60)
        StudyLog.objects.create(user=self.user, exam_section=science, actual_duration_minutes=45)

        page = self.client.get(reverse("studypath:history_study_time"))
        by_name = {s["name"]: s for s in page.context["study_time"]}
        self.assertEqual(by_name["Math"]["label"], "2 hrs")
        self.assertEqual(by_name["Reading"]["label"], "1 hr")
        self.assertEqual(by_name["Science"]["label"], "45m")
        self.assertEqual(by_name["Math"]["percent"], 53)    # 120 of 225 minutes
        self.assertEqual(by_name["Reading"]["percent"], 27)  # 60 of 225
        self.assertEqual(by_name["Science"]["percent"], 20)  # 45 of 225
        self.assertContains(page, "Study time by subject")
        self.assertContains(page, "2 hrs")

        # Turning Science off hides it from the totals and percentages, same as the plan does.
        profile.include_science = False
        profile.save(update_fields=["include_science"])
        study_time = self.client.get(reverse("studypath:history_study_time")).context["study_time"]
        self.assertEqual({s["name"] for s in study_time}, {"Math", "Reading"})
        by_name = {s["name"]: s for s in study_time}
        self.assertEqual(by_name["Math"]["percent"], 67)    # 120 of 180, Science excluded
        self.assertEqual(by_name["Reading"]["percent"], 33)

    def test_empty_state_when_no_logs_in_range(self):
        page = self.client.get(reverse("studypath:history_study_time"))
        self.assertEqual(page.context["study_time"], [])
        self.assertEqual(page.context["timeline"], [])
        self.assertContains(page, "No study time logged in this range")

    def test_range_filter_excludes_logs_outside_the_window(self):
        profile = StudyProfile.objects.get(user=self.user, is_active=True)
        math = profile.exam.sections.get(name="Math")
        StudyLog.objects.create(user=self.user, exam_section=math, actual_duration_minutes=30)
        old = StudyLog.objects.create(user=self.user, exam_section=math, actual_duration_minutes=90)
        old.completed_at = timezone.now() - timedelta(days=45)
        old.save(update_fields=["completed_at"])

        page30 = self.client.get(reverse("studypath:history_study_time"), {"range": 30})
        self.assertEqual({s["name"]: s["label"] for s in page30.context["study_time"]}, {"Math": "30m"})

        page60 = self.client.get(reverse("studypath:history_study_time"), {"range": 60})
        self.assertEqual({s["name"]: s["label"] for s in page60.context["study_time"]}, {"Math": "2 hrs"})

    def test_timeline_buckets_daily_for_short_ranges_and_weekly_for_long_ones(self):
        profile = StudyProfile.objects.get(user=self.user, is_active=True)
        math = profile.exam.sections.get(name="Math")
        StudyLog.objects.create(user=self.user, exam_section=math, actual_duration_minutes=30)

        page7 = self.client.get(reverse("studypath:history_study_time"), {"range": 7})
        timeline7 = page7.context["timeline"]
        self.assertEqual(len(timeline7), 7)
        # Every bucket label names a month, not just a bare day number, so it reads as a date.
        self.assertTrue(all(b["label"][:3].isalpha() for b in timeline7), timeline7)
        self.assertContains(page7, 'class="st-chart"')
        self.assertContains(page7, 'class="st-bar-col"')

        timeline60 = self.client.get(reverse("studypath:history_study_time"), {"range": 60}).context["timeline"]
        self.assertLess(len(timeline60), 60)
        self.assertEqual(sum(b["minutes"] for b in timeline60), 30)


class DrillApiTests(AfterBaselineTestCase):
    """The practice page and its drill endpoints (start, answer, finish)."""

    def setUp(self):
        super().setUp()
        self.finish_signup()
        self.topic = Topic.objects.get(name="Algebra")

    def post(self, name, body=None, *args):
        return self.client.post(reverse(f"studypath:{name}", args=args), body or {}, content_type="application/json")

    def start(self):
        r = self.post("drill_start", {"topic_id": self.topic.id})
        self.assertEqual(r.status_code, 200)
        return r.json()

    def test_page_shows_real_topics_and_no_answers(self):
        page = self.client.get(reverse("studypath:practice"))
        self.assertEqual([s["section"] for s in page.context["menu"]], ["English", "Math", "Reading", "Science"])
        self.assertIsNotNone(page.context["recommended"])
        self.assertContains(page, 'id="practice-data"')
        self.assertContains(page, "Recommended for you")
        for leaked in ["var DATA", "is_correct", "Table reading"]:  # old hardcoded bank and its topic names
            self.assertNotContains(page, leaked)

    def test_start_sends_questions_without_answers(self):
        data = self.start()
        self.assertEqual((data["topic"], data["section"], len(data["questions"])), ("Algebra", "Math", 5))
        self.assertNotIn("is_correct", json.dumps(data))
        self.assertEqual(TestAttempt.objects.get(id=data["drill"]).user, self.user)

    def test_answer_then_finish(self):
        data = self.start()
        right = 0
        for i, q in enumerate(data["questions"]):
            correct = Question.objects.get(id=q["id"]).choices.get(is_correct=True).id
            pick = correct if i < 3 else next(c["id"] for c in q["choices"] if c["id"] != correct)
            r = self.post("drill_answer", {"question_id": q["id"], "choice_id": pick}, data["drill"])
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["correct_choice_id"], correct)
            right += r.json()["correct"]
        self.assertEqual(right, 3)
        r = self.post("drill_finish", None, data["drill"])
        self.assertEqual(r.json(), {"correct": 3, "total": 5, "percent": 60})

    def test_bad_requests(self):
        self.assertEqual(self.post("drill_start", {"topic_id": "7"}).status_code, 400)
        self.assertEqual(self.post("drill_start", {"topic_id": 999999}).status_code, 404)
        data = self.start()
        q = data["questions"][0]
        self.assertEqual(self.post("drill_answer", {"question_id": q["id"]}, data["drill"]).status_code, 400)
        self.assertEqual(self.post("drill_answer", {"question_id": q["id"], "choice_id": 999999}, data["drill"]).status_code, 404)
        self.assertEqual(self.client.get(reverse("studypath:drill_start")).status_code, 405)

    def test_cannot_use_someone_elses_drill_or_a_baseline(self):
        data = self.start()
        other = User.objects.create_user(email="snoop@example.com", password="studypath123")
        give_pro(other)
        self.client.force_login(other)
        q = data["questions"][0]
        self.assertEqual(self.post("drill_answer", {"question_id": q["id"], "choice_id": q["choices"][0]["id"]}, data["drill"]).status_code, 404)
        self.assertEqual(self.post("drill_finish", None, data["drill"]).status_code, 404)
        self.client.force_login(self.user)
        self.assertEqual(self.post("drill_finish", None, self.attempt.id).status_code, 404)  # the baseline isn't a drill

    def test_science_drill_is_refused_without_science(self):
        StudyProfile.objects.filter(user=self.user).update(include_science=False)
        science = Topic.objects.filter(exam_section__name="Science").first()
        self.assertEqual(self.post("drill_start", {"topic_id": science.id}).status_code, 404)
        sections = [s["section"] for s in self.client.get(reverse("studypath:practice")).context["menu"]]
        self.assertNotIn("Science", sections)

    def test_unpaid_students_get_403(self):
        Subscription.objects.filter(user=self.user).delete()
        self.assertEqual(self.post("drill_start", {"topic_id": self.topic.id}).json(), {"error": "subscription_required"})
        self.assertEqual(self.post("drill_finish", None, 1).status_code, 403)


class OnboardingPageTests(TestCase):
    def test_no_sample_plan_and_saving_leads_to_the_baseline(self):
        user = User.objects.create_user(email="onboard-page@example.com", password="studypath123")
        self.client.force_login(user)
        page = self.client.get(reverse("studypath:onboarding"))
        for gone in ['id="v-plan"', 'id="v-calc"', "Mockup", "plan is ready"]:
            self.assertNotContains(page, gone)
        self.assertContains(page, reverse("studypath:baseline"))
        self.assertContains(page, "include_science: S.diag !== 'nosci'")  # the Science choice is sent



class ChatPageTests(AfterBaselineTestCase):
    """The Dewey page and its endpoints. The AI call is replaced, so nothing reaches Gemini."""

    def setUp(self):
        super().setUp()
        self.finish_signup()

    def send(self, body):
        return self.client.post(reverse("studypath:chat_send"), body, content_type="application/json")

    def test_page_replaces_coming_soon(self):
        page = self.client.get(reverse("studypath:chat"))
        self.assertContains(page, "Chat with Dewey")
        self.assertNotContains(page, "has not been built yet")
        for suggestion in dewey.SUGGESTIONS:
            self.assertContains(page, suggestion)

    def test_send_and_see_the_conversation_after_reload(self):
        with mock.patch.object(dewey, "_generate", return_value="Reading needs the most love."):
            r = self.send({"message": "What should I focus on?"})
        self.assertEqual(r.json(), {"reply": "Reading needs the most love."})
        page = self.client.get(reverse("studypath:chat"))
        self.assertContains(page, "What should I focus on?")
        self.assertContains(page, "Reading needs the most love.")

    def test_replies_are_escaped(self):
        with mock.patch.object(dewey, "_generate", return_value="<script>alert(1)</script>"):
            self.send({"message": "hi"})
        page = self.client.get(reverse("studypath:chat"))
        self.assertNotContains(page, "<script>alert(1)</script>")
        self.assertContains(page, "&lt;script&gt;")

    def test_errors_come_back_as_messages(self):
        self.assertEqual(self.send({"message": 5}).status_code, 400)
        self.assertEqual(self.send({"message": ""}).json(), {"error": "Type a question first."})
        with mock.patch.object(dewey, "_generate", side_effect=dewey.DeweyError(dewey.UNAVAILABLE)):
            r = self.send({"message": "hi"})
        self.assertEqual((r.status_code, r.json()), (503, {"error": dewey.UNAVAILABLE}))

    def test_new_chat_clears_the_page(self):
        with mock.patch.object(dewey, "_generate", return_value="Hello!"):
            self.send({"message": "hi"})
        self.assertEqual(self.client.post(reverse("studypath:chat_new")).json(), {"ok": True})
        self.assertNotContains(self.client.get(reverse("studypath:chat")), "Hello!")

    def test_unpaid_students_cannot_chat(self):
        Subscription.objects.filter(user=self.user).delete()
        self.assertEqual(self.send({"message": "hi"}).json(), {"error": "subscription_required"})
        self.assertRedirects(self.client.get(reverse("studypath:chat")), reverse("studypath:dashboard"),
                             fetch_redirect_response=False)


class MergedGateTests(AfterBaselineTestCase):
    """Kendra's page guard and avatar page, combined with the paywall and about_you."""

    def test_about_page_forwards_to_about_you_but_still_saves_the_avatar(self):
        give_pro(self.user)
        self.assertRedirects(self.client.get(reverse("studypath:about")), reverse("studypath:about_you"))
        r = self.client.post(reverse("studypath:about"), {"avatar": "dw-calm"}, content_type="application/json")
        self.assertEqual(r.json(), {"saved": True})
        self.user.refresh_from_db()
        self.assertEqual(self.user.avatar, "dw-calm")
        bad = self.client.post(reverse("studypath:about"), {"avatar": "not-a-dewey"}, content_type="application/json")
        self.assertEqual(bad.status_code, 400)

    def test_pro_without_onboarding_is_sent_to_onboarding_first(self):
        other = User.objects.create_user(email="paid-early@example.com", password="studypath123")
        give_pro(other)
        self.client.force_login(other)
        for name in ["plan", "practice", "history", "log", "chat", "profile", "dashboard"]:
            self.assertRedirects(self.client.get(reverse(f"studypath:{name}")), reverse("studypath:onboarding"),
                                 fetch_redirect_response=False, msg_prefix=name)


class ChangePasswordTests(TestCase):
    """The Profile page's "Change password" dialog, backed by Django's PasswordChangeView."""

    def setUp(self):
        self.password = "Cedar!River42Moon"
        self.user = User.objects.create_user(email="pw-change@example.com", password=self.password)
        self.client.force_login(self.user)

    def change(self, old, new1, new2):
        return self.client.post(reverse("studypath:change_password"), {
            "old_password": old, "new_password1": new1, "new_password2": new2,
        })

    def still_logged_in(self):
        # Home forwards an authenticated user to the dashboard and anyone else to login, so this
        # is a real check of request.user.is_authenticated, not just a leftover session key.
        self.assertRedirects(self.client.get(reverse("home")), reverse("studypath:dashboard"),
                             fetch_redirect_response=False)

    def test_wrong_current_password_is_rejected(self):
        response = self.change("WrongPassword!1", "NewSecret!99Moon", "NewSecret!99Moon")
        self.assertEqual(response.status_code, 400)
        self.assertIn("old_password", response.json()["errors"])
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.password))

    def test_mismatched_new_passwords_are_rejected(self):
        response = self.change(self.password, "NewSecret!99Moon", "Different!99Moon")
        self.assertEqual(response.status_code, 400)
        self.assertIn("new_password2", response.json()["errors"])
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.password))

    def test_correct_change_works_and_keeps_the_user_logged_in(self):
        response = self.change(self.password, "NewSecret!99Moon", "NewSecret!99Moon")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"saved": True})
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("NewSecret!99Moon"))
        self.still_logged_in()

    def test_requires_login(self):
        self.client.logout()
        response = self.change(self.password, "NewSecret!99Moon", "NewSecret!99Moon")
        self.assertEqual(response.status_code, 302)

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(reverse("studypath:change_password")).status_code, 405)


class RealPlanTests(TestCase):
    """The dashboard, study plan and profile pages show the student's own onboarding answers
    and their real weekly plan, not the old demo student."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_act", stdout=io.StringIO())
        cls.user = User.objects.create_user(email="realplan@example.com", password="studypath123", display_name="Jordan")
        cls.exam_date = timezone.localdate() + timedelta(days=45)
        StudyProfile.objects.create(
            user=cls.user, exam=baseline.baseline_exam(), target_score=25, weekly_study_hours=4,
            exam_date=cls.exam_date, weekly_availability={str(d): 90 for d in range(7)},
            include_science=False,
        )
        baseline.finish(baseline.start(cls.user, baseline.baseline_exam(), "short"))
        give_pro(cls.user)
        cls.user.about_you_done_at = timezone.now()
        cls.user.save(update_fields=["about_you_done_at"])

    def setUp(self):
        self.client.force_login(self.user)

    def state(self):
        return self.client.get(reverse("studypath:api_dashboard")).json()

    def test_dashboard_uses_the_saved_profile(self):
        s = self.state()
        self.assertEqual(s["student"]["first_name"], "Jordan")
        self.assertEqual(s["exam"]["date"], self.exam_date.isoformat())
        self.assertEqual(s["exam"]["days_left"], 45)
        self.assertEqual(s["week"]["goal_minutes"], 240)
        self.assertEqual((s["score"]["target_low"], s["score"]["target_high"]), (23, 27))  # target 25 +/- TARGET_BAND
        sessions = [i for i in s["path"] if i["type"] == "session"]
        self.assertTrue(sessions)
        # Science is off, so no Science sessions (the demo student only had Science).
        self.assertNotIn("Science", {i["section_label"] for i in sessions})

    def test_finishing_a_session_completes_its_task(self):
        from planning.models import StudyTask
        first = next(i for i in self.state()["path"] if i["type"] == "session" and i["status"] == "current")
        session = self.client.post(reverse("studypath:session_start", args=[first["id"]]), "{}",
                                   content_type="application/json").json()["session"]
        q = session["questions"][0]
        self.assertNotIn("is_correct", json.dumps(session))
        r = self.client.post(reverse("studypath:session_answer", args=[first["id"]]),
                             json.dumps({"question_id": q["id"], "choice": "A"}), content_type="application/json")
        self.assertIn(r.json()["correct_choice"], "ABCD")
        r = self.client.post(reverse("studypath:session_complete", args=[first["id"]]),
                             json.dumps({"seconds": 600, "finished": True}), content_type="application/json")
        self.assertEqual(StudyTask.objects.get(id=first["id"]).status, StudyTask.Status.COMPLETED)
        self.assertEqual(r.json()["dashboard"]["week"]["sessions_done"], 1)

    def test_profile_settings_are_prefilled_and_save(self):
        page = self.client.get(reverse("studypath:profile"))
        self.assertContains(page, f'value="{self.exam_date.isoformat()}"')
        self.assertContains(page, 'id="sp-plan-init"')
        self.assertContains(page, "<option selected>ACT</option>")
        # An older saved exam date that isn't a Saturday must not block other changes (like the
        # Science switch): the page only checks the date rules when the date itself changes.
        self.assertContains(page, "var newDate = d.value !== d.defaultValue;")
        new_date = timezone.localdate() + timedelta(days=30)
        r = self.client.post(reverse("studypath:onboarding"), json.dumps({
            "exam": "ACT", "exam_date": new_date.isoformat(), "target_score": 30, "weekly_hours": 5,
            "availability": {str(d): 90 for d in range(7)}, "practice_test_weekday": None, "include_science": False,
        }), content_type="application/json")
        self.assertTrue(r.json()["plan_built"])
        s = self.state()
        self.assertEqual(s["exam"]["date"], new_date.isoformat())
        self.assertEqual(s["score"]["target_low"], 28)  # target 30 - TARGET_BAND
        self.assertEqual(s["week"]["goal_minutes"], 300)


class ScienceNoticeTests(TestCase):
    """The persistent "Science has no test results yet" notice, on Profile and the Study plan
    page: shown only while Science is on and the student's latest scores don't cover it."""

    NOTICE = "Science has no test results yet, so its study time is based on an assumed average score."

    @classmethod
    def setUpTestData(cls):
        call_command("seed_act", stdout=io.StringIO())
        cls.user = User.objects.create_user(email="sci-notice@example.com", password="studypath123")
        cls.exam = baseline.baseline_exam()
        cls.profile = StudyProfile.objects.create(
            user=cls.user, exam=cls.exam, target_score=25, weekly_study_hours=4,
            exam_date=timezone.localdate() + timedelta(days=45),
            weekly_availability={str(d): 90 for d in range(7)}, include_science=False,
        )
        cls.attempt = baseline.start(cls.user, cls.exam, "short")
        baseline.finish(cls.attempt)  # taken with Science off: no Science PracticeScore rows at all
        give_pro(cls.user)
        cls.user.about_you_done_at = timezone.now()
        cls.user.save(update_fields=["about_you_done_at"])

    def setUp(self):
        self.client.force_login(self.user)

    def set_science(self, on):
        # Mirrors "Update my plan": the toggle and a plan rebuild happen together.
        self.profile.include_science = on
        self.profile.save(update_fields=["include_science"])
        weekly_plan.build_week_plan(self.user)

    def assertNoticeOn(self, expected):
        assertion = self.assertContains if expected else self.assertNotContains
        assertion(self.client.get(reverse("studypath:profile")), self.NOTICE)
        assertion(self.client.get(reverse("studypath:plan")), self.NOTICE)

    def test_hidden_when_science_is_off(self):
        self.assertNoticeOn(False)

    def test_shown_when_science_is_on_with_no_science_data(self):
        self.set_science(True)
        self.assertNoticeOn(True)

    def test_hidden_once_the_latest_attempt_covers_science(self):
        self.set_science(True)
        section = self.exam.sections.get(name="Science")
        PracticeScore.objects.create(user=self.user, exam_section=section, score=5, max_score=8,
                                     test_attempt=self.attempt)
        self.assertNoticeOn(False)


class StudyPlanFutureWeeksTests(TestCase):
    """The Study plan page: self-heals an expired plan the same way the dashboard does, and
    future weeks that only have the timed-test row say sessions aren't added yet."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_act", stdout=io.StringIO())
        cls.user = User.objects.create_user(email="plan-future@example.com", password="studypath123")
        cls.exam = baseline.baseline_exam()
        cls.profile = StudyProfile.objects.create(
            user=cls.user, exam=cls.exam, target_score=30, weekly_study_hours=6,
            exam_date=timezone.localdate() + timedelta(days=60),
            weekly_availability={str(d): 90 for d in range(6)},  # Mon-Sat free, Sunday is not
            practice_test_weekday=6,  # Sunday: never one of the free study days above
        )
        baseline.finish(baseline.start(cls.user, cls.exam, "short"))  # also builds the first plan
        give_pro(cls.user)
        cls.user.about_you_done_at = timezone.now()
        cls.user.save(update_fields=["about_you_done_at"])

    def setUp(self):
        self.client.force_login(self.user)

    def test_visiting_after_the_plan_expired_rebuilds_it_with_no_missed_tasks(self):
        old = weekly_plan.build_week_plan(self.user, start=timezone.localdate() - timedelta(days=30))
        self.assertTrue(old.tasks.exists())

        page = self.client.get(reverse("studypath:plan"))
        self.assertEqual(page.status_code, 200)

        fresh = weekly_plan.active_plan(self.user)
        self.assertNotEqual(fresh.id, old.id)
        self.assertEqual(fresh.start_date, timezone.localdate())
        old.refresh_from_db()
        self.assertEqual(old.status, StudyPlan.Status.ARCHIVED)

        statuses = {r["status"] for w in page.context["plan_json"]["weeks"] for r in w["rows"]}
        self.assertNotIn("Missed", statuses)

    def test_future_week_with_only_the_test_row_gets_the_new_line_current_week_does_not(self):
        page = self.client.get(reverse("studypath:plan"))
        data = page.context["plan_json"]

        current = data["weeks"][data["current"]]
        self.assertTrue(any(not r["test"] for r in current["rows"]), current)  # real sessions this week

        future = next(w for w in data["weeks"][data["current"] + 1:] if w["rows"])
        self.assertTrue(all(r["test"] for r in future["rows"]), future)  # only the test row, no sessions

        # The page renders both weeks' schedules client-side from this same data (plan.html's
        # show()), so this is the exact condition it branches on: the current week's row list
        # has a real session (the old message's own check, left untouched, wouldn't even fire
        # here since rows.length isn't 0 either way), while the future week's doesn't.
        self.assertContains(page, "Study sessions for this week are added when the week starts.")


class PracticeTestTests(AfterBaselineTestCase):
    """The Practice page's practice test: the baseline exam again, any time, for Pro students."""

    def setUp(self):
        super().setUp()
        self.finish_signup()

    def start(self, length="short"):
        r = self.client.post(reverse("studypath:practice_test"), {"length": length})
        attempt = TestAttempt.objects.get(user=self.user, attempt_type=baseline.PRACTICE_TEST, completed_at__isnull=True)
        self.assertRedirects(r, reverse("studypath:practice_test_exam", args=[attempt.id]))
        return attempt

    def test_practice_page_links_to_it_and_start_page_offers_both_lengths(self):
        self.assertContains(self.client.get(reverse("studypath:practice")), reverse("studypath:practice_test"))
        page = self.client.get(reverse("studypath:practice_test"))
        self.assertContains(page, "How long do you want your practice test to be?")
        self.assertContains(page, 'value="standard"')
        self.assertContains(page, 'value="short"')

    def test_exam_page_uses_practice_urls_and_hides_answers(self):
        attempt = self.start()
        page = self.client.get(reverse("studypath:practice_test_exam", args=[attempt.id]))
        self.assertContains(page, reverse("studypath:practice_test_finish", args=[attempt.id]))
        self.assertContains(page, reverse("studypath:practice_test_answer", args=[attempt.id]))
        self.assertNotContains(page, "is_correct")
        self.assertEqual(attempt.question_count, baseline.SHORT_MAX_QUESTIONS)

    def test_finishing_saves_scores_shows_results_and_rebuilds_the_plan(self):
        plan_before = weekly_plan.active_plan(self.user)
        attempt = self.start()
        response = attempt.responses.select_related("question").first()
        right = response.question.choices.get(is_correct=True)
        r = self.client.post(reverse("studypath:practice_test_answer", args=[attempt.id]),
                             {"question_id": response.question_id, "choice_id": right.id}, content_type="application/json")
        self.assertEqual(r.json(), {"saved": True})
        r = self.client.post(reverse("studypath:practice_test_finish", args=[attempt.id]), {"answers": "{}"})
        self.assertRedirects(r, reverse("studypath:test_results", args=[attempt.id]))
        attempt.refresh_from_db()
        self.assertTrue(attempt.is_complete)
        self.assertContains(self.client.get(reverse("studypath:test_results", args=[attempt.id])), "Practice test")
        rebuilt = weekly_plan.active_plan(self.user)
        self.assertNotEqual(rebuilt.id, plan_before.id)  # a finished timed test rebuilds the plan now
        plan_before.refresh_from_db()
        self.assertEqual(plan_before.status, StudyPlan.Status.ARCHIVED)

    def test_practice_tests_pool_with_the_baseline_but_drills_still_dont_count(self):
        before = drills.drill_menu(self.user, baseline.baseline_exam())
        attempt = self.start("standard")
        for r in attempt.responses.select_related("question"):  # a perfect practice test
            baseline.save_answer(attempt, r.question_id, r.question.choices.get(is_correct=True).id)
        baseline.finish(attempt)
        pooled = weekly_plan.pooled_scores(self.user, attempt.exam)
        # Both the baseline (self.attempt) and this practice test contributed: summed across every
        # section's asked count is more than either attempt's own question_count alone.
        whole_total = sum(s.max_score for s in pooled if s.topic_id is None)
        self.assertEqual(whole_total, self.attempt.question_count + attempt.question_count)
        rebuilt = weekly_plan.build_week_plan(self.user)  # e.g. "Update my plan"
        self.assertTrue(rebuilt.tasks.exists())
        # Drill recommendations are a separate, pre-existing rule: still untouched by this.
        self.assertEqual(drills.drill_menu(self.user, baseline.baseline_exam()), before)

    def minutes_by_section(self, plan):
        totals = {}
        for t in plan.tasks.select_related("exam_section"):
            totals[t.exam_section.name] = totals.get(t.exam_section.name, 0) + t.planned_duration_minutes
        return totals

    def test_finishing_changes_the_shares_when_the_results_differ(self):
        # self.attempt (the baseline) was left entirely blank, so every section is equally weak
        # and gets roughly the same share. Acing Math on a practice test, while leaving every
        # other section blank just like the baseline, should pull time away from Math alone.
        minutes_before = self.minutes_by_section(weekly_plan.active_plan(self.user))
        attempt = self.start("standard")
        for r in attempt.responses.select_related("question__exam_section"):
            if r.question.exam_section.name == "Math":
                right = r.question.choices.get(is_correct=True)
                baseline.save_answer(attempt, r.question_id, right.id)
        baseline.finish(attempt)
        minutes_after = self.minutes_by_section(weekly_plan.active_plan(self.user))
        self.assertLess(minutes_after["Math"], minutes_before["Math"])

    def test_resumes_instead_of_starting_twice_then_can_take_another(self):
        attempt = self.start()
        r = self.client.post(reverse("studypath:practice_test"), {"length": "standard"})
        self.assertRedirects(r, reverse("studypath:practice_test_exam", args=[attempt.id]))
        self.assertContains(self.client.get(reverse("studypath:practice_test")), "Your practice test is in progress")
        baseline.finish(attempt)
        self.assertNotEqual(self.start().id, attempt.id)

    def test_baseline_and_other_students_tests_are_not_reachable_here(self):
        self.assertEqual(self.client.get(reverse("studypath:practice_test_exam", args=[self.attempt.id])).status_code, 404)
        other = User.objects.create_user(email="other-practice@example.com", password="studypath123")
        theirs = baseline.start(other, baseline.baseline_exam(), "short", baseline.PRACTICE_TEST)
        self.assertEqual(self.client.get(reverse("studypath:practice_test_exam", args=[theirs.id])).status_code, 404)

    def test_no_science_questions_when_science_is_off(self):
        StudyProfile.objects.filter(user=self.user, is_active=True).update(include_science=False)
        page = self.client.get(reverse("studypath:practice_test"))
        self.assertNotContains(page, "Science:")  # the length options list no Science section
        for length in ("short", "standard"):
            attempt = self.start(length)
            self.assertFalse(attempt.responses.filter(question__exam_section__name="Science").exists(), length)
            self.assertTrue(attempt.responses.exists())
            baseline.finish(attempt)

    def test_science_questions_when_science_is_on(self):
        attempt = self.start("short")
        self.assertTrue(attempt.responses.filter(question__exam_section__name="Science").exists())

    def test_needs_pro(self):
        self.user.subscriptions.all().delete()
        r = self.client.get(reverse("studypath:practice_test"))
        self.assertRedirects(r, reverse("studypath:dashboard"), fetch_redirect_response=False)


class DashboardPracticeTestCardTests(TestCase):
    """The dashboard's "Next timed practice test" card: a live link to the confirm popup only on
    the student's scheduled test day, otherwise locked. Begin reuses the practice_test view
    (PracticeTestTests above already covers that view's own behavior in depth)."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_act", stdout=io.StringIO())
        cls.user = User.objects.create_user(email="nt-card@example.com", password="studypath123")
        cls.profile = StudyProfile.objects.create(
            user=cls.user, exam=baseline.baseline_exam(), target_score=25, weekly_study_hours=4,
            exam_date=timezone.localdate() + timedelta(days=45),
            weekly_availability={str(d): 90 for d in range(7)},
        )
        baseline.finish(baseline.start(cls.user, baseline.baseline_exam(), "short"))
        give_pro(cls.user)
        cls.user.about_you_done_at = timezone.now()
        cls.user.save(update_fields=["about_you_done_at"])

    def setUp(self):
        self.client.force_login(self.user)

    def set_test_day(self, weekday):
        # Mirrors the real "Update my plan" flow: it never just saves the field, it rebuilds the
        # plan in the same step, so the week's study days reflect whichever day is excluded now.
        self.profile.practice_test_weekday = weekday
        self.profile.save(update_fields=["practice_test_weekday"])
        weekly_plan.build_week_plan(self.user)

    def nt_open_tag(self, page):
        return re.search(r'<button[^>]*id="nt-open"[^>]*>', page.content.decode()).group()

    def dashboard_state(self, page):
        """The embedded JSON a fresh page load boots dashboard.js from (see DATA_CONTRACT.md) —
        nt-big/nt-small's text comes from here at runtime, not from static server-rendered HTML."""
        m = re.search(r'<script id="sp-dashboard"[^>]*>(.*?)</script>', page.content.decode(), re.DOTALL)
        return json.loads(m.group(1))

    def test_card_is_a_live_link_only_on_the_test_day(self):
        exam = baseline.baseline_exam()
        standard = baseline.plan(exam, "standard", self.user)
        today = timezone.localdate().weekday()

        self.set_test_day(today)
        page = self.client.get(reverse("studypath:dashboard"))
        self.assertNotIn("disabled", self.nt_open_tag(page))
        self.assertContains(page, 'id="nt-dialog"')
        # The popup's numbers come from baseline.plan(), not hardcoded.
        self.assertContains(page, f"{standard['questions']} questions")
        # Through _real_dashboard(), not just plan_backend in isolation: a test day equal to
        # today must come back as today, not a week away (regression for a bug report where
        # _real_dashboard overwrote this label with a bare weekday name, "Friday" instead of
        # "Today, Nov 27", even though is_today itself was already correct).
        next_test = self.dashboard_state(page)["next_test"]
        self.assertTrue(next_test["is_today"])
        self.assertTrue(next_test["label"].startswith("Today,"), next_test["label"])

        self.set_test_day((today + 1) % 7)  # scheduled, but not today
        page = self.client.get(reverse("studypath:dashboard"))
        self.assertIn("disabled", self.nt_open_tag(page))
        next_test = self.dashboard_state(page)["next_test"]
        self.assertFalse(next_test["is_today"])
        self.assertNotIn("Today", next_test["label"])

        self.profile.practice_test_weekday = None  # never scheduled
        self.profile.save(update_fields=["practice_test_weekday"])
        page = self.client.get(reverse("studypath:dashboard"))
        self.assertIn("disabled", self.nt_open_tag(page))

    def path_items(self, page):
        return self.dashboard_state(page)["path"]

    def test_todays_trophy_node_is_active_only_when_the_test_is_today(self):
        today = timezone.localdate().weekday()
        self.set_test_day(today)
        items = self.path_items(self.client.get(reverse("studypath:dashboard")))

        trophies = [i for i in items if i["type"] == "test"]
        self.assertEqual(len(trophies), 1)  # exactly one, not also a second one pushed to the end
        self.assertEqual(trophies[0]["status"], "active")

        # Under today's own header, not after every later day (the original bug): the trophy is
        # the next item right after the "<Weekday>, today" divider.
        today_index = next(i for i, it in enumerate(items) if it.get("today"))
        self.assertTrue(items[today_index]["label"].endswith(", today"))
        self.assertEqual(items[today_index + 1], trophies[0])

    def test_future_trophy_node_stays_locked(self):
        today = timezone.localdate().weekday()
        self.set_test_day((today + 1) % 7)  # scheduled, but not today
        items = self.path_items(self.client.get(reverse("studypath:dashboard")))

        trophies = [i for i in items if i["type"] == "test"]
        self.assertEqual(len(trophies), 1)
        self.assertEqual(trophies[0]["status"], "locked")
        self.assertFalse(any(it.get("today") for it in items[items.index(trophies[0]):]))

    def test_card_and_trophy_show_done_once_this_weeks_test_is_finished(self):
        today = timezone.localdate().weekday()
        self.set_test_day(today)

        attempt = baseline.start(self.user, baseline.baseline_exam(), "short", baseline.PRACTICE_TEST)
        baseline.finish(attempt)

        page = self.client.get(reverse("studypath:dashboard"))
        self.assertIn("disabled", self.nt_open_tag(page))
        self.assertTrue(self.dashboard_state(page)["next_test"]["done"])

        trophies = [i for i in self.path_items(page) if i["type"] == "test"]
        self.assertEqual(len(trophies), 1)
        self.assertEqual(trophies[0]["status"], "done")

        # The unlimited Practice page flow itself must stay unaffected: starting another timed
        # practice test is not blocked just because this week's one is already finished.
        self.assertIsNotNone(baseline.start(self.user, baseline.baseline_exam(), "short", baseline.PRACTICE_TEST))

    def test_no_trophy_node_when_no_test_day_is_scheduled(self):
        self.profile.practice_test_weekday = None
        self.profile.save(update_fields=["practice_test_weekday"])
        items = self.path_items(self.client.get(reverse("studypath:dashboard")))
        self.assertFalse(any(i["type"] == "test" for i in items))

    def test_free_tier_student_cannot_reach_the_dashboard_or_the_popups_target(self):
        self.user.subscriptions.all().delete()
        self.assertRedirects(self.client.get(reverse("studypath:dashboard")), reverse("studypath:payment"))
        # Same gate the popup's own Begin button posts to, in case it's ever reached directly.
        r = self.client.post(reverse("studypath:practice_test"), {"length": "standard"})
        self.assertRedirects(r, reverse("studypath:dashboard"), fetch_redirect_response=False)

    def test_begin_in_the_popup_starts_the_chosen_length(self):
        self.set_test_day(timezone.localdate().weekday())
        exam = baseline.baseline_exam()
        for length in TestAttempt.Length.values:
            expected_questions = baseline.plan(exam, length, self.user)["questions"]
            r = self.client.post(reverse("studypath:practice_test"), {"length": length})
            attempt = TestAttempt.objects.get(user=self.user, attempt_type=baseline.PRACTICE_TEST, completed_at__isnull=True)
            self.assertRedirects(r, reverse("studypath:practice_test_exam", args=[attempt.id]))
            self.assertEqual(attempt.length, length)
            self.assertEqual(attempt.question_count, expected_questions)
            baseline.finish(attempt)


class MoodCheckinTests(AfterBaselineTestCase):
    """The Profile page's "Ask how I'm feeling when I log my day" switch, and what it gates on
    the Log page."""

    def setUp(self):
        super().setUp()
        self.finish_signup()
        self.profile = StudyProfile.objects.get(user=self.user, is_active=True)

    def set_mood_checkin(self, on):
        return self.client.post(reverse("studypath:save_mood_checkin"), json.dumps({"ask_mood": on}),
                                content_type="application/json")

    def test_toggle_saves(self):
        self.assertTrue(self.profile.ask_mood)  # default
        r = self.set_mood_checkin(False)
        self.assertEqual(r.json(), {"saved": True, "ask_mood": False})
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.ask_mood)
        self.set_mood_checkin(True)
        self.profile.refresh_from_db()
        self.assertTrue(self.profile.ask_mood)

    def test_log_page_shows_the_mood_question_only_when_on(self):
        page = self.client.get(reverse("studypath:log"))
        self.assertContains(page, "How are you feeling?")
        self.assertContains(page, 'id="mood-switch"')
        self.assertContains(page, 'type="radio" name="mood"')

        self.set_mood_checkin(False)
        page = self.client.get(reverse("studypath:log"))
        self.assertNotContains(page, 'id="mood-switch"')
        self.assertNotContains(page, 'type="radio" name="mood"')
        self.assertContains(page, "Mood check-ins are off.")

    def test_logging_with_it_off_saves_fine(self):
        self.set_mood_checkin(False)
        # Every weekday is a study day, so there's always a "current" session today regardless
        # of which day of the week the suite happens to run on.
        self.profile.weekly_availability = {str(d): 60 for d in range(7)}
        self.profile.save(update_fields=["weekly_availability"])
        weekly_plan.build_week_plan(self.user)
        plan = weekly_plan.active_plan(self.user)
        current = next(s for s in real_sessions.session_items(plan, timezone.localdate()) if s["status"] == "current")
        r = self.client.post(reverse("studypath:log_save"), json.dumps({
            "tasks": [current["id"]], "off_plan": False, "status": "done", "minutes": current["minutes"],
            "mood": None, "notes": "",
        }), content_type="application/json")
        self.assertEqual(r.json(), {"ok": True})
        log = StudyLog.objects.get(user=self.user, study_task_id=current["id"])
        self.assertIsNone(log.mood_rating)

    def test_pages_that_read_mood_rating_still_load(self):
        self.set_mood_checkin(False)
        StudyLog.objects.create(
            user=self.user, exam_section=self.profile.exam.sections.first(),
            actual_duration_minutes=20, mood_rating=None,
        )
        self.assertEqual(self.client.get(reverse("studypath:log")).status_code, 200)
        self.assertEqual(self.client.get(reverse("studypath:history")).status_code, 200)


class LogEditTests(AfterBaselineTestCase):
    """log_edit: changing what was logged today, and only today (studypath_ui/views.py)."""

    def setUp(self):
        super().setUp()
        self.finish_signup()
        self.section = Topic.objects.get(name="Algebra").exam_section
        self.today_log = StudyLog.objects.create(
            user=self.user, exam_section=self.section, actual_duration_minutes=20,
            mood_rating=3, notes_text="felt okay",
        )

    def edit(self, **body):
        return self.client.post(reverse("studypath:log_edit"), json.dumps(body), content_type="application/json")

    def test_updates_minutes_mood_and_notes(self):
        r = self.edit(logs=[{"id": self.today_log.id, "minutes": 45}], mood="confident", notes="Great session")
        self.assertEqual(r.status_code, 200)
        self.today_log.refresh_from_db()
        self.assertEqual(self.today_log.actual_duration_minutes, 45)
        self.assertEqual(self.today_log.mood_rating, 5)
        self.assertEqual(self.today_log.notes_text, "Great session")

    def test_cannot_edit_a_past_days_log(self):
        yesterday = StudyLog.objects.create(
            user=self.user, exam_section=self.section, actual_duration_minutes=10,
            completed_at=timezone.now() - timedelta(days=1),
        )
        r = self.edit(logs=[{"id": yesterday.id, "minutes": 99}])
        self.assertEqual(r.status_code, 400)
        yesterday.refresh_from_db()
        self.assertEqual(yesterday.actual_duration_minutes, 10)

    def test_rejects_minutes_outside_1_to_600(self):
        self.assertEqual(self.edit(logs=[{"id": self.today_log.id, "minutes": 0}]).status_code, 400)
        self.assertEqual(self.edit(logs=[{"id": self.today_log.id, "minutes": 601}]).status_code, 400)
        self.today_log.refresh_from_db()
        self.assertEqual(self.today_log.actual_duration_minutes, 20)

    def test_cannot_edit_someone_elses_log(self):
        other = User.objects.create_user(email="other-log@example.com", password="studypath123")
        StudyProfile.objects.create(
            user=other, exam=baseline.baseline_exam(), target_score=30, weekly_study_hours=6,
            exam_date=timezone.localdate() + timedelta(days=60), weekly_availability={"0": 60},
        )
        baseline.finish(baseline.start(other, baseline.baseline_exam(), "short"))
        give_pro(other)
        self.client.force_login(other)
        r = self.edit(logs=[{"id": self.today_log.id, "minutes": 45}])
        self.assertEqual(r.status_code, 400)
        self.today_log.refresh_from_db()
        self.assertEqual(self.today_log.actual_duration_minutes, 20)


class StreakTests(SimpleTestCase):
    """real_sessions.streak_from: the streak counter on the dashboard. Pure date math,
    so no database is needed."""

    TODAY = timezone.datetime(2026, 11, 25).date()  # a Wednesday

    def test_consecutive_studied_days_count_up(self):
        mon, tue, wed = self.TODAY - timedelta(days=2), self.TODAY - timedelta(days=1), self.TODAY
        days = real_sessions.streak_from({mon, tue, wed}, {mon, tue, wed}, self.TODAY)["days"]
        self.assertEqual(days, 3)

    def test_a_missed_planned_day_breaks_the_streak(self):
        mon, tue, wed = self.TODAY - timedelta(days=2), self.TODAY - timedelta(days=1), self.TODAY
        days = real_sessions.streak_from({mon, tue, wed}, {mon, wed}, self.TODAY)["days"]  # tue was planned, not studied
        self.assertEqual(days, 1)  # only today counts; tue breaks the chain back to mon

    def test_a_day_with_nothing_planned_is_a_rest_day_not_a_break(self):
        mon, wed = self.TODAY - timedelta(days=2), self.TODAY
        days = real_sessions.streak_from({mon, wed}, {mon, wed}, self.TODAY)["days"]  # tue has nothing planned
        self.assertEqual(days, 2)

    def test_today_in_progress_does_not_break_an_earlier_streak(self):
        mon = self.TODAY - timedelta(days=1)
        days = real_sessions.streak_from({mon}, {mon}, self.TODAY)["days"]  # nothing logged today yet
        self.assertEqual(days, 1)


class RealSessionsTests(AfterBaselineTestCase):
    """real_sessions.py: today's path locks everything after the first open task, and
    finishing one unlocks the next and logs the time (studypath_ui/real_sessions.py)."""

    def setUp(self):
        super().setUp()
        self.finish_signup()
        profile = StudyProfile.objects.get(user=self.user, is_active=True)
        today = timezone.localdate()
        StudyPlan.objects.filter(user=self.user, status=StudyPlan.Status.ACTIVE).update(
            status=StudyPlan.Status.ARCHIVED
        )
        self.plan = StudyPlan.objects.create(
            study_profile=profile, user=self.user, start_date=today, end_date=today + timedelta(days=6),
        )
        topic = Topic.objects.get(name="Algebra")
        self.first = StudyTask.objects.create(
            study_plan=self.plan, exam_section=topic.exam_section, topic=topic,
            scheduled_date=today, planned_duration_minutes=30, sequence_order=0,
        )
        self.second = StudyTask.objects.create(
            study_plan=self.plan, exam_section=topic.exam_section, topic=topic,
            scheduled_date=today, planned_duration_minutes=30, sequence_order=1,
        )

    def test_first_open_task_is_current_the_rest_are_locked(self):
        items = real_sessions.session_items(self.plan, timezone.localdate())
        self.assertEqual([(i["id"], i["status"]) for i in items],
                         [(self.first.id, "current"), (self.second.id, "locked")])

    def test_finishing_a_session_unlocks_the_next_one_and_writes_a_log(self):
        self.assertEqual(self.client.post(reverse("studypath:session_start", args=[self.first.id])).status_code, 200)
        r = self.client.post(reverse("studypath:session_complete", args=[self.first.id]),
                             json.dumps({"seconds": 600, "finished": True}), content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.first.refresh_from_db()
        self.assertEqual(self.first.status, "completed")
        self.assertTrue(StudyLog.objects.filter(user=self.user, study_task=self.first).exists())
        items = real_sessions.session_items(self.plan, timezone.localdate())
        self.assertEqual(next(i for i in items if i["id"] == self.second.id)["status"], "current")

    def test_the_locked_session_cannot_be_started(self):
        r = self.client.post(reverse("studypath:session_start", args=[self.second.id]))
        self.assertEqual(r.status_code, 403)

    def test_a_merged_60_minute_session_gets_10_questions_not_5(self):
        self.first.planned_duration_minutes = 60
        self.first.save(update_fields=["planned_duration_minutes"])
        r = self.client.post(reverse("studypath:session_start", args=[self.first.id]))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.json()["session"]["questions"]), 10)


class FeedbackTests(AfterBaselineTestCase):
    """Profile's Help and feedback form (not paywalled: login is enough)."""

    def send(self, **body):
        return self.client.post(reverse("studypath:feedback_send"), json.dumps(body), content_type="application/json")

    def test_saves_feedback_for_the_logged_in_user(self):
        r = self.send(topic="An idea or feedback", message="Add a dark mode for the chat popup.")
        self.assertEqual(r.status_code, 200)
        msg = SupportMessage.objects.get(user=self.user)
        self.assertEqual(msg.subject, "An idea or feedback")
        self.assertEqual(msg.message, "Add a dark mode for the chat popup.")
        self.assertEqual(msg.status, SupportMessage.Status.OPEN)

    def test_rejects_an_empty_message(self):
        r = self.send(topic="An idea or feedback", message="   ")
        self.assertEqual(r.status_code, 400)
        self.assertFalse(SupportMessage.objects.exists())

    def test_rejects_an_unknown_topic(self):
        r = self.send(topic="Something I made up", message="Hello")
        self.assertEqual(r.status_code, 400)
        self.assertFalse(SupportMessage.objects.exists())

    def test_requires_login(self):
        self.client.logout()
        url = reverse("studypath:feedback_send")
        r = self.client.post(url, json.dumps({"topic": "An idea or feedback", "message": "Hello"}),
                             content_type="application/json")
        self.assertRedirects(r, reverse("login") + "?next=" + url, fetch_redirect_response=False)
        self.assertFalse(SupportMessage.objects.exists())

    def test_student_sees_their_own_past_messages_newest_first(self):
        first = SupportMessage.objects.create(
            user=self.user, subject="An idea or feedback", message="First message."
        )
        first.created_at = timezone.now() - timedelta(minutes=5)
        first.save(update_fields=["created_at"])
        SupportMessage.objects.create(user=self.user, subject="Something is not working", message="Second message.")

        page = self.client.get(reverse("studypath:profile"))
        self.assertContains(page, "Your past messages")
        self.assertContains(page, "First message.")
        self.assertContains(page, "Second message.")
        self.assertEqual([m.message for m in page.context["past_messages"]], ["Second message.", "First message."])

    def test_never_shows_another_students_messages(self):
        other = User.objects.create_user(email="otherfeedback@example.com", password="studypath123")
        SupportMessage.objects.create(user=other, subject="An idea or feedback", message="Someone else's secret.")

        page = self.client.get(reverse("studypath:profile"))
        self.assertNotContains(page, "Someone else's secret.")
        self.assertEqual(list(page.context["past_messages"]), [])

    def test_empty_state_when_no_messages_sent(self):
        page = self.client.get(reverse("studypath:profile"))
        self.assertContains(page, "You haven't sent any messages yet.")


class TemplateCommentTests(SimpleTestCase):
    """Django's {# ... #} comment tag only comments out its own line: anything after the first
    newline inside one prints as literal page text instead of being hidden. {% comment %} ...
    {% endcomment %} has no such limit, so use that for anything longer than one line."""

    def test_every_hash_comment_closes_on_the_same_line(self):
        templates_dir = pathlib.Path(__file__).resolve().parent / "templates"
        offenders = []
        for path in sorted(templates_dir.rglob("*.html")):
            text = path.read_text(encoding="utf-8")
            pos = 0
            while True:
                start = text.find("{#", pos)
                if start == -1:
                    break
                end = text.find("#}", start + 2)
                line = text.count("\n", 0, start) + 1
                rel = path.relative_to(templates_dir)
                if end == -1:
                    offenders.append(f"{rel}:{line}: {{# is never closed with #}}")
                    break
                if "\n" in text[start:end]:
                    offenders.append(f"{rel}:{line}: {{# ... #}} spans multiple lines (use {{% comment %}})")
                pos = end + 2
        self.assertEqual(offenders, [])
