"""Intervention tracking helpers for follow-up and closure reporting."""

from __future__ import annotations

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from .models import MentorChatRequest

REMINDER_INTERVAL = timedelta(hours=48)
REMINDER_AFTER_DAYS = 7


def _chat_request_inbox_body(chat_request: MentorChatRequest) -> str:
    parts = [chat_request.message] if chat_request.message else []
    if chat_request.reason:
        parts.append(_('Reason: %(reason)s') % {'reason': chat_request.get_reason_display()})
    if chat_request.preferred_time:
        parts.append(
            _('Preferred time: %(time)s') % {'time': chat_request.get_preferred_time_display()}
        )
    return '\n'.join(parts) or _('A student would like to arrange a support conversation.')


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
    if chat_request.reason:
        notification_message += _(' Reason: %(reason)s.') % {
            'reason': chat_request.get_reason_display(),
        }
    if chat_request.preferred_time:
        notification_message += _(' Preferred time: %(time)s.') % {
            'time': chat_request.get_preferred_time_display(),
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
    inbox_body = _chat_request_inbox_body(chat_request)
    inbox_message, message_created = Message.objects.get_or_create(
        recipient=mentor_user,
        sender=chat_request.student.user,
        category='help_requests',
        related_content_type=content_type,
        related_object_id=str(chat_request.pk),
        parent_message=None,
        defaults={
            'subject': _('A student requested a conversation'),
            'body': inbox_body,
            'institution_id': chat_request.institution_id,
        },
    )
    if not message_created:
        inbox_message.subject = _('A student requested a conversation')
        inbox_message.body = inbox_body
        inbox_message.read_at = None
        inbox_message.created_at = timezone.now()
        inbox_message.save(update_fields=['subject', 'body', 'read_at', 'created_at'])


def _invalidate_student_mentoring_cache(student) -> None:
    if student.user_id:
        from riskapp.student_mentoring import invalidate_student_mentoring_cache

        invalidate_student_mentoring_cache(student.user_id)


def _validate_request_details(message: str, reason: str, preferred_time: str) -> tuple[str, str, str]:
    if not isinstance(message, str) or len(message.strip()) > 500:
        raise ValidationError(_('Your note must be 500 characters or fewer.'))
    message = message.strip()
    reason = str(reason or '').strip()
    preferred_time = str(preferred_time or '').strip()
    if reason and reason not in dict(MentorChatRequest.REASON_CHOICES):
        raise ValidationError(_('Choose a valid reason for your request.'))
    if preferred_time and preferred_time not in dict(MentorChatRequest.PREFERRED_TIME_CHOICES):
        raise ValidationError(_('Choose a valid preferred time.'))
    return message, reason, preferred_time


def create_mentor_chat_request(
    student,
    message: str = '',
    reason: str = '',
    preferred_time: str = '',
) -> tuple[MentorChatRequest, bool]:
    """Create a request without silently reusing or editing an existing open request."""
    message, reason, preferred_time = _validate_request_details(message, reason, preferred_time)
    if student.institution_id is None:
        raise ValidationError(_('Your profile needs an institution assignment before requesting a chat.'))
    if student.mentor_id is None or student.mentor.institution_id != student.institution_id:
        raise ValidationError(_('A mentor is not assigned to your institution yet.'))

    existing = MentorChatRequest.objects.filter(
        student=student,
        status__in=MentorChatRequest.OPEN_STATUSES,
    ).first()
    if existing is not None:
        return existing, False

    try:
        with transaction.atomic():
            chat_request = MentorChatRequest.objects.create(
                student=student,
                mentor=student.mentor,
                institution_id=student.institution_id,
                message=message,
                reason=reason,
                preferred_time=preferred_time,
            )
    except IntegrityError:
        existing = MentorChatRequest.objects.filter(
            student=student,
            status__in=MentorChatRequest.OPEN_STATUSES,
        ).first()
        if existing is None:
            raise
        return existing, False

    _ensure_mentor_chat_delivery(chat_request)
    _invalidate_student_mentoring_cache(student)
    return chat_request, True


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
        _invalidate_student_mentoring_cache(student)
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
    _invalidate_student_mentoring_cache(student)
    return chat_request, True


def update_mentor_chat_note(chat_request: MentorChatRequest, message: str) -> MentorChatRequest:
    message, _reason, _preferred_time = _validate_request_details(message, '', '')
    with transaction.atomic():
        locked_request = MentorChatRequest.objects.select_for_update().get(pk=chat_request.pk)
        if locked_request.status not in MentorChatRequest.OPEN_STATUSES:
            raise ValidationError(_('This request is no longer open.'))
        locked_request.message = message
        locked_request.save(update_fields=['message'])

        from django.contrib.contenttypes.models import ContentType

        from riskapp.models import Message

        content_type = ContentType.objects.get_for_model(locked_request)
        inbox_message = Message.objects.filter(
            category='help_requests',
            related_content_type=content_type,
            related_object_id=str(locked_request.pk),
            parent_message__isnull=True,
        ).first()
        if inbox_message is not None:
            locked_request.message = message
            inbox_message.body = _chat_request_inbox_body(locked_request)
            inbox_message.save(update_fields=['body'])
    _invalidate_student_mentoring_cache(chat_request.student)
    return locked_request


def remind_mentor_chat_request(
    chat_request: MentorChatRequest,
    *,
    now=None,
) -> MentorChatRequest:
    now = now or timezone.now()
    with transaction.atomic():
        locked_request = MentorChatRequest.objects.select_for_update().get(pk=chat_request.pk)
        if locked_request.status not in MentorChatRequest.OPEN_STATUSES:
            raise ValidationError(_('This request is no longer open.'))
        if now < locked_request.created_at + timedelta(days=REMINDER_AFTER_DAYS):
            raise ValidationError(_('You can send a reminder after the request has been open for 7 days.'))
        latest_contact = locked_request.last_reminded_at or locked_request.created_at
        if now < latest_contact + REMINDER_INTERVAL:
            raise ValidationError(_('You can send another reminder after 48 hours.'))
        locked_request.last_reminded_at = now
        locked_request.save(update_fields=['last_reminded_at'])
        _ensure_mentor_chat_delivery(locked_request)
    _invalidate_student_mentoring_cache(chat_request.student)
    return locked_request


def _notify_mentor_chat_cancelled(chat_request: MentorChatRequest) -> None:
    if not chat_request.mentor.user_id:
        return

    from django.contrib.contenttypes.models import ContentType

    from riskapp.models import Message, Notification

    content_type = ContentType.objects.get_for_model(chat_request)
    original_message = Message.objects.filter(
        recipient=chat_request.mentor.user,
        category='help_requests',
        related_content_type=content_type,
        related_object_id=str(chat_request.pk),
        parent_message__isnull=True,
    ).first()
    title = _('A student cancelled a mentor chat request')
    body = _('%(student)s cancelled their mentor chat request.') % {
        'student': chat_request.student.name,
    }
    cancellation_message = Message.objects.create(
        recipient=chat_request.mentor.user,
        sender=chat_request.student.user,
        category='help_requests',
        subject=title,
        body=body,
        related_content_type=content_type,
        related_object_id=str(chat_request.pk),
        parent_message=original_message,
        institution_id=chat_request.institution_id,
    )
    Notification.objects.create(
        user=chat_request.mentor.user,
        kind='staff_update',
        title=title,
        message=body,
        inbox_message=cancellation_message,
    )


def cancel_mentor_chat_request(chat_request: MentorChatRequest, *, now=None) -> MentorChatRequest:
    now = now or timezone.now()
    with transaction.atomic():
        locked_request = MentorChatRequest.objects.select_for_update().get(pk=chat_request.pk)
        if locked_request.status not in MentorChatRequest.OPEN_STATUSES:
            raise ValidationError(_('This request is no longer open.'))
        locked_request.status = MentorChatRequest.STATUS_CANCELLED
        locked_request.resolved_at = now
        locked_request.save(update_fields=['status', 'resolved_at'])
        _notify_mentor_chat_cancelled(locked_request)
    _invalidate_student_mentoring_cache(chat_request.student)
    return locked_request


def close_mentor_chat_request(chat_request: MentorChatRequest, *, now=None) -> MentorChatRequest:
    now = now or timezone.now()
    with transaction.atomic():
        locked_request = MentorChatRequest.objects.select_for_update().get(pk=chat_request.pk)
        if locked_request.status not in MentorChatRequest.OPEN_STATUSES:
            raise ValidationError(_('This request is no longer open.'))
        locked_request.status = MentorChatRequest.STATUS_CLOSED
        locked_request.resolved_at = now
        locked_request.save(update_fields=['status', 'resolved_at'])
        if locked_request.student.user_id:
            from riskapp.inbox import _create_inbox_message
            from riskapp.services import create_in_app_notification

            title = _('Your mentoring request was closed')
            body = _('Your mentor closed your request. You can request another conversation whenever you need support.')
            message = _create_inbox_message(
                locked_request.student.user, locked_request.mentor.user, 'mentor',
                title, body, related=locked_request.student,
            )
            create_in_app_notification(
                locked_request.student.user, 'mentor_message', title,
                _('Open your inbox for an update about your mentoring request.'),
                inbox_message=message,
            )
    _invalidate_student_mentoring_cache(chat_request.student)
    return locked_request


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
    if changed:
        _invalidate_student_mentoring_cache(student)
    return changed
