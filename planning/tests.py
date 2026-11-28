import io
from collections import Counter, defaultdict
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from catalog.models import Exam
from progress.models import PracticeScore

from . import weekly_plan as wp
from .models import StudyPlan, StudyProfile

User = get_user_model()
MONDAY = date(2026, 11, 2)


def act(english=(6, 8), math=(2, 8), reading=(7, 8), science=(5, 8), math_topics=()):
    return [
        wp.SectionInput("English", 25, *english),
        wp.SectionInput("Math", 25, *math, topics=math_topics),
        wp.SectionInput("Reading", 25, *reading),
        wp.SectionInput("Science", 25, *science),
    ]


class RuleTests(SimpleTestCase):
    def test_weaker_sections_get_bigger_shares(self):
        shares = wp.section_shares(act())
        self.assertAlmostEqual(sum(shares.values()), 1)
        self.assertEqual(max(shares, key=shares.get), "Math")       # 2 of 8
        self.assertEqual(min(shares, key=shares.get), "Reading")    # 7 of 8
        self.assertGreater(shares["Science"], shares["English"])

    def test_every_section_keeps_a_minimum(self):
        shares = wp.section_shares(act(english=(8, 8), reading=(8, 8), science=(8, 8), math=(0, 8)))
        self.assertTrue(all(s >= wp.MIN_SHARE for s in shares.values()))

    def test_no_scores_splits_by_exam_weight(self):
        shares = wp.section_shares([wp.SectionInput("A", 60), wp.SectionInput("B", 20)])
        self.assertGreater(shares["A"], shares["B"])

    def test_apportion_adds_up_exactly(self):
        for count in range(0, 25):
            parts = wp.apportion({"a": 0.5, "b": 0.3, "c": 0.2}, count, minimum=1)
            self.assertEqual(sum(parts.values()), count)
        self.assertEqual(wp.apportion({"a": 0.9, "b": 0.1}, 10, minimum=1)["b"], 1)

    def test_weak_topics_get_more_blocks(self):
        section = wp.SectionInput("Math", 25, 3, 8, topics=(
            wp.TopicInput("Algebra", 2, 2), wp.TopicInput("Geometry", 0, 3), wp.TopicInput("Stats", 1, 3)))
        counts = Counter(wp.topic_sequence(section, 6))
        self.assertEqual(sum(counts.values()), 6)
        self.assertGreater(counts["Geometry"], counts["Algebra"])
        self.assertEqual(wp.topic_sequence(section, 6)[0], "Geometry")

    def test_study_days_respect_availability_test_day_and_exam_date(self):
        free = {0: 60, 2: 60, 4: 90, 5: 120}   # Mon, Wed, Fri, Sat
        days = wp.study_days(MONDAY, free, practice_test_weekday=5)
        self.assertEqual([d.weekday() for d, _ in days], [0, 2, 4])
        days = wp.study_days(MONDAY, free, exam_date=MONDAY + timedelta(days=4))
        self.assertEqual([d.weekday() for d, _ in days], [0, 2])
        # The test day is used when it's the only free day.
        self.assertEqual(len(wp.study_days(MONDAY, {5: 120}, practice_test_weekday=5)), 1)


class PlanWeekTests(SimpleTestCase):
    def plan(self, sections=None, weekly=360, free=None):
        free = free or {0: 90, 1: 60, 2: 90, 3: 60, 4: 60, 5: 120}
        return wp.plan_week(sections or act(), weekly, wp.study_days(MONDAY, free))

    def test_uses_the_whole_weekly_goal(self):
        sessions = self.plan()
        self.assertEqual(sum(s.minutes for s in sessions), 360)

    def test_weakest_section_gets_the_most_time(self):
        minutes = Counter()
        for s in self.plan():
            minutes[s.section] += s.minutes
        self.assertEqual(minutes.most_common(1)[0][0], "Math")
        self.assertEqual(set(minutes), {"English", "Math", "Reading", "Science"})

    def test_no_day_goes_over_its_free_time(self):
        free = {0: 90, 1: 60, 2: 90, 3: 60, 4: 60, 5: 120}
        used = defaultdict(int)
        for s in self.plan(free=free):
            used[s.day] += s.minutes
        for day, minutes in used.items():
            self.assertLessEqual(minutes, free[day.weekday()])

    def test_less_free_time_than_the_goal_fills_what_there_is(self):
        sessions = self.plan(weekly=600, free={0: 60, 2: 60})
        self.assertEqual(sum(s.minutes for s in sessions), 120)

    def test_sections_are_spread_over_the_week(self):
        days_with_math = {s.day for s in self.plan() if s.section == "Math"}
        self.assertGreaterEqual(len(days_with_math), 3)

    def test_weakest_section_comes_first_each_day(self):
        sessions = self.plan()
        shares = wp.section_shares(act())
        for day in {s.day for s in sessions}:
            todays = sorted((s for s in sessions if s.day == day), key=lambda s: s.order)
            self.assertEqual([s.order for s in todays], list(range(len(todays))))
            self.assertEqual(todays, sorted(todays, key=lambda s: -shares[s.section]))

    def test_sessions_name_the_weak_topics(self):
        topics = (wp.TopicInput("Algebra", 2, 2), wp.TopicInput("Geometry", 0, 1))
        math = [s for s in self.plan(sections=act(math_topics=topics)) if s.section == "Math"]
        minutes = Counter()
        for s in math:
            minutes[s.topic] += s.minutes
        self.assertGreater(minutes["Geometry"], minutes["Algebra"])

    def test_no_free_days_means_no_sessions(self):
        self.assertEqual(wp.plan_week(act(), 360, []), [])


class BuildWeekPlanTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_act", stdout=io.StringIO())
        cls.exam = Exam.objects.get(code="ACT")
        cls.user = User.objects.create_user(email="plan@example.com", password="studypath123")

    def make_profile(self, **extra):
        values = dict(
            user=self.user, exam=self.exam, target_score=30, weekly_study_hours=6,
            exam_date=timezone.localdate() + timedelta(days=60),
            weekly_availability={"0": 90, "1": 60, "2": 90, "3": 60, "4": 60, "5": 120},
            practice_test_weekday=None,
        )
        values.update(extra)
        return StudyProfile.objects.create(**values)

    def score(self, section_name, correct, total):
        section = self.exam.sections.get(name=section_name)
        PracticeScore.objects.create(user=self.user, exam_section=section, score=correct, max_score=total,
                                     test_attempt=self.attempt)

    def test_no_profile_no_plan(self):
        self.assertIsNone(wp.build_week_plan(self.user))

    def test_saves_a_week_from_the_latest_scores(self):
        from assessments.models import TestAttempt
        self.make_profile()
        self.attempt = TestAttempt.objects.create(user=self.user, exam=self.exam, attempt_type="diagnostic",
                                                  question_count=32, time_limit_seconds=60)
        for name, correct in [("English", 7), ("Math", 1), ("Reading", 6), ("Science", 5)]:
            self.score(name, correct, 8)
        plan = wp.build_week_plan(self.user, start=MONDAY)
        self.assertEqual((plan.start_date, plan.end_date), (MONDAY, MONDAY + timedelta(days=6)))
        tasks = list(plan.tasks.select_related("exam_section"))
        self.assertEqual(sum(t.planned_duration_minutes for t in tasks), 360)
        minutes = Counter()
        for t in tasks:
            minutes[t.exam_section.name] += t.planned_duration_minutes
        self.assertEqual(minutes.most_common(1)[0][0], "Math")

    def test_rebuilding_archives_the_old_plan(self):
        self.make_profile()
        first = wp.build_week_plan(self.user, start=MONDAY)
        second = wp.build_week_plan(self.user, start=MONDAY + timedelta(days=7))
        first.refresh_from_db()
        self.assertEqual(first.status, StudyPlan.Status.ARCHIVED)
        self.assertEqual(wp.active_plan(self.user), second)

    def test_plan_stops_before_the_exam(self):
        self.make_profile(exam_date=MONDAY + timedelta(days=3))
        plan = wp.build_week_plan(self.user, start=MONDAY)
        self.assertEqual(plan.end_date, MONDAY + timedelta(days=2))
        self.assertTrue(all(t.scheduled_date < MONDAY + timedelta(days=3) for t in plan.tasks.all()))

    def test_has_science_data(self):
        from assessments.models import TestAttempt
        self.attempt = TestAttempt.objects.create(user=self.user, exam=self.exam, attempt_type="diagnostic",
                                                  question_count=24, time_limit_seconds=60)
        self.assertFalse(wp.has_science_data(self.user, self.exam))  # no scores at all yet
        for name, correct in [("English", 7), ("Math", 1), ("Reading", 6)]:  # baseline without Science
            self.score(name, correct, 8)
        self.assertFalse(wp.has_science_data(self.user, self.exam))
        self.score("Science", 5, 8)  # a later attempt that does cover Science
        self.assertTrue(wp.has_science_data(self.user, self.exam))


class PooledScoresTests(TestCase):
    """weekly_plan.pooled_scores: the baseline and every finished timed practice test are pooled
    together into one set of right/asked counts; drills and daily sessions (both SAMPLE_SET)
    never are, and Science is only ever read when the profile actually studies it."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_act", stdout=io.StringIO())
        cls.exam = Exam.objects.get(code="ACT")
        cls.user = User.objects.create_user(email="pooled@example.com", password="studypath123")
        cls.english = cls.exam.sections.get(name="English")
        cls.math = cls.exam.sections.get(name="Math")
        cls.science = cls.exam.sections.get(name="Science")

    def attempt(self, attempt_type):
        from assessments.models import TestAttempt
        return TestAttempt.objects.create(
            user=self.user, exam=self.exam, attempt_type=attempt_type,
            question_count=8, time_limit_seconds=60, completed_at=timezone.now(),
        )

    def score(self, attempt, section, correct, total, source=PracticeScore.Source.SITE_TEST):
        PracticeScore.objects.create(user=self.user, exam_section=section, score=correct, max_score=total,
                                     test_attempt=attempt, source=source)

    def pooled_section_totals(self):
        return {s.exam_section_id: (s.score, s.max_score)
                for s in wp.pooled_scores(self.user, self.exam) if s.topic_id is None}

    def test_pools_baseline_plus_two_timed_tests(self):
        self.score(self.attempt("diagnostic"), self.english, 4, 8)
        self.score(self.attempt("timed_test"), self.english, 6, 8)
        self.score(self.attempt("timed_test"), self.english, 8, 8)
        self.assertEqual(self.pooled_section_totals()[self.english.id], (18, 24))

    def test_a_drill_does_not_change_the_pool(self):
        self.score(self.attempt("diagnostic"), self.english, 4, 8)
        before = self.pooled_section_totals()
        self.score(self.attempt("sample_set"), self.english, 5, 5, source=PracticeScore.Source.SAMPLE_SET)
        self.assertEqual(self.pooled_section_totals(), before)

    def test_no_additional_tests_matches_the_single_attempt(self):
        """A student with no timed tests yet gets exactly the baseline's own numbers back —
        pooling one attempt with nothing else is a no-op, same as before this existed."""
        baseline_attempt = self.attempt("diagnostic")
        self.score(baseline_attempt, self.english, 4, 8)
        self.score(baseline_attempt, self.math, 2, 8)
        self.assertEqual(self.pooled_section_totals(), {self.english.id: (4, 8), self.math.id: (2, 8)})

    def test_science_is_pooled_too_when_it_is_studied(self):
        self.score(self.attempt("diagnostic"), self.science, 3, 8)
        self.score(self.attempt("timed_test"), self.science, 5, 8)
        self.assertEqual(self.pooled_section_totals()[self.science.id], (8, 16))


class OnboardingSaveTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_act", stdout=io.StringIO())
        cls.user = User.objects.create_user(email="onboard@example.com", password="studypath123")

    def setUp(self):
        self.client.force_login(self.user)

    def answers(self, **extra):
        data = {"exam": "ACT", "weekly_hours": 6, "availability": {"0": 120, "2": 120, "5": 180},
                "exam_date": (timezone.localdate() + timedelta(days=56)).isoformat(),
                "target_score": 30, "practice_test_weekday": 5}
        data.update(extra)
        return data

    def post(self, data):
        return self.client.post(reverse("studypath:onboarding"), data, content_type="application/json")

    def test_saves_the_profile(self):
        r = self.post(self.answers())
        self.assertEqual(r.json(), {"saved": True, "plan_built": False})  # no baseline yet
        profile = StudyProfile.objects.get(user=self.user, is_active=True)
        self.assertEqual(profile.weekly_availability, {"0": 120, "2": 120, "5": 180})
        self.assertEqual((profile.target_score, profile.practice_test_weekday), (30, 5))

    def test_saving_again_replaces_the_profile(self):
        self.post(self.answers())
        self.post(self.answers(weekly_hours=8))
        self.assertEqual(StudyProfile.objects.filter(user=self.user, is_active=True).get().weekly_study_hours, 8)

    def test_rejects_bad_answers(self):
        for bad in [{"exam": "LSAT"}, {"target_score": 40}, {"exam_date": "2000-01-01"},
                    {"weekly_hours": 0}, {"availability": {"9": 60}}, {"target_score": "abc"}]:
            r = self.post(self.answers(**bad))
            self.assertEqual(r.status_code, 400, bad)
        self.assertFalse(StudyProfile.objects.filter(user=self.user).exists())

    def test_saves_the_science_choice(self):
        self.post(self.answers())
        self.assertTrue(StudyProfile.objects.get(user=self.user, is_active=True).include_science)  # default
        self.post(self.answers(include_science=False))
        self.assertFalse(StudyProfile.objects.get(user=self.user, is_active=True).include_science)
        self.assertEqual(self.post(self.answers(include_science="no")).status_code, 400)

    def test_new_student_goes_to_onboarding_first(self):
        self.assertRedirects(self.client.get(reverse("studypath:dashboard")), reverse("studypath:onboarding"))

    def test_ask_mood_defaults_true_and_is_carried_forward_on_resave(self):
        # This form never asks about ask_mood, so a resave (e.g. "Update my plan") must not
        # quietly reset it back to the default.
        self.post(self.answers())
        profile = StudyProfile.objects.get(user=self.user, is_active=True)
        self.assertTrue(profile.ask_mood)
        profile.ask_mood = False
        profile.save(update_fields=["ask_mood"])
        self.post(self.answers(weekly_hours=8))  # a routine resave, unrelated to mood
        self.assertFalse(StudyProfile.objects.get(user=self.user, is_active=True).ask_mood)


class PlanOverviewTests(TestCase):
    """wp.plan_overview: the "Your plan is ready" numbers on the baseline results page."""

    @classmethod
    def setUpTestData(cls):
        from assessments import baseline
        call_command("seed_act", stdout=io.StringIO())
        cls.user = User.objects.create_user(email="overview@example.com", password="studypath123")
        exam = baseline.baseline_exam()
        # Mondays, Wednesdays and Saturdays free; the weekly timed test on Friday.
        StudyProfile.objects.create(
            user=cls.user, exam=exam, target_score=30, weekly_study_hours=6,
            exam_date=timezone.localdate() + timedelta(days=60), practice_test_weekday=4,
            weekly_availability={"0": 120, "2": 120, "4": 60, "5": 180},
        )
        attempt = baseline.start(cls.user, exam, "short")
        for q in baseline.questions_for(attempt):
            if q["section"] != "Math":
                right = attempt.responses.get(question_id=q["id"]).question.choices.get(is_correct=True)
                baseline.save_answer(attempt, q["id"], right.id)
        baseline.finish(attempt)
        cls.results = baseline.results(attempt)

    def overview(self):
        return wp.plan_overview(wp.active_plan(self.user), self.results)

    def test_profile_numbers(self):
        o = self.overview()
        self.assertEqual((o["exam"], o["target"], o["weekly"], o["test_day"]), ("ACT", 30, "6 hrs", "Friday"))
        self.assertEqual(o["weeks_left"], 9)  # 60 days, rounded up
        self.assertEqual(o["study_days"], 3)

    def test_weakest_section_is_the_biggest_focus(self):
        o = self.overview()
        self.assertEqual(o["focus"], "Math")  # every Math answer was wrong
        self.assertEqual(o["weakest"]["name"], "Math")
        math = next(s for s in o["sections"] if s["name"] == "Math")
        self.assertTrue(math["focus"])
        self.assertEqual(math["width"], 100)
        self.assertEqual(math["correct"], 0)
        self.assertLessEqual(len(o["weak_topics"]), wp.WEAK_TOPICS_SHOWN)

    def test_days_include_the_timed_test(self):
        days = self.overview()["days"]
        self.assertEqual([d["date"] for d in days], sorted(d["date"] for d in days))
        tests = [d for d in days if d["test"]]
        self.assertEqual(len(tests), 1)
        self.assertEqual(tests[0]["date"].weekday(), 4)
        self.assertEqual(tests[0]["sessions"], ["Timed practice test"])
        self.assertEqual(sum(d["minutes"] for d in days), 360)

    def test_a_tie_has_no_biggest_focus(self):
        plan = wp.active_plan(self.user)
        plan.tasks.all().delete()
        for i, section in enumerate(plan.study_profile.exam.sections.order_by("display_order")):
            plan.tasks.create(exam_section=section, scheduled_date=plan.start_date, planned_duration_minutes=60, sequence_order=i)
        o = wp.plan_overview(plan, self.results)
        self.assertIsNone(o["focus"])
        self.assertFalse(any(s["focus"] for s in o["sections"]))

    def test_length_format(self):
        self.assertEqual([wp.length(m) for m in (30, 60, 90, 360)], ["30m", "1 hr", "1h 30m", "6 hrs"])


class ScienceToggleTests(TestCase):
    """include_science: students who skip Science don't get it in their weekly plan."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_act", stdout=io.StringIO())
        cls.user = User.objects.create_user(email="sci@example.com", password="studypath123")

    def setUp(self):
        self.client.force_login(self.user)

    def answers(self, **extra):
        data = {"exam": "ACT", "weekly_hours": 6,
                "availability": {str(d): 120 for d in range(6)},
                "exam_date": (timezone.localdate() + timedelta(days=56)).isoformat(),
                "target_score": 30, "practice_test_weekday": 5}
        data.update(extra)
        return data

    def post(self, data):
        return self.client.post(reverse("studypath:onboarding"), data, content_type="application/json")

    def test_defaults_to_true_when_left_out(self):
        self.post(self.answers())
        self.assertTrue(StudyProfile.objects.get(user=self.user, is_active=True).include_science)

    def test_saves_false_when_turned_off(self):
        self.post(self.answers(include_science=False))
        self.assertFalse(StudyProfile.objects.get(user=self.user, is_active=True).include_science)

    def test_accepts_a_string_value_too(self):
        # The onboarding form posts a real JSON bool, but save_profile also has to cope with
        # callers (or stray form data) that send "false" as text.
        self.post(self.answers(include_science="false"))
        self.assertFalse(StudyProfile.objects.get(user=self.user, is_active=True).include_science)

    def test_plan_excludes_science_when_turned_off(self):
        self.post(self.answers(include_science=False))
        plan = wp.build_week_plan(self.user)
        self.assertFalse(plan.tasks.filter(exam_section__name="Science").exists())

    def test_plan_includes_science_by_default(self):
        self.post(self.answers())
        plan = wp.build_week_plan(self.user)
        self.assertTrue(plan.tasks.filter(exam_section__name="Science").exists())
