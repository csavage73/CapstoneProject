"""
StudyPath — accounts models (UC-1 signup, UC-8 login, UC-24 password reset,
UC-25 profile edit, UC-39 delete).
"""

from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.db import models
from django.utils import timezone


# ADDED - Dewey profile pictures a student can pick on "Tell us about you".
AVATAR_CHOICES = [
    ("dw-happy", "Happy"),
    ("dw-confident", "Confident"),
    ("dw-focused", "Focused"),
    ("dw-calm", "Calm"),
    ("dw-okay", "Okay"),
]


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
    Django supplies `password` (the hash) and `last_login`, so the schema's
    password_hash column is covered.
    """

    email = models.EmailField(max_length=255, unique=True)
    display_name = models.CharField(max_length=255, blank=True)
    year_in_school = models.CharField(max_length=20, blank=True, choices=[
        ('9th grade', '9th grade'), ('10th grade', '10th grade'),
        ('11th grade', '11th grade'), ('12th grade', '12th grade'),
        ('College', 'College'), ('Other', 'Other'),
    ])
    school_name = models.CharField(max_length=80, blank=True)
    # ADDED — set when the student answers or skips "Tell us about you" after paying, so it's asked once.
    about_you_done_at = models.DateTimeField(null=True, blank=True)
    stripe_customer_id = models.CharField(max_length=255, unique=True, null=True, blank=True, editable=False)
    timezone_name = models.CharField(max_length=255, default="UTC")
    avatar = models.CharField(max_length=20, choices=AVATAR_CHOICES, default="dw-happy")  # ADDED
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
