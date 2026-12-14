from django.conf import settings
from django.contrib.auth import views as auth_views
from django.urls import path, reverse_lazy

from . import views
from .auth_views import InstitutionLoginView
from .forms import DiagnosticPasswordResetForm, RateLimitedAuthenticationForm
from .inbox import (
    delete_inbox_message,
    inbox_message_action,
    inbox_page,
    inbox_report_export,
    mark_inbox_read,
    set_message_read_state,
    set_notification_read_state,
)
from .mfa_views import challenge_totp, setup_totp
from .oidc_views import oidc_callback, oidc_login
from .views_assignment_tracker import (
    assignment_detail,
    assignment_extension_request,
    assignment_note,
    student_assignment_tracker,
)
from .views_lms_activity import student_lms_activity
from .views_my_progress import (
    student_my_progress,
    student_progress_intervention_detail,
    student_progress_snapshot_detail,
)
from .views_recommended_actions import (
    save_recommended_action_note,
    student_recommended_actions,
    submit_recommended_action_feedback,
    update_recommended_action_status,
)
from .views_risk_analysis import request_data_review, student_risk_analysis
from .views_student_assessments import StudentAssessmentsView
from .views_student_mentoring import (
    cancel_student_mentoring_request,
    create_student_mentoring_request,
    remind_student_mentoring_request,
    student_mentoring,
    update_student_mentoring_note,
)

urlpatterns = [
    path('dev/components/', views.component_gallery, name='component_gallery'),
    path('healthz/', views.health_check, name='health_check'),
    path('readyz/', views.readiness_check, name='readiness_check'),
    path('api/docs/', views.api_docs, name='api_docs'),
    path('api/schema/', views.api_schema, name='api_schema'),
    path('', views.index, name='index'),
    path(
        'login/',
        InstitutionLoginView.as_view(
            template_name='riskapp/login.html',
            authentication_form=RateLimitedAuthenticationForm,
            extra_context={'oidc_login_enabled': settings.OIDC_LOGIN_ENABLED},
        ),
        name='login',
    ),
    path(
        'password-reset/',
        auth_views.PasswordResetView.as_view(
            template_name='registration/password_reset_form.html',
            email_template_name='registration/password_reset_email.html',
            subject_template_name='registration/password_reset_subject.txt',
            form_class=DiagnosticPasswordResetForm,
            success_url=reverse_lazy('password_reset_done'),
        ),
        name='password_reset',
    ),
    path(
        'password-reset/done/',
        auth_views.PasswordResetDoneView.as_view(
            template_name='registration/password_reset_done.html',
        ),
        name='password_reset_done',
    ),
    path(
        'reset/<uidb64>/<token>/',
        auth_views.PasswordResetConfirmView.as_view(
            template_name='registration/password_reset_confirm.html',
            success_url=reverse_lazy('password_reset_complete'),
        ),
        name='password_reset_confirm',
    ),
    path(
        'reset/complete/',
        auth_views.PasswordResetCompleteView.as_view(
            template_name='registration/password_reset_complete.html',
        ),
        name='password_reset_complete',
    ),
    path('mfa/setup/', setup_totp, name='mfa_setup'),
    path('mfa/challenge/', challenge_totp, name='mfa_challenge'),
    path('oidc/login/', oidc_login, name='oidc_login'),
    path('oidc/callback/', oidc_callback, name='oidc_callback'),
    path('logout/', views.logout_view, name='logout'),
    path('search/', views.search, name='search'),
    path('command-palette/students/', views.command_palette_students, name='command_palette_students'),
    path('dashboard/', views.dashboard, name='dashboard'),
    path('mentor/interventions/', views.mentor_section, {'section': 'interventions'}, name='mentor_interventions'),
    path('mentor/interventions/create/', views.mentor_record_intervention, name='mentor_record_intervention'),
    path('mentor/sessions/', views.mentor_section, {'section': 'sessions'}, name='mentor_sessions'),
    path(
        'mentor/sessions/<int:request_id>/close/',
        views.mentor_close_session_request,
        name='mentor_close_session_request',
    ),
    path('mentor/progress/', views.mentor_section, {'section': 'progress'}, name='mentor_progress'),
    path('mentor/reports/', views.mentor_section, {'section': 'reports'}, name='mentor_reports'),
    path('mentor/profile/', views.mentor_section, {'section': 'profile'}, name='mentor_profile'),
    path('student/profile/', views.student_portal_section, {'section': 'profile'}, name='student_profile'),
    path('student/planner/', views.student_portal_section, {'section': 'planner'}, name='student_planner'),
    path('student/planner/calendar.ics', views.student_calendar_export, name='student_calendar_export'),
    path('student/attendance/', views.student_portal_section, {'section': 'attendance'}, name='student_attendance'),
    path('student/assessments/', StudentAssessmentsView.as_view(), name='student_assessments'),
    path('student/assignments/', student_assignment_tracker, name='student_assignments'),
    path('student/assignments/<int:assignment_id>/detail/', assignment_detail, name='assignment_detail'),
    path('student/assignments/<int:assignment_id>/note/', assignment_note, name='assignment_note'),
    path(
        'student/assignments/<int:assignment_id>/extension/',
        assignment_extension_request,
        name='assignment_extension_request',
    ),
    path('student/lms/', student_lms_activity, name='student_lms'),
    path(
        'student/risk-analysis/data-review/',
        request_data_review,
        name='student_data_review_request',
    ),
    path('student/risk-analysis/', student_risk_analysis, name='student_risk_analysis'),
    path('student/recommendations/', student_recommended_actions, name='student_recommendations'),
    path(
        'student/recommendations/actions/<int:action_id>/status/',
        update_recommended_action_status,
        name='student_recommended_action_status',
    ),
    path(
        'student/recommendations/actions/<int:action_id>/note/',
        save_recommended_action_note,
        name='student_recommended_action_note',
    ),
    path(
        'student/recommendations/actions/<int:action_id>/feedback/',
        submit_recommended_action_feedback,
        name='student_recommended_action_feedback',
    ),
    path('student/mentoring/', student_mentoring, name='student_mentoring'),
    path('student/mentoring/request/', create_student_mentoring_request, name='student_mentoring_request'),
    path(
        'student/mentoring/requests/<int:request_id>/note/',
        update_student_mentoring_note,
        name='student_mentoring_note',
    ),
    path(
        'student/mentoring/requests/<int:request_id>/remind/',
        remind_student_mentoring_request,
        name='student_mentoring_reminder',
    ),
    path(
        'student/mentoring/requests/<int:request_id>/cancel/',
        cancel_student_mentoring_request,
        name='student_mentoring_cancel',
    ),
    path(
        'student/notifications/', views.student_portal_section,
        {'section': 'notifications'}, name='student_notifications',
    ),
    path('student/progress/', student_my_progress, name='student_progress'),
    path(
        'student/progress/snapshots/<int:snapshot_id>/',
        student_progress_snapshot_detail,
        name='student_progress_snapshot_detail',
    ),
    path(
        'student/progress/check-ins/<int:intervention_id>/',
        student_progress_intervention_detail,
        name='student_progress_intervention_detail',
    ),
    path('student/support/', views.student_portal_section, {'section': 'support'}, name='student_support'),
    path(
        'student/actions/<slug:action_key>/complete/',
        views.complete_student_action,
        name='complete_student_action',
    ),
    path('inbox/', inbox_page, name='inbox'),
    path('inbox/mark-all-read/', mark_inbox_read, name='mark_inbox_read'),
    path('inbox/export.csv', inbox_report_export, name='inbox_report_export'),
    path('inbox/actions/', inbox_message_action, name='inbox_action'),
    path('inbox/<int:message_id>/actions/', inbox_message_action, name='inbox_message_action'),
    path('inbox/<int:message_id>/state/', set_message_read_state, name='set_message_read_state'),
    path(
        'inbox/notifications/<int:notification_id>/state/',
        set_notification_read_state,
        name='set_notification_read_state',
    ),
    path('inbox/<int:message_id>/delete/', delete_inbox_message, name='delete_inbox_message'),
    path('inbox/<int:message_id>/', inbox_page, name='inbox_detail'),
    path('my-mentor-chat-request/', views.request_mentor_chat, name='request_mentor_chat'),
    path('analytics/', views.analytics, name='analytics'),
    path('analytics/export.csv', views.analytics_export, name='analytics_export'),
    path('analytics/export.pdf', views.analytics_export, name='analytics_export_pdf'),
    path('admin-dashboard/', views.admin_dashboard, name='admin_dashboard'),
    path('model-versions/', views.model_versions, name='model_versions'),
    path('data-imports/', views.data_imports, name='data_imports'),
    path('admin-enrolments/', views.admin_enrolments, name='admin_enrolments'),
    path(
        'admin-enrolments/<int:enrolment_id>/edit/',
        views.admin_enrolments,
        name='admin_enrolment_edit',
    ),
    path(
        'data-imports/quarantine/<int:record_id>/reprocess/',
        views.reprocess_quarantined,
        name='reprocess_quarantined',
    ),
    path('data-imports/examples/<str:source_type>.csv', views.data_import_example, name='data_import_example'),
    path('admin-users/', views.admin_users, name='admin_users'),
    path('admin-users/<int:user_id>/', views.admin_user_edit, name='admin_user_edit'),
    path('admin-notifications/', views.admin_notification_templates, name='admin_notification_templates'),
    path(
        'admin-notifications/<int:template_id>/',
        views.admin_notification_template_edit,
        name='admin_notification_template_edit',
    ),
    path('audit-log/', views.audit_log, name='audit_log'),
    path('audit-log/export.csv', views.audit_log, name='audit_log_export'),
    path('audit-log/export.pdf', views.audit_log, name='audit_log_export_pdf'),
    path('notification-preferences/', views.notification_preferences, name='notification_preferences'),
    path('notifications/', views.notification_inbox, name='notification_inbox'),
    path('notifications/dropdown/', views.notification_dropdown, name='notification_dropdown'),
    path('notifications/updates/', views.notification_updates, name='notification_updates'),
    path('my-data/', views.privacy_requests, name='privacy_requests'),
    path('privacy/notice/', views.privacy_notice, name='privacy_notice'),
    path(
        'privacy-requests/<int:request_id>/review/',
        views.review_privacy_request,
        name='review_privacy_request',
    ),
    path(
        'privacy-requests/<int:request_id>/withdraw/',
        views.withdraw_privacy_request,
        name='withdraw_privacy_request',
    ),
    path(
        'notifications/<int:notification_id>/read/',
        views.mark_notification_read,
        name='mark_notification_read',
    ),
    path('alerts/', views.mentor_inbox, name='mentor_inbox'),
    path('alerts/<int:alert_id>/details/', views.mentor_alert_drawer, name='mentor_alert_drawer'),
    path('alerts/acknowledge-selected/', views.acknowledge_alerts, name='acknowledge_alerts'),
    path(
        'alerts/acknowledge-selected/undo/',
        views.undo_bulk_acknowledgements,
        name='undo_bulk_acknowledgements',
    ),
    path('alerts/resolve-selected/', views.resolve_alerts, name='resolve_alerts'),
    path('alerts/<int:alert_id>/acknowledge/', views.acknowledge_alert, name='acknowledge_alert'),
    path('alerts/<int:alert_id>/resolve/', views.resolve_alert, name='resolve_alert'),
    path(
        'alerts/<int:alert_id>/flag-false-positive/',
        views.flag_false_positive,
        name='flag_false_positive',
    ),
    path('student/<int:student_id>/', views.student_detail, name='student_detail'),
    path('my-data/export/', views.export_my_student_data, name='export_my_student_data'),
    path('student/<int:student_id>/intervene/', views.record_intervention, name='record_intervention'),
    path(
        'student/<int:student_id>/interventions/<int:intervention_id>/follow-up/',
        views.record_follow_up,
        name='record_follow_up',
    ),
    path('api/health/', views.api_health, name='api_health'),
    path('api/v1/students/<int:student_id>/risk/', views.api_student_risk, name='api_student_risk'),
    path('api/v1/alerts/', views.api_alerts, name='api_alerts'),
    path(
        'api/v1/alerts/<int:alert_id>/acknowledge/',
        views.api_acknowledge_alert,
        name='api_acknowledge_alert',
    ),
    path('api/v1/interventions/', views.api_interventions, name='api_interventions'),
    path('api/v1/analytics/risk-distribution/', views.api_analytics, name='api_analytics'),
    path('api/v1/analytics/trends/', views.api_analytics_trends, name='api_analytics_trends'),
    path('api/v1/admin/model-versions/', views.api_model_versions, name='api_model_versions'),
]
