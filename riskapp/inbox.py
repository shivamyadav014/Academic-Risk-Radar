import re
from collections import OrderedDict
from datetime import datetime

from django.contrib import messages as django_messages
from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import CharField, Q, Subquery
from django.db.models.functions import Cast
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from alerts.models import Alert
from governance.permissions import InstitutionRoleQuerysetMixin, role_required
from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    DataImportLog,
    LmsActivity,
    QuarantinedRecord,
)
from ingestion.services import reprocess_quarantined_record
from interventions.models import Intervention, MentorChatRequest
from interventions.services import request_mentor_chat
from profiles.models import Course, FacultyMentor, Section, Student, UserProfile

from .access import user_role, visible_students
from .models import Message, Notification
from .services import create_in_app_notification, record_audit

ROLE_CATEGORIES = {
    'student': (
        ('mentor', 'Mentor'),
        ('meetings', 'Meetings'),
        ('attendance', 'Attendance'),
        ('deadlines', 'Deadlines'),
        ('system', 'System'),
    ),
    'instructor': (
        ('system', 'System'),
        ('support_flags', 'Support flags'),
        ('help_requests', 'Help requests'),
        ('meetings', 'Meetings'),
        ('follow_ups_due', 'Follow-ups due'),
    ),
    'mentor': (
        ('system', 'System'),
        ('support_flags', 'Support flags'),
        ('help_requests', 'Help requests'),
        ('meetings', 'Meetings'),
        ('follow_ups_due', 'Follow-ups due'),
    ),
    'hod': (
        ('system', 'System'),
        ('dean_messages', 'Dean messages'),
        ('escalated_cases', 'Escalated cases'),
        ('sla_breaches', 'SLA breaches'),
        ('mentor_workload', 'Mentor workload'),
        ('weekly_summary', 'Weekly summary'),
    ),
    'dean': (
        ('system', 'System'),
        ('cross_department_summary', 'Cross-department summary'),
        ('repeated_breaches', 'Repeated breaches'),
        ('approvals', 'Approvals'),
    ),
    'admin': (
        ('system', 'System'),
        ('import_failures', 'Import failures'),
        ('access_requests', 'Access requests'),
        ('privacy_requests', 'Consent / privacy requests'),
        ('audit_events', 'Audit events'),
    ),
}

SAFE_STUDENT_LEGACY_KINDS = {'follow_up'}
LEGACY_CATEGORY_MAP = {
    'alert': 'support_flags',
    'escalation': 'escalated_cases',
    'follow_up': 'follow_ups_due',
    'staff_update': 'support_flags',
}
MEETING_STATUS_LABELS = {
    'pending': 'Awaiting student response',
    'confirmed': 'Confirmed',
    'reschedule_requested': 'Change requested',
    'rescheduled': 'Updated invitation sent',
}


def _role_categories(role):
    return ROLE_CATEGORIES.get(role, ROLE_CATEGORIES['student'])


def _role_scoped_messages(user, role=None):
    role = role or user_role(user)
    if role not in ROLE_CATEGORIES:
        return Message.objects.none()
    profile = UserProfile.objects.filter(user=user).first()
    queryset = Message.objects.filter(recipient=user)
    categories = [key for key, _label in _role_categories(role)]
    if role in {'mentor', 'instructor', 'hod'}:
        categories.append('internal_note')
    queryset = queryset.filter(category__in=categories)
    if role == 'dean':
        queryset = queryset.filter(related_content_type__isnull=True)
    if profile:
        if profile.institution_id:
            queryset = queryset.filter(
                Q(institution_id=profile.institution_id) | Q(institution__isnull=True)
            )
        else:
            queryset = queryset.filter(institution__isnull=True)

    related_models = []
    if role in {'student', 'instructor', 'mentor', 'hod'}:
        related_models.extend([
            Student,
            Alert,
            Intervention,
            AttendanceRecord,
            AssessmentRecord,
            AssignmentSubmission,
            LmsActivity,
            MentorChatRequest,
        ])
    if role in {'instructor', 'hod'}:
        related_models.extend([Section, Course])
    if role == 'hod':
        related_models.append(FacultyMentor)
    if role == 'admin':
        related_models.extend([DataImportLog, QuarantinedRecord])

    related_filter = Q(related_content_type__isnull=True)
    for model in related_models:
        model_queryset = model.objects.all()
        if model is MentorChatRequest:
            model_queryset = model_queryset.filter(student__in=visible_students(user))
        elif model is QuarantinedRecord:
            institution_id = profile.institution_id if profile else None
            model_queryset = model_queryset.filter(institution_id=institution_id)
        else:
            model_queryset = InstitutionRoleQuerysetMixin.scope_queryset(model_queryset, user)
        allowed_ids = model_queryset.annotate(
            _inbox_object_id=Cast('pk', output_field=CharField())
        ).values('_inbox_object_id')
        related_filter |= Q(
            related_content_type=ContentType.objects.get_for_model(model),
            related_object_id__in=Subquery(allowed_ids),
        )
    return queryset.filter(related_filter).select_related('sender', 'related_content_type')


def _legacy_scope_queryset(user, role=None):
    role = role or user_role(user)
    queryset = Notification.objects.filter(user=user)
    profile = UserProfile.objects.filter(user=user).only(
        'institution_id', 'department'
    ).first()
    if role == 'student':
        queryset = queryset.filter(
            Q(kind__in=SAFE_STUDENT_LEGACY_KINDS)
            | Q(
                kind='mentor_message',
                inbox_message__recipient=user,
                inbox_message__category__in=('mentor', 'meetings'),
            )
        )
        queryset = queryset.filter(
            Q(kind__in=SAFE_STUDENT_LEGACY_KINDS)
            | Q(
                inbox_message__related_content_type__model='student',
                inbox_message__related_object_id__in=Subquery(
                    Student.objects.filter(user=user).annotate(
                        _inbox_object_id=Cast('pk', output_field=CharField())
                    ).values('_inbox_object_id')
                ),
            )
        )
    if role == 'mentor':
        visible_student_ids = visible_students(user).annotate(
            _inbox_object_id=Cast('pk', output_field=CharField())
        ).values('_inbox_object_id')
        queryset = queryset.filter(
            Q(mentor_chat_request__isnull=True)
            | Q(
                mentor_chat_request__mentor__user_id=user.pk,
                mentor_chat_request__student__in=visible_students(user),
            )
        )
        queryset = queryset.filter(
            Q(inbox_message__isnull=True)
            | Q(
                kind='attendance_follow_up',
                inbox_message__recipient=user,
                inbox_message__category='support_flags',
                inbox_message__related_content_type=ContentType.objects.get_for_model(Student),
                inbox_message__related_object_id__in=Subquery(visible_student_ids),
            )
            | Q(
                kind='staff_update',
                inbox_message__recipient=user,
                inbox_message__category__in=('support_flags', 'meetings'),
                inbox_message__related_content_type=ContentType.objects.get_for_model(Student),
                inbox_message__related_object_id__in=Subquery(visible_student_ids),
            )
        )
    elif role == 'instructor':
        visible_student_ids = visible_students(user).annotate(
            _inbox_object_id=Cast('pk', output_field=CharField())
        ).values('_inbox_object_id')
        queryset = queryset.filter(
            Q(inbox_message__isnull=True)
            | Q(
            kind='staff_update',
            inbox_message__recipient=user,
            inbox_message__category='meetings',
            inbox_message__related_content_type=ContentType.objects.get_for_model(Student),
            inbox_message__related_object_id__in=Subquery(visible_student_ids),
            )
        )
    else:
        queryset = queryset.filter(mentor_chat_request__isnull=True)
    if role == 'hod':
        queryset = queryset.filter(
            Q(inbox_message__isnull=True)
            | Q(
                kind='staff_update',
                inbox_message__in=_role_scoped_messages(user, role).filter(category='escalated_cases'),
            )
        )
    elif role not in {'student', 'mentor', 'instructor'}:
        queryset = queryset.filter(inbox_message__isnull=True)
    if role in {'student', 'mentor', 'instructor', 'hod'}:
        student_scope = Q(student__institution_id=profile.institution_id) if profile and profile.institution_id else (
            Q(student__institution__isnull=True)
        )
        if role == 'student':
            student_scope &= Q(student__user_id=user.pk)
        elif role == 'mentor':
            student_scope &= (
                Q(student__mentor__user_id=user.pk)
                | Q(student__mentor_assignments__mentor__user_id=user.pk, student__mentor_assignments__active=True)
            )
        elif role == 'instructor':
            student_scope &= Q(student__enrolments__section__instructor_id=user.pk)
        elif profile and profile.department:
            student_scope &= Q(student__department=profile.department)
        else:
            return queryset.none()
        scoped_alerts = Alert.objects.filter(student_scope).distinct()
        scoped_interventions = Intervention.objects.filter(student_scope).distinct()
        queryset = queryset.filter(
            (Q(alert__isnull=True) | Q(alert_id__in=scoped_alerts.values('pk')))
            & (Q(intervention__isnull=True) | Q(intervention_id__in=scoped_interventions.values('pk')))
        )
    elif role in {'dean', 'admin'}:
        queryset = queryset.none()
    return queryset


def _legacy_inbox_queryset(user, role=None):
    role = role or user_role(user)
    category_map = dict(LEGACY_CATEGORY_MAP)
    if role == 'student':
        category_map['follow_up'] = 'deadlines'
    allowed_categories = {key for key, _label in _role_categories(role)}
    kinds = [
        kind for kind, category in category_map.items()
        if category in allowed_categories and (role != 'student' or kind in SAFE_STUDENT_LEGACY_KINDS)
    ]
    return _legacy_scope_queryset(user, role).filter(
        kind__in=kinds,
        inbox_message__isnull=True,
    )


def _replace_names(text, names, replacement):
    alternatives = sorted({name for name in names if name}, key=len, reverse=True)
    if not alternatives:
        return text
    pattern = re.compile(
        r'(?<!\w)(?:' + '|'.join(re.escape(name) for name in alternatives) + r')(?!\w)',
        flags=re.IGNORECASE,
    )
    return pattern.sub(replacement, text)


def _safe_student_text(text, user):
    text = re.sub(r'\bhigh[\s-]+risk\w*\b', 'needs more support', text, flags=re.IGNORECASE)
    text = re.sub(r'\brisk\w*\b', 'support', text, flags=re.IGNORECASE)
    text = re.sub(r'\balert\w*\b', 'messages', text, flags=re.IGNORECASE)
    own_student = Student.objects.filter(user=user).first()
    other_students = Student.objects.exclude(user=user)
    if own_student is None:
        other_students = Student.objects.all()
    names = list(other_students.values_list('name', flat=True))
    student_users = User.objects.filter(profile__role='student').exclude(pk=user.pk)
    names.extend(
        name for first, last in student_users.values_list('first_name', 'last_name')
        for name in (first, last, f'{first} {last}'.strip())
    )
    return _replace_names(text, names, 'another student')


def _safe_dean_text(text, user):
    names = list(Student.objects.values_list('name', flat=True))
    names.extend(
        name for first, last in User.objects.filter(profile__role='student').values_list(
            'first_name', 'last_name'
        )
        for name in (first, last, f'{first} {last}'.strip())
    )
    return _replace_names(text, names, 'a student')


def _message_list(user, role, category='', search=''):
    if role == 'student':
        search = _safe_student_text(search, user)
    elif role == 'dean':
        search = _safe_dean_text(search, user)
    categories = [key for key, _label in _role_categories(role)]
    queryset = _role_scoped_messages(user, role)
    if category in categories:
        queryset = queryset.filter(category=category)
    if search:
        queryset = queryset.filter(Q(subject__icontains=search) | Q(body__icontains=search))

    messages = list(queryset[:200])
    groups = OrderedDict()
    for message in messages:
        key = ('group', message.category, message.group_key) if message.group_key else ('message', message.pk)
        row = groups.get(key)
        if row is None:
            row = {
                'id': message.pk,
                'subject': message.subject,
                'body': message.body,
                'category': message.category,
                'sender': (
                    message.sender.get_full_name() or message.sender.username
                    if message.sender else 'Academic team'
                ),
                'created_at': message.created_at,
                'read_at': message.read_at,
                'is_mandatory': message.is_mandatory,
                'meeting_at': message.meeting_at,
                'meeting_location': message.meeting_location,
                'action_state': message.action_state,
                'group_count': 0,
                'entry_type': 'message',
            }
            groups[key] = row
        row['group_count'] += 1
        if message.created_at > row['created_at']:
            row.update({
                'id': message.pk,
                'subject': message.subject,
                'body': message.body,
                'sender': (
                    message.sender.get_full_name() or message.sender.username
                    if message.sender else 'Academic team'
                ),
                'created_at': message.created_at,
                'read_at': message.read_at,
                'is_mandatory': message.is_mandatory,
                'meeting_at': message.meeting_at,
                'meeting_location': message.meeting_location,
                'action_state': message.action_state,
            })

    legacy_category_map = dict(LEGACY_CATEGORY_MAP)
    if role == 'student':
        legacy_category_map['follow_up'] = 'deadlines'
    legacy = _legacy_inbox_queryset(user, role)
    if category:
        legacy = legacy.filter(kind__in=[
            kind for kind, mapped in legacy_category_map.items() if mapped == category
        ])
    if search:
        legacy = legacy.filter(Q(title__icontains=search) | Q(message__icontains=search))
    for notification in legacy.select_related('alert', 'intervention')[:200]:
        mapped_category = legacy_category_map[notification.kind]
        key = ('legacy-group', mapped_category, notification.title) if notification.kind == 'alert' else (
            'legacy', notification.pk
        )
        row = groups.get(key)
        if row is None:
            row = {
                'id': notification.pk,
                'subject': notification.title,
                'body': notification.message,
                'category': mapped_category,
                'sender': 'Academic team',
                'created_at': notification.created_at,
                'read_at': notification.read_at,
                'is_mandatory': False,
                'group_count': 0,
                'entry_type': 'notification',
            }
            groups[key] = row
        row['group_count'] += 1
        if notification.created_at > row['created_at']:
            row.update({
                'id': notification.pk,
                'subject': notification.title,
                'body': notification.message,
                'created_at': notification.created_at,
                'read_at': notification.read_at,
            })

    category_labels = dict(_role_categories(role))
    rows = sorted(groups.values(), key=lambda row: (row['created_at'], row['id']), reverse=True)
    for row in rows:
        if role == 'student':
            for key in ('subject', 'body', 'sender'):
                row[key] = _safe_student_text(row[key], user)
        elif role == 'dean':
            for key in ('subject', 'body', 'sender'):
                row[key] = _safe_dean_text(row[key], user)
        row['category_label'] = category_labels.get(row['category'], 'Staff note')
        row['preview'] = row['body'][:150]
    return rows


def _inbox_context(request, selected=None, selected_type='message'):
    role = user_role(request.user)
    category = request.GET.get('category', '').strip()
    search = request.GET.get('q', '').strip()[:100]
    if role == 'student':
        search = _safe_student_text(search, request.user)
    elif role == 'dean':
        search = _safe_dean_text(search, request.user)
    rows = _message_list(request.user, role, category, search)
    legacy_unread = _legacy_inbox_queryset(request.user, role).filter(read_at__isnull=True)
    unread_messages = _role_scoped_messages(request.user, role).filter(read_at__isnull=True)
    unread_count = unread_messages.count() + legacy_unread.count()
    profile = UserProfile.objects.filter(user=request.user).first()
    mentor_options = []
    open_chat_request = None
    if role == 'student':
        student = visible_students(request.user).filter(user=request.user).first()
        if student is not None:
            open_chat_request = MentorChatRequest.objects.filter(
                student=student,
                status__in=MentorChatRequest.OPEN_STATUSES,
            ).select_related('mentor').first()
    selected_student_id = selected.get('related_student_id') if selected else None
    if role == 'hod' and selected_student_id and profile:
        mentor_options = list(FacultyMentor.objects.filter(
            institution_id=profile.institution_id,
            department=profile.department,
            user__profile__role='mentor',
            user__is_active=True,
        ).values('pk', 'name'))
    return {
        'inbox_rows': rows,
        'selected_message': selected,
        'selected_type': selected_type,
        'inbox_role': role,
        'categories': _role_categories(role),
        'active_category': category,
        'search_query': search,
        'inbox_unread_count': unread_count,
        'inbox_detail_open': selected is not None,
        'mentor_options': mentor_options,
        'open_chat_request': open_chat_request,
    }


@role_required()
def inbox_page(request, message_id=None):
    selected = None
    selected_type = 'message'
    role = user_role(request.user)
    if message_id is not None:
        selected = get_object_or_404(_role_scoped_messages(request.user, role), pk=message_id)
        if selected.read_at is None:
            selected.read_at = timezone.now()
            selected.save(update_fields=['read_at'])
        Notification.objects.filter(
            user=request.user,
            inbox_message=selected,
            read_at__isnull=True,
        ).update(read_at=timezone.now())
        related_student = _related_student(selected)
        meeting_root = (
            _meeting_thread_root(selected)
            if selected.category == 'meetings'
            else selected
        )
        existing_meeting = None
        can_schedule_meeting = False
        if role in {'instructor', 'mentor'} and related_student is not None:
            if selected.category == 'meetings':
                can_schedule_meeting = (
                    selected.action_state == 'reschedule_requested'
                    and meeting_root.action_state == 'reschedule_requested'
                )
                existing_meeting = meeting_root
            else:
                existing_meeting = selected.replies.filter(
                    category='meetings',
                ).order_by('-created_at').first()
                can_schedule_meeting = existing_meeting is None
        if related_student is not None:
            record_audit(
                'inbox.student_detail_opened',
                actor=request.user.username,
                details={'message_id': selected.pk, 'student_id': related_student.pk},
                institution_id=related_student.institution_id,
            )
        case_context = None
        if role == 'hod' and selected.category == 'escalated_cases' and related_student:
            parent = selected.parent_message
            if parent and parent.category in {'help_requests', 'support_flags', 'meetings'}:
                case_context = {'subject': parent.subject, 'body': parent.body}
        mentor_case = (
            role == 'mentor' and related_student and selected.category == 'support_flags'
            and selected.parent_message_id and selected.parent_message.category == 'escalated_cases'
        )
        if mentor_case:
            original = selected.parent_message.parent_message
            if (
                original and original.category in {'help_requests', 'support_flags', 'meetings'}
                and _related_student(original) == related_student
            ):
                case_context = {'subject': original.subject, 'body': original.body}
        selected = {
            'id': selected.pk,
            'subject': selected.subject,
            'body': selected.body,
            'sender': (
                selected.sender.get_full_name() or selected.sender.username
                if selected.sender else 'Academic team'
            ),
            'created_at': selected.created_at,
            'read_at': selected.read_at,
            'acknowledged_at': selected.acknowledged_at,
            'is_mandatory': selected.is_mandatory,
            'action_state': selected.action_state,
            'category': selected.category,
            'meeting_at': selected.meeting_at or meeting_root.meeting_at,
            'meeting_location': selected.meeting_location or meeting_root.meeting_location,
            'meeting_status_label': _meeting_status_label(
                (
                    selected.action_state
                    if selected.category == 'meetings' and (
                        role == 'student' or selected.action_state == 'confirmed'
                    )
                    else existing_meeting.action_state
                    if existing_meeting is not None
                    else meeting_root.action_state or selected.action_state
                )
            ),
            'has_student': _related_student(selected) is not None,
            'can_schedule_meeting': can_schedule_meeting,
            'has_meeting_invitation': existing_meeting is not None,
            'related_student_id': getattr(_related_student(selected), 'pk', None),
            'student_name': related_student.name if related_student and (role == 'hod' or mentor_case) else '',
            'student_identifier': related_student.student_id if related_student and (role == 'hod' or mentor_case) else '',
            'case_context': case_context,
            'is_quarantined_row': isinstance(selected.related_object, QuarantinedRecord),
            'entry_type': 'message',
        }
        if role == 'student':
            for key in ('subject', 'body', 'sender'):
                selected[key] = _safe_student_text(selected[key], request.user)
        elif role == 'dean':
            for key in ('subject', 'body', 'sender'):
                selected[key] = _safe_dean_text(selected[key], request.user)
    elif request.GET.get('notification_id'):
        selected = get_object_or_404(
            _legacy_scope_queryset(request.user, role),
            pk=request.GET['notification_id'],
        )
        if selected.kind not in (
            SAFE_STUDENT_LEGACY_KINDS if role == 'student' else {'alert', 'escalation', 'follow_up'}
        ):
            return render(request, 'riskapp/inbox.html', _inbox_context(request), status=404)
        selected_type = 'notification'
        if selected.read_at is None:
            selected.read_at = timezone.now()
            selected.save(update_fields=['read_at'])
        related_student = (
            selected.alert.student if selected.alert_id else
            selected.intervention.student if selected.intervention_id else None
        )
        if related_student is not None:
            record_audit(
                'inbox.student_detail_opened',
                actor=request.user.username,
                details={'notification_id': selected.pk, 'student_id': related_student.pk},
                institution_id=related_student.institution_id,
            )
        selected = {
            'id': selected.pk,
            'subject': selected.title,
            'body': selected.message,
            'sender': 'Academic team',
            'created_at': selected.created_at,
            'read_at': selected.read_at,
            'is_mandatory': False,
            'entry_type': 'notification',
        }
        if role == 'student':
            for key in ('subject', 'body', 'sender'):
                selected[key] = _safe_student_text(selected[key], request.user)
        elif role == 'dean':
            for key in ('subject', 'body', 'sender'):
                selected[key] = _safe_dean_text(selected[key], request.user)
    return render(request, 'riskapp/inbox.html', _inbox_context(request, selected, selected_type))


def _related_student(message):
    related = message.related_object
    if isinstance(related, Student):
        return related
    if isinstance(related, (Alert, Intervention, MentorChatRequest)):
        return related.student
    return None


def _profile(user):
    return UserProfile.objects.filter(user=user).first()


def _create_inbox_message(
    recipient,
    sender,
    category,
    subject,
    body,
    *,
    related=None,
    parent=None,
    group_key='',
    mandatory=False,
    institution_id=None,
    action_state='',
    meeting_at=None,
    meeting_location='',
):
    content_type = ContentType.objects.get_for_model(related) if related is not None else None
    if institution_id is None and related is not None:
        student = related if isinstance(related, Student) else getattr(related, 'student', None)
        institution_id = getattr(student, 'institution_id', None)
    if institution_id is None:
        institution_id = _profile(recipient).institution_id if _profile(recipient) else None
    return Message.objects.create(
        recipient=recipient,
        sender=sender,
        category=category,
        subject=subject[:200],
        body=body,
        related_content_type=content_type,
        related_object_id=str(related.pk) if related is not None else '',
        parent_message=parent,
        group_key=group_key,
        institution_id=institution_id,
        is_mandatory=mandatory,
        action_state=action_state,
        meeting_at=meeting_at,
        meeting_location=meeting_location,
    )


def _parse_meeting_datetime(value):
    if not value:
        raise ValidationError('Choose a meeting date and time.')
    try:
        meeting_at = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValidationError('Enter a valid meeting date and time.') from exc
    if timezone.is_naive(meeting_at):
        meeting_at = timezone.make_aware(meeting_at, timezone.get_current_timezone())
    if meeting_at <= timezone.now():
        raise ValidationError('Choose a future meeting date and time.')
    return meeting_at


def _meeting_thread_root(message):
    current = message
    while (
        current.parent_message_id
        and current.parent_message.category == 'meetings'
    ):
        current = current.parent_message
    return current


def _meeting_group_key(message):
    root = _meeting_thread_root(message)
    return root.group_key or f'thread-{root.pk}'


def _meeting_status_label(action_state):
    return MEETING_STATUS_LABELS.get(action_state, 'Status not recorded')


def _student_message_text(value):
    value = value.strip()
    if len(value) > 1000:
        raise ValidationError('Please keep your message under 1,000 characters.')
    if re.search(r'\b(?:risk\w*|alert\w*)\b', value, re.IGNORECASE):
        raise ValidationError('Please use supportive, student-focused wording.')
    return value


def _role_users(role, institution_id, department=None):
    queryset = User.objects.filter(
        is_active=True,
        profile__role=role,
        profile__institution_id=institution_id,
    )
    if department:
        queryset = queryset.filter(profile__department=department)
    return queryset.distinct()


@role_required()
@require_POST
def inbox_message_action(request, message_id=None):
    role = user_role(request.user)
    selected = None
    if message_id is not None:
        selected = get_object_or_404(_role_scoped_messages(request.user, role), pk=message_id)

    action = request.POST.get('action', '').strip()
    note = request.POST.get('note', '').strip()
    try:
        if role == 'student':
            student = get_object_or_404(visible_students(request.user), user=request.user)
            if action == 'request_help':
                _chat_request, created = request_mentor_chat(student, note)
                if created:
                    django_messages.success(request, 'Your mentor has been asked to connect with you.')
                elif note:
                    django_messages.success(request, 'Your note has been sent to your mentor.')
                else:
                    django_messages.success(request, 'Your mentor has been reminded about your open request.')
            elif action == 'reschedule_meeting' and selected is not None:
                if selected.category != 'meetings':
                    return HttpResponseForbidden('This action is not available.')
                if selected.sender_id is None or selected.sender_id == request.user.pk:
                    return HttpResponseForbidden('This message cannot be replied to.')
                if _related_student(selected) != student:
                    return HttpResponseForbidden('This meeting is not linked to your account.')
                if selected.action_state in {'confirmed', 'reschedule_requested'}:
                    raise ValidationError('This meeting cannot be changed in its current state.')
                proposed_time = _parse_meeting_datetime(request.POST.get('meeting_at', '').strip())
                text = _student_message_text(note)
                reply_body = text or 'The student requested a different meeting time.'
                with transaction.atomic():
                    selected.action_state = 'reschedule_requested'
                    selected.save(update_fields=['action_state'])
                    meeting_root = _meeting_thread_root(selected)
                    if meeting_root.pk != selected.pk:
                        meeting_root.action_state = 'reschedule_requested'
                        meeting_root.save(update_fields=['action_state'])
                    reply = _create_inbox_message(
                        selected.sender,
                        request.user,
                        'meetings',
                        'Meeting time change requested',
                        reply_body,
                        related=student,
                        parent=selected,
                        group_key=_meeting_group_key(selected),
                        action_state='reschedule_requested',
                        meeting_at=proposed_time,
                        meeting_location=selected.meeting_location,
                    )
                    create_in_app_notification(
                        selected.sender,
                        'staff_update',
                        'Student requested a new meeting time',
                        'A student requested a different time. Open your meetings inbox to review it.',
                        inbox_message=reply,
                    )
                django_messages.success(request, 'Your new meeting time has been requested.')
            elif action == 'reply' and selected is not None:
                if (
                    selected.category != 'mentor'
                    or selected.sender_id is None
                    or selected.sender_id == request.user.pk
                    or _related_student(selected) != student
                ):
                    return HttpResponseForbidden('This message cannot be replied to.')
                text = _student_message_text(note)
                if not text:
                    raise ValidationError('Write a short note before sending.')
                _create_inbox_message(
                    selected.sender,
                    request.user,
                    'help_requests',
                    'A message from a student',
                    text,
                    related=_related_student(selected),
                    parent=selected,
                    group_key=f'thread-{selected.pk}',
                )
                django_messages.success(request, 'Your message has been sent.')
            elif action == 'confirm_meeting' and selected is not None and selected.category == 'meetings':
                if (
                    selected.sender_id is None
                    or selected.sender_id == request.user.pk
                    or _related_student(selected) != student
                ):
                    return HttpResponseForbidden('This meeting is not available.')
                if selected.action_state in {'confirmed', 'reschedule_requested'}:
                    raise ValidationError('This meeting cannot be confirmed in its current state.')
                with transaction.atomic():
                    selected.action_state = 'confirmed'
                    selected.acknowledged_at = timezone.now()
                    selected.save(update_fields=['action_state', 'acknowledged_at'])
                    meeting_root = _meeting_thread_root(selected)
                    if meeting_root.pk != selected.pk:
                        meeting_root.action_state = 'confirmed'
                        meeting_root.save(update_fields=['action_state'])
                    reply = _create_inbox_message(
                        selected.sender,
                        request.user,
                        'meetings',
                        'Meeting confirmed',
                        'The student confirmed the proposed meeting time.',
                        related=student,
                        parent=selected,
                        group_key=_meeting_group_key(selected),
                        action_state='confirmed',
                        meeting_at=selected.meeting_at,
                        meeting_location=selected.meeting_location,
                    )
                    create_in_app_notification(
                        selected.sender,
                        'staff_update',
                        'Student confirmed a meeting',
                        'A student confirmed the proposed meeting time. Open your meetings inbox for details.',
                        inbox_message=reply,
                    )
                django_messages.success(request, 'Meeting confirmed.')
            else:
                return HttpResponseForbidden('This action is not available.')
        elif role in {'instructor', 'mentor'} and selected is not None:
            student = _related_student(selected)
            if action == 'acknowledge':
                if selected.category not in {'support_flags', 'help_requests', 'meetings'}:
                    return HttpResponseForbidden('This action is not available.')
                selected.acknowledged_at = timezone.now()
                selected.read_at = selected.read_at or timezone.now()
                update_fields = ['acknowledged_at', 'read_at']
                if selected.category != 'meetings':
                    selected.action_state = 'acknowledged'
                    update_fields.append('action_state')
                selected.save(update_fields=update_fields)
                django_messages.success(
                    request,
                    'The meeting update has been marked as reviewed.'
                    if selected.category == 'meetings'
                    else 'The message has been acknowledged.',
                )
            elif action in {'message_student', 'set_meeting'}:
                if student is None or student.user_id is None:
                    raise ValidationError('This message is not linked to a student account.')
                text = _student_message_text(note)
                if not text:
                    raise ValidationError('Add a short, supportive note before sending.')
                meeting = action == 'set_meeting'
                meeting_root = (
                    _meeting_thread_root(selected)
                    if meeting and selected.category == 'meetings'
                    else None
                )
                if meeting:
                    if meeting_root is not None:
                        if (
                            selected.action_state != 'reschedule_requested'
                            or meeting_root.action_state != 'reschedule_requested'
                        ):
                            raise ValidationError(
                                'A revised invitation can only be sent after the student requests a new time.'
                            )
                    elif selected.replies.filter(category='meetings').exists():
                        raise ValidationError(
                            'A meeting invitation already exists for this inbox item.'
                        )
                    meeting_at = _parse_meeting_datetime(request.POST.get('meeting_at', '').strip())
                    meeting_location = request.POST.get('meeting_location', '').strip()
                    if len(meeting_location) > 255:
                        raise ValidationError('Keep the meeting location under 256 characters.')
                    parent_message = meeting_root or selected
                    group_key = _meeting_group_key(selected)
                    with transaction.atomic():
                        outbound = _create_inbox_message(
                            student.user,
                            request.user,
                            'meetings',
                            'Meeting invitation',
                            text,
                            related=student,
                            parent=parent_message,
                            group_key=group_key,
                            mandatory=True,
                            action_state='pending',
                            meeting_at=meeting_at,
                            meeting_location=meeting_location,
                        )
                        create_in_app_notification(
                            student.user,
                            'mentor_message',
                            'Meeting invitation',
                            'A meeting invitation is waiting in your inbox.',
                            inbox_message=outbound,
                        )
                        if selected.category == 'meetings':
                            meeting_root.action_state = 'pending'
                            meeting_root.save(update_fields=['action_state'])
                            if selected.pk != meeting_root.pk:
                                selected.action_state = 'rescheduled'
                                selected.save(update_fields=['action_state'])
                        else:
                            selected.action_state = 'meeting_set'
                            selected.save(update_fields=['action_state'])
                else:
                    outbound = _create_inbox_message(
                        student.user,
                        request.user,
                        'mentor',
                        'A message from your academic team',
                        text,
                        related=student,
                        parent=selected,
                        group_key=f'thread-{selected.pk}',
                    )
                    create_in_app_notification(
                        student.user,
                        'mentor_message',
                        'New message from your academic team',
                        'Open your inbox to read it.',
                        inbox_message=outbound,
                    )
                django_messages.success(request, 'The student has been sent a message.')
                return redirect('inbox_detail', message_id=selected.pk)
            elif action == 'write_note':
                if not note:
                    raise ValidationError('Write a note before saving.')
                _create_inbox_message(
                    request.user,
                    request.user,
                    'internal_note',
                    'Private staff note',
                    note[:2000],
                    related=student,
                    parent=selected,
                )
                django_messages.success(request, 'The private staff note has been saved.')
            elif action == 'escalate_hod':
                if student is None:
                    raise ValidationError('This message is not linked to a student.')
                hods = _role_users('hod', student.institution_id, student.department)
                created = 0
                for hod in hods:
                    escalation = _create_inbox_message(
                        hod,
                        request.user,
                        'escalated_cases',
                        'A department case needs review',
                        'A case in your department needs a supportive review.',
                        related=student,
                        parent=selected,
                    )
                    create_in_app_notification(
                        hod, 'staff_update', 'Department case needs review',
                        'Open your inbox to review a newly escalated case.',
                        inbox_message=escalation,
                    )
                    created += 1
                if not created:
                    raise ValidationError('No department head is available for this case.')
                selected.action_state = 'escalated'
                selected.save(update_fields=['action_state'])
                django_messages.success(request, 'The case has been sent to the department head.')
            else:
                return HttpResponseForbidden('This action is not available.')
        elif role == 'hod' and selected is not None:
            student = _related_student(selected)
            if action == 'acknowledge' and selected.category == 'escalated_cases':
                selected.acknowledged_at = timezone.now()
                selected.action_state = 'acknowledged'
                selected.read_at = selected.read_at or timezone.now()
                selected.save(update_fields=['acknowledged_at', 'action_state', 'read_at'])
                django_messages.success(request, 'The department case has been acknowledged.')
            elif action in {'reassign', 'remind_mentor'}:
                if student is None:
                    raise ValidationError('This message is not linked to a department student.')
                if action == 'remind_mentor' and len(note) > 1000:
                    raise ValidationError('Please keep your message under 1,000 characters.')
                if action == 'reassign':
                    mentor = get_object_or_404(
                        FacultyMentor.objects.select_related('user').filter(
                            institution_id=student.institution_id,
                            department=student.department,
                            user__profile__role='mentor',
                            user__is_active=True,
                        ),
                        pk=request.POST.get('mentor_id'),
                    )
                    student.mentor = mentor
                    student.save(update_fields=['mentor'])
                    recipient = mentor.user
                    subject = 'A student was assigned to your support queue'
                    action_state = 'reassigned'
                else:
                    if student.mentor_id is None or student.mentor.user_id is None:
                        raise ValidationError('No mentor is assigned to this student.')
                    recipient = student.mentor.user
                    subject = 'A department head sent a follow-up reminder'
                    action_state = selected.action_state
                mentor_message = _create_inbox_message(
                    recipient,
                    request.user,
                    'support_flags',
                    subject,
                    note if action == 'remind_mentor' and note else
                    'Please review the assigned case and record the next supportive step.',
                    related=student,
                    parent=selected,
                )
                create_in_app_notification(
                    recipient,
                    'staff_update',
                    subject,
                    'Open your inbox to read the department head’s message.'
                    if action == 'remind_mentor' and note else mentor_message.body,
                    inbox_message=mentor_message,
                )
                if action == 'reassign':
                    selected.action_state = action_state
                    record_audit(
                        'inbox.case_reassigned',
                        actor=request.user.username,
                        details={'message_id': selected.pk, 'student_id': student.pk, 'mentor_id': mentor.pk},
                        institution_id=student.institution_id,
                    )
                selected.acknowledged_at = selected.acknowledged_at or timezone.now()
                selected.save(update_fields=['action_state', 'acknowledged_at'])
                django_messages.success(request, 'The mentor has been updated.')
            elif action == 'escalate_dean':
                profile = _profile(request.user)
                deans = _role_users('dean', profile.institution_id) if profile else User.objects.none()
                count = 0
                for dean in deans:
                    _create_inbox_message(
                        dean,
                        request.user,
                        'repeated_breaches',
                        'Department summary needs review',
                        'A department support summary has been escalated for review.',
                        parent=selected,
                        group_key=f'department-summary-{profile.institution_id}-{profile.department}',
                        institution_id=profile.institution_id,
                    )
                    count += 1
                if not count:
                    raise ValidationError('No dean is available for this institution.')
                selected.action_state = 'escalated_to_dean'
                selected.acknowledged_at = selected.acknowledged_at or timezone.now()
                selected.save(update_fields=['action_state', 'acknowledged_at'])
                django_messages.success(request, 'An aggregate summary has been sent to the dean.')
            else:
                return HttpResponseForbidden('This action is not available.')
        elif role == 'dean' and selected is not None:
            if action in {'approve', 'reject'} and selected.category == 'approvals':
                selected.action_state = action + 'd' if action == 'approve' else 'rejected'
                selected.acknowledged_at = timezone.now()
                selected.save(update_fields=['action_state', 'acknowledged_at'])
                if selected.sender_id:
                    _create_inbox_message(
                        selected.sender,
                        request.user,
                        'approvals',
                        'Approval decision recorded',
                        'The submitted request has been ' + ('approved.' if action == 'approve' else 'rejected.'),
                        parent=selected,
                        institution_id=_profile(request.user).institution_id,
                    )
                django_messages.success(request, 'The decision has been recorded.')
            elif action == 'message_hod':
                profile = _profile(request.user)
                hods = _role_users('hod', profile.institution_id) if profile else User.objects.none()
                text = note.strip()
                if not text or len(text) > 1000:
                    raise ValidationError('Write a message of up to 1,000 characters.')
                for hod in hods:
                    _create_inbox_message(
                        hod,
                        request.user,
                        'dean_messages',
                        'A message from the dean',
                        text,
                        parent=selected,
                        institution_id=profile.institution_id,
                    )
                django_messages.success(request, 'Your message has been sent to department heads.')
            else:
                return HttpResponseForbidden('This action is not available.')
        elif role == 'admin':
            if action == 'broadcast':
                subject = request.POST.get('subject', '').strip()[:200]
                body = request.POST.get('body', '').strip()[:2000]
                if not subject or not body:
                    raise ValidationError('Enter both a subject and message for the notice.')
                admin_profile = _profile(request.user)
                recipients = User.objects.filter(
                    is_active=True,
                    profile__isnull=False,
                    profile__role__in=ROLE_CATEGORIES,
                )
                if admin_profile and admin_profile.institution_id:
                    recipients = recipients.filter(profile__institution_id=admin_profile.institution_id)
                if recipients.filter(profile__role='student').exists():
                    _student_message_text(subject)
                    _student_message_text(body)
                count = 0
                for recipient in recipients.exclude(pk=request.user.pk):
                    _create_inbox_message(
                        recipient,
                        request.user,
                        'system',
                        subject,
                        body,
                        mandatory=False,
                        institution_id=admin_profile.institution_id if admin_profile else None,
                    )
                    count += 1
                django_messages.success(request, f'Notice sent to {count} accounts.')
            elif action == 'retry_sync' and selected is not None:
                related = selected.related_object
                if not isinstance(related, QuarantinedRecord):
                    raise ValidationError('This message has no stored row available to retry.')
                import_id = _profile(request.user).institution_id
                try:
                    reprocess_quarantined_record(
                        related.pk,
                        import_id,
                        request.user,
                        related.raw_payload,
                    )
                except PermissionError as exc:
                    raise ValidationError(str(exc)) from exc
                selected.action_state = 'retry_requested'
                selected.save(update_fields=['action_state'])
                django_messages.success(request, 'The stored row retry has been submitted.')
            else:
                return HttpResponseForbidden('This action is not available.')
        else:
            return HttpResponseForbidden('This action is not available.')
    except ValidationError as exc:
        django_messages.error(request, '; '.join(exc.messages))
    return redirect('inbox_detail', message_id=selected.pk) if selected else redirect('inbox')


@role_required('hod')
@require_GET
def inbox_report_export(request):
    scoped_messages = _role_scoped_messages(request.user, 'hod')
    rows = scoped_messages.values('category').distinct()
    categories = _role_categories('hod')
    counts = {
        row['category']: Message.objects.filter(
            pk__in=scoped_messages.values('pk'),
            category=row['category'],
        ).count()
        for row in rows
    }
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="department-inbox-summary.csv"'
    response.write('Category,Messages\n')
    for category, label in categories:
        response.write(f'"{label}",{counts.get(category, 0)}\n')
    record_audit(
        'inbox.department_report_exported',
        actor=request.user.username,
        details={'categories': len(categories)},
        institution_id=_profile(request.user).institution_id if _profile(request.user) else None,
    )
    return response


@role_required()
@require_POST
def set_message_read_state(request, message_id):
    message = get_object_or_404(_role_scoped_messages(request.user), pk=message_id)
    state = request.POST.get('state')
    if state == 'read' and message.read_at is None:
        message.read_at = timezone.now()
        message.save(update_fields=['read_at'])
        Notification.objects.filter(
            user=request.user,
            inbox_message=message,
            read_at__isnull=True,
        ).update(read_at=message.read_at)
    elif state == 'unread' and message.read_at is not None:
        message.read_at = None
        message.save(update_fields=['read_at'])
        Notification.objects.filter(user=request.user, inbox_message=message).update(read_at=None)
    return redirect('inbox')


@role_required()
@require_POST
def set_notification_read_state(request, notification_id):
    notification = get_object_or_404(
        _legacy_inbox_queryset(request.user),
        pk=notification_id,
    )
    state = request.POST.get('state')
    if state == 'read' and notification.read_at is None:
        notification.read_at = timezone.now()
        notification.save(update_fields=['read_at'])
        if notification.inbox_message_id:
            Message.objects.filter(
                pk=notification.inbox_message_id,
                recipient=request.user,
                read_at__isnull=True,
            ).update(read_at=notification.read_at)
    elif state == 'unread' and notification.read_at is not None:
        notification.read_at = None
        notification.save(update_fields=['read_at'])
        if notification.inbox_message_id:
            Message.objects.filter(
                pk=notification.inbox_message_id,
                recipient=request.user,
            ).update(read_at=None)
    return redirect('inbox')


@role_required()
@require_POST
def mark_inbox_read(request):
    role = user_role(request.user)
    now = timezone.now()
    messages = _role_scoped_messages(request.user, role).filter(read_at__isnull=True)
    messages.update(read_at=now)
    _legacy_scope_queryset(request.user, role).filter(read_at__isnull=True).update(read_at=now)
    return redirect('inbox')


@role_required()
@require_POST
def delete_inbox_message(request, message_id):
    message = get_object_or_404(_role_scoped_messages(request.user), pk=message_id)
    if message.is_mandatory:
        return HttpResponseForbidden('Mandatory messages cannot be deleted.')
    message.delete()
    return redirect('inbox')


@role_required()
def legacy_notification_inbox(request):
    return inbox_page(request)
