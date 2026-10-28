import io
import json
import re
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from django.utils import timezone

from planning.models import StudyPlan, StudyProfile
from progress.models import PracticeScore

from . import baseline
from .models import TestAttempt

User = get_user_model()


class BaselineExamTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_act", stdout=io.StringIO())
        cls.user = User.objects.create_user(email="new@example.com", password="studypath123")
        # Onboarding comes first, so the student already has a study profile.
        StudyProfile.objects.create(
            user=cls.user, exam=baseline.baseline_exam(), target_score=30, weekly_study_hours=6,
            exam_date=timezone.localdate() + timedelta(days=60),
            weekly_availability={"0": 120, "2": 120, "4": 60, "5": 120},
        )

    def setUp(self):
        self.client.force_login(self.user)

    def start(self, length):
        response = self.client.post(reverse("studypath:baseline"), {"length": length})
        attempt = TestAttempt.objects.get(user=self.user)
        self.assertRedirects(response, reverse("studypath:baseline_exam", args=[attempt.id]))
        return attempt

    def exam_data(self, attempt):
        page = self.client.get(reverse("studypath:baseline_exam", args=[attempt.id])).content.decode()
        raw = re.search(r'<script id="baseline-data" type="application/json">(.*?)</script>', page, re.S).group(1)
        return json.loads(raw)

    def test_new_student_is_sent_to_the_baseline(self):
        response = self.client.post(reverse("login"), {"email": "new@example.com", "password": "studypath123"}, follow=True)
        self.assertEqual(response.redirect_chain[-1][0], reverse("studypath:baseline"))
        self.assertContains(response, "Standard length")
        self.assertContains(response, "Shortened")

    def test_short_exam_is_smaller_and_quicker(self):
        exam = baseline.baseline_exam()
        standard = baseline.plan(exam, "standard")
        short = baseline.plan(exam, "short")
        self.assertEqual(standard["questions"], 32)  # all 8 seeded questions in each section
        self.assertLess(short["questions"], standard["questions"])
        self.assertLess(short["seconds"], standard["seconds"])

    def test_full_bank_uses_full_act_counts(self):
        exam = baseline.baseline_exam()
        english = exam.sections.get(name="English")
        for n in range(60):
            q = english.questions.create(prompt_text=f"Extra {n}")
            q.choices.create(choice_text="a", is_correct=True, display_order=0)
        standard = {s["name"]: s for s in baseline.plan(exam, "standard")["sections"]}
        short = {s["name"]: s for s in baseline.plan(exam, "short")["sections"]}
        self.assertEqual((standard["English"]["questions"], standard["English"]["minutes"]), (50, 35))
        self.assertEqual(short["English"]["questions"], 17)

    def test_exam_page_never_includes_answers(self):
        attempt = self.start("short")
        data = self.exam_data(attempt)
        self.assertEqual(len(data["questions"]), attempt.question_count)
        for q in data["questions"]:
            for c in q["choices"]:
                self.assertEqual(set(c), {"id", "text"})

    def test_answers_are_saved_graded_and_scored(self):
        attempt = self.start("standard")
        data = self.exam_data(attempt)
        url = reverse("studypath:baseline_answer", args=[attempt.id])
        correct_ids = {}
        for q in data["questions"]:
            correct_ids[q["id"]] = next(c.id for c in attempt.responses.get(question_id=q["id"]).question.choices.all() if c.is_correct)
        # Answer every English and Math question correctly through the API, leave the rest blank.
        for q in data["questions"]:
            if q["section"] in ("English", "Math"):
                r = self.client.post(url, {"question_id": q["id"], "choice_id": correct_ids[q["id"]]}, content_type="application/json")
                self.assertEqual(r.json(), {"saved": True})
        response = self.client.post(reverse("studypath:baseline_finish", args=[attempt.id]), {"answers": "{}"})
        self.assertRedirects(response, reverse("studypath:baseline_results", args=[attempt.id]))
        attempt.refresh_from_db()
        result = baseline.results(attempt)
        self.assertEqual(result["correct"], 16)
        scaled = {s["name"]: s["scaled"] for s in result["sections"]}
        self.assertEqual(scaled, {"English": 36, "Math": 36, "Reading": 1, "Science": 1})
        self.assertEqual(attempt.score, 19)  # (36 + 36 + 1 + 1) / 4 = 18.5, rounded up
        # Finished students go straight to the dashboard from now on.
        self.assertEqual(self.client.get(reverse("studypath:dashboard")).status_code, 200)

        # Scores are saved: whole exam, each section, each topic.
        scores = PracticeScore.objects.filter(test_attempt=attempt)
        whole = scores.get(exam_section__isnull=True)
        self.assertEqual((whole.score, whole.max_score), (16, 32))
        section = {s.exam_section.name: s.percentage for s in scores.filter(exam_section__isnull=False, topic__isnull=True)}
        self.assertEqual(section, {"English": 100, "Math": 100, "Reading": 0, "Science": 0})
        topic = {t.topic.name: (t.exam_section.name, int(t.score), int(t.max_score), t.percentage)
                 for t in scores.filter(topic__isnull=False)}
        self.assertEqual(len(topic), 14)
        self.assertEqual(topic["Grammar and usage"], ("English", 4, 4, 100))
        self.assertEqual(topic["Data interpretation"], ("Science", 0, 5, 0))
        page = self.client.get(reverse("studypath:baseline_results", args=[attempt.id]))
        self.assertContains(page, "Grammar and usage <b>100%</b>", html=False)

        # Finishing built this week's plan, with Reading and Science (all wrong) getting the most time.
        plan = StudyPlan.objects.get(user=self.user, status=StudyPlan.Status.ACTIVE)
        minutes = {}
        for t in plan.tasks.select_related("exam_section"):
            minutes[t.exam_section.name] = minutes.get(t.exam_section.name, 0) + t.planned_duration_minutes
        self.assertEqual(sum(minutes.values()), 360)
        self.assertGreater(min(minutes["Reading"], minutes["Science"]), max(minutes["English"], minutes["Math"]))
        self.assertContains(page, "Your study plan for this week")

    def test_finishing_twice_saves_scores_once(self):
        attempt = self.start("short")
        url = reverse("studypath:baseline_finish", args=[attempt.id])
        self.client.post(url, {"answers": "{}"})
        count = PracticeScore.objects.filter(test_attempt=attempt).count()
        self.client.post(url, {"answers": "{}"})
        self.assertGreater(count, 1)
        self.assertEqual(PracticeScore.objects.filter(test_attempt=attempt).count(), count)

    def test_finish_form_answers_count(self):
        attempt = self.start("short")
        first = attempt.responses.order_by("id").first()
        right = first.question.choices.get(is_correct=True)
        self.client.post(reverse("studypath:baseline_finish", args=[attempt.id]),
                         {"answers": json.dumps({str(first.question_id): right.id})})
        first.refresh_from_db()
        self.assertTrue(first.is_correct)

    def test_choice_from_another_question_is_rejected(self):
        attempt = self.start("short")
        a, b = attempt.responses.order_by("id")[:2]
        other_choice = b.question.choices.first()
        r = self.client.post(reverse("studypath:baseline_answer", args=[attempt.id]),
                             {"question_id": a.question_id, "choice_id": other_choice.id}, content_type="application/json")
        self.assertEqual(r.status_code, 404)

    def test_time_runs_out(self):
        attempt = self.start("short")
        attempt.started_at -= timedelta(seconds=attempt.time_limit_seconds + baseline.GRACE_SECONDS + 1)
        attempt.save()
        q = attempt.responses.first()
        r = self.client.post(reverse("studypath:baseline_answer", args=[attempt.id]),
                             {"question_id": q.question_id, "choice_id": q.question.choices.first().id}, content_type="application/json")
        self.assertEqual(r.status_code, 409)
        # Opening the exam again grades it and shows the results.
        r = self.client.get(reverse("studypath:baseline_exam", args=[attempt.id]))
        self.assertRedirects(r, reverse("studypath:baseline_results", args=[attempt.id]))

    def test_resume_instead_of_starting_twice(self):
        attempt = self.start("short")
        self.assertContains(self.client.get(reverse("studypath:baseline")), "Resume exam")
        self.client.post(reverse("studypath:baseline"), {"length": "standard"})
        self.assertEqual(TestAttempt.objects.filter(user=self.user).count(), 1)
        self.assertEqual(TestAttempt.objects.get(user=self.user).id, attempt.id)

    def test_cannot_open_someone_elses_exam(self):
        attempt = self.start("short")
        other = User.objects.create_user(email="other@example.com", password="x" * 10)
        self.client.force_login(other)
        self.assertEqual(self.client.get(reverse("studypath:baseline_exam", args=[attempt.id])).status_code, 404)

    def test_login_required(self):
        self.client.logout()
        r = self.client.get(reverse("studypath:baseline"))
        self.assertRedirects(r, reverse("login") + "?next=" + reverse("studypath:baseline"), fetch_redirect_response=False)
