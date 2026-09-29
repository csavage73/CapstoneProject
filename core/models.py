"""
StudyPath — shared abstract mixins used across apps.
"""

from django.db import models


class TimeStamped(models.Model):
    """created_at / updated_at pair used by most tables."""

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True
