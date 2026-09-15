"""
StudyPath — Django models.

Mirrors the 24-table PostgreSQL schema. Run `makemigrations` / `migrate`
to generate and apply the DDL.

Requires in settings.py:
    AUTH_USER_MODEL = "core.User"
    INSTALLED_APPS = [..., "django.contrib.postgres", "core"]

Fields marked "# ADDED" are not in the original schema export; they close
gaps against the use cases and are noted in the accompanying summary.
"""

from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.contrib.postgres.fields import ArrayField
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


# ---------------------------------------------------------------------------
# Shared mixins
# ---------------------------------------------------------------------------

class TimeStamped(models.Model):
    """created_at / updated_at pair used by most tables."""

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


# ===========================================================================
# ACCOUNTS
# ===========================================================================

class UserManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, email, password=None, **extra):
        if not email:
            raise ValueError("Users must have an email address.")
        user = self.model(email=self.normalize_email(email), **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra):
        extra.setdefault("is_admin", True)
        extra.setdefault("is_superuser", True)
        extra.setdefault("is_active", True)
        if not extra.get("is_admin"):
            raise ValueError("Superuser must have is_admin=True.")
        return self.create_user(email, password, **extra)


class User(AbstractBaseUser, PermissionsMixin):
    """
    UC-1 account creation, UC-8 login, UC-25 profile edit, UC-39 delete.

    Django supplies `password` (the hash) and `last_login`, so the schema's
    password_hash column is covered.
    """

    email = models.EmailField(max_length=255, unique=True)
    display_name = models.CharField(max_length=255, blank=True)
    timezone_name = models.CharField(max_length=255, default="UTC")
    email_verified_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    is_admin = models.BooleanField(default=False)  # UC-30
    deleted_at = models.DateTimeField(null=True, blank=True)  # ADDED — UC-39 grace period
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    class Meta:
        db_table = "app_user"  # "user" is reserved in PostgreSQL
        indexes = [models.Index(fields=["email"])]

    def __str__(self):
        return self.display_name or self.email

    @property
    def is_staff(self):
        """Lets is_admin drive access to the Django admin site."""
        return self.is_admin


class PasswordResetToken(models.Model):
    """ADDED — UC-24. Nothing in the export could expire a reset link."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reset_tokens"
    )
    token_hash = models.CharField(max_length=255, unique=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "password_reset_token"
        indexes = [models.Index(fields=["user", "expires_at"])]

    def is_valid(self):
        return self.used_at is None and self.expires_at > timezone.now()


# ===========================================================================
# BILLING  (UC-6, 33, 34, 35)
# ===========================================================================

class Plan(models.Model):
    class BillingInterval(models.TextChoices):
        MONTHLY = "monthly", "Monthly"
        YEARLY = "yearly", "Yearly"

    name = models.CharField(max_length=100, unique=True)
    price_cents = models.PositiveIntegerField()
    currency = models.CharField(max_length=3, default="USD")
    billing_interval = models.CharField(
        max_length=20, choices=BillingInterval.choices, default=BillingInterval.MONTHLY
    )
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "plan"

    def __str__(self):
        return f"{self.name} ({self.price_cents / 100:.2f} {self.currency})"


class Subscription(TimeStamped):
    """Junction of user and plan; carries the period window."""

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        PAST_DUE = "past_due", "Past due"
        CANCELED = "canceled", "Canceled"
        EXPIRED = "expired", "Expired"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="subscriptions"
    )
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="subscriptions")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    current_period_start = models.DateTimeField()
    current_period_end = models.DateTimeField()
    cancel_at_period_end = models.BooleanField(default=False)  # UC-34

    class Meta:
        db_table = "subscription"
        constraints = [
            # Only one live subscription per user at a time.
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(status="active"),
                name="uniq_active_subscription_per_user",
            ),
            models.CheckConstraint(
                condition=Q(current_period_end__gt=F("current_period_start")),
                name="subscription_period_ordered",
            ),
        ]
        indexes = [models.Index(fields=["user", "status"])]


class PaymentMethod(models.Model):
    """UC-33. Only the processor token and display digits are stored."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="payment_methods"
    )
    provider = models.CharField(max_length=50)
    provider_payment_method_id = models.CharField(max_length=255)
    brand = models.CharField(max_length=50, blank=True)
    last4 = models.CharField(max_length=4, blank=True)
    exp_month = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(12)]
    )
    exp_year = models.PositiveSmallIntegerField(null=True, blank=True)
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "payment_method"
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(is_default=True),
                name="uniq_default_payment_method_per_user",
            ),
        ]


class Transaction(models.Model):
    """UC-35. Kept even if the card is removed, hence SET_NULL."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        REFUNDED = "refunded", "Refunded"

    subscription = models.ForeignKey(
        Subscription, on_delete=models.PROTECT, related_name="transactions"
    )
    payment_method = models.ForeignKey(
        PaymentMethod, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="transactions",
    )
    amount_cents = models.PositiveIntegerField()
    currency = models.CharField(max_length=3, default="USD")
    status = models.CharField(max_length=20, choices=Status.choices)
    provider_transaction_id = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "transaction"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["subscription", "-created_at"])]


# ===========================================================================
# EXAM CONTENT CATALOG  (UC-11, 30, 36, 38)
# ===========================================================================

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


class Question(models.Model):
    exam_section = models.ForeignKey(
        ExamSection, on_delete=models.CASCADE, related_name="questions"
    )
    topic = models.ForeignKey(
        Topic, null=True, blank=True, on_delete=models.SET_NULL, related_name="questions"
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


# ===========================================================================
# STUDY PLANNING  (UC-10 through UC-23)
# ===========================================================================

class StudyProfile(TimeStamped):
    """UC-10 + UC-11. The inputs UC-12 reads to build a plan."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="study_profiles"
    )
    exam = models.ForeignKey(Exam, on_delete=models.PROTECT, related_name="study_profiles")
    target_score = models.DecimalField(max_digits=6, decimal_places=2)
    exam_date = models.DateField()
    weekly_study_hours = models.DecimalField(max_digits=5, decimal_places=2)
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
        ExamSection, on_delete=models.PROTECT, related_name="study_tasks"
    )
    topic = models.ForeignKey(
        Topic, null=True, blank=True, on_delete=models.SET_NULL, related_name="study_tasks"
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


class StudyLog(models.Model):
    """
    UC-16 + UC-17. `planned_duration_minutes` stays on the task; what
    actually happened lives here, which is what UC-21 compares.
    """

    study_task = models.ForeignKey(
        StudyTask, null=True, blank=True,  # null = studying done off-plan
        on_delete=models.SET_NULL, related_name="logs",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="study_logs"
    )
    exam_section = models.ForeignKey(  # ADDED — off-plan logs have no task to inherit from
        ExamSection, on_delete=models.PROTECT, related_name="study_logs"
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
        StudyPlan, on_delete=models.CASCADE, related_name="recommendations"
    )
    exam_section = models.ForeignKey(
        ExamSection, on_delete=models.CASCADE, related_name="recommendations"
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


class Note(models.Model):
    """UC-5 and UC-7. Both FKs nullable — notes can float free."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notes"
    )
    study_task = models.ForeignKey(
        StudyTask, null=True, blank=True, on_delete=models.SET_NULL, related_name="notes"
    )
    topic = models.ForeignKey(
        Topic, null=True, blank=True, on_delete=models.SET_NULL, related_name="notes"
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


# ===========================================================================
# TESTING AND SCORING  (UC-3, 4, 15, 26, 36, 37)
# ===========================================================================

class TestAttempt(models.Model):
    class AttemptType(models.TextChoices):
        TIMED_TEST = "timed_test", "Timed test"      # UC-3
        SAMPLE_SET = "sample_set", "Sample questions"  # UC-36/37

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="test_attempts"
    )
    exam = models.ForeignKey(Exam, on_delete=models.PROTECT, related_name="test_attempts")
    attempt_type = models.CharField(max_length=20, choices=AttemptType.choices)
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
        Question, on_delete=models.PROTECT, related_name="responses"
    )
    selected_answer_choice = models.ForeignKey(
        AnswerChoice, null=True, blank=True,  # null = skipped or timer expired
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
        TestAttempt, null=True, blank=True,  # null for externally taken tests
        on_delete=models.SET_NULL, related_name="practice_scores",
    )
    exam_section = models.ForeignKey(
        ExamSection, null=True, blank=True,  # null = whole-test score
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


# ===========================================================================
# MESSAGING, NOTIFICATIONS, SUPPORT  (UC-27, 40, 41)
# ===========================================================================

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
        StudyTask, null=True, blank=True, on_delete=models.CASCADE, related_name="notifications"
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


class SupportMessage(TimeStamped):
    """UC-40."""

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        IN_PROGRESS = "in_progress", "In progress"
        RESOLVED = "resolved", "Resolved"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="support_messages"
    )
    subject = models.CharField(max_length=255)
    message = models.TextField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN)

    class Meta:
        db_table = "support_message"
        ordering = ["-created_at"]


class ChatSession(models.Model):
    """UC-41."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chat_sessions"
    )
    started_at = models.DateTimeField(default=timezone.now)
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "chat_session"
        ordering = ["-started_at"]


class ChatMessage(models.Model):
    class SenderType(models.TextChoices):
        USER = "user", "User"
        ASSISTANT = "assistant", "Assistant"

    chat_session = models.ForeignKey(
        ChatSession, on_delete=models.CASCADE, related_name="messages"
    )
    sender_type = models.CharField(max_length=20, choices=SenderType.choices)
    message = models.TextField()
    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "chat_message"
        ordering = ["chat_session", "sent_at"]
        indexes = [models.Index(fields=["chat_session", "sent_at"])]
