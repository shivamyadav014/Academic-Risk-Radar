from django.conf import settings
from django.urls import reverse

from .access import user_role
from .models import Notification

PAGE_TITLES = {
    'dashboard': 'Overview',
    'student_profile': 'My academic profile',
    'student_planner': 'My academic planner',
    'student_attendance': 'My attendance',
    'student_assessments': 'My assessments',
    'student_assignments': 'Assignment tracker',
    'student_lms': 'LMS activity',
    'student_risk_analysis': 'My risk analysis',
    'student_recommendations': 'Recommended actions',
    'student_mentoring': 'Mentoring sessions',
    'student_notifications': 'Notifications',
    'student_progress': 'My progress',
    'student_support': 'Help & support',
    'mentor_interventions': 'Intervention records',
    'mentor_sessions': 'Mentoring sessions',
    'mentor_progress': 'Progress tracking',
    'mentor_reports': 'Reports',
    'mentor_profile': 'Profile',
    'mentor_section': 'Mentor workspace',
    'index': 'Students',
    'student_detail': 'Student profile',
    'analytics': 'Analytics',
    'mentor_inbox': 'Mentor inbox',
    'notification_preferences': 'Notification preferences',
    'admin_dashboard': 'Workbench',
    'model_versions': 'Risk models',
    'data_imports': 'Data imports',
    'admin_users': 'User accounts',
    'admin_user_edit': 'Edit account',
    'admin_enrolments': 'Student enrolments',
    'admin_enrolment_edit': 'Edit enrolment',
    'admin_notification_templates': 'Message templates',
    'admin_notification_template_edit': 'Edit message template',
    'audit_log': 'Audit trail',
    'privacy_requests': 'My data & privacy',
    'privacy_notice': 'Privacy notice',
    'mfa_setup': 'Set up administrator verification',
    'mfa_challenge': 'Verify sign-in',
    'search': 'Search students',
    'command_palette_students': 'Command palette',
    'notification_dropdown': 'Notifications',
    'inbox': 'Inbox',
    'inbox_detail': 'Inbox',
    'notification_inbox': 'Inbox',
}

ROLE_NAVIGATION = {
    'student': (
        ('dashboard', 'My overview', 'home', ('dashboard',)),
        ('student_profile', 'My academic profile', 'book', ('student_profile',)),
        ('student_planner', 'My academic planner', 'calendar', ('student_planner', 'student_calendar_export')),
        ('student_attendance', 'My attendance', 'chart', ('student_attendance',)),
        ('student_assessments', 'My assessments', 'book', ('student_assessments',)),
        ('student_assignments', 'Assignment tracker', 'check', ('student_assignments',)),
        ('student_lms', 'LMS activity', 'layers', ('student_lms',)),
        ('student_risk_analysis', 'My risk analysis', 'chart', ('student_risk_analysis',)),
        ('student_recommendations', 'Recommended actions', 'check', ('student_recommendations',)),
        ('student_mentoring', 'Mentoring sessions', 'users', ('student_mentoring',)),
        ('inbox', 'Inbox', 'inbox', (
            'inbox', 'inbox_detail', 'notification_inbox', 'student_notifications',
        )),
        ('student_progress', 'My progress', 'chart', ('student_progress',)),
        ('student_support', 'Help & support', 'help', ('student_support',)),
        ('privacy_requests', 'My data & privacy', 'privacy', ('privacy_requests', 'export_my_student_data')),
    ),
    'instructor': (
        ('dashboard', 'Course overview', 'home', ('dashboard',)),
        ('index', 'My students', 'users', ('index', 'student_detail')),
        ('analytics', 'Analytics', 'chart', ('analytics', 'analytics_export', 'analytics_export_pdf')),
        ('inbox', 'Inbox', 'inbox', ('inbox', 'inbox_detail', 'notification_inbox')),
    ),
    'mentor': (
        ('dashboard', 'Overview', 'home', ('dashboard',)),
        ('index', 'My mentees', 'users', ('index',)),
        ('mentor_inbox', 'At-risk students', 'alert', ('mentor_inbox', 'mentor_alert_drawer')),
        ('mentor_interventions', 'Intervention records', 'check', ('mentor_interventions',)),
        ('mentor_sessions', 'Mentoring sessions', 'users', ('mentor_sessions',)),
        ('mentor_progress', 'Progress tracking', 'chart', ('mentor_progress',)),
        ('inbox', 'Inbox', 'inbox', ('inbox', 'inbox_detail', 'notification_inbox')),
        (
            'mentor_reports', 'Reports', 'chart',
            ('mentor_reports', 'analytics', 'analytics_export', 'analytics_export_pdf'),
        ),
        ('mentor_profile', 'Profile', 'privacy', ('mentor_profile',)),
    ),
    'hod': (
        ('dashboard', 'Department overview', 'home', ('dashboard',)),
        ('index', 'Students', 'users', ('index', 'student_detail')),
        ('analytics', 'Analytics', 'chart', ('analytics', 'analytics_export', 'analytics_export_pdf')),
        ('inbox', 'Inbox', 'inbox', ('inbox', 'inbox_detail', 'notification_inbox')),
    ),
    'dean': (
        ('dashboard', 'Institution overview', 'home', ('dashboard',)),
        ('analytics', 'Analytics', 'chart', ('analytics', 'analytics_export', 'analytics_export_pdf')),
        ('audit_log', 'Audit summary', 'shield', ('audit_log', 'audit_log_export', 'audit_log_export_pdf')),
        ('inbox', 'Inbox', 'inbox', ('inbox', 'inbox_detail', 'notification_inbox')),
    ),
    'admin': (
        ('dashboard', 'Workbench', 'home', ('dashboard', 'admin_dashboard')),
        ('model_versions', 'Model versions', 'layers', ('model_versions',)),
        ('data_imports', 'Data imports', 'upload', ('data_imports', 'reprocess_quarantined', 'data_import_example')),
        ('admin_users', 'Users & roles', 'users', ('admin_users', 'admin_user_edit')),
        (
            'admin_enrolments',
            'Student enrolments',
            'book',
            ('admin_enrolments', 'admin_enrolment_edit'),
        ),
        (
            'admin_notification_templates',
            'Message templates',
            'mail',
            ('admin_notification_templates', 'admin_notification_template_edit'),
        ),
        ('audit_log', 'Audit', 'shield', ('audit_log', 'audit_log_export', 'audit_log_export_pdf')),
        ('inbox', 'Inbox', 'inbox', ('inbox', 'inbox_detail', 'notification_inbox')),
    ),
}


def current_user_role(request):
    role = user_role(request.user)
    page_name = getattr(getattr(request, 'resolver_match', None), 'url_name', None)
    user = request.user
    shell_display_name = 'Guest'
    if user.is_authenticated:
        shell_display_name = user.get_full_name().strip() or user.username
    context = {
        'user_role': role,
        'page_title': PAGE_TITLES.get(page_name, 'Workspace'),
        'prototype_mode': settings.PROTOTYPE_MODE,
        'notifications': [],
        'unread_notification_count': 0,
        'navigation_items': [],
        'shell_display_name': shell_display_name,
        'mentor_avatar_initials': '',
    }
    # The notification fragment does not render the application shell.
    if page_name == 'notification_dropdown':
        return context
    if role == 'mentor' and page_name == 'index':
        context['page_title'] = 'My mentees'
    if request.user.is_authenticated:
        if role == 'student':
            from profiles.models import Student

            student = Student.objects.filter(user=request.user).only('name').first()
            if student:
                context['shell_display_name'] = student.name
        elif role == 'mentor':
            from profiles.models import FacultyMentor

            from .student_mentoring import mentor_initials

            mentor = FacultyMentor.objects.filter(user=request.user).only('name').first()
            if mentor:
                context['shell_display_name'] = mentor.name
                context['mentor_avatar_initials'] = mentor_initials(mentor.name)
        from .inbox import (
            _legacy_inbox_queryset,
            _legacy_scope_queryset,
            _role_scoped_messages,
        )

        profile = getattr(request.user, 'profile', None) if role == 'admin' else None
        institution_id = getattr(profile, 'institution_id', None)
        context['navigation_items'] = [
            {
                'label': label,
                'icon': icon,
                'url': reverse(url_name),
                'active': page_name in active_names,
            }
            for url_name, label, icon, active_names in ROLE_NAVIGATION.get(role, ())
            if not (
                role == 'student'
                and page_name in {'inbox', 'inbox_detail', 'notification_inbox'}
                and url_name == 'student_risk_analysis'
            )
            if (
                role != 'admin'
                or url_name not in {'data_imports', 'admin_enrolments'}
                or institution_id is not None
            )
        ]
        is_student_inbox = role == 'student' and page_name in {'inbox', 'inbox_detail', 'notification_inbox'}
        if page_name == 'notification_dropdown' or is_student_inbox:
            user_notifications = Notification.objects.none()
            context['notifications'] = []
            context['unread_notification_count'] = (
                Notification.objects.filter(
                    user=request.user,
                    kind='mentor_message',
                    inbox_message__recipient=request.user,
                    inbox_message__category__in=('mentor', 'meetings'),
                    read_at__isnull=True,
                ).count()
                if is_student_inbox else 0
            )
        else:
            user_notifications = _legacy_scope_queryset(request.user, role)
            context['notifications'] = user_notifications[:5]
            context['unread_notification_count'] = user_notifications.filter(
                read_at__isnull=True
            ).count()
        context['notification_latest_id'] = (
            _legacy_scope_queryset(request.user, role)
            .order_by('-pk')
            .values_list('pk', flat=True)
            .first()
            or 0
        )
        unread_messages = _role_scoped_messages(request.user, role).filter(read_at__isnull=True)
        legacy_inbox_unread = _legacy_inbox_queryset(request.user, role).filter(
            read_at__isnull=True
        )
        context['inbox_unread_count'] = unread_messages.count() + legacy_inbox_unread.count()
    if role == 'student':
        context.update({
            'privacy_notice_version': settings.PRIVACY_NOTICE_VERSION,
            'privacy_notice_text': settings.PRIVACY_NOTICE_TEXT,
            'privacy_notice_acknowledged': request.user.privacy_notice_acknowledgements.filter(
                notice_version=settings.PRIVACY_NOTICE_VERSION
            ).exists(),
        })
    return context
