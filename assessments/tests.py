import io
import json
import re
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from django.utils import timezone

from catalog.models import Question, Topic
from planning import weekly_plan
from planning.models import StudyPlan, StudyProfile
from progress import score_history
from progress.models import PracticeScore
from studypath_ui.tests import give_pro

from . import baseline, practice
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
        # Full ACT counts, or the whole section when the bank is smaller. With 50 questions in each
        # section: all 50 English, 45 of the 50 Math, 36 of the 50 Reading, 40 of the 50 Science.
        self.assertEqual([s["questions"] for s in standard["sections"]], [50, 45, 36, 40])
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
        self.assertEqual(short["English"]["questions"], 4)  # a bigger bank doesn't grow the short exam

    def test_short_exam_is_at_most_15_split_evenly(self):
        short = baseline.plan(baseline.baseline_exam(), "short")
        self.assertEqual(short["questions"], baseline.SHORT_MAX_QUESTIONS)
        counts = [s["questions"] for s in short["sections"]]
        self.assertEqual(len(counts), 4)
        self.assertLessEqual(max(counts) - min(counts), 1)  # 4, 4, 4, 3

    def test_questions_are_spread_evenly_over_topics(self):
        exam = baseline.baseline_exam()
        math = exam.sections.get(name="Math")
        # Make one topic much bigger than the rest: an even spread must not follow the bank's skew.
        big = math.topics.create(name="Big topic")
        for n in range(40):
            q = math.questions.create(prompt_text=f"Big {n}", topic=big)
            q.choices.create(choice_text="a", is_correct=True, display_order=0)
        topics = math.questions.filter(is_active=True).values_list("topic_id", flat=True).distinct().count()
        for _ in range(5):
            picked = baseline._pick(math, topics)  # the seeded Geometry topic has only 1 question
            per_topic = {}
            for topic_id in math.questions.filter(id__in=picked).values_list("topic_id", flat=True):
                per_topic[topic_id] = per_topic.get(topic_id, 0) + 1
            self.assertEqual(len(picked), len(set(picked)))
            self.assertEqual(set(per_topic.values()), {1}, per_topic)  # one from every topic, big one included

    def test_small_topics_running_out_are_filled_from_others(self):
        math = baseline.baseline_exam().sections.get(name="Math")
        total = math.questions.filter(is_active=True).count()
        self.assertEqual(sorted(baseline._pick(math, total)),
                         sorted(math.questions.filter(is_active=True).values_list("id", flat=True)))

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
        self.assertRedirects(response, reverse("studypath:baseline_results", args=[attempt.id]),
                             fetch_redirect_response=False)
        attempt.refresh_from_db()
        result = baseline.results(attempt)
        asked = {s["name"]: s["questions"] for s in baseline.plan(attempt.exam, "standard")["sections"]}
        right = asked["English"] + asked["Math"]
        self.assertEqual(result["correct"], right)
        scaled = {s["name"]: s["scaled"] for s in result["sections"]}
        self.assertEqual(scaled, {"English": 36, "Math": 36, "Reading": 1, "Science": 1})
        self.assertEqual(attempt.score, 24)  # (36 + 36 + 1) / 3 = 24.33: Science is excluded from the composite
        # Finished students who haven't paid land on the payment page, not the baseline again.
        self.assertRedirects(self.client.get(reverse("studypath:dashboard")),
                             reverse("studypath:payment"))

        # Scores are saved: whole exam, each section, each topic.
        scores = PracticeScore.objects.filter(test_attempt=attempt)
        whole = scores.get(exam_section__isnull=True)
        self.assertEqual((whole.score, whole.max_score), (right, sum(asked.values())))
        section = {s.exam_section.name: s.percentage for s in scores.filter(exam_section__isnull=False, topic__isnull=True)}
        self.assertEqual(section, {"English": 100, "Math": 100, "Reading": 0, "Science": 0})
        topic = {t.topic.name: (t.exam_section.name, int(t.score), int(t.max_score), t.percentage)
                 for t in scores.filter(topic__isnull=False)}
        self.assertEqual(len(topic), 14)
        self.assertEqual(topic["Grammar and usage"], ("English", 21, 21, 100))  # all 50 English asked
        # Science asks 40 of 50: every Experimental design (6) and Conflicting viewpoints (9) question,
        # and the other 25 from Data interpretation, since topics are spread as evenly as possible.
        self.assertEqual(topic["Experimental design"], ("Science", 0, 6, 0))
        self.assertEqual(topic["Conflicting viewpoints"], ("Science", 0, 9, 0))
        self.assertEqual(topic["Data interpretation"], ("Science", 0, 25, 0))
        give_pro(self.user)
        page = self.client.get(reverse("studypath:baseline_results", args=[attempt.id]))
        self.assertContains(page, "Grammar and usage <b>100%</b>", html=False)

        # Finishing built this week's plan, with Reading and Science (all wrong) getting the most time.
        plan = StudyPlan.objects.get(user=self.user, status=StudyPlan.Status.ACTIVE)
        minutes = {}
        for t in plan.tasks.select_related("exam_section"):
            minutes[t.exam_section.name] = minutes.get(t.exam_section.name, 0) + t.planned_duration_minutes
        self.assertEqual(sum(minutes.values()), 360)
        self.assertGreater(min(minutes["Reading"], minutes["Science"]), max(minutes["English"], minutes["Math"]))
        # The plan screen (moved here from onboarding) uses this exam and the real plan.
        self.assertContains(page, "Your ACT plan is ready!")
        overview = page.context["overview"]
        self.assertEqual(sum(s["minutes"] for s in overview["sections"]), 360)
        by_name = {s["name"]: s for s in overview["sections"]}
        self.assertEqual((by_name["English"]["correct"], by_name["English"]["total"]), (asked["English"], asked["English"]))
        # Reading and Science are both all wrong and weighted the same, so they tie for the most time,
        # and a tie has no single biggest focus (weekly_plan.plan_overview).
        self.assertEqual(by_name["Reading"]["minutes"], by_name["Science"]["minutes"])
        self.assertIsNone(overview["focus"])
        self.assertEqual(sum(s["focus"] for s in overview["sections"]), 0)
        self.assertEqual(overview["weakest"]["name"], result["weakest"]["name"])
        self.assertNotContains(page, "Biggest focus")  # no label on a tie
        self.assertContains(page, "Your first week")

    def test_composite_excludes_science_even_when_all_four_sections_are_taken(self):
        """The real ACT's composite is English, Math and Reading only (see the dashboard's ACT
        Info popup); Science gets its own score but never moves it."""
        attempt = baseline.start(self.user, baseline.baseline_exam(), "short")
        # Every non-Science question right, every Science question wrong, so a composite that
        # still averaged Science in would visibly differ from one that doesn't.
        for r in attempt.responses.select_related("question__exam_section"):
            if r.question.exam_section.name != "Science":
                baseline.save_answer(attempt, r.question_id, r.question.choices.get(is_correct=True).id)
        baseline.finish(attempt)
        attempt.refresh_from_db()
        result = baseline.results(attempt)
        scaled = {s["name"]: s["scaled"] for s in result["sections"]}
        self.assertIn("Science", scaled)  # Science still gets its own score...
        self.assertLess(scaled["Science"], scaled["English"])  # ...and it's the low one, so it would show if included
        non_science = [s["scaled"] for s in result["sections"] if s["name"] != "Science"]
        self.assertEqual(result["composite"], int(sum(non_science) / len(non_science) + 0.5))
        self.assertEqual(attempt.score, result["composite"])  # the saved score matches, same as always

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
        self.assertRedirects(r, reverse("studypath:baseline_results", args=[attempt.id]),
                             fetch_redirect_response=False)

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

    def test_questions_sharing_a_passage_stay_together_and_show_it(self):
        attempt = self.start("standard")
        data = self.exam_data(attempt)
        order = [q["passage"] for q in data["questions"] if q["section"] == "Science"]
        for passage in set(order) - {None}:  # each passage's questions form one unbroken block
            spots = [i for i, p in enumerate(order) if p == passage]
            self.assertEqual(spots, list(range(spots[0], spots[-1] + 1)))
        self.assertEqual({str(p) for p in order if p}, set(data["passages"]))
        first = next(q for q in data["questions"] if q["passage"])
        self.assertTrue(data["passages"][str(first["passage"])]["title"].startswith("Passage"))
        self.assertIn("<table>", "".join(p["content"] for p in data["passages"].values()))



class PracticeDrillTests(TestCase):
    """assessments/practice.py: the drill menu, picking questions, grading and saving scores."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_act", stdout=io.StringIO())
        cls.exam = baseline.baseline_exam()
        cls.user = User.objects.create_user(email="drills@example.com", password="studypath123")
        StudyProfile.objects.create(
            user=cls.user, exam=cls.exam, target_score=30, weekly_study_hours=6,
            exam_date=timezone.localdate() + timedelta(days=60),
            weekly_availability={"0": 120, "2": 120, "4": 60, "5": 120},
        )
        # A standard baseline with every Math question right and everything else blank.
        attempt = baseline.start(cls.user, cls.exam, "standard")
        for q in baseline.questions_for(attempt):
            if q["section"] == "Math":
                right = attempt.responses.get(question_id=q["id"]).question.choices.get(is_correct=True)
                baseline.save_answer(attempt, q["id"], right.id)
        baseline.finish(attempt)
        cls.topics = {t.name: t for t in Topic.objects.filter(exam_section__exam=cls.exam)}

    def drill(self, topic_name, **kw):
        return practice.start_drill(self.user, self.topics[topic_name], **kw)

    def answer_all(self, attempt, correct=True):
        for r in attempt.responses.select_related("question"):
            choice = r.question.choices.get(is_correct=correct) if correct else r.question.choices.filter(is_correct=False).first()
            practice.answer(attempt, r.question_id, choice.id)

    def test_menu_lists_sections_in_order_with_weakest_topics_first(self):
        menu = practice.drill_menu(self.user, self.exam)
        self.assertEqual([s["section"] for s in menu], ["English", "Math", "Reading", "Science"])
        math = {d["name"]: d["percent"] for d in menu[1]["drills"]}
        self.assertEqual(set(math.values()), {100})  # all Math right on the baseline
        for section in menu:
            percents = [d["percent"] for d in section["drills"] if d["percent"] is not None]
            self.assertEqual(percents, sorted(percents))
            self.assertTrue(all(d["available"] > 0 for d in section["drills"]))

    def test_untested_topics_come_last_and_other_students_dont_count(self):
        other = User.objects.create_user(email="other-drills@example.com", password="studypath123")
        menu = practice.drill_menu(other, self.exam)
        self.assertTrue(all(d["percent"] is None and d["total"] == 0 for s in menu for d in s["drills"]))
        self.assertIsNone(practice.recommended(menu)["percent"])
        self.assertEqual(practice.recommended(practice.drill_menu(self.user, self.exam))["percent"], 0)

    def test_drill_is_untimed_and_from_one_topic(self):
        attempt = self.drill("Algebra")
        self.assertEqual((attempt.attempt_type, attempt.time_limit_seconds), (TestAttempt.AttemptType.SAMPLE_SET, None))
        topics = list(attempt.responses.values_list("question__topic__name", flat=True))
        self.assertEqual(topics, ["Algebra"] * practice.DRILL_SIZE)
        self.assertEqual(attempt.question_count, practice.DRILL_SIZE)

    def test_next_drill_avoids_recent_questions(self):
        first = set(self.drill("Algebra").responses.values_list("question_id", flat=True))
        second = set(self.drill("Algebra").responses.values_list("question_id", flat=True))
        self.assertFalse(first & second)  # 16 Algebra questions, so 10 fresh ones are available

    def test_small_and_empty_topics(self):
        small = self.topics["Algebra"].exam_section.topics.create(name="Just one")
        q = small.exam_section.questions.create(prompt_text="Only question", topic=small)
        q.choices.create(choice_text="a", is_correct=True, display_order=0)
        self.assertEqual(practice.start_drill(self.user, small).question_count, 1)  # fewer than DRILL_SIZE
        empty = self.topics["Algebra"].exam_section.topics.create(name="Nothing here")
        self.assertIsNone(practice.start_drill(self.user, empty))

    def test_passage_questions_stay_together(self):
        for _ in range(5):
            order = list(self.drill("Data interpretation").responses.order_by("id").values_list("question__passage_id", flat=True))
            for passage in set(order) - {None}:
                spots = [i for i, p in enumerate(order) if p == passage]
                self.assertEqual(spots, list(range(spots[0], spots[-1] + 1)))

    def test_answer_gives_feedback_and_cannot_be_changed(self):
        attempt = self.drill("Geometry")
        response = attempt.responses.select_related("question").first()
        right = response.question.choices.get(is_correct=True)
        wrong = response.question.choices.filter(is_correct=False).first()
        result = practice.answer(attempt, response.question_id, wrong.id)
        self.assertEqual(result, {"correct": False, "correct_choice_id": right.id, "explanation": response.question.explanation})
        # Now that the answer is known, picking it doesn't change the result.
        self.assertFalse(practice.answer(attempt, response.question_id, right.id)["correct"])
        response.refresh_from_db()
        self.assertEqual(response.selected_answer_choice_id, wrong.id)

    def test_answer_rejects_questions_and_choices_from_elsewhere(self):
        attempt = self.drill("Geometry")
        response = attempt.responses.first()
        outside = Question.objects.exclude(id__in=attempt.responses.values("question_id")).first()
        self.assertIsNone(practice.answer(attempt, outside.id, outside.choices.first().id))
        self.assertIsNone(practice.answer(attempt, response.question_id, outside.choices.first().id))

    def test_finish_saves_drill_scores_once(self):
        attempt = self.drill("Geometry")
        self.answer_all(attempt)
        self.assertEqual(practice.finish(attempt), {"correct": 5, "total": 5, "percent": 100})
        practice.finish(attempt)
        rows = PracticeScore.objects.filter(test_attempt=attempt)
        self.assertEqual(rows.count(), 3)  # whole drill, its section, its topic
        self.assertEqual(set(rows.values_list("source", flat=True)), {PracticeScore.Source.SAMPLE_SET})
        self.assertEqual(rows.get(topic__isnull=False).topic.name, "Geometry")

    def test_drills_move_topic_accuracy_but_not_the_plan(self):
        before = list(weekly_plan.pooled_scores(self.user, self.exam))
        inference = lambda: next(d for d in practice.drill_menu(self.user, self.exam)[2]["drills"] if d["name"] == "Inference")
        start = inference()  # all wrong on the baseline (Reading was left blank)
        attempt = self.drill("Inference")
        self.answer_all(attempt)
        practice.finish(attempt)
        # The plan still reads the baseline (and any timed tests), not the drill.
        self.assertEqual(list(weekly_plan.pooled_scores(self.user, self.exam)), before)
        # But the menu counts it: the drill's questions, all right, are added to the baseline's.
        n = attempt.question_count
        after = inference()
        self.assertEqual((start["correct"], after["correct"], after["total"]), (0, n, start["total"] + n))
        self.assertEqual(after["percent"], round(100 * n / (start["total"] + n)))
        # And Test scores lists only the baseline as a test, while weakest topics include drills.
        h = score_history.history(self.user)
        self.assertEqual(len(h["tests"]), 1)
        self.assertNotIn("Inference", [t["name"] for t in h["weakest"] if t["percent"] == 0])


class WithoutScienceTests(TestCase):
    """Students who choose the ACT without Science get no Science anywhere."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_act", stdout=io.StringIO())
        cls.exam = baseline.baseline_exam()
        cls.user = User.objects.create_user(email="no-science@example.com", password="studypath123")
        cls.profile = StudyProfile.objects.create(
            user=cls.user, exam=cls.exam, target_score=30, weekly_study_hours=6, include_science=False,
            exam_date=timezone.localdate() + timedelta(days=60),
            weekly_availability={"0": 120, "2": 120, "4": 60, "5": 120},
        )
        cls.science = cls.exam.sections.get(name="Science")

    def test_baseline_has_no_science(self):
        standard = baseline.plan(self.exam, "standard", self.user)
        self.assertEqual([s["name"] for s in standard["sections"]], ["English", "Math", "Reading"])
        short = baseline.plan(self.exam, "short", self.user)
        self.assertEqual([s["questions"] for s in short["sections"]], [5, 5, 5])  # 15 over 3 sections
        attempt = baseline.start(self.user, self.exam, "standard")
        self.assertFalse(attempt.responses.filter(question__exam_section=self.science).exists())
        self.assertEqual(attempt.question_count, standard["questions"])

    def test_students_with_science_still_get_it(self):
        other = User.objects.create_user(email="with-science@example.com", password="studypath123")
        names = [s["name"] for s in baseline.plan(self.exam, "standard", other)["sections"]]
        self.assertIn("Science", names)

    def test_plan_gives_no_time_to_science(self):
        attempt = baseline.start(self.user, self.exam, "short")
        baseline.finish(attempt)  # builds the week
        plan = weekly_plan.active_plan(self.user)
        self.assertTrue(plan.tasks.exists())
        self.assertFalse(plan.tasks.filter(exam_section=self.science).exists())

    def test_science_off_ignores_science_even_from_a_timed_test(self):
        # A Science score can exist in the pool (e.g. from before the student turned it off); the
        # plan itself must still ignore it, the same as it already ignores it on the baseline.
        attempt = TestAttempt.objects.create(user=self.user, exam=self.exam, attempt_type=baseline.PRACTICE_TEST,
                                             question_count=8, time_limit_seconds=60, completed_at=timezone.now())
        PracticeScore.objects.create(user=self.user, exam_section=self.science, score=8, max_score=8, test_attempt=attempt)
        pooled_science = [s for s in weekly_plan.pooled_scores(self.user, self.exam) if s.exam_section_id == self.science.id]
        self.assertTrue(pooled_science)  # the row is really in the pool...
        plan = weekly_plan.build_week_plan(self.user)
        self.assertFalse(plan.tasks.filter(exam_section=self.science).exists())  # ...but the plan still ignores it

    def test_composite_is_unaffected_when_science_is_off(self):
        attempt = baseline.start(self.user, self.exam, "short")
        responses = list(attempt.responses.select_related("question"))
        for r in responses[:2]:  # a couple right, not a clean sweep, so the average isn't trivial
            baseline.save_answer(attempt, r.question_id, r.question.choices.get(is_correct=True).id)
        baseline.finish(attempt)
        attempt.refresh_from_db()
        result = baseline.results(attempt)
        self.assertEqual({s["name"] for s in result["sections"]}, {"English", "Math", "Reading"})
        # No Science section exists to exclude, so this is exactly the plain average, as before.
        self.assertEqual(result["composite"],
                          int(sum(s["scaled"] for s in result["sections"]) / len(result["sections"]) + 0.5))
        self.assertEqual(attempt.score, result["composite"])

    def test_drills_leave_out_science(self):
        menu = practice.drill_menu(self.user, self.exam)
        self.assertEqual([s["section"] for s in menu], ["English", "Math", "Reading"])
        science_topic = self.science.topics.first()
        self.assertIsNone(practice.start_drill(self.user, science_topic))
