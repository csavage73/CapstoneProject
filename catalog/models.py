"""
StudyPath — exam content catalog models (UC-11, 30, 36, 38).
"""

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q


class Exam(models.Model):
    code = models.CharField(max_length=20, unique=True)  # LSAT, MCAT, GRE
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    min_score = models.PositiveIntegerField(null=True, blank=True)  # ADDED — UC-15 range check
    max_score = models.PositiveIntegerField(null=True, blank=True)  # ADDED
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "exam"

    def __str__(self):
        return self.code


class ExamSection(models.Model):
    exam = models.ForeignKey(Exam, on_delete=models.CASCADE, related_name="sections")
    name = models.CharField(max_length=255)
    weight_percentage = models.DecimalField(max_digits=5, decimal_places=2)
    display_order = models.PositiveSmallIntegerField(default=0)
    description = models.TextField(blank=True)

    class Meta:
        db_table = "exam_section"
        ordering = ["exam", "display_order"]
        constraints = [
            # Scoped to the exam — otherwise no two exams could share a
            # section name like "Reading Comprehension".
            models.UniqueConstraint(fields=["exam", "name"], name="uniq_section_name_per_exam"),
            models.UniqueConstraint(fields=["id", "exam"], name="uniq_section_id_exam"),
            models.CheckConstraint(
                condition=Q(weight_percentage__gte=0) & Q(weight_percentage__lte=100),
                name="section_weight_in_range",
            ),
        ]

    def __str__(self):
        return f"{self.exam.code} — {self.name}"


class Topic(models.Model):
    exam_section = models.ForeignKey(
        ExamSection, on_delete=models.CASCADE, related_name="topics"
    )
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)

    class Meta:
        db_table = "topic"
        constraints = [
            models.UniqueConstraint(
                fields=["exam_section", "name"], name="uniq_topic_name_per_section"
            ),
            # Lets study_task reference (topic, section) as a composite FK.
            models.UniqueConstraint(fields=["id", "exam_section"], name="uniq_topic_id_section"),
        ]

    def __str__(self):
        return self.name


class Passage(models.Model):
    """ADDED — reading material several questions share, e.g. a Science passage with data tables.
    `content` is HTML from the question bank file (paragraphs and tables), shown as-is."""

    exam_section = models.ForeignKey(
        ExamSection, on_delete=models.CASCADE, related_name="passages"
    )
    title = models.CharField(max_length=255)
    content = models.TextField()

    class Meta:
        db_table = "passage"
        constraints = [
            models.UniqueConstraint(fields=["exam_section", "title"], name="uniq_passage_title_per_section"),
        ]

    def __str__(self):
        return self.title


class Question(models.Model):
    exam_section = models.ForeignKey(
        ExamSection, on_delete=models.CASCADE, related_name="questions"
    )
    topic = models.ForeignKey(
        Topic, null=True, blank=True, on_delete=models.SET_NULL, related_name="questions"
    )
    passage = models.ForeignKey(  # ADDED — null for stand-alone questions
        Passage, null=True, blank=True, on_delete=models.PROTECT, related_name="questions"
    )
    prompt_text = models.TextField()
    explanation = models.TextField(blank=True)  # ADDED — UC-36 shows an explanation
    exam_year = models.PositiveSmallIntegerField(null=True, blank=True)  # ADDED — UC-3 step 3
    difficulty = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(5)]
    )
    is_active = models.BooleanField(default=True)  # ADDED — retire a question without deleting
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "question"
        indexes = [
            models.Index(fields=["exam_section", "is_active"]),
            models.Index(fields=["topic"]),
        ]


class AnswerChoice(models.Model):
    """UC-3 gives four choices per question with exactly one correct."""

    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="choices")
    choice_text = models.TextField()
    is_correct = models.BooleanField(default=False)
    display_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "answer_choice"
        ordering = ["question", "display_order"]
        constraints = [
            models.UniqueConstraint(
                fields=["question"],
                condition=Q(is_correct=True),
                name="one_correct_choice_per_question",
            ),
            models.UniqueConstraint(
                fields=["question", "display_order"], name="uniq_choice_order_per_question"
            ),
        ]
