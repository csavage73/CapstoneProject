"""Load the ACT exam, its sections, passages and question bank.

    python manage.py seed_act

Safe to run more than once: anything already loaded is left alone, except that questions
loaded before they had a topic, explanation or passage get those filled in.
"""

import json
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import transaction

from catalog.models import AnswerChoice, Exam, ExamSection, Passage, Question, Topic

DATA_FILE = Path(__file__).resolve().parents[2] / "data" / "act_sample_questions.json"

# A prompt that was typo-fixed after already being seeded elsewhere: maps its old wording to the
# new one so a rerun renames the existing row instead of creating a duplicate under the new text.
RENAMED_PROMPTS = {
    "Choose the best replacement for the bracketed word.\n\n"
    "The comittee of scientists [have] reached a unamimous conclusion.":
        "Choose the best replacement for the bracketed word.\n\n"
        "The committee of scientists [have] reached a unanimous conclusion.",
}


class Command(BaseCommand):
    help = "Load the ACT exam and its question bank."

    @transaction.atomic
    def handle(self, *args, **options):
        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        info = data["exam"]
        exam, _ = Exam.objects.get_or_create(
            code=info["code"],
            defaults={k: info[k] for k in ("name", "min_score", "max_score", "description")},
        )
        added = updated = passages_added = 0
        for order, sec in enumerate(data["sections"]):
            section, _ = ExamSection.objects.get_or_create(
                exam=exam, name=sec["name"],
                defaults={"weight_percentage": sec["weight"], "display_order": order},
            )
            # Questions name their passage by title.
            passages = {}
            for p in sec.get("passages", []):
                passage, created = Passage.objects.get_or_create(
                    exam_section=section, title=p["title"], defaults={"content": p["content"]},
                )
                passages[p["title"]] = passage
                passages_added += created
            for q in sec["questions"]:
                topic, _ = Topic.objects.get_or_create(exam_section=section, name=q["topic"])
                passage = passages[q["passage"]] if q.get("passage") else None
                explanation = q.get("explanation", "")
                old_prompt = next(
                    (old for old, new in RENAMED_PROMPTS.items() if new == q["text"]), None
                )
                if old_prompt:
                    Question.objects.filter(
                        exam_section=section, prompt_text=old_prompt
                    ).update(prompt_text=q["text"])
                question, created = Question.objects.get_or_create(
                    exam_section=section, prompt_text=q["text"],
                    defaults={"topic": topic, "passage": passage, "explanation": explanation},
                )
                if not created:
                    fill = {}
                    if question.topic_id is None:
                        fill["topic"] = topic
                    if passage and question.passage_id is None:
                        fill["passage"] = passage
                    if explanation and not question.explanation:
                        fill["explanation"] = explanation
                    if fill:
                        for field, value in fill.items():
                            setattr(question, field, value)
                        question.save(update_fields=list(fill))
                        updated += 1
                    continue
                AnswerChoice.objects.bulk_create(
                    AnswerChoice(question=question, choice_text=text, display_order=i, is_correct=i == q["answer"])
                    for i, text in enumerate(q["choices"])
                )
                added += 1
        self.stdout.write(self.style.SUCCESS(
            f"{exam.code}: added {added} questions and {passages_added} passages, "
            f"filled in {updated} existing questions."
        ))
