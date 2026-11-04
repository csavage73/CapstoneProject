from django.utils import timezone

from .models import Subscription


def has_active_pro(user):
    """Paid (or trialing) Pro whose period hasn't ended. Kept current by the webhook and _sync_pro."""
    return Subscription.objects.filter(
        user=user, status=Subscription.Status.ACTIVE, current_period_end__gt=timezone.now(),
    ).exists()
