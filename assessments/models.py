"""
StudyPath — test-taking models (UC-3, 4, 36, 37).
"""

from django.conf import settings
from django.core.validators import MaxValueValidator
from django.db import models
from django.utils import timezone


class TestAttempt(models.Model):
    class AttemptType(models.TextChoices):
        TIMED_TEST = "timed_test", "Timed test"      # UC-3
        SAMPLE_SET = "sample_set", "Sample questions"  # UC-36/37
        DIAGNOSTIC = "diagnostic", "Baseline diagnostic"  # ADDED — new students' first exam

    class Length(models.TextChoices):
        STANDARD = "standard", "Standard length"
        SHORT = "short", "Shortened"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="test_attempts"
    )
    exam = models.ForeignKey("catalog.Exam", on_delete=models.PROTECT, related_name="test_attempts")
    attempt_type = models.CharField(max_length=20, choices=AttemptType.choices)
    length = models.CharField(                            # ADDED — the student's pick for a diagnostic
        max_length=10, choices=Length.choices, blank=True,
    )
    question_count = models.PositiveSmallIntegerField()   # ADDED — UC-3 step 4
    time_limit_seconds = models.PositiveIntegerField(     # ADDED — UC-3 timer; null = untimed
        null=True, blank=True,
        validators=[MaxValueValidator(4 * 60 * 60)],      # UC-3 alt flow 4b: max 4 hours
    )
    started_at = models.DateTimeField(default=timezone.now)
    completed_at = models.DateTimeField(null=True, blank=True)
    score = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)

    class Meta:
        db_table = "test_attempt"
        ordering = ["-started_at"]
        indexes = [models.Index(fields=["user", "-started_at"])]

    @property
    def is_complete(self):
        return self.completed_at is not None


class QuestionResponse(models.Model):
    """One row per question shown. UC-4's review screen reads these."""

    test_attempt = models.ForeignKey(
        TestAttempt, on_delete=models.CASCADE, related_name="responses"
    )
    question = models.ForeignKey(
        "catalog.Question", on_delete=models.PROTECT, related_name="responses"
    )
    selected_answer_choice = models.ForeignKey(
        "catalog.AnswerChoice", null=True, blank=True,  # null = skipped or timer expired
        on_delete=models.SET_NULL, related_name="responses",
    )
    # Stored rather than derived: if an admin fixes an answer key later,
    # historical scores must not silently change.
    is_correct = models.BooleanField(default=False)
    time_spent_seconds = models.PositiveIntegerField(null=True, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "question_response"
        constraints = [
            models.UniqueConstraint(
                fields=["test_attempt", "question"], name="uniq_question_per_attempt"
            ),
        ]
        indexes = [models.Index(fields=["test_attempt"])]
