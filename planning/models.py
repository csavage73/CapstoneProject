"""
StudyPath — study planning models (UC-10 through UC-23).
"""

from django.conf import settings
from django.core.validators import MaxValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from core.models import TimeStamped


class StudyProfile(TimeStamped):
    """UC-10 + UC-11. The inputs UC-12 reads to build a plan."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="study_profiles"
    )
    exam = models.ForeignKey("catalog.Exam", on_delete=models.PROTECT, related_name="study_profiles")
    target_score = models.DecimalField(max_digits=6, decimal_places=2)
    exam_date = models.DateField()
    weekly_study_hours = models.DecimalField(max_digits=5, decimal_places=2)
    # ADDED — free study minutes per weekday from onboarding, keyed "0" (Monday) to "6" (Sunday).
    # Days left out are not study days.
    weekly_availability = models.JSONField(default=dict, blank=True)
    practice_test_weekday = models.PositiveSmallIntegerField(  # ADDED — 0 = Monday; weekly timed test
        null=True, blank=True, validators=[MaxValueValidator(6)],
    )
    # ADDED — the ACT's Science section is optional. Students who skip it (onboarding step 4)
    # get no Science questions on the baseline, no Science drills and no Science study time.
    include_science = models.BooleanField(default=True)
    # ADDED — Profile page's "Ask how I'm feeling when I log my day" switch. Purely a prompt
    # preference: the Log page's own answer, and whether to ask at all, never changes the plan.
    ask_mood = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "study_profile"
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(is_active=True),
                name="uniq_active_profile_per_user",
            ),
            models.UniqueConstraint(fields=["id", "user"], name="uniq_profile_id_user"),
            models.CheckConstraint(
                condition=Q(weekly_study_hours__gt=0) & Q(weekly_study_hours__lte=168),
                name="weekly_hours_in_range",
            ),
        ]

    OPTIONAL_SECTION = "Science"

    def sections(self):
        """The exam's sections this student studies, in order: Science is left out when they
        chose the ACT without it."""
        sections = self.exam.sections.order_by("display_order")
        return sections if self.include_science else sections.exclude(name=self.OPTIONAL_SECTION)

    @property
    def days_until_exam(self):
        """UC-31 exam countdown."""
        return (self.exam_date - timezone.localdate()).days


class StudyPlan(TimeStamped):
    """UC-12. Header row; the schedule itself lives in StudyTask."""

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        COMPLETED = "completed", "Completed"
        ARCHIVED = "archived", "Archived"

    study_profile = models.ForeignKey(
        StudyProfile, on_delete=models.CASCADE, related_name="study_plans"
    )
    user = models.ForeignKey(  # ADDED — shortcut, guarded by the constraint below
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="study_plans"
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    start_date = models.DateField()
    end_date = models.DateField()
    generated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "study_plan"
        constraints = [
            models.UniqueConstraint(
                fields=["user"], condition=Q(status="active"), name="uniq_active_plan_per_user"
            ),
            models.CheckConstraint(
                condition=Q(end_date__gte=F("start_date")), name="plan_dates_ordered"
            ),
        ]
        indexes = [models.Index(fields=["user", "status"])]


class StudyTask(TimeStamped):
    """One scheduled study session. UC-13 reads these; UC-22 rewrites them."""

    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        COMPLETED = "completed", "Completed"
        INCOMPLETE = "incomplete", "Incomplete"
        SKIPPED = "skipped", "Skipped"

    study_plan = models.ForeignKey(StudyPlan, on_delete=models.CASCADE, related_name="tasks")
    exam_section = models.ForeignKey(
        "catalog.ExamSection", on_delete=models.PROTECT, related_name="study_tasks"
    )
    topic = models.ForeignKey(
        "catalog.Topic", null=True, blank=True, on_delete=models.SET_NULL, related_name="study_tasks"
    )
    scheduled_date = models.DateField()
    planned_duration_minutes = models.PositiveIntegerField()
    sequence_order = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SCHEDULED)

    class Meta:
        db_table = "study_task"
        ordering = ["scheduled_date", "sequence_order"]
        constraints = [
            models.UniqueConstraint(fields=["id", "study_plan"], name="uniq_task_id_plan"),
            models.CheckConstraint(
                condition=Q(planned_duration_minutes__gt=0), name="planned_minutes_positive"
            ),
        ]
        indexes = [
            # The dashboard's hottest query: today's tasks for a plan.
            models.Index(fields=["study_plan", "scheduled_date"]),
            models.Index(fields=["study_plan", "status"]),
        ]


class Note(models.Model):
    """UC-5 and UC-7. Both FKs nullable — notes can float free."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notes"
    )
    study_task = models.ForeignKey(
        StudyTask, null=True, blank=True, on_delete=models.SET_NULL, related_name="notes"
    )
    topic = models.ForeignKey(
        "catalog.Topic", null=True, blank=True, on_delete=models.SET_NULL, related_name="notes"
    )
    title = models.CharField(max_length=255, blank=True)
    content = models.TextField(blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)  # ADDED — UC-7 "maybe recover?"
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "notes"
        ordering = ["-updated_at"]
        indexes = [models.Index(fields=["user", "-updated_at"])]
