import io

from django.core.management import call_command
from django.test import TestCase

from .models import AnswerChoice, Passage, Question


def seed():
    out = io.StringIO()
    call_command("seed_act", stdout=out)
    return out.getvalue()


class SeedActTests(TestCase):
    def test_loads_questions_passages_and_explanations(self):
        seed()
        self.assertEqual(Question.objects.count(), 200)  # 50 in each of the 4 sections
        self.assertEqual(Passage.objects.count(), 6)
        self.assertEqual(Question.objects.filter(passage__isnull=False).count(), 42)
        self.assertFalse(Question.objects.filter(topic__isnull=True).exists())
        # Every question has exactly one correct choice.
        for question in Question.objects.prefetch_related("choices"):
            self.assertEqual(sum(c.is_correct for c in question.choices.all()), 1, question.prompt_text[:40])

        # A practice question kept its answer (letter D = 4th choice), explanation and passage.
        gold = Question.objects.get(prompt_text="According to Table 1, which of the metals listed has the greatest density?")
        self.assertEqual(gold.choices.get(is_correct=True).choice_text, "Gold")
        self.assertEqual(gold.explanation, "Gold’s density of 19.3 g/cm³ is the highest in Table 1.")
        self.assertEqual(gold.passage.title, "Passage I: DATA REPRESENTATION · Properties of Metals")
        self.assertEqual(gold.topic.name, "Data interpretation")
        self.assertIn("<table>", gold.passage.content)

    def test_running_again_adds_nothing(self):
        seed()
        counts = (Question.objects.count(), AnswerChoice.objects.count(), Passage.objects.count())
        self.assertIn("added 0 questions and 0 passages", seed())
        self.assertEqual((Question.objects.count(), AnswerChoice.objects.count(), Passage.objects.count()), counts)

    def test_fills_in_missing_explanation_and_passage(self):
        seed()
        gold = Question.objects.get(prompt_text__startswith="According to Table 1, which of the metals")
        Question.objects.filter(pk=gold.pk).update(explanation="", passage=None)
        self.assertIn("filled in 1 existing questions", seed())
        gold.refresh_from_db()
        self.assertTrue(gold.explanation)
        self.assertIsNotNone(gold.passage)
