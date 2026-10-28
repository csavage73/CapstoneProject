"""
StudyPath — progress tracking models (UC-15, 16, 17, 19, 20, 21, 22, 26).
"""

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


class StudyLog(models.Model):
    """
    UC-16 + UC-17. `planned_duration_minutes` stays on the task; what
    actually happened lives here, which is what UC-21 compares.
    """

    study_task = models.ForeignKey(
        "planning.StudyTask", null=True, blank=True,  # null = studying done off-plan
        on_delete=models.SET_NULL, related_name="logs",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="study_logs"
    )
    exam_section = models.ForeignKey(  # ADDED — off-plan logs have no task to inherit from
        "catalog.ExamSection", on_delete=models.PROTECT, related_name="study_logs"
    )
    completed_at = models.DateTimeField(default=timezone.now)
    actual_duration_minutes = models.PositiveIntegerField()
    mood_rating = models.PositiveSmallIntegerField(  # UC-17, optional
        null=True, blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(5)],
    )
    notes_text = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "study_log"
        indexes = [
            models.Index(fields=["user", "-completed_at"]),   # UC-19 streak
            models.Index(fields=["user", "exam_section"]),     # UC-20 time by subject
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(actual_duration_minutes__gt=0), name="actual_minutes_positive"
            ),
        ]


class Recommendation(models.Model):
    """UC-21 generates; UC-22 acts on it."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        ACCEPTED = "accepted", "Accepted"
        PARTIAL = "partial", "Partially accepted"
        REJECTED = "rejected", "Rejected"

    study_plan = models.ForeignKey(  # points at the plan, not the profile
        "planning.StudyPlan", on_delete=models.CASCADE, related_name="recommendations"
    )
    exam_section = models.ForeignKey(
        "catalog.ExamSection", on_delete=models.CASCADE, related_name="recommendations"
    )
    rule_code = models.CharField(max_length=50)  # ADDED — which if/else rule fired
    reason = models.TextField()
    status = models.CharField(  # replaces is_dismissed; UC-22 has three outcomes
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "recommendation"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["study_plan", "status"])]


class PracticeScore(models.Model):
    """
    UC-15, 26, 37. One table for site tests, sample sets, and scores from
    tests taken elsewhere — so UC-26's trend chart has a single source.
    """

    class Source(models.TextChoices):
        SITE_TEST = "site_test", "Taken on StudyPath"
        SAMPLE_SET = "sample_set", "Sample question set"
        EXTERNAL = "external", "Taken elsewhere"  # UC-15 alt flow 3a

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="practice_scores"
    )
    test_attempt = models.ForeignKey(
        "assessments.TestAttempt", null=True, blank=True,  # null for externally taken tests
        on_delete=models.SET_NULL, related_name="practice_scores",
    )
    exam_section = models.ForeignKey(
        "catalog.ExamSection", null=True, blank=True,  # null = whole-test score
        on_delete=models.PROTECT, related_name="practice_scores",
    )
    topic = models.ForeignKey(  # ADDED — per-topic results; null = section or whole-test score
        "catalog.Topic", null=True, blank=True,
        on_delete=models.PROTECT, related_name="practice_scores",
    )
    source = models.CharField(  # ADDED
        max_length=20, choices=Source.choices, default=Source.SITE_TEST
    )
    score = models.DecimalField(max_digits=6, decimal_places=2)
    max_score = models.DecimalField(max_digits=6, decimal_places=2)
    taken_on = models.DateField(default=timezone.localdate)  # ADDED — UC-15 step 4
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "practice_score"
        ordering = ["-taken_on"]
        constraints = [
            models.CheckConstraint(
                condition=Q(score__gte=0) & Q(score__lte=F("max_score")),
                name="score_within_max",
            ),
        ]
        indexes = [models.Index(fields=["user", "taken_on"])]

    @property
    def percentage(self):
        return float(self.score) / float(self.max_score) * 100
