from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from .models import Conversation


@shared_task
def purge_expired_conversations() -> dict[str, int]:
    cutoff = timezone.now() - timedelta(days=settings.CHATBOT_RETENTION_DAYS)
    expired = Conversation.objects.filter(updated_at__lt=cutoff)
    count = expired.count()
    expired.delete()
    return {'conversations_deleted': count}
