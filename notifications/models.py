"""
StudyPath — reminders and notifications models (UC-27).
"""

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.core.validators import MaxValueValidator
from django.db import models

from core.models import TimeStamped


class ReminderSetting(TimeStamped):
    """UC-27."""

    class Channel(models.TextChoices):
        EMAIL = "email", "Email"
        BROWSER = "browser", "Browser push"
        IN_APP = "in_app", "In-app"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reminder_settings"
    )
    channel = models.CharField(max_length=20, choices=Channel.choices)
    is_enabled = models.BooleanField(default=True)
    time_of_day = models.TimeField()
    days_of_week = ArrayField(  # 0 = Monday … 6 = Sunday
        models.PositiveSmallIntegerField(validators=[MaxValueValidator(6)]),
        default=list, blank=True,
    )

    class Meta:
        db_table = "reminder_setting"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "channel"], name="uniq_reminder_channel_per_user"
            ),
        ]


class Notification(models.Model):
    class Type(models.TextChoices):
        STUDY_REMINDER = "study_reminder", "Study reminder"
        STREAK = "streak", "Streak milestone"
        EXAM_COUNTDOWN = "exam_countdown", "Exam countdown"
        BILLING = "billing", "Billing"
        SYSTEM = "system", "System"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications"
    )
    study_task = models.ForeignKey(  # ADDED — UC-27 step 6 deep-links to the task
        "planning.StudyTask", null=True, blank=True, on_delete=models.CASCADE, related_name="notifications"
    )
    type = models.CharField(max_length=30, choices=Type.choices)
    title = models.CharField(max_length=255)
    body = models.TextField(blank=True)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "notification"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "is_read", "-created_at"])]
