"""Intervention tracking helpers for follow-up and closure reporting."""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from .models import MentorChatRequest


def mark_outcome(intervention, outcome: str) -> str:
    """Persist a follow-up outcome label for an intervention."""
    intervention.outcome = outcome
    intervention.save(update_fields=['outcome'])
    return outcome


def _ensure_mentor_chat_delivery(chat_request: MentorChatRequest) -> None:
    if not chat_request.mentor.user_id:
        return

    from django.contrib.contenttypes.models import ContentType

    from riskapp.models import Message, Notification

    mentor_user = chat_request.mentor.user
    notification_title = _('A student requested a mentor chat')
    notification_message = _('%(student)s would like to arrange a support conversation.') % {
        'student': chat_request.student.name,
    }
    notification, notification_created = Notification.objects.get_or_create(
        user=mentor_user,
        kind='mentor_chat_request',
        mentor_chat_request=chat_request,
        defaults={
            'title': notification_title,
            'message': notification_message,
        },
    )
    if not notification_created:
        notification.title = notification_title
        notification.message = notification_message
        notification.read_at = None
        notification.created_at = timezone.now()
        notification.save(update_fields=['title', 'message', 'read_at', 'created_at'])

    content_type = ContentType.objects.get_for_model(chat_request)
    inbox_message, message_created = Message.objects.get_or_create(
        recipient=mentor_user,
        sender=chat_request.student.user,
        category='help_requests',
        related_content_type=content_type,
        related_object_id=str(chat_request.pk),
        parent_message=None,
        defaults={
            'subject': _('A student requested a conversation'),
            'body': chat_request.message or _('A student would like to arrange a support conversation.'),
            'institution_id': chat_request.institution_id,
        },
    )
    if not message_created:
        inbox_message.subject = _('A student requested a conversation')
        inbox_message.body = chat_request.message or _(
            'A student would like to arrange a support conversation.'
        )
        inbox_message.read_at = None
        inbox_message.created_at = timezone.now()
        inbox_message.save(update_fields=['subject', 'body', 'read_at', 'created_at'])


def request_mentor_chat(student, message: str = '') -> tuple[MentorChatRequest, bool]:
    if student.institution_id is None:
        raise ValidationError(_('Your profile needs an institution assignment before requesting a chat.'))
    if student.mentor_id is None or student.mentor.institution_id != student.institution_id:
        raise ValidationError(_('A mentor is not assigned to your institution yet.'))
    open_request = MentorChatRequest.objects.filter(
        student=student,
        status__in=MentorChatRequest.OPEN_STATUSES,
    ).first()
    if open_request is not None:
        updated_message = message.strip()[:500]
        if updated_message and updated_message != open_request.message:
            open_request.message = updated_message
            open_request.save(update_fields=['message'])
        _ensure_mentor_chat_delivery(open_request)
        return open_request, False

    try:
        with transaction.atomic():
            chat_request = MentorChatRequest.objects.create(
                student=student,
                mentor=student.mentor,
                institution_id=student.institution_id,
                message=message.strip()[:500],
            )
    except IntegrityError:
        open_request = MentorChatRequest.objects.filter(
            student=student,
            status__in=MentorChatRequest.OPEN_STATUSES,
        ).first()
        if open_request is None:
            raise
        _ensure_mentor_chat_delivery(open_request)
        return open_request, False

    _ensure_mentor_chat_delivery(chat_request)
    return chat_request, True


def reassign_open_mentor_chat_requests(student, mentor) -> int:
    """Move pending requests and their inbox delivery with a student's primary mentor."""
    from django.contrib.contenttypes.models import ContentType

    from riskapp.models import Message, Notification

    requests = MentorChatRequest.objects.select_for_update().filter(
        student=student,
        status__in=MentorChatRequest.OPEN_STATUSES,
    ).select_related('mentor')
    changed = 0
    for chat_request in requests:
        if mentor is None:
            chat_request.status = MentorChatRequest.STATUS_CLOSED
            chat_request.resolved_at = timezone.now()
            chat_request.save(update_fields=['status', 'resolved_at'])
            Notification.objects.filter(mentor_chat_request=chat_request).delete()
            changed += 1
            continue

        if chat_request.mentor_id == mentor.pk:
            continue
        chat_request.mentor = mentor
        chat_request.save(update_fields=['mentor'])
        Notification.objects.filter(mentor_chat_request=chat_request).delete()
        content_type = ContentType.objects.get_for_model(chat_request)
        Message.objects.filter(
            related_content_type=content_type,
            related_object_id=str(chat_request.pk),
            category='help_requests',
            parent_message__isnull=True,
        ).update(recipient_id=mentor.user_id)
        _ensure_mentor_chat_delivery(chat_request)
        changed += 1
    return changed
