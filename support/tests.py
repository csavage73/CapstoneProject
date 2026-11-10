import io
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from assessments import baseline
from planning.models import StudyProfile

from . import dewey
from .models import ChatMessage, ChatSession

User = get_user_model()


class DeweyTests(TestCase):
    """support/dewey.py. The AI call (_generate) is replaced, so no test reaches Gemini."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_act", stdout=io.StringIO())
        cls.user = User.objects.create_user(email="dewey@example.com", password="studypath123",
                                            display_name="Secret Name", school_name="Secret High")
        StudyProfile.objects.create(
            user=cls.user, exam=baseline.baseline_exam(), target_score=30, weekly_study_hours=6,
            exam_date=timezone.localdate() + timedelta(days=60), practice_test_weekday=4,
            weekly_availability={"0": 120, "2": 120, "5": 180},
        )
        attempt = baseline.start(cls.user, baseline.baseline_exam(), "short")
        baseline.finish(attempt)  # all blank

    def ask(self, text, reply="Sure thing!"):
        with mock.patch.object(dewey, "_generate", return_value=reply) as fake:
            answer = dewey.ask(self.user, text)
        return answer, fake

    def test_summary_has_study_data_but_no_personal_details(self):
        summary = dewey.student_summary(self.user)
        for fact in ["Exam: ACT", "Target score: 30", "Weekly study goal: 6 hrs", "Friday", "Baseline exam", "This week's plan"]:
            self.assertIn(fact, summary)
        prompt = dewey.instructions(self.user)
        for private in ["dewey@example.com", "Secret Name", "Secret High"]:
            self.assertNotIn(private, prompt)

    def test_summary_before_onboarding(self):
        fresh = User.objects.create_user(email="fresh-dewey@example.com", password="studypath123")
        self.assertIn("hasn't finished onboarding", dewey.student_summary(fresh))

    def test_question_and_reply_are_saved_and_sent_with_history(self):
        self.assertEqual(self.ask("Why Math?")[0], "Sure thing!")
        _, fake = self.ask("And Science?", reply="Science too.")
        system, history, question = fake.call_args.args
        self.assertIn("You are Dewey", system)
        self.assertEqual([m.message for m in history], ["Why Math?", "Sure thing!"])
        self.assertEqual(question, "And Science?")
        self.assertEqual(dewey.messages(self.user), [
            {"from": "me", "text": "Why Math?"}, {"from": "dewey", "text": "Sure thing!"},
            {"from": "me", "text": "And Science?"}, {"from": "dewey", "text": "Science too."},
        ])

    def test_failed_answer_saves_nothing(self):
        with mock.patch.object(dewey, "_generate", side_effect=dewey.DeweyError(dewey.UNAVAILABLE)):
            with self.assertRaises(dewey.DeweyError):
                dewey.ask(self.user, "Hello?")
        self.assertFalse(ChatMessage.objects.exists())

    def test_empty_long_and_too_many_questions_are_refused(self):
        for text in ["", "   ", "x" * (dewey.MAX_MESSAGE_LENGTH + 1)]:
            with self.assertRaises(dewey.DeweyError) as raised:
                self.ask(text)
            self.assertEqual(raised.exception.status, 400)
        session = ChatSession.objects.create(user=self.user)
        ChatMessage.objects.bulk_create(
            ChatMessage(chat_session=session, sender_type=ChatMessage.SenderType.USER, message="q")
            for _ in range(dewey.DAILY_LIMIT)
        )
        with self.assertRaises(dewey.DeweyError) as raised:
            self.ask("One more?")
        self.assertEqual(raised.exception.status, 429)

    def test_new_chat_starts_fresh_but_keeps_the_old_one(self):
        self.ask("First chat")
        dewey.new_chat(self.user)
        self.assertEqual(dewey.messages(self.user), [])
        _, fake = self.ask("Second chat")
        self.assertEqual(fake.call_args.args[1], [])  # the old chat isn't sent as history
        self.assertEqual(ChatSession.objects.filter(user=self.user).count(), 2)

    @override_settings(GEMINI_API_KEY="")
    def test_missing_key_gives_a_friendly_error_without_calling_out(self):
        with self.assertRaises(dewey.DeweyError) as raised:
            dewey.ask(self.user, "Hello?")
        self.assertEqual(str(raised.exception), dewey.NOT_CONFIGURED)


@override_settings(AI_PROVIDER="gemini", GEMINI_API_KEY="test-key", GEMINI_MODELS=["first-model", "second-model"])
class GeminiFallbackTests(TestCase):
    """dewey._generate with a fake Gemini client: which failures move on to the next model."""

    def run_with(self, outcomes):
        """outcomes: {model: reply text or an exception}. Returns (result or DeweyError, models tried)."""
        from google.genai import errors

        tried = []

        def generate_content(model, contents, config):
            tried.append(model)
            outcome = outcomes[model]
            if isinstance(outcome, Exception):
                raise outcome
            return mock.Mock(text=outcome)

        client = mock.Mock()
        client.models.generate_content.side_effect = generate_content
        with mock.patch("google.genai.Client", return_value=client), self.assertLogs("support.dewey", "WARNING") as logs:
            try:
                result = dewey._generate("system", [], "If 3x + 7 = 22, what is x?")
            except dewey.DeweyError as e:
                result = e
            dewey.log.warning("end")  # assertLogs needs at least one record
        self.errors = errors
        self.logs = logs.output
        return result, tried

    def api_error(self, code):
        from google.genai import errors
        cls = errors.ServerError if code >= 500 else errors.ClientError
        return cls(code, {"error": {"code": code, "message": f"error {code}", "status": "X"}})

    def test_busy_retired_or_rate_limited_models_hand_off(self):
        for code in (503, 504, 429, 404):
            result, tried = self.run_with({"first-model": self.api_error(code), "second-model": "x = 5"})
            self.assertEqual((result, tried), ("x = 5", ["first-model", "second-model"]), code)
            self.assertTrue(any(f"first-model failed with {code}" in line for line in self.logs))

    def test_timeouts_and_empty_replies_hand_off(self):
        import httpx
        for first in (httpx.ReadTimeout("slow"), ""):
            result, tried = self.run_with({"first-model": first, "second-model": "x = 5"})
            self.assertEqual((result, tried), ("x = 5", ["first-model", "second-model"]))

    def test_a_bad_key_stops_right_away(self):
        result, tried = self.run_with({"first-model": self.api_error(403), "second-model": "x = 5"})
        self.assertIsInstance(result, dewey.DeweyError)
        self.assertEqual(tried, ["first-model"])

    def test_all_models_failing_gives_the_friendly_error(self):
        result, tried = self.run_with({"first-model": self.api_error(503), "second-model": self.api_error(503)})
        self.assertEqual(str(result), dewey.UNAVAILABLE)
        self.assertEqual(tried, ["first-model", "second-model"])

    def test_instructions_ask_for_plain_text_math(self):
        user = User.objects.create_user(email="plain@example.com", password="studypath123")
        self.assertIn("no LaTeX, no Markdown", dewey.instructions(user))
