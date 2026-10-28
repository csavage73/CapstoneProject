"""Load the ACT exam, its sections and a starter set of questions.

    python manage.py seed_act

Safe to run more than once: anything already loaded is left alone, except that questions
loaded before they had topics get their topic filled in.
"""

import json
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import transaction

from catalog.models import AnswerChoice, Exam, ExamSection, Question, Topic

DATA_FILE = Path(__file__).resolve().parents[2] / "data" / "act_sample_questions.json"


class Command(BaseCommand):
    help = "Load the ACT exam and sample questions for the baseline exam."

    @transaction.atomic
    def handle(self, *args, **options):
        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        info = data["exam"]
        exam, _ = Exam.objects.get_or_create(
            code=info["code"],
            defaults={k: info[k] for k in ("name", "min_score", "max_score", "description")},
        )
        added = tagged = 0
        for order, sec in enumerate(data["sections"]):
            section, _ = ExamSection.objects.get_or_create(
                exam=exam, name=sec["name"],
                defaults={"weight_percentage": sec["weight"], "display_order": order},
            )
            for q in sec["questions"]:
                topic, _ = Topic.objects.get_or_create(exam_section=section, name=q["topic"])
                question, created = Question.objects.get_or_create(
                    exam_section=section, prompt_text=q["text"], defaults={"topic": topic},
                )
                if not created:
                    if question.topic_id is None:
                        question.topic = topic
                        question.save(update_fields=["topic"])
                        tagged += 1
                    continue
                AnswerChoice.objects.bulk_create(
                    AnswerChoice(question=question, choice_text=text, display_order=i, is_correct=i == q["answer"])
                    for i, text in enumerate(q["choices"])
                )
                added += 1
        self.stdout.write(self.style.SUCCESS(
            f"{exam.code}: added {added} questions, gave {tagged} existing questions a topic."
        ))
