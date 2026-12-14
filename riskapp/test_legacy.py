import re
import smtplib
from datetime import date, timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import Group, User
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlsafe_base64_encode
from redis.exceptions import RedisError

from alerts.models import Alert
from governance.models import AuditEntry
from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    DataImportLog,
    LmsActivity,
    QuarantinedRecord,
)
from ingestion.services import import_source_file
from ingestion.tasks import process_import_file
from interventions.models import Intervention, MentorChatRequest
from interventions.services import request_mentor_chat
from profiles.models import (
    Course,
    Enrolment,
    FacultyMentor,
    Institution,
    MentorAssignment,
    Section,
    Student,
    UserProfile,
)
from scoring.models import RiskModelVersion, RiskSnapshot

from . import attendance_logic
from .forms import DiagnosticPasswordResetForm, StudentMentorAssignmentForm
from .models import (
    ActionFeedback,
    ActionNote,
    Message,
    Notification,
    NotificationPreference,
    NotificationTemplate,
    StudentActionProgress,
)
from .recommended_actions import (
    _summary,
    filter_and_sort_actions,
    recommended_actions_page_data,
    status_transition_error,
)
from .risk_engine import score_risk
from .templatetags.ui_copy import risk_factor_label


class AttendanceLogicTests(SimpleTestCase):
    def test_band_boundaries(self):
        bands = (
            (100, 'ok'),
            (76.0, 'ok'),
            (75.9, 'mid'),
            (66.0, 'mid'),
            (65.9, 'warn'),
            (56.0, 'warn'),
            (55.9, 'low'),
            (0, 'low'),
        )
        for percentage, expected in bands:
            with self.subTest(percentage=percentage):
                self.assertEqual(attendance_logic.band(percentage), expected)

    def test_summary_band_uses_unrounded_percentage(self):
        summary = attendance_logic.summarize([{
            'course_id': 1,
            'course_code': 'CSE101',
            'course_name': 'Foundations',
            'attended': 7596,
            'total': 10000,
            'recorded_on': date(2026, 8, 20),
        }])[0]

        self.assertEqual(summary['percentage'], 76.0)
        self.assertEqual(summary['band'], 'mid')

    def test_delta_presentation(self):
        cases = (
            (None, ('—', 'muted')),
            (0, ('→ 0', 'neutral')),
            (2.5, ('▲ 2.5', 'positive')),
            (-3, ('▼ 3', 'negative')),
        )
        for delta, expected in cases:
            with self.subTest(delta=delta):
                self.assertEqual(attendance_logic.delta_presentation(delta), expected)

    def test_recovery_text_is_bounded_and_supportive(self):
        self.assertEqual(
            attendance_logic.recovery_text(75, 100),
            "You're at or above the target.",
        )
        self.assertEqual(
            attendance_logic.recovery_text(70, 100),
            'Attend the next 20 classes in a row to reach 75%.',
        )
        over_limit = attendance_logic.recovery_text(50, 100)
        self.assertEqual(over_limit, 'Your mentor can help map out next steps.')
        self.assertNotRegex(over_limit, r'\d')

    def test_chart_date_range_uses_actual_record_dates(self):
        rows = [
            {
                'course_id': 1,
                'course_code': 'CSE101',
                'course_name': 'Foundations',
                'attended': 80,
                'total': 100,
                'recorded_on': date(2026, 8, 20),
            },
            {
                'course_id': 1,
                'course_code': 'CSE101',
                'course_name': 'Foundations',
                'attended': 75,
                'total': 100,
                'recorded_on': date(2026, 11, 11),
            },
        ]
        trend = attendance_logic.chart_payload(rows, date(2026, 1, 1))

        self.assertEqual(trend['date_range'], 'Aug 20 - Nov 11, 2026')
        self.assertEqual(trend['target'], attendance_logic.TARGET)
        self.assertEqual(trend['target_label'], attendance_logic.TARGET_LABEL)
        self.assertEqual(trend['datasets'][0]['bands'], ['ok', 'mid'])
        self.assertEqual(
            [
                (item['band'], item['min'], item['max'])
                for item in trend['band_ranges']
            ],
            [('low', 0, 56), ('warn', 56, 66), ('mid', 66, 76), ('ok', 76, 100)],
        )
        self.assertEqual(
            [item['label'] for item in trend['band_legend']],
            ['76-100%', '66-75%', '56-65%', '0-55%'],
        )


class RecommendedActionServiceTests(SimpleTestCase):
    def test_summary_handles_no_actions_and_counts_due_steps(self):
        today = date(2026, 12, 8)
        empty = _summary(80001, [], today)
        self.assertEqual(empty['progress_percent'], 0)
        self.assertEqual(empty['total_count'], 0)
        self.assertEqual(empty['message'], "No steps right now. We'll add suggestions when your indicators change.")

        due_today = StudentActionProgress(
            status=StudentActionProgress.STATUS_TODO,
            due_date=today,
        )
        due_soon = StudentActionProgress(
            status=StudentActionProgress.STATUS_IN_PROGRESS,
            due_date=today + timedelta(days=6),
        )
        outside_week = StudentActionProgress(
            status=StudentActionProgress.STATUS_TODO,
            due_date=today + timedelta(days=7),
        )
        summary = _summary(80002, [due_today, due_soon, outside_week], today)
        self.assertEqual(summary['todo_count'], 2)
        self.assertEqual(summary['in_progress_count'], 1)
        self.assertEqual(summary['due_this_week_count'], 2)
        self.assertEqual(summary['progress_percent'], 0)

    def test_status_transition_rules_accept_only_requested_transitions(self):
        allowed = {
            ('todo', 'in_progress'),
            ('in_progress', 'done'),
            ('todo', 'skipped'),
            ('in_progress', 'skipped'),
            ('done', 'todo'),
            ('skipped', 'todo'),
        }
        for current in ('todo', 'in_progress', 'done', 'skipped'):
            for target in ('todo', 'in_progress', 'done', 'skipped'):
                with self.subTest(current=current, target=target):
                    error = status_transition_error(current, target)
                    self.assertEqual(error is None, (current, target) in allowed)

    def test_filter_and_sort_actions_preserve_status_and_factor_constraints(self):
        actions = [
            {
                'status': 'todo',
                'factor_name': 'assessment',
                'priority': 10,
                'due_date': date(2026, 12, 10),
                'id': 1,
            },
            {
                'status': 'in_progress',
                'factor_name': 'attendance',
                'priority': 20,
                'due_date': date(2026, 12, 9),
                'id': 2,
            },
        ]
        result = filter_and_sort_actions(
            actions,
            status='in_progress',
            factor='attendance',
            sort='due_date',
        )
        self.assertEqual([action['id'] for action in result], [2])


class RoleAccessTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.student_user = User.objects.create_user(username='student1', password='password123')
        self.other_student_user = User.objects.create_user(username='student2', password='password123')
        self.mentor_user = User.objects.create_user(username='mentor1', password='password123')
        self.instructor_user = User.objects.create_user(username='instructor1', password='password123')
        self.hod_user = User.objects.create_user(username='hod1', password='password123')
        self.dean_user = User.objects.create_user(username='dean1', password='password123')
        self.admin_user = User.objects.create_user(username='admin1', password='password123', is_staff=True)

        UserProfile.objects.create(user=self.student_user, role='student')
        UserProfile.objects.create(user=self.other_student_user, role='student')
        UserProfile.objects.create(user=self.mentor_user, role='mentor')
        UserProfile.objects.create(user=self.instructor_user, role='instructor', department='CSE')
        UserProfile.objects.create(user=self.hod_user, role='hod', department='CSE')
        UserProfile.objects.create(user=self.dean_user, role='dean')
        UserProfile.objects.create(user=self.admin_user, role='admin')

        self.mentor = FacultyMentor.objects.create(name='Dr. Rao', email='rao@example.com', department='CSE')
        self.mentor.user = self.mentor_user
        self.mentor.save(update_fields=['user'])

        self.student = Student.objects.create(
            student_id='S001',
            name='Aisha Khan',
            email='aisha@example.com',
            programme='B.Tech CSE',
            department='CSE',
            year=2,
            mentor=self.mentor,
            user=self.student_user,
        )
        self.other_student = Student.objects.create(
            student_id='S002',
            name='Rohan Mehta',
            email='rohan@example.com',
            programme='B.Tech CSE',
            year=2,
            mentor=self.mentor,
            user=self.other_student_user,
        )
        self.unassigned_student = Student.objects.create(
            student_id='S003',
            name='Naina Shah',
            email='naina@example.com',
            programme='B.Tech CSE',
            year=2,
            mentor=None,
            user=None,
        )

        self.model = RiskModelVersion.objects.create(
            version_name='v1-test',
            attendance_weight=0.4,
            assessment_weight=0.4,
            assignment_weight=0.1,
            lms_weight=0.1,
            low_threshold=35,
            medium_threshold=55,
            high_threshold=75,
            is_active=True,
        )
        self.snapshot = RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            band='watch',
            score=62.5,
            contributing_factors={'attendance': 32.0, 'assessment': 74.0},
        )

    def force_admin_login(self):
        self.client.force_login(self.admin_user)
        session = self.client.session
        session['admin_mfa_verified'] = True
        session.save()

    def configure_enrolment_tenant(self):
        institution = Institution.objects.create(name='Enrolment workflow institution')
        admin_profile = self.admin_user.profile
        admin_profile.institution = institution
        admin_profile.save(update_fields=['institution'])
        for student in (self.student, self.other_student, self.unassigned_student):
            student.institution = institution
            student.save(update_fields=['institution'])
        for user in (self.student_user, self.other_student_user):
            user.profile.institution = institution
            user.profile.save(update_fields=['institution'])

        course = Course.objects.create(
            code='ENR101',
            name='Enrolment Fundamentals',
            institution=institution,
        )
        section = Section.objects.create(
            course=course,
            name='A',
            semester='Fall 2026',
            institution=institution,
        )
        parallel_section = Section.objects.create(
            course=course,
            name='B',
            semester='Fall 2026',
            institution=institution,
        )
        next_term_section = Section.objects.create(
            course=course,
            name='A',
            semester='Spring 2027',
            institution=institution,
        )
        other_course = Course.objects.create(
            code='ENR102',
            name='Enrolment Practicum',
            institution=institution,
        )
        other_course_section = Section.objects.create(
            course=other_course,
            name='A',
            semester='Fall 2026',
            institution=institution,
        )
        return (
            institution,
            course,
            section,
            parallel_section,
            next_term_section,
            other_course,
            other_course_section,
        )

    def test_health_check_is_public_for_platform_probes(self):
        response = self.client.get(reverse('health_check'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'status': 'ok'})

    def test_api_documentation_and_openapi_schema_are_public(self):
        docs = self.client.get(reverse('api_docs'))
        schema = self.client.get(reverse('api_schema'))

        self.assertEqual(docs.status_code, 200)
        self.assertContains(docs, reverse('api_schema'))
        self.assertEqual(schema.status_code, 200)
        self.assertTrue(schema['Content-Type'].startswith('application/vnd.oai.openapi'))
        self.assertIn(b'openapi: 3.1.0', b''.join(schema.streaming_content))

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_password_reset_allows_admin_to_reset_with_one_time_email_link(self):
        self.admin_user.email = 'admin@example.edu'
        self.admin_user.save(update_fields=['email'])
        self.assertContains(self.client.get(reverse('login')), 'Forgot password?')
        self.assertEqual(self.client.get(reverse('password_reset')).status_code, 200)

        request_response = self.client.post(reverse('password_reset'), {
            'email': 'admin@example.edu',
        })

        self.assertRedirects(request_response, reverse('password_reset_done'))
        done_response = self.client.get(reverse('password_reset_done'))
        self.assertContains(done_response, 'same whether or not an account matches')
        self.assertContains(done_response, 'does not confirm delivery')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['admin@example.edu'])
        self.assertIn('one-time link', mail.outbox[0].body)
        reset_path = re.search(r'/reset/([^/\s]+)/([^/\s]+)/', mail.outbox[0].body)
        self.assertIsNotNone(reset_path)
        reset_url = reverse(
            'password_reset_confirm',
            kwargs={'uidb64': reset_path.group(1), 'token': reset_path.group(2)},
        )
        absolute_link = re.search(r'https?://[^\s]+', mail.outbox[0].body)
        self.assertIsNotNone(absolute_link)
        parsed_link = urlsplit(absolute_link.group(0))
        self.assertTrue(parsed_link.scheme)
        self.assertTrue(parsed_link.netloc)
        self.assertEqual(parsed_link.path, reset_url)

        confirm_response = self.client.get(reset_url, follow=True)
        self.assertEqual(confirm_response.status_code, 200)
        self.assertContains(confirm_response, 'Choose a new password')
        complete_response = self.client.post(confirm_response.request['PATH_INFO'], {
            'new_password1': 'UpdatedAdminPassword!2026',
            'new_password2': 'UpdatedAdminPassword!2026',
        })

        self.assertRedirects(complete_response, reverse('password_reset_complete'))
        self.admin_user.refresh_from_db()
        self.assertTrue(self.admin_user.check_password('UpdatedAdminPassword!2026'))
        expired_response = self.client.get(reset_url)
        self.assertEqual(expired_response.status_code, 200)
        self.assertContains(expired_response, 'Reset link expired')
        self.assertTrue(self.client.login(
            username=self.admin_user.username,
            password='UpdatedAdminPassword!2026',
        ))
        self.assertFalse(self.client.login(
            username=self.admin_user.username,
            password='password123',
        ))

    def test_password_reset_rejects_invalid_token(self):
        uidb64 = urlsafe_base64_encode(str(self.admin_user.pk).encode('utf-8'))
        response = self.client.get(reverse(
            'password_reset_confirm',
            kwargs={'uidb64': uidb64, 'token': 'invalid-reset-token'},
        ))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Reset link expired')

    @override_settings(PASSWORD_RESET_TIMEOUT=-1)
    def test_password_reset_rejects_expired_token(self):
        uidb64 = urlsafe_base64_encode(str(self.admin_user.pk).encode('utf-8'))
        token = default_token_generator.make_token(self.admin_user)
        response = self.client.get(reverse(
            'password_reset_confirm',
            kwargs={'uidb64': uidb64, 'token': token},
        ))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Reset link expired')

    def test_password_reset_logs_smtp_failures_without_sensitive_values(self):
        self.admin_user.email = 'admin@example.edu'
        self.admin_user.save(update_fields=['email'])
        self.assertEqual(
            [user.pk for user in DiagnosticPasswordResetForm().get_users('admin@example.edu')],
            [self.admin_user.pk],
        )
        email_settings = {
            'EMAIL_BACKEND': 'django.core.mail.backends.smtp.EmailBackend',
            'EMAIL_HOST': 'smtp.gmail.com',
            'EMAIL_PORT': 587,
            'EMAIL_USE_TLS': True,
            'EMAIL_USE_SSL': False,
            'EMAIL_HOST_USER': 'admin@example.edu',
            'EMAIL_HOST_PASSWORD': 'test-secret-should-not-be-logged',
            'DEFAULT_FROM_EMAIL': 'admin@example.edu',
        }
        failures = (
            (
                'SMTP authentication failed',
                'django.core.mail.backends.smtp.EmailBackend.open',
                smtplib.SMTPAuthenticationError(535, b'authentication rejected'),
            ),
            (
                'SMTP connection/login failed',
                'django.core.mail.backends.smtp.EmailBackend.open',
                smtplib.SMTPServerDisconnected('connection closed'),
            ),
            (
                'SMTP email delivery failed',
                'django.core.mail.backends.smtp.EmailBackend.send_messages',
                smtplib.SMTPDataError(554, b'delivery rejected'),
            ),
        )

        for expected_log, patch_target, failure in failures:
            with self.subTest(expected_log=expected_log):
                with (
                    override_settings(**email_settings),
                    patch(patch_target, side_effect=failure) as smtp_method,
                    self.assertLogs('riskapp.forms', level='ERROR') as captured,
                ):
                    response = self.client.post(
                        reverse('password_reset'),
                        {'email': 'admin@example.edu'},
                        follow=True,
                    )
                    self.assertEqual(smtp_method.call_count, 1)
                    self.assertEqual(response.status_code, 200)

                self.assertIn(expected_log, '\n'.join(captured.output))
                self.assertNotIn('admin@example.edu', '\n'.join(captured.output))
                self.assertNotIn('test-secret-should-not-be-logged', '\n'.join(captured.output))
                self.assertEqual(
                    response.redirect_chain,
                    [(reverse('password_reset_done'), 302)],
                )
                self.assertContains(response, 'does not confirm delivery')
                self.assertNotContains(response, 'test-secret-should-not-be-logged')
                self.assertNotContains(response, 'admin@example.edu')

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_password_reset_response_does_not_disclose_unknown_email(self):
        self.admin_user.email = 'admin@example.edu'
        self.admin_user.save(update_fields=['email'])
        response = self.client.post(reverse('password_reset'), {'email': 'unknown@example.edu'})
        self.assertRedirects(response, reverse('password_reset_done'))
        self.assertContains(self.client.get(reverse('password_reset_done')), 'same whether or not an account matches')
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(REDIS_URL='')
    def test_readiness_check_reports_database_connection(self):
        response = self.client.get(reverse('readiness_check'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            'status': 'ready',
            'dependencies': {'database': 'ok', 'cache': 'process-local'},
        })

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_health_endpoints_remain_available_to_http_container_probes(self):
        for endpoint in ('health_check', 'readiness_check'):
            with self.subTest(endpoint=endpoint):
                response = self.client.get(reverse(endpoint))
                self.assertEqual(response.status_code, 200)

    @override_settings(REDIS_URL='redis://cache.example.edu:6379/1')
    @patch('riskapp.views.cache.set', side_effect=RedisError('connection failed'))
    def test_readiness_check_fails_when_configured_shared_cache_is_down(self, _cache_set):
        response = self.client.get(reverse('readiness_check'))

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {
            'status': 'not_ready',
            'dependencies': {'database': 'ok', 'cache': 'unavailable'},
        })

    def test_student_cannot_access_other_student_record(self):
        self.client.force_login(self.student_user)
        response = self.client.get(reverse('student_detail', args=[self.other_student.pk]))
        self.assertEqual(response.status_code, 403)

    def test_student_risk_api_is_scoped_to_own_record(self):
        self.client.force_login(self.student_user)

        own_record = self.client.get(reverse('api_student_risk', args=[self.student.pk]))
        other_record = self.client.get(reverse('api_student_risk', args=[self.other_student.pk]))

        self.assertEqual(own_record.status_code, 200)
        self.assertEqual(own_record.json()['student_id'], self.student.pk)
        self.assertEqual(other_record.status_code, 403)

    def test_mentor_chat_requires_student_institution_and_assigned_mentor(self):
        with self.assertRaises(ValidationError):
            request_mentor_chat(self.student)

        institution = Institution.objects.create(name='Chat request institution')
        self.student.institution = institution
        self.student.mentor = None
        self.student.save(update_fields=['institution', 'mentor'])

        with self.assertRaises(ValidationError):
            request_mentor_chat(self.student)

    def test_unauthenticated_api_requests_return_json_401(self):
        requests = (
            ('GET', reverse('api_student_risk', args=[self.student.pk])),
            ('GET', reverse('api_alerts')),
            ('GET', reverse('api_interventions')),
            ('POST', reverse('api_interventions')),
            ('GET', reverse('api_analytics')),
            ('GET', reverse('api_analytics_trends')),
            ('GET', reverse('api_model_versions')),
        )

        for method, url in requests:
            with self.subTest(method=method, url=url):
                response = getattr(self.client, method.lower())(url)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json(), {'error': 'Authentication required.'})
                self.assertNotIn('Location', response.headers)

    def test_mentor_cannot_access_unassigned_student_record(self):
        self.client.force_login(self.mentor_user)
        response = self.client.get(reverse('student_detail', args=[self.unassigned_student.pk]))
        self.assertEqual(response.status_code, 403)

    def test_mentor_can_access_assigned_mentee_record(self):
        self.client.force_login(self.mentor_user)
        response = self.client.get(reverse('student_detail', args=[self.student.pk]))
        self.assertEqual(response.status_code, 200)

    def test_student_profile_shows_academic_sources_and_risk_history(self):
        course = Course.objects.create(code='CSE201', name='Algorithms')
        AttendanceRecord.objects.create(
            student=self.student,
            course=course,
            attended=8,
            total=10,
            percentage=80,
            recorded_on='2026-10-01',
        )
        AssessmentRecord.objects.create(
            student=self.student,
            course=course,
            assessment_name='Midterm',
            score=72,
            max_score=100,
            recorded_on='2026-10-02',
        )
        AssignmentSubmission.objects.create(
            student=self.student,
            course=course,
            assignment_name='Project proposal',
            submitted=False,
            due_date='2026-10-03',
        )
        LmsActivity.objects.create(
            student=self.student,
            course=course,
            login_count=4,
            resource_views=12,
            activity_date='2026-10-04',
        )
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('student_detail', args=[self.student.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Attendance history')
        self.assertContains(response, 'Assignment submissions')
        self.assertContains(response, 'Project proposal')
        self.assertContains(response, 'LMS activity')
        self.assertContains(response, 'Risk assessment history')
        self.assertContains(response, 'v1-test')
        self.assertGreaterEqual(len(response.context['risk_history']), 1)

    def test_student_profile_lists_courses_from_uploaded_records_without_enrolments(self):
        attendance_course = Course.objects.create(code='CSE301', name='Networks')
        assignment_course = Course.objects.create(code='CSE302', name='Databases')
        lms_course = Course.objects.create(code='CSE303', name='Operating Systems')
        other_student_course = Course.objects.create(code='CSE304', name='Distributed Systems')
        AttendanceRecord.objects.create(student=self.student, course=attendance_course)
        AssessmentRecord.objects.create(
            student=self.student,
            course=attendance_course,
            assessment_name='Quiz',
        )
        AssignmentSubmission.objects.create(
            student=self.student,
            course=assignment_course,
            assignment_name='Project',
        )
        LmsActivity.objects.create(student=self.student, course=lms_course)
        AttendanceRecord.objects.create(student=self.other_student, course=other_student_course)
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('student_profile'))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.student.enrolments.exists())
        self.assertContains(response, '3 courses')
        self.assertContains(response, 'CSE301')
        self.assertContains(response, 'CSE302')
        self.assertContains(response, 'CSE303')
        self.assertNotContains(response, 'CSE304')
        self.assertContains(response, 'From uploaded academic records')

    def test_lms_activity_page_renders_calendar_from_student_records(self):
        course = Course.objects.create(code='CSE305', name='Computer Networks')
        activity_date = timezone.localdate()
        LmsActivity.objects.create(
            student=self.student,
            course=course,
            login_count=4,
            resource_views=3,
            activity_date=activity_date,
        )
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('student_lms'))

        self.assertEqual(response.status_code, 200)
        calendar_weeks = response.context['calendar_weeks']
        year_start = activity_date.replace(month=1, day=1)
        first_week = year_start - timedelta(days=year_start.weekday())
        current_week = activity_date - timedelta(days=activity_date.weekday())
        expected_week_count = ((current_week - first_week).days // 7) + 1
        self.assertEqual(len(calendar_weeks), expected_week_count)
        month_labels = [week['label'] for week in calendar_weeks if week['label']]
        self.assertEqual(month_labels[0], 'Jan')
        self.assertEqual(month_labels.count('Jan'), 1)
        self.assertEqual(len(month_labels), len(set(month_labels)))
        self.assertNotContains(response, 'This year')
        calendar_days = [
            day
            for week in calendar_weeks
            for day in week['days']
            if not day['empty']
        ]
        self.assertEqual(calendar_days[0]['date'], year_start)
        self.assertEqual(calendar_days[-1]['date'], activity_date)
        activity_day = next(
            day
            for week in calendar_weeks
            for day in week['days']
            if not day['empty'] and day['date'] == activity_date
        )
        self.assertEqual(activity_day['logins'], 4)
        self.assertEqual(activity_day['views'], 3)
        self.assertEqual(activity_day['intensity'], 3)
        self.assertContains(response, 'lms-heatmap-cell--3')

    def test_trend_api_is_paginated_and_scoped_to_hod_department(self):
        self.client.force_login(self.hod_user)
        self.other_student.department = 'ECE'
        self.other_student.save(update_fields=['department'])
        yesterday = timezone.now() - timedelta(days=1)
        RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            band='high',
            score=82,
            computed_at=yesterday,
            score_date=yesterday.date(),
        )
        RiskSnapshot.objects.create(
            student=self.other_student,
            model_version=self.model,
            band='high',
            score=82,
        )

        first_page = self.client.get(reverse('api_analytics_trends'), {'page_size': 1})
        second_page = self.client.get(reverse('api_analytics_trends'), {'page': 2, 'page_size': 1})

        self.assertEqual(first_page.status_code, 200)
        self.assertEqual(first_page.json()['pagination']['total'], 2)
        self.assertEqual(first_page.json()['trend'][0]['band'], 'high')
        self.assertEqual(second_page.json()['trend'][0]['band'], 'watch')

    def test_trend_api_rejects_invalid_date_ranges_and_student_cohort_access(self):
        self.client.force_login(self.hod_user)
        invalid = self.client.get(reverse('api_analytics_trends'), {'from': 'not-a-date'})
        too_long = self.client.get(reverse('api_analytics_trends'), {
            'from': '2026-01-01', 'to': '2026-04-02',
        })
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(too_long.status_code, 400)

        self.client.force_login(self.student_user)
        denied = self.client.get(reverse('api_analytics_trends'))
        self.assertEqual(denied.status_code, 403)

    def test_instructor_can_view_only_students_in_taught_sections(self):
        instructor = User.objects.create_user(username='instructor', password='password123')
        UserProfile.objects.create(user=instructor, role='instructor', department='CSE')
        course = Course.objects.create(code='CSE101', name='Programming')
        section = Section.objects.create(
            course=course, name='A', semester='2026-fall', instructor=instructor,
        )
        Enrolment.objects.create(
            student=self.student, course=course, semester='2026-fall',
            section=section,
        )
        self.client.force_login(instructor)

        visible = self.client.get(reverse('student_detail', args=[self.student.pk]))
        hidden = self.client.get(reverse('student_detail', args=[self.unassigned_student.pk]))

        self.assertEqual(visible.status_code, 200)
        self.assertEqual(hidden.status_code, 403)

    def test_dean_can_read_institution_detail_but_student_cannot(self):
        institution = Institution.objects.create(name='Dean campus')
        self.student.institution = institution
        self.student.save(update_fields=['institution'])
        dean = User.objects.create_user(username='dean', password='password123')
        UserProfile.objects.create(user=dean, role='dean', institution=institution)
        self.client.force_login(dean)
        session = self.client.session
        session['admin_mfa_verified'] = True
        session.save()

        response = self.client.get(reverse('student_detail', args=[self.student.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Aisha Khan')
        self.assertNotContains(response, 'Record mentoring intervention')

    def test_admin_cannot_view_raw_marks(self):
        self.force_admin_login()
        self.assertTrue(self.client.session['admin_mfa_verified'])
        raw_mark_views = (
            reverse('student_detail', args=[self.student.pk]),
            reverse('export_my_student_data'),
            reverse('api_student_risk', args=[self.student.pk]),
            reverse('analytics'),
            reverse('analytics_export'),
            reverse('analytics_export_pdf'),
            reverse('api_analytics'),
        )
        for url in raw_mark_views:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 403)

    def test_admin_dashboard_reports_institution_scoped_alert_sla_metrics(self):
        institution = Institution.objects.create(name='Alert metrics institution')
        self.admin_user.profile.institution = institution
        self.admin_user.profile.save(update_fields=['institution'])
        self.student.institution = institution
        self.student.save(update_fields=['institution'])
        now = timezone.now()
        snapshots = [self.snapshot]
        snapshots.extend(
            RiskSnapshot.objects.create(
                student=self.student,
                model_version=self.model,
                band='watch',
                score=62.5,
                contributing_factors={'attendance': 32.0},
                score_date=timezone.localdate() + timedelta(days=offset),
            )
            for offset in (1, 2)
        )
        Alert.objects.create(
            student=self.student,
            mentor=self.mentor,
            risk_snapshot=snapshots[0],
            message='Acknowledged in time',
            created_at=now - timedelta(hours=3),
            breach_at=now - timedelta(hours=1),
            acknowledged_at=now - timedelta(hours=2),
            status=Alert.STATUS_ACKNOWLEDGED,
        )
        Alert.objects.create(
            student=self.student,
            mentor=self.mentor,
            risk_snapshot=snapshots[1],
            message='Overdue',
            created_at=now - timedelta(hours=3),
            breach_at=now - timedelta(hours=1),
        )
        Alert.objects.create(
            student=self.student,
            mentor=self.mentor,
            risk_snapshot=snapshots[2],
            message='Not due yet',
            created_at=now,
            breach_at=now + timedelta(hours=1),
        )
        self.force_admin_login()

        response = self.client.get(reverse('admin_dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['alert_volume'], 3)
        self.assertEqual(response.context['acknowledged_alert_count'], 1)
        self.assertEqual(response.context['overdue_alert_count'], 1)
        self.assertEqual(response.context['acknowledgement_sla_rate'], 50.0)
        self.assertContains(response, 'Acknowledgement SLA')

    def test_successful_login_redirects_to_dashboard(self):
        user = User.objects.create_user(username='login_user', password='password123')
        UserProfile.objects.create(user=user, role='student')

        response = self.client.post(
            reverse('login'),
            {'username': 'login_user', 'password': 'password123', 'role': 'student'},
            follow=True,
        )

        self.assertRedirects(response, reverse('dashboard'))
        self.assertEqual(response.request['PATH_INFO'], reverse('dashboard'))

    def test_anonymous_login_page_renders_without_user_shell_data(self):
        response = self.client.get(reverse('login'), {'next': '/'})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Log in')
        self.assertContains(response, 'Account type')
        self.assertContains(response, 'Academic Risk Radar')

    def test_login_role_must_match_the_account_role(self):
        response = self.client.post(reverse('login'), {
            'username': 'student1',
            'password': 'password123',
            'role': 'mentor',
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'The selected role does not match this account.')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_command_palette_search_is_limited_to_role_scoped_students(self):
        foreign_institution = Institution.objects.create(name='Separate command-palette campus')
        Student.objects.create(
            student_id='S004',
            name='Outside Campus Student',
            email='outside@example.com',
            institution=foreign_institution,
            mentor=self.mentor,
        )
        self.client.force_login(self.student_user)
        own_result = self.client.get(
            reverse('command_palette_students'), {'q': 'Aisha'}
        )
        other_result = self.client.get(
            reverse('command_palette_students'), {'q': 'Rohan'}
        )

        self.assertEqual(own_result.status_code, 200)
        self.assertEqual(len(own_result.json()['results']), 1)
        self.assertEqual(set(own_result.json()['results'][0]), {'label', 'url'})
        self.assertIn('Aisha Khan', own_result.json()['results'][0]['label'])
        self.assertEqual(other_result.json()['results'], [])
        self.client.force_login(self.mentor_user)
        foreign_result = self.client.get(
            reverse('command_palette_students'), {'q': 'Outside Campus'}
        )
        self.assertEqual(foreign_result.json()['results'], [])

    def test_command_palette_requires_the_matching_role_group(self):
        self.student_user.groups.clear()
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('command_palette_students'), {'q': 'Aisha'})

        self.assertEqual(response.status_code, 403)

    def test_command_palette_never_searches_individuals_for_sysadmin(self):
        self.force_admin_login()

        response = self.client.get(reverse('command_palette_students'), {'q': 'Aisha'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'results': []})

    def test_command_palette_and_notifications_allow_all_six_group_roles(self):
        instructor = User.objects.create_user(username='palette_instructor', password='password123')
        hod = User.objects.create_user(username='palette_hod', password='password123')
        dean = User.objects.create_user(username='palette_dean', password='password123')
        UserProfile.objects.create(user=instructor, role='instructor', department='CSE')
        UserProfile.objects.create(user=hod, role='hod', department='CSE')
        UserProfile.objects.create(user=dean, role='dean')

        for user in (
            self.student_user,
            instructor,
            self.mentor_user,
            hod,
            dean,
            self.admin_user,
        ):
            with self.subTest(role=user.profile.role):
                self.client.force_login(user)
                session = self.client.session
                session['admin_mfa_verified'] = True
                session.save()
                palette_response = self.client.get(
                    reverse('command_palette_students'), {'q': 'Aisha'}
                )
                notification_response = self.client.get(reverse('notification_dropdown'))
                self.assertEqual(palette_response.status_code, 200)
                self.assertEqual(notification_response.status_code, 200)

    def test_command_palette_search_query_count_is_bounded(self):
        self.client.force_login(self.student_user)

        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(
                reverse('command_palette_students'), {'q': 'Aisha'}
            )

        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(queries), 16)

    def test_notification_dropdown_returns_only_the_signed_in_users_items(self):
        Notification.objects.create(
            user=self.student_user,
            kind='follow_up',
            title='Your support update',
            message='A private update for you.',
        )
        Notification.objects.create(
            user=self.other_student_user,
            kind='follow_up',
            title='Another student update',
            message='This belongs to a different student.',
        )
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('notification_dropdown'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Your support update')
        self.assertNotContains(response, 'Another student update')
        self.assertContains(response, 'aria-live="polite"')

    def test_notification_updates_returns_new_owned_notifications_and_unread_count(self):
        previous = Notification.objects.create(
            user=self.student_user,
            kind='follow_up',
            title='Earlier reminder',
            message='Already present when the page loaded.',
        )
        self.client.force_login(self.student_user)
        incoming = Notification.objects.create(
            user=self.student_user,
            kind='follow_up',
            title='New mentor message',
            message='Your mentor sent you an update.',
        )
        Notification.objects.create(
            user=self.other_student_user,
            kind='follow_up',
            title='Another student notification',
            message='Private to another student.',
        )

        response = self.client.get(
            reverse('notification_updates'),
            {'after': previous.pk},
        )
        payload = response.json()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload['latest_id'], incoming.pk)
        self.assertEqual(payload['unread_count'], 2)
        self.assertEqual(
            payload['notifications'],
            [{
                'pk': incoming.pk,
                'title': 'New mentor message',
                'message': 'Your mentor sent you an update.',
            }],
        )
        self.assertEqual(payload['inbox_url'], reverse('notification_inbox'))

    def test_notification_updates_rejects_invalid_cursor(self):
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('notification_updates'), {'after': '-1'})

        self.assertEqual(response.status_code, 400)

    def test_authenticated_shell_exposes_notification_polling_configuration(self):
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-notification-poll')
        self.assertContains(response, reverse('notification_updates'))
        self.assertContains(response, 'id="notification-count"')

    def test_notification_dropdown_query_count_is_bounded(self):
        self.client.force_login(self.student_user)

        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse('notification_dropdown'))

        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(queries), 20)

    def test_mark_notification_read_htmx_updates_only_owned_notification(self):
        notification = Notification.objects.create(
            user=self.student_user,
            kind='follow_up',
            title='A private reminder',
            message='Your mentor check-in is coming up.',
        )
        another_notifications = Notification.objects.create(
            user=self.other_student_user,
            kind='follow_up',
            title='Private to another student',
            message='This cannot be marked by the current account.',
        )
        self.client.force_login(self.student_user)

        denied = self.client.post(
            reverse('mark_notification_read', args=[another_notifications.pk]),
            HTTP_HX_REQUEST='true',
        )
        response = self.client.post(
            reverse('mark_notification_read', args=[notification.pk]),
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(denied.status_code, 404)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['HX-Trigger'], 'notificationsUpdated')
        notification.refresh_from_db()
        self.assertIsNotNone(notification.read_at)

    @override_settings(AUTH_FAILURE_LIMIT=3, AUTH_FAILURE_WINDOW_SECONDS=60)
    def test_login_is_rate_limited_by_username_and_ip(self):
        cache.clear()
        for _ in range(3):
            response = self.client.post(reverse('login'), {
                'username': 'student1',
                'password': 'incorrect',
                'role': 'student',
            })
            self.assertEqual(response.status_code, 200)

        blocked = self.client.post(reverse('login'), {
            'username': 'mentor1',
            'password': 'password123',
            'role': 'mentor',
        })

        self.assertEqual(blocked.status_code, 200)
        self.assertContains(blocked, 'Too many unsuccessful sign-in attempts')
        self.assertNotIn('_auth_user_id', self.client.session)
        cache.clear()

    def test_dashboard_renders_role_scoped_overview(self):
        self.client.force_login(self.mentor_user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Recent support snapshots')
        self.assertContains(response, 'Alert queue')
        self.assertContains(response, 'Support, not judgement')
        self.assertContains(response, 'Aisha Khan')

    def test_command_palette_is_role_aware_and_accessible(self):
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="command-palette"')
        self.assertContains(response, 'aria-labelledby="command-palette-title"')
        self.assertContains(response, 'Search pages and actions')
        self.assertNotContains(response, 'Search pages and students')
        self.assertNotContains(response, 'Search pages, students, and actions')
        self.assertNotContains(response, 'data-command-students')
        self.assertContains(response, 'aria-label="Breadcrumb"')
        self.assertContains(response, 'data-shortcuts-open')

        self.client.force_login(self.mentor_user)
        mentor_response = self.client.get(reverse('dashboard'))

        self.assertEqual(mentor_response.status_code, 200)
        self.assertContains(mentor_response, 'Search pages and students')
        self.assertContains(mentor_response, 'data-command-students')

    @override_settings(PROTOTYPE_MODE=True)
    def test_prototype_data_notice_is_not_displayed(self):
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('dashboard'))

        self.assertNotContains(response, 'Prototype environment.')
        self.assertNotContains(response, 'Records created by')
        self.assertNotContains(response, 'academic rows are not linked to a batch')

    def test_risk_factor_labels_are_readable(self):
        self.assertEqual(risk_factor_label('lms_activity'), 'LMS activity')
        self.assertEqual(risk_factor_label('assessment'), 'Assessment')

    def test_sidebar_destinations_load_with_exactly_one_matching_active_item_for_each_role(self):
        role_users = (
            ('student', self.student_user),
            ('instructor', self.instructor_user),
            ('mentor', self.mentor_user),
            ('hod', self.hod_user),
            ('dean', self.dean_user),
            ('admin', self.admin_user),
        )
        for role, user in role_users:
            with self.subTest(role=role):
                if role == 'admin':
                    self.force_admin_login()
                else:
                    self.client.force_login(user)
                    if role == 'dean':
                        session = self.client.session
                        session['admin_mfa_verified'] = True
                        session.save()
                landing = self.client.get(reverse('dashboard'))
                self.assertEqual(landing.status_code, 200)
                content = landing.content.decode()
                nav = re.search(
                    r'<nav class="nav-list"[^>]*>(.*?)</nav>',
                    content,
                    re.DOTALL,
                )
                self.assertIsNotNone(nav)
                destinations = re.findall(
                    r'<a class="nav-link[^"]*" href="([^"]+)"',
                    nav.group(1),
                )
                self.assertTrue(destinations)
                for destination in destinations:
                    response = self.client.get(destination)
                    self.assertEqual(
                        response.status_code,
                        200,
                        f'{role} sidebar destination {destination} did not load',
                    )
                    page = response.content.decode()
                    active_links = re.findall(
                        r'<a class="nav-link[^"]*\bactive\b[^"]*"[^>]*aria-current="page"',
                        page,
                    )
                    self.assertEqual(
                        len(active_links),
                        1,
                        f'{role} destination {destination} should have one active link',
                    )

    def test_shared_topbar_and_privacy_banner_are_labeled_and_versioned(self):
        self.client.force_login(self.student_user)
        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'aria-label="Search"')
        self.assertContains(response, 'aria-label="Help"')
        self.assertContains(response, 'aria-label="Notifications"')
        self.assertContains(response, 'aria-label="Profile menu"')
        self.assertContains(response, 'data-privacy-banner')
        self.assertContains(response, f'data-user="{self.student_user.pk}"')
        self.assertContains(response, 'data-version=')
        self.assertContains(response, 'Review</a>')
        self.assertNotContains(response, 'privacy_notice_text')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(response, f'href="{reverse("privacy_notice")}"')

    def test_mentor_profile_menu_does_not_link_to_student_only_privacy_notice(self):
        self.client.force_login(self.mentor_user)
        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        mentor_navigation_labels = [item['label'] for item in response.context['navigation_items']]
        self.assertIn('Inbox', mentor_navigation_labels)
        self.assertNotIn('Notifications', mentor_navigation_labels)
        self.assertContains(response, 'aria-label="Profile menu"')
        self.assertContains(response, f'href="{reverse("mentor_profile")}">My Profile</a>')
        self.assertContains(
            response,
            f'href="{reverse("inbox")}?category=help_requests">',
        )
        self.assertContains(response, 'Help &amp; support')
        self.assertContains(response, f'href="{reverse("notification_preferences")}">Preferences</a>')
        self.assertContains(response, 'aria-label="Keyboard shortcuts"')
        self.assertContains(response, 'aria-controls="keyboard-shortcuts"')
        self.assertNotContains(response, f'href="{reverse("privacy_notice")}"')
        self.assertEqual(self.client.get(reverse('privacy_notice')).status_code, 403)
        support = self.client.get(reverse('inbox'), {'category': 'help_requests'})
        self.assertEqual(support.status_code, 200)
        self.assertEqual(support.context['active_category'], 'help_requests')

    def test_student_sidebar_uses_inbox_label(self):
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        student_navigation_labels = [item['label'] for item in response.context['navigation_items']]
        self.assertIn('Inbox', student_navigation_labels)
        self.assertNotIn('Notifications', student_navigation_labels)

    def test_mentor_profile_menu_uses_the_authenticated_mentors_own_profile(self):
        other_mentor_user = User.objects.create_user(username='mentor2', password='password123')
        UserProfile.objects.create(user=other_mentor_user, role='mentor')
        other_mentor = FacultyMentor.objects.create(
            name='Dr. Other Mentor',
            email='other-mentor@example.com',
            department='ECE',
            user=other_mentor_user,
        )

        self.client.force_login(self.mentor_user)
        dashboard = self.client.get(reverse('dashboard'))
        self.assertContains(dashboard, self.mentor.name)
        self.assertContains(dashboard, 'mentor')

        profile = self.client.get(reverse('mentor_profile'))
        self.assertEqual(profile.status_code, 200)
        self.assertContains(profile, self.mentor.name)
        self.assertContains(profile, self.mentor.email)
        self.assertNotContains(profile, other_mentor.name)
        self.assertNotContains(profile, other_mentor.email)

        self.client.force_login(other_mentor_user)
        other_profile = self.client.get(reverse('mentor_profile'))
        self.assertContains(other_profile, other_mentor.name)
        self.assertContains(other_profile, other_mentor.email)
        self.assertNotContains(other_profile, self.mentor.name)
        self.assertNotContains(other_profile, self.mentor.email)

    def test_student_profile_menu_links_to_their_own_academic_profile(self):
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'href="{reverse("student_profile")}">My Profile</a>')
        self.assertEqual(self.client.get(reverse('student_profile')).status_code, 200)

    def test_student_pages_use_support_language_without_banned_labels(self):
        self.client.force_login(self.student_user)
        paths = (
            reverse('dashboard'),
            reverse('student_detail', args=[self.student.pk]),
            reverse('notification_inbox'),
            reverse('notification_preferences'),
            reverse('privacy_requests'),
            reverse('privacy_notice'),
        )
        for path in paths:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                visible_copy = re.sub(
                    r'<[^>]+>',
                    ' ',
                    response.content.decode(),
                ).lower()
                for banned_phrase in ('at risk', 'failing', 'alert'):
                    self.assertNotIn(banned_phrase, visible_copy)

    def test_notification_preferences_accept_only_supported_frequencies(self):
        self.client.force_login(self.student_user)
        preference = NotificationPreference.objects.create(
            user=self.student_user,
            digest_frequency='weekly',
        )

        page = self.client.get(reverse('notification_preferences'))
        self.assertEqual(page.status_code, 200)
        for value in ('immediate', 'daily', 'weekly'):
            self.assertContains(page, f'<option value="{value}"')

        saved = self.client.post(reverse('notification_preferences'), {
            'digest_frequency': 'daily',
            'email_enabled': 'on',
        })

        self.assertRedirects(saved, reverse('notification_preferences'))
        preference.refresh_from_db()
        self.assertEqual(preference.digest_frequency, 'daily')
        self.assertTrue(preference.email_enabled)

        rejected = self.client.post(reverse('notification_preferences'), {
            'digest_frequency': 'never',
        })

        self.assertEqual(rejected.status_code, 200)
        self.assertContains(rejected, 'Choose a supported email notification frequency.')
        preference.refresh_from_db()
        self.assertEqual(preference.digest_frequency, 'daily')
        self.assertTrue(preference.email_enabled)

    def test_global_search_returns_only_students_in_the_users_scope(self):
        self.client.force_login(self.mentor_user)

        visible = self.client.get(reverse('search'), {'q': 'Aisha'})
        outside_scope = self.client.get(reverse('search'), {'q': 'Naina'})

        self.assertEqual(visible.status_code, 200)
        self.assertContains(visible, 'Aisha Khan')
        self.assertEqual(outside_scope.status_code, 200)
        self.assertNotContains(outside_scope, 'Naina Shah')

    def test_administrator_cannot_search_individual_student_records(self):
        self.force_admin_login()

        response = self.client.get(reverse('search'), {'q': 'Aisha'})

        self.assertEqual(response.status_code, 403)
        self.assertNotIn(b'Aisha Khan', response.content)

    def test_administrator_dashboard_shows_aggregates_without_student_details(self):
        self.force_admin_login()

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Accounts by role')
        self.assertContains(response, 'Failed imports')
        self.assertNotContains(response, 'Risk distribution')
        self.assertNotContains(response, 'Aisha Khan')

    def test_analytics_filters_and_exports_only_the_role_scoped_results(self):
        self.client.force_login(self.mentor_user)

        response = self.client.get(reverse('analytics'), {
            'band': 'watch',
            'department': 'CSE',
        })
        export = self.client.get(reverse('analytics_export'), {
            'band': 'watch',
            'department': 'CSE',
        })
        invalid = self.client.get(reverse('analytics'), {'band': 'critical'})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Filter this report')
        self.assertContains(response, 'Support score trend')
        self.assertContains(response, '<polyline')
        self.assertEqual(export.status_code, 200)
        self.assertIn('S001', export.content.decode())
        self.assertNotIn('S002', export.content.decode())
        self.assertEqual(invalid.status_code, 400)

    def test_semester_is_not_used_to_attribute_or_filter_risk_exports(self):
        self.client.force_login(self.mentor_user)

        all_terms = self.client.get(reverse('analytics'))
        selected_term = self.client.get(reverse('analytics'), {'semester': 'Fall 2026'})
        export = self.client.get(
            reverse('analytics_export'),
            {'semester': 'Fall 2026'},
        )

        self.assertEqual(all_terms.status_code, 200)
        self.assertEqual(selected_term.status_code, 200)
        self.assertEqual(
            all_terms.context['band_breakdown'],
            selected_term.context['band_breakdown'],
        )
        self.assertNotIn('semester', selected_term.context['report_filters'])
        self.assertNotIn('semester_distribution', selected_term.context)
        self.assertIn('S001', export.content.decode())
        self.assertNotIn('Semester', export.content.decode())

    def test_student_dashboard_and_directory_are_scoped_to_their_record(self):
        self.client.force_login(self.student_user)

        dashboard = self.client.get(reverse('dashboard'))
        directory = self.client.get(reverse('index'))
        analytics = self.client.get(reverse('analytics'))

        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, 'Aisha Khan')
        self.assertEqual(directory.status_code, 200)
        self.assertContains(directory, 'Aisha Khan')
        self.assertNotContains(directory, 'Rohan Mehta')
        self.assertEqual(analytics.status_code, 403)

    def test_mentor_dashboard_counts_only_assigned_mentees(self):
        self.other_student.mentor = None
        self.other_student.save(update_fields=['mentor'])
        awaiting_snapshot = Student.objects.create(
            student_id='S004',
            name='Awaiting Snapshot',
            email='awaiting@example.edu',
            mentor=self.mentor,
        )
        RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            band=RiskSnapshot.RISK_HIGH,
            score=82,
            score_date=timezone.localdate() + timedelta(days=1),
            contributing_factors={'ranked': [{'name': 'attendance'}]},
        )
        RiskSnapshot.objects.create(
            student=self.other_student,
            model_version=self.model,
            band=RiskSnapshot.RISK_HIGH,
            score=88,
            contributing_factors={'ranked': [{'name': 'assessment'}]},
        )
        self.client.force_login(self.mentor_user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['mentor_total'], 2)
        self.assertEqual(response.context['mentor_high_count'], 1)
        self.assertEqual(response.context['mentor_snapshot_count'], 1)
        self.assertFalse(response.context['mentor_trend_has_data'])
        self.assertContains(response, 'Not enough historical snapshots')
        self.assertContains(
            response,
            f'class="mentor-student-name" href="{reverse("student_detail", args=[self.student.pk])}"',
        )
        self.assertNotContains(response, 'View profile')
        self.assertNotContains(response, 'data-mentor-row data-row-href')
        self.assertEqual(
            {row['student'].pk for row in response.context['mentee_rows']},
            {self.student.pk, awaiting_snapshot.pk},
        )
        no_snapshot_row = next(
            row for row in response.context['mentee_rows']
            if row['student'] == awaiting_snapshot
        )
        self.assertIsNone(no_snapshot_row['snapshot'])
        self.assertNotContains(response, self.other_student.name)

    def test_mentor_semester_filter_changes_academics_but_not_current_risk(self):
        fall_course = Course.objects.create(code='FALL101', name='Fall course')
        spring_course = Course.objects.create(code='SPRING101', name='Spring course')
        Enrolment.objects.create(
            student=self.student,
            course=fall_course,
            semester='Fall 2026',
        )
        Enrolment.objects.create(
            student=self.other_student,
            course=spring_course,
            semester='Spring 2027',
        )
        AttendanceRecord.objects.create(
            student=self.student,
            course=fall_course,
            attended=9,
            total=10,
            percentage=90,
        )
        AttendanceRecord.objects.create(
            student=self.other_student,
            course=spring_course,
            attended=2,
            total=10,
            percentage=20,
        )
        AssessmentRecord.objects.create(
            student=self.student,
            course=fall_course,
            score=80,
            max_score=100,
            assessment_name='Fall assessment',
        )
        AssessmentRecord.objects.create(
            student=self.other_student,
            course=spring_course,
            score=30,
            max_score=100,
            assessment_name='Spring assessment',
        )
        RiskSnapshot.objects.create(
            student=self.other_student,
            model_version=self.model,
            band=RiskSnapshot.RISK_HIGH,
            score=88,
            computed_at=timezone.now() - timedelta(seconds=1),
            contributing_factors={'ranked': [{'name': 'assessment'}]},
        )
        self.client.force_login(self.mentor_user)

        all_periods = self.client.get(reverse('dashboard'))
        fall = self.client.get(reverse('dashboard'), {'semester': 'Fall 2026'})
        spring = self.client.get(reverse('dashboard'), {'semester': 'Spring 2027'})

        for response in (all_periods, fall, spring):
            with self.subTest(semester=response.context['selected_mentor_semester']):
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context['mentor_total'], 2)
                self.assertEqual(response.context['mentor_high_count'], 1)
                self.assertEqual(response.context['mentor_snapshot_count'], 2)
                self.assertEqual(
                    {row['student'].pk for row in response.context['mentee_rows']},
                    {self.student.pk, self.other_student.pk},
                )
                self.assertNotContains(response, '<th>Semester</th>')

        self.assertEqual(
            fall.context['mentor_distribution_chart'],
            spring.context['mentor_distribution_chart'],
        )
        self.assertEqual(
            fall.context['mentor_trend_chart'],
            spring.context['mentor_trend_chart'],
        )
        fall_rows = {row['student'].pk: row for row in fall.context['mentee_rows']}
        spring_rows = {row['student'].pk: row for row in spring.context['mentee_rows']}
        self.assertEqual(fall_rows[self.student.pk]['attendance'], 90)
        self.assertEqual(fall_rows[self.student.pk]['assessment'], 80)
        self.assertIsNone(fall_rows[self.other_student.pk]['attendance'])
        self.assertIsNone(fall_rows[self.other_student.pk]['assessment'])
        self.assertEqual(spring_rows[self.other_student.pk]['attendance'], 20)
        self.assertEqual(spring_rows[self.other_student.pk]['assessment'], 30)
        self.assertIsNone(spring_rows[self.student.pk]['attendance'])
        self.assertIsNone(spring_rows[self.student.pk]['assessment'])

    def test_mentor_monthly_trend_aggregates_all_high_mentees_in_each_month(self):
        now = timezone.now()
        historical_time = now - timedelta(days=20)
        RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            band=RiskSnapshot.RISK_HIGH,
            score=82,
            computed_at=historical_time,
            score_date=historical_time.date(),
        )
        for student, score_date in (
            (self.student, timezone.localdate(now) + timedelta(days=1)),
            (self.other_student, timezone.localdate(now)),
        ):
            RiskSnapshot.objects.create(
                student=student,
                model_version=self.model,
                band=RiskSnapshot.RISK_HIGH,
                score=85,
                computed_at=now,
                score_date=score_date,
            )
        self.client.force_login(self.mentor_user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['mentor_high_count'], 2)
        chart = response.context['mentor_trend_chart']
        self.assertEqual(chart['datasets'][0]['data'][-1], 2)

    def test_mentor_dashboard_upcoming_follow_ups_exclude_past_and_completed(self):
        now = timezone.now()
        past = Intervention.objects.create(
            student=self.student,
            mentor=self.mentor,
            summary='Past follow-up should not appear.',
            status=Intervention.STATUS_FOLLOW_UP,
            follow_up_due_at=now - timedelta(days=11),
        )
        upcoming = Intervention.objects.create(
            student=self.student,
            mentor=self.mentor,
            summary='Upcoming follow-up should appear.',
            status=Intervention.STATUS_FOLLOW_UP,
            follow_up_due_at=now + timedelta(days=2),
        )
        completed = Intervention.objects.create(
            student=self.student,
            mentor=self.mentor,
            summary='Completed follow-up should not appear.',
            status=Intervention.STATUS_COMPLETED,
            follow_up_due_at=now + timedelta(days=1),
            followed_up_at=now,
        )
        self.client.force_login(self.mentor_user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context['follow_up_items'].values_list('pk', flat=True)),
            [upcoming.pk],
        )
        self.assertNotContains(response, past.summary)
        self.assertNotContains(response, completed.summary)
        self.assertContains(response, upcoming.summary)

    def test_mentor_dashboard_alert_queue_uses_real_assigned_alerts_and_actions(self):
        self.other_student.mentor = None
        self.other_student.save(update_fields=['mentor'])
        alert = Alert.objects.create(
            student=self.student,
            mentor=self.mentor,
            risk_snapshot=self.snapshot,
            message='Review the current support indicators.',
            status=Alert.STATUS_PENDING,
        )
        outside_snapshot = RiskSnapshot.objects.create(
            student=self.other_student,
            model_version=self.model,
            band=RiskSnapshot.RISK_HIGH,
            score=88,
            contributing_factors={'ranked': []},
        )
        Alert.objects.create(
            student=self.other_student,
            mentor=self.mentor,
            risk_snapshot=outside_snapshot,
            message='This alert is outside the mentor scope.',
        )
        self.client.force_login(self.mentor_user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['mentor_alert_count'], 1)
        self.assertContains(response, 'Review the current support indicators.')
        self.assertContains(response, 'Acknowledge')
        self.assertContains(response, 'Record intervention')
        self.assertNotContains(response, self.other_student.name)

        acknowledged = self.client.post(reverse('acknowledge_alert', args=[alert.pk]))
        alert.refresh_from_db()
        self.assertRedirects(acknowledged, reverse('mentor_inbox'))
        self.assertEqual(alert.status, Alert.STATUS_ACKNOWLEDGED)

        resolved = self.client.post(reverse('resolve_alert', args=[alert.pk]))
        alert.refresh_from_db()
        self.assertRedirects(resolved, reverse('mentor_inbox'))
        self.assertEqual(alert.status, Alert.STATUS_RESOLVED)

    def test_mentor_trend_uses_historical_months_and_ignores_future_snapshots(self):
        now = timezone.now()
        historical_time = now - timedelta(days=65)
        RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            band=RiskSnapshot.RISK_HIGH,
            score=82,
            score_date=historical_time.date(),
            computed_at=historical_time,
            contributing_factors={'ranked': []},
        )
        RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            band=RiskSnapshot.RISK_HIGH,
            score=92,
            score_date=timezone.localdate(now) + timedelta(days=2),
            computed_at=now + timedelta(days=2),
            contributing_factors={'ranked': []},
        )
        self.client.force_login(self.mentor_user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['mentor_trend_has_data'])
        chart = response.context['mentor_trend_chart']
        self.assertEqual(len(chart['labels']), 6)
        historical_label = timezone.localtime(historical_time).strftime('%b %Y')
        self.assertEqual(chart['datasets'][0]['data'][chart['labels'].index(historical_label)], 1)
        self.assertEqual(chart['datasets'][0]['data'][-1], 0)
        self.assertNotIn(2, chart['datasets'][0]['data'])

    def test_mentor_monthly_trend_does_not_fall_back_to_older_scored_evaluation(self):
        now = timezone.now()
        RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            band=RiskSnapshot.RISK_HIGH,
            score=90,
            score_date=timezone.localtime(now).date(),
            computed_at=now - timedelta(minutes=1),
            contributing_factors={'ranked': []},
        )
        RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            status=RiskSnapshot.STATUS_INSUFFICIENT_DATA,
            band=None,
            score=None,
            score_date=timezone.localtime(now).date(),
            computed_at=now,
            contributing_factors={
                'ranked': [],
                'coverage_summary': {'sufficient': False},
            },
        )
        self.client.force_login(self.mentor_user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        chart = response.context['mentor_trend_chart']
        self.assertIsNone(chart['datasets'][0]['data'][-1])

    def test_mentor_workspace_sections_are_assigned_scope_and_mentor_only(self):
        self.other_student.mentor = None
        self.other_student.save(update_fields=['mentor'])
        self.client.force_login(self.mentor_user)
        sections = (
            ('mentor_interventions', 'Intervention records'),
            ('mentor_sessions', 'Mentoring sessions'),
            ('mentor_progress', 'Progress tracking'),
            ('mentor_reports', 'Mentor reports'),
            ('mentor_profile', 'Mentor profile'),
        )
        for route_name, heading in sections:
            with self.subTest(section=route_name):
                response = self.client.get(reverse(route_name))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, heading)
                self.assertNotContains(response, self.other_student.name)
                if route_name == 'mentor_profile':
                    self.assertNotContains(response, f'href="{reverse("privacy_notice")}"')

        self.client.force_login(self.student_user)
        denied = self.client.get(reverse('mentor_reports'))
        self.assertEqual(denied.status_code, 403)

    def test_mentor_progress_pending_follow_up_count_is_not_limited_to_visible_rows(self):
        now = timezone.now()
        Intervention.objects.bulk_create([
            Intervention(
                student=self.student,
                mentor=self.mentor,
                summary=f'Pending follow-up {index}',
                status=Intervention.STATUS_FOLLOW_UP,
                follow_up_due_at=now + timedelta(days=1),
            )
            for index in range(51)
        ])
        self.client.force_login(self.mentor_user)

        response = self.client.get(reverse('mentor_progress'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['pending_follow_up_count'], 51)
        self.assertEqual(len(response.context['pending_follow_ups']), 50)
        self.assertContains(response, '<strong>51</strong>')

    def test_mentor_progress_open_alert_count_only_includes_alerts_routed_to_mentor(self):
        other_mentor = FacultyMentor.objects.create(
            name='Other Mentor',
            email='other-mentor@example.com',
        )
        Alert.objects.create(
            student=self.student,
            mentor=other_mentor,
            risk_snapshot=self.snapshot,
            message='Pending alert routed to another mentor.',
            status=Alert.STATUS_PENDING,
        )
        self.client.force_login(self.mentor_user)

        response = self.client.get(reverse('mentor_progress'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['mentor_open_alert_count'], 0)

        own_snapshot = RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            band=RiskSnapshot.RISK_HIGH,
            score=82,
            score_date=timezone.localdate() + timedelta(days=1),
            contributing_factors={'ranked': []},
        )
        Alert.objects.create(
            student=self.student,
            mentor=self.mentor,
            risk_snapshot=own_snapshot,
            message='Acknowledged alert routed to this mentor.',
            status=Alert.STATUS_ACKNOWLEDGED,
        )

        response = self.client.get(reverse('mentor_progress'))

        self.assertEqual(response.context['mentor_open_alert_count'], 1)

    def test_mentor_can_record_structured_intervention_for_assigned_mentee_only(self):
        self.other_student.mentor = None
        self.other_student.save(update_fields=['mentor'])
        primary_mentor = FacultyMentor.objects.create(
            name='Primary Mentor', email='primary-mentor@example.com', department='CSE'
        )
        self.student.mentor = primary_mentor
        self.student.save(update_fields=['mentor'])
        MentorAssignment.objects.create(student=self.student, mentor=self.mentor, active=True)
        self.client.force_login(self.mentor_user)
        form_data = {
            'student_id': str(self.student.pk),
            'intervention_date': timezone.localdate().isoformat(),
            'action_type': 'attendance_support',
            'identified_issue': 'Transport delays affect morning classes.',
            'summary': 'Discussed barriers and attendance options.',
            'action_agreed': 'Check campus transport options.',
            'follow_up_due_at': (timezone.now() + timedelta(days=7)).strftime('%Y-%m-%dT%H:%M'),
            'status': 'follow_up',
        }

        response = self.client.post(reverse('mentor_record_intervention'), form_data)

        intervention = Intervention.objects.get(student=self.student)
        self.assertRedirects(response, reverse('student_detail', args=[self.student.pk]))
        self.assertEqual(intervention.action_type, 'attendance_support')
        self.assertEqual(intervention.mentor, self.mentor)
        self.assertEqual(intervention.identified_issue, form_data['identified_issue'])
        self.assertEqual(intervention.action_agreed, form_data['action_agreed'])
        self.assertEqual(intervention.outcome, '')
        self.assertEqual(intervention.status, Intervention.STATUS_FOLLOW_UP)

        follow_up = self.client.post(
            reverse('record_follow_up', args=[self.student.pk, intervention.pk]),
            {'outcome': 'Transport plan confirmed.'},
        )
        intervention.refresh_from_db()
        self.assertEqual(intervention.status, Intervention.STATUS_COMPLETED)
        self.assertIsNotNone(intervention.followed_up_at)
        self.assertEqual(intervention.action_agreed, form_data['action_agreed'])
        self.assertEqual(intervention.outcome, 'Transport plan confirmed.')
        self.assertRedirects(follow_up, reverse('student_detail', args=[self.student.pk]))

        followed_up_again = self.client.post(
            reverse('record_follow_up', args=[self.student.pk, intervention.pk]),
            {'outcome': 'This must not replace the recorded outcome.'},
        )
        intervention.refresh_from_db()
        self.assertRedirects(
            followed_up_again, reverse('student_detail', args=[self.student.pk])
        )
        self.assertEqual(intervention.action_agreed, form_data['action_agreed'])
        self.assertEqual(intervention.outcome, 'Transport plan confirmed.')
        self.assertEqual(
            AuditEntry.objects.filter(action='intervention.followed_up').count(),
            1,
        )
        self.assertContains(
            self.client.get(reverse('mentor_interventions')),
            'Agreed: Check campus transport options.',
        )
        self.assertContains(
            self.client.get(reverse('mentor_interventions')),
            'Outcome: Transport plan confirmed.',
        )
        self.assertContains(
            self.client.get(reverse('student_detail', args=[self.student.pk])),
            'Outcome: Transport plan confirmed.',
        )

        denied = self.client.post(reverse('mentor_record_intervention'), {
            **form_data, 'student_id': str(self.other_student.pk),
        })
        self.assertEqual(denied.status_code, 404)
        self.assertEqual(Intervention.objects.filter(student=self.other_student).count(), 0)

    def test_mentor_pending_follow_ups_include_overdue_but_not_completed_records(self):
        now = timezone.now()
        overdue = Intervention.objects.create(
            student=self.student,
            mentor=self.mentor,
            summary='Overdue intervention',
            status=Intervention.STATUS_FOLLOW_UP,
            follow_up_due_at=now - timedelta(days=1),
        )
        upcoming = Intervention.objects.create(
            student=self.student,
            mentor=self.mentor,
            summary='Upcoming intervention',
            status=Intervention.STATUS_FOLLOW_UP,
            follow_up_due_at=now + timedelta(days=2),
        )
        completed = Intervention.objects.create(
            student=self.student,
            mentor=self.mentor,
            summary='Completed intervention',
            status=Intervention.STATUS_COMPLETED,
            follow_up_due_at=now + timedelta(days=1),
            followed_up_at=now,
        )
        self.client.force_login(self.mentor_user)

        response = self.client.get(reverse('mentor_interventions'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context['pending_follow_ups'].values_list('pk', flat=True)),
            [overdue.pk, upcoming.pk],
        )
        self.assertContains(response, 'Past due')
        self.assertContains(response, overdue.summary)
        self.assertContains(response, completed.summary)
        self.assertContains(
            self.client.get(reverse('student_detail', args=[self.student.pk])),
            'Past due',
        )

    def test_intervention_cannot_be_created_completed_without_follow_up_outcome(self):
        self.client.force_login(self.mentor_user)

        response = self.client.post(
            reverse('record_intervention', args=[self.student.pk]),
            {
                'summary': 'Support action without follow-up outcome.',
                'action_agreed': 'Try a weekly study schedule.',
                'status': Intervention.STATUS_COMPLETED,
            },
            follow=True,
        )

        self.assertRedirects(response, reverse('student_detail', args=[self.student.pk]))
        self.assertFalse(Intervention.objects.filter(student=self.student).exists())
        self.assertContains(
            response,
            'Record a follow-up outcome before completing the intervention.',
        )

    def test_student_portal_pages_are_self_scoped_and_student_only(self):
        self.client.force_login(self.student_user)
        portal_pages = (
            ('student_profile', 'My academic profile'),
            ('student_planner', 'My academic planner'),
            ('student_attendance', 'My attendance'),
            ('student_assessments', 'My assessments'),
            ('student_assignments', 'Assignment tracker'),
            ('student_lms', 'LMS activity'),
            ('student_risk_analysis', 'My risk analysis'),
            ('student_recommendations', 'Recommended actions'),
            ('student_mentoring', 'Mentoring sessions'),
            ('student_notifications', 'Notifications'),
            ('student_progress', 'My progress'),
            ('student_support', 'Help &amp; support'),
        )
        for route_name, heading in portal_pages:
            with self.subTest(page=route_name):
                response = self.client.get(reverse(route_name))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, heading)
                self.assertNotContains(response, self.other_student.name)

        self.client.logout()
        anonymous_response = self.client.get(reverse('student_attendance'))
        self.assertEqual(anonymous_response.status_code, 302)
        self.assertEqual(
            parse_qs(urlsplit(anonymous_response.url).query).get('next'),
            [reverse('student_attendance')],
        )

        self.client.force_login(self.mentor_user)
        denied = self.client.get(reverse('student_attendance'))
        self.assertEqual(denied.status_code, 403)

    def test_student_attendance_displays_course_rings_from_own_records(self):
        course = Course.objects.create(code='CSE406', name='Advanced Java Programming')
        other_course = Course.objects.create(code='OTH101', name='Other Learner Course')
        AttendanceRecord.objects.create(
            student=self.student,
            course=course,
            attended=7,
            total=10,
            percentage=70,
            recorded_on=timezone.localdate() - timedelta(days=1),
        )
        AttendanceRecord.objects.create(
            student=self.student,
            course=course,
            attended=4,
            total=5,
            percentage=80,
            recorded_on=timezone.localdate(),
        )
        AttendanceRecord.objects.create(
            student=self.other_student,
            course=other_course,
            attended=0,
            total=10,
            percentage=0,
        )
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('student_attendance'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context['attendance_courses']), 1)
        summary = response.context['attendance_courses'][0]
        self.assertEqual(summary['course_code'], 'CSE406')
        self.assertEqual(summary['attended'], 11)
        self.assertEqual(summary['total'], 15)
        self.assertEqual(summary['percentage'], 73.3)
        self.assertEqual(summary['record_count'], 2)
        self.assertEqual(summary['classes_to_target'], 1)
        self.assertEqual(response.context['attendance_history'][0]['delta'], 10.0)
        trend = response.context['attendance_trend']
        self.assertEqual(trend['target'], attendance_logic.TARGET)
        self.assertEqual(trend['target_label'], attendance_logic.TARGET_LABEL)
        self.assertEqual(trend['datasets'][0]['label'], 'CSE406')
        self.assertEqual(trend['datasets'][0]['data'], [70.0, 80.0])
        self.assertEqual(trend['datasets'][0]['bands'], ['mid', 'ok'])
        self.assertContains(response, 'role="meter"')
        self.assertContains(response, 'aria-valuenow="73.3"')
        self.assertContains(response, '73.3%')
        self.assertContains(response, 'Recovery planner')
        self.assertContains(response, 'Attendance trend')
        self.assertContains(response, 'Building consistency')
        self.assertContains(response, 'data-attendance-search')
        self.assertNotContains(response, 'OTH101')

    def test_student_attendance_omits_ring_when_delivered_total_is_zero(self):
        course = Course.objects.create(code='CSE407', name='No classes recorded')
        AttendanceRecord.objects.create(
            student=self.student,
            course=course,
            attended=0,
            total=0,
            percentage=0,
        )
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('student_attendance'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['attendance_courses'], [])
        self.assertContains(response, 'Course attendance summaries will appear')
        self.assertNotContains(response, 'role="meter"')

    def test_student_attendance_ring_colors_follow_requested_percentage_bands(self):
        bands = (
            (100, 'ok'),
            (76, 'ok'),
            (75, 'mid'),
            (66, 'mid'),
            (65, 'warn'),
            (56, 'warn'),
            (55, 'low'),
            (0, 'low'),
        )
        for index, (percentage, _color) in enumerate(bands):
            course = Course.objects.create(code=f'ATT{index:03}', name=f'Attendance course {index}')
            AttendanceRecord.objects.create(
                student=self.student,
                course=course,
                attended=percentage,
                total=100,
                percentage=percentage,
            )
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('student_attendance'))

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        for band_name in ('ok', 'mid', 'warn', 'low'):
            with self.subTest(band=band_name):
                self.assertEqual(
                    html.count(f'student-attendance-ring {band_name}'),
                    sum(expected_band == band_name for _, expected_band in bands),
                )

    def test_student_academic_profile_shows_course_summary_and_shortcuts(self):
        course = Course.objects.create(code='CSE202', name='Data Structures')
        Enrolment.objects.create(student=self.student, course=course, semester='Fall 2026')
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('student_profile'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Aisha Khan')
        self.assertContains(response, 'Registration Number')
        self.assertNotContains(response, 'Student ID')
        self.assertContains(response, 'S001')
        self.assertContains(response, 'Dr. Rao')
        self.assertContains(response, 'Courses in your records')
        self.assertContains(response, 'CSE202')
        self.assertContains(response, 'Data Structures')
        self.assertContains(response, 'Fall 2026')
        self.assertContains(response, reverse('student_attendance'))
        self.assertContains(response, reverse('student_assessments'))
        self.assertNotContains(response, self.other_student.name)

    def test_student_planner_is_self_scoped_and_exports_calendar_events(self):
        course = Course.objects.create(code='CSE203', name='Operating Systems')
        due_date = timezone.localdate() + timedelta(days=3)
        AssignmentSubmission.objects.create(
            student=self.student,
            course=course,
            assignment_name='Project, design; review',
            due_date=due_date,
        )
        AssignmentSubmission.objects.create(
            student=self.student,
            course=course,
            assignment_name='Already submitted',
            submitted=True,
            due_date=due_date,
        )
        AssignmentSubmission.objects.create(
            student=self.other_student,
            course=course,
            assignment_name='Another student private assignment',
            due_date=due_date,
        )
        follow_up = timezone.now() + timedelta(days=4)
        Intervention.objects.create(
            student=self.student,
            mentor=self.mentor,
            summary='Discuss progress, set next steps\nReview study resources',
            follow_up_due_at=follow_up,
            status=Intervention.STATUS_FOLLOW_UP,
        )
        self.client.force_login(self.student_user)

        planner_response = self.client.get(reverse('student_planner'))

        self.assertEqual(planner_response.status_code, 200)
        self.assertContains(planner_response, 'Add to calendar')
        self.assertContains(planner_response, 'Project, design; review')
        self.assertContains(planner_response, 'Mentor sessions and follow-ups')
        self.assertNotContains(planner_response, 'Already submitted')
        self.assertNotContains(planner_response, 'Another student private assignment')

        calendar_response = self.client.get(reverse('student_calendar_export'))
        calendar = calendar_response.content.decode()

        self.assertEqual(calendar_response.status_code, 200)
        self.assertEqual(calendar_response['Content-Type'], 'text/calendar; charset=utf-8')
        self.assertEqual(
            calendar_response['Content-Disposition'],
            'attachment; filename="academic-planner.ics"',
        )
        self.assertIn('BEGIN:VCALENDAR', calendar)
        self.assertIn('SUMMARY:Assignment due: Project\\, design\\; review', calendar)
        self.assertIn('SUMMARY:Mentoring session', calendar)
        self.assertIn('TZID:Asia/Kolkata', calendar)
        self.assertIn('DTSTART;TZID=Asia/Kolkata:', calendar)
        self.assertNotIn('Discuss progress', calendar)
        self.assertTrue(all(
            len(line.encode('utf-8')) <= 75
            for line in calendar.split('\r\n')
            if line
        ))
        self.assertNotIn('Already submitted', calendar)
        self.assertNotIn('Another student private assignment', calendar)

        self.client.force_login(self.mentor_user)
        self.assertEqual(self.client.get(reverse('student_calendar_export')).status_code, 403)

    def test_student_recommendation_progress_is_persisted_and_self_scoped(self):
        RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            band=RiskSnapshot.RISK_WATCH,
            score=60,
            score_date=timezone.localdate() + timedelta(days=1),
            contributing_factors={'ranked': [{'name': 'attendance'}]},
        )
        self.client.force_login(self.student_user)
        action_url = reverse('complete_student_action', args=['attendance'])

        completed = self.client.post(action_url, {
            'completed': 'true', 'return_to': 'recommendations',
        })

        self.assertRedirects(completed, reverse('student_recommendations'))
        progress = StudentActionProgress.objects.get(student=self.student, action_key='attendance')
        self.assertIsNotNone(progress.completed_at)
        self.assertContains(self.client.get(reverse('student_recommendations')), 'Completed')

        reopened = self.client.post(action_url, {'completed': 'false'})
        self.assertRedirects(reopened, reverse('dashboard'))
        progress.refresh_from_db()
        self.assertEqual(progress.status, StudentActionProgress.STATUS_TODO)
        self.assertIsNone(progress.completed_at)

        self.client.force_login(self.other_student_user)
        denied = self.client.post(action_url, {'completed': 'false'})
        self.assertEqual(denied.status_code, 404)
        self.assertTrue(StudentActionProgress.objects.filter(student=self.student).exists())

    def _create_recommendation_snapshot(
        self,
        *,
        student=None,
        factors=None,
        computed_at=None,
        score_date=None,
    ):
        student = student or self.student
        return RiskSnapshot.objects.create(
            student=student,
            model_version=self.model,
            band=RiskSnapshot.RISK_WATCH,
            score=60,
            score_date=score_date or timezone.localdate() + timedelta(days=1),
            computed_at=computed_at or timezone.now(),
            contributing_factors={
                'ranked': factors or [
                    {'name': 'assignment', 'weighted_contribution': 20.0},
                    {'name': 'attendance', 'weighted_contribution': 15.0},
                    {'name': 'assessment', 'weighted_contribution': 10.0},
                ],
            },
        )

    def test_recommended_actions_priority_and_filter_sort_query_parameters(self):
        now = timezone.now()
        self._create_recommendation_snapshot(
            factors=[
                {'name': 'assignment', 'weighted_contribution': 10.0},
                {'name': 'attendance', 'weighted_contribution': 20.0},
                {'name': 'assessment', 'weighted_contribution': 20.0},
            ],
            computed_at=now,
        )
        self.client.force_login(self.student_user)
        recommended_actions_page_data(self.student, now=now)
        attendance = StudentActionProgress.objects.get(
            student=self.student,
            action_key='attendance',
        )
        assessment = StudentActionProgress.objects.get(
            student=self.student,
            action_key='assessment',
        )
        attendance.due_date = timezone.localdate() + timedelta(days=1)
        assessment.due_date = timezone.localdate() + timedelta(days=2)
        attendance.save(update_fields=['due_date'])
        assessment.save(update_fields=['due_date'])
        cache.delete(f'recommended-actions-summary:{self.student_user.pk}')
        actions_data = recommended_actions_page_data(self.student, now=now)
        self.assertEqual(actions_data['start_here']['factor_name'], 'attendance')
        self.assertEqual(
            sum(action['priority_tag'] == 'Largest influence' for action in actions_data['actions']),
            1,
        )

        self._create_recommendation_snapshot(
            factors=[
                {'name': 'assignment', 'weighted_contribution': 30.0},
                {'name': 'attendance', 'weighted_contribution': 20.0},
                {'name': 'assessment', 'weighted_contribution': 10.0},
            ],
            computed_at=now + timedelta(minutes=1),
            score_date=timezone.localdate() + timedelta(days=2),
        )
        actions_data = recommended_actions_page_data(
            self.student,
            now=now + timedelta(minutes=1),
        )
        self.assertEqual(actions_data['start_here']['factor_name'], 'assignment')

        response = self.client.get(
            reverse('student_recommendations'),
            {'factor': 'attendance', 'status': 'todo', 'sort': 'due_date'},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'id="recommended-action-{attendance.pk}"')
        self.assertNotContains(response, f'id="recommended-action-{assessment.pk}"')
        self.assertEqual(response.context['current_factor'], 'attendance')
        self.assertEqual(response.context['current_status'], 'todo')
        self.assertEqual(response.context['current_sort'], 'due_date')

    def test_recommended_actions_week_empty_state_and_completed_guidance(self):
        self._create_recommendation_snapshot()
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('student_recommendations'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'No steps are due this week.')
        self.assertNotContains(response, 'recommended-week-strip')

        action_rows = list(StudentActionProgress.objects.filter(student=self.student))
        action_rows[0].due_date = timezone.localdate() + timedelta(days=2)
        action_rows[0].save(update_fields=['due_date'])
        cache.delete(f'recommended-actions-summary:{self.student_user.pk}')
        response = self.client.get(reverse('student_recommendations'))
        self.assertContains(response, 'recommended-week-strip')
        self.assertNotContains(response, 'No steps are due this week.')

        for index, action in enumerate(action_rows):
            action.status = (
                StudentActionProgress.STATUS_DONE
                if index % 2 == 0
                else StudentActionProgress.STATUS_SKIPPED
            )
            action.save(update_fields=['status', 'updated_at'])
        cache.delete(f'recommended-actions-summary:{self.student_user.pk}')
        response = self.client.get(reverse('student_recommendations'))

        self.assertContains(
            response,
            'Marking a step done does not change your indicator. It updates when new records arrive.',
        )
        self.assertContains(
            response,
            f'href="{reverse("student_risk_analysis")}"',
            html=False,
        )
        self.assertIsNone(response.context['start_here'])

    def test_recommended_action_due_week_and_stale_snapshot_use_server_date(self):
        fixed_now = timezone.now() + timedelta(days=1)
        fixed_today = timezone.localdate(fixed_now)
        self._create_recommendation_snapshot(computed_at=fixed_now)
        recommended_actions_page_data(self.student, now=fixed_now)
        action_rows = list(StudentActionProgress.objects.filter(student=self.student))
        for action, offset in zip(action_rows, (0, 6, 7)):
            action.due_date = fixed_today + timedelta(days=offset)
            action.save(update_fields=['due_date'])
        cache.delete(f'recommended-actions-summary:{self.student_user.pk}')
        data = recommended_actions_page_data(self.student, now=fixed_now)
        self.assertEqual(data['summary']['due_this_week_count'], 2)

        stale_at = fixed_now - timedelta(days=8)
        self._create_recommendation_snapshot(
            student=self.other_student,
            computed_at=stale_at,
        )
        stale_data = recommended_actions_page_data(self.other_student, now=fixed_now)
        self.assertTrue(stale_data['data_notice'])
        self.client.force_login(self.other_student_user)
        self.assertContains(
            self.client.get(reverse('student_recommendations')),
            'Suggestions are based on data from',
        )

    def test_recommended_action_note_feedback_and_status_endpoints_are_student_scoped(self):
        self._create_recommendation_snapshot()
        self.client.force_login(self.student_user)
        self.client.get(reverse('student_recommendations'))
        action = StudentActionProgress.objects.get(
            student=self.student,
            action_key='assignment',
        )
        status_url = reverse('student_recommended_action_status', args=[action.pk])
        note_url = reverse('student_recommended_action_note', args=[action.pk])
        feedback_url = reverse('student_recommended_action_feedback', args=[action.pk])

        invalid_transition = self.client.post(
            status_url,
            {'status': 'done'},
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(invalid_transition.status_code, 400)
        invalid_form_transition = self.client.post(status_url, {'status': 'done'})
        self.assertEqual(invalid_form_transition.status_code, 400)
        valid_transition = self.client.post(
            status_url,
            {'status': 'in_progress'},
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(valid_transition.status_code, 200)
        action.refresh_from_db()
        self.assertEqual(action.status, StudentActionProgress.STATUS_IN_PROGRESS)

        too_long_note = self.client.post(
            note_url,
            {'text': 'x' * 501},
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(too_long_note.status_code, 400)
        too_long_feedback = self.client.post(
            feedback_url,
            {
                'reason': ActionFeedback.REASON_ALREADY_DONE,
                'message': 'x' * 501,
            },
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(too_long_feedback.status_code, 400)
        empty_note = self.client.post(
            note_url,
            {'text': ''},
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(empty_note.status_code, 200)
        self.assertFalse(ActionNote.objects.filter(action=action).exists())

        invalid_feedback = self.client.post(
            feedback_url,
            {'reason': ActionFeedback.REASON_OTHER, 'message': ''},
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(invalid_feedback.status_code, 400)
        valid_feedback = self.client.post(
            feedback_url,
            {'reason': ActionFeedback.REASON_ALREADY_DONE, 'message': ''},
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(valid_feedback.status_code, 200)
        self.assertTrue(ActionFeedback.objects.filter(action=action, user=self.student_user).exists())

        ActionNote.objects.create(user=self.student_user, action=action, text='private note')
        self.client.force_login(self.other_student_user)
        self.assertEqual(self.client.get(reverse('student_recommendations')).status_code, 200)
        self.assertEqual(self.client.post(status_url, {'status': 'done'}).status_code, 404)
        self.assertEqual(self.client.post(note_url, {'text': 'changed'}).status_code, 404)
        self.assertEqual(
            self.client.post(
                feedback_url,
                {'reason': ActionFeedback.REASON_NOT_RELEVANT},
            ).status_code,
            404,
        )
        self.assertEqual(ActionNote.objects.get(action=action).text, 'private note')
        self.assertEqual(ActionFeedback.objects.filter(action=action).count(), 1)

    def test_student_notifications_hide_staff_only_legacy_alerts(self):
        Notification.objects.create(
            user=self.student_user,
            kind='alert',
            title='Internal support alert',
            message='Staff-only detail.',
        )
        Notification.objects.create(
            user=self.student_user,
            kind='follow_up',
            title='A follow-up is ready',
            message='Your mentor has planned a check-in.',
        )
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('student_notifications'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'A follow-up is ready')
        self.assertNotContains(response, 'Internal support alert')
        self.assertNotContains(response, 'Staff-only detail.')

    def test_student_dashboard_shows_explainable_self_scoped_activity(self):
        course = Course.objects.create(code='CSE305', name='Applied Systems')
        today = timezone.localdate()
        AttendanceRecord.objects.create(
            student=self.student, course=course, attended=8, total=10,
            percentage=80, recorded_on=today,
        )
        AssignmentSubmission.objects.create(
            student=self.student, course=course, assignment_name='Design brief',
            submitted=True, due_date=today,
        )
        AssignmentSubmission.objects.create(
            student=self.student, course=course, assignment_name='Past due brief',
            submitted=False, due_date=today - timedelta(days=1),
        )
        AssignmentSubmission.objects.create(
            student=self.student, course=course, assignment_name='Upcoming brief',
            submitted=False, due_date=today + timedelta(days=1),
        )
        LmsActivity.objects.create(
            student=self.student, course=course, login_count=3,
            resource_views=9, activity_date=today,
        )
        second_course = Course.objects.create(code='CSE307', name='Data Systems')
        LmsActivity.objects.create(
            student=self.student, course=second_course, login_count=2,
            resource_views=3, activity_date=today,
        )
        RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            band='watch',
            score=62.5,
            score_date=timezone.localdate() - timedelta(days=1),
            contributing_factors={'ranked': [{
                'name': 'attendance', 'observed_value': 80,
                'source_record_count': 1, 'weighted_contribution': 8,
            }]},
        )
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Academic health summary')
        self.assertContains(response, 'Attendance')
        self.assertContains(response, 'Active days (term)')
        self.assertContains(response, 'Assignment completion')
        self.assertContains(response, 'Recent activity')
        self.assertNotContains(response, 'My alerts')
        self.assertNotContains(response, 'Alert queue')
        self.assertEqual(response.context['lms_summary']['active_days_term'], 1)
        self.assertEqual(response.context['lms_summary']['logins'], 5)
        self.assertEqual(response.context['student_record'], self.student)

        tracker = self.client.get(reverse('student_assignments'))
        self.assertEqual(tracker.status_code, 200)
        self.assertContains(tracker, 'Past due brief')
        self.assertContains(tracker, 'Overdue')
        self.assertContains(tracker, 'Upcoming brief')
        self.assertContains(tracker, 'To do')

    def test_student_can_create_one_open_mentor_chat_request(self):
        institution = Institution.objects.create(name='Student support campus')
        self.student.institution = institution
        self.student.save(update_fields=['institution'])
        self.student_user.profile.institution = institution
        self.student_user.profile.save(update_fields=['institution'])
        self.mentor.institution = institution
        self.mentor.save(update_fields=['institution'])
        self.mentor_user.profile.institution = institution
        self.mentor_user.profile.save(update_fields=['institution'])
        self.client.force_login(self.student_user)
        dashboard = self.client.get(reverse('dashboard'))
        self.assertEqual(dashboard.context['user_role'], 'student')
        self.assertEqual(dashboard.context['student_record'].institution_id, institution.pk)
        self.assertIsNotNone(dashboard.context['student_record'].mentor_id)
        self.assertIsNone(dashboard.context['open_chat_request'])
        self.assertContains(dashboard, 'student-chat-request')
        self.assertContains(dashboard, 'Request a chat with my mentor')

        response = self.client.post(reverse('request_mentor_chat'), {
            'message': 'I would appreciate a short check-in.',
        })
        self.assertRedirects(response, reverse('dashboard'))
        chat_request = MentorChatRequest.objects.get(student=self.student)
        self.assertEqual(chat_request.mentor, self.mentor)
        self.assertEqual(chat_request.institution, institution)
        self.assertEqual(chat_request.message, 'I would appreciate a short check-in.')

        Message.objects.filter(
            recipient=self.mentor_user,
            sender=self.student_user,
            category='help_requests',
        ).delete()
        repeated = self.client.post(reverse('request_mentor_chat'), {
            'message': 'A second message.',
        })
        self.assertRedirects(repeated, reverse('dashboard'))

        self.assertEqual(
            MentorChatRequest.objects.filter(
                student=self.student,
                status__in=MentorChatRequest.OPEN_STATUSES,
            ).count(),
            1,
        )
        self.assertTrue(Notification.objects.filter(
            user=self.mentor_user, kind='mentor_chat_request'
        ).exists())
        self.assertTrue(AuditEntry.objects.filter(action='mentor_chat.requested').exists())

        notification = Notification.objects.get(
            user=self.mentor_user,
            kind='mentor_chat_request',
            mentor_chat_request=chat_request,
        )
        help_request = Message.objects.get(
            recipient=self.mentor_user,
            sender=self.student_user,
            category='help_requests',
        )
        self.assertEqual(
            Message.objects.filter(
                recipient=self.mentor_user,
                sender=self.student_user,
                category='help_requests',
            ).count(),
            1,
        )
        self.client.force_login(self.mentor_user)
        notification_dropdown = self.client.get(reverse('notification_dropdown'))
        mentor_inbox = self.client.get(reverse('inbox'))
        self.assertContains(notification_dropdown, notification.title)
        self.assertContains(notification_dropdown, reverse('inbox') + '?category=help_requests')
        self.assertContains(mentor_inbox, help_request.subject)
        response = self.client.post(reverse('mark_notification_read', args=[notification.pk]))
        self.assertRedirects(
            response,
            reverse('inbox') + '?category=help_requests',
        )
        notification.refresh_from_db()
        self.assertIsNotNone(notification.read_at)

        response = self.client.post(
            reverse('inbox_message_action', args=[help_request.pk]),
            {'action': 'message_student', 'note': 'I am available to talk this week.'},
        )
        self.assertRedirects(response, reverse('inbox_detail', args=[help_request.pk]))
        mentor_message = Message.objects.get(
            recipient=self.student_user,
            sender=self.mentor_user,
            category='mentor',
        )
        student_notification = Notification.objects.get(
            user=self.student_user,
            kind='mentor_message',
            inbox_message=mentor_message,
        )
        self.assertIsNone(student_notification.read_at)
        self.client.force_login(self.student_user)
        student_notifications = self.client.get(reverse('notification_dropdown'))
        self.assertContains(student_notifications, student_notification.title)
        self.assertContains(
            student_notifications,
            reverse('inbox_detail', args=[mentor_message.pk]),
        )
        student_inbox = self.client.get(reverse('inbox'))
        self.assertContains(student_inbox, mentor_message.subject)
        student_notification.refresh_from_db()
        self.assertIsNone(student_notification.read_at)
        opened_message = self.client.get(reverse('inbox_detail', args=[mentor_message.pk]))
        self.assertEqual(opened_message.status_code, 200)
        student_notification.refresh_from_db()
        self.assertIsNotNone(student_notification.read_at)
        response = self.client.post(
            reverse('inbox_message_action', args=[mentor_message.pk]),
            {'action': 'reply', 'note': 'Thank you. I would like to talk on Friday.'},
        )
        self.assertRedirects(response, reverse('inbox_detail', args=[mentor_message.pk]))
        student_reply = Message.objects.get(
            recipient=self.mentor_user,
            sender=self.student_user,
            parent_message=mentor_message,
        )
        self.client.force_login(self.mentor_user)
        self.assertContains(self.client.get(reverse('inbox')), student_reply.body)

        chat_request.status = MentorChatRequest.STATUS_CLOSED
        chat_request.resolved_at = timezone.now()
        chat_request.save(update_fields=['status', 'resolved_at'])
        self.client.force_login(self.student_user)
        response = self.client.post(reverse('request_mentor_chat'), {
            'message': 'I would appreciate another check-in.',
        })
        self.assertRedirects(response, reverse('dashboard'))
        new_request = MentorChatRequest.objects.exclude(pk=chat_request.pk).get()
        new_notification = Notification.objects.get(
            user=self.mentor_user,
            kind='mentor_chat_request',
            mentor_chat_request=new_request,
        )
        self.assertIsNone(new_notification.read_at)

        self.client.force_login(self.mentor_user)
        notification_dropdown = self.client.get(reverse('notification_dropdown'))
        self.assertContains(notification_dropdown, new_notification.title)
        self.assertEqual(notification_dropdown.context['unread_notification_count'], 1)

    def test_instructor_dashboard_lists_assigned_sections(self):
        instructor = User.objects.create_user(username='section_instructor', password='password123')
        UserProfile.objects.create(user=instructor, role='instructor', department='CSE')
        course = Course.objects.create(code='CSE306', name='Systems Design')
        section = Section.objects.create(
            course=course, name='B', semester='2026-fall', instructor=instructor,
        )
        Enrolment.objects.create(
            student=self.student, course=course, semester='2026-fall', section=section,
        )
        self.client.force_login(instructor)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'My teaching sections')
        self.assertContains(response, 'CSE306')
        self.assertContains(response, '2026-fall')

    def test_instructor_detail_and_analytics_exclude_unassigned_course_data(self):
        instructor = User.objects.create_user(username='course_scope_instructor', password='password123')
        UserProfile.objects.create(user=instructor, role='instructor', department='CSE')
        assigned_course = Course.objects.create(code='CSE401', name='Assigned Course')
        other_course = Course.objects.create(code='CSE402', name='Other Course')
        section = Section.objects.create(
            course=assigned_course, name='A', semester='2026-fall', instructor=instructor,
        )
        Enrolment.objects.create(
            student=self.student, course=assigned_course, semester='2026-fall',
            section=section,
        )
        Enrolment.objects.create(
            student=self.student, course=other_course, semester='2026-fall',
        )
        AssessmentRecord.objects.create(
            student=self.student, course=assigned_course, assessment_name='Assigned quiz',
            score=80, max_score=100, recorded_on=timezone.localdate(),
        )
        AssessmentRecord.objects.create(
            student=self.student, course=other_course, assessment_name='Other course quiz',
            score=40, max_score=100, recorded_on=timezone.localdate(),
        )
        self.client.force_login(instructor)

        detail = self.client.get(reverse('student_detail', args=[self.student.pk]))
        report = self.client.get(reverse('analytics'), {'course': other_course.code})

        self.assertEqual(detail.status_code, 200)
        self.assertEqual(
            list(detail.context['assessment_records'].values_list('course__code', flat=True)),
            [assigned_course.code],
        )
        self.assertContains(detail, 'Assigned quiz')
        self.assertNotContains(detail, 'Other course quiz')
        self.assertEqual(report.status_code, 200)
        self.assertFalse(report.context['students'].exists())
        assigned_dashboard = self.client.get(
            reverse('dashboard'), {'course': assigned_course.code}
        )
        unassigned_dashboard = self.client.get(
            reverse('dashboard'), {'course': other_course.code}
        )
        self.assertEqual(assigned_dashboard.context['average_assessment'], 80)
        self.assertEqual(unassigned_dashboard.context['visible_student_count'], 0)

    def test_hod_dashboard_contains_only_department_students(self):
        head = User.objects.create_user(username='department_head', password='password123')
        UserProfile.objects.create(user=head, role='hod', department='CSE')
        self.client.force_login(head)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Department overview')
        self.assertContains(response, 'Aisha Khan')
        self.assertNotContains(response, 'Naina Shah')

    def test_dean_dashboard_uses_institution_aggregates_without_names(self):
        institution = Institution.objects.create(name='Leadership campus')
        self.student.institution = institution
        self.student.save(update_fields=['institution'])
        self.other_student.institution = institution
        self.other_student.department = 'CSE'
        self.other_student.save(update_fields=['institution', 'department'])
        dean = User.objects.create_user(username='institution_dean', password='password123')
        UserProfile.objects.create(user=dean, role='dean', institution=institution)
        self.client.force_login(dean)
        session = self.client.session
        session['admin_mfa_verified'] = True
        session.save()

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Institution overview')
        self.assertContains(response, 'Department comparison')
        self.assertEqual(response.context['department_distribution'][0]['student_count'], 2)
        self.assertNotContains(response, 'Aisha Khan')
        self.assertNotContains(response, 'student_detail')

    def test_admin_workbench_and_model_version_actions(self):
        self.force_admin_login()

        for route_name in ('admin_dashboard', 'model_versions', 'audit_log'):
            with self.subTest(route=route_name):
                self.assertEqual(self.client.get(reverse(route_name)).status_code, 200)
        self.admin_user.profile.institution = Institution.objects.create(name='Admin import tenant')
        self.admin_user.profile.save(update_fields=['institution'])
        self.assertEqual(self.client.get(reverse('data_imports')).status_code, 200)
        self.admin_user.profile.institution = None
        self.admin_user.profile.save(update_fields=['institution'])

        preview = self.client.post(reverse('model_versions'), {
            'action': 'preview',
            'version_name': 'v2-preview',
        })
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, 'Preview on')
        self.assertFalse(RiskModelVersion.objects.filter(version_name='v2-preview').exists())

        created = self.client.post(reverse('model_versions'), {
            'action': 'create',
            'version_name': 'v2-created',
        })
        self.assertRedirects(created, reverse('model_versions'))
        self.model.refresh_from_db()
        new_version = RiskModelVersion.objects.get(version_name='v2-created')
        self.assertFalse(self.model.is_active)
        self.assertTrue(new_version.is_active)

        rollback = self.client.post(reverse('model_versions'), {
            'action': 'activate',
            'version_id': self.model.pk,
        })
        self.assertRedirects(rollback, reverse('model_versions'))
        self.model.refresh_from_db()
        new_version.refresh_from_db()
        self.assertTrue(self.model.is_active)
        self.assertFalse(new_version.is_active)

    def test_import_history_is_paginated(self):
        institution = Institution.objects.create(name='Paged import tenant')
        self.admin_user.profile.institution = institution
        self.admin_user.profile.save(update_fields=['institution'])
        DataImportLog.objects.bulk_create([
            DataImportLog(
                source_type='assessment',
                institution=institution,
                filename=f'assessment-{index}.csv',
                total_records=1,
            )
            for index in range(12)
        ])
        QuarantinedRecord.objects.bulk_create([
            QuarantinedRecord(
                source_type='assessment',
                institution=institution,
                row_number=index,
                raw_payload={'student_id': f'S-{index}'},
                error_message='Needs correction.',
            )
            for index in range(1, 13)
        ])
        other_institution = Institution.objects.create(name='Other quarantined tenant')
        QuarantinedRecord.objects.create(
            source_type='assessment',
            institution=other_institution,
            row_number=1,
            raw_payload={'student_id': 'OTHER-TENANT-STUDENT'},
            error_message='Needs correction.',
        )
        self.force_admin_login()

        first_page = self.client.get(reverse('data_imports'))
        second_batch_page = self.client.get(reverse('data_imports'), {'batch_page': 2})
        second_review_page = self.client.get(reverse('data_imports'), {'review_page': 2})

        self.assertEqual(first_page.context['logs'].paginator.count, 12)
        self.assertEqual(len(first_page.context['logs']), 10)
        self.assertEqual(len(second_batch_page.context['logs']), 2)
        self.assertEqual(first_page.context['pending_review_count'], 12)
        self.assertEqual(len(first_page.context['quarantined']), 10)
        self.assertEqual(len(second_review_page.context['quarantined']), 2)
        self.assertContains(first_page, 'Recent import batches')
        self.assertContains(first_page, 'Quarantined (all batches)')
        self.assertContains(first_page, '12 pending')
        first_review_row = first_page.context['quarantined'][0]
        self.assertContains(first_page, 'Original uploaded values')
        self.assertContains(first_page, first_review_row.raw_payload['student_id'])
        self.assertContains(first_page, 'Corrected row data (JSON)')
        self.assertContains(first_page, 'assessment_name, course_code')
        self.assertNotContains(first_page, 'OTHER-TENANT-STUDENT')
        self.assertEqual(
            first_review_row.payload_json.strip(),
            '{\n  "student_id": "' + first_review_row.raw_payload['student_id'] + '"\n}',
        )

    def test_django_admin_denies_individual_academic_records_but_keeps_model_config(self):
        self.configure_enrolment_tenant()
        self.force_admin_login()

        for route_name in (
            'admin:profiles_student_changelist',
            'admin:ingestion_assessmentrecord_changelist',
            'admin:ingestion_quarantinedrecord_changelist',
            'admin:scoring_risksnapshot_changelist',
        ):
            with self.subTest(route_name=route_name):
                response = self.client.get(reverse(route_name))
                self.assertEqual(response.status_code, 403)

        config_response = self.client.get(
            reverse('admin:scoring_riskmodelversion_changelist')
        )
        self.assertEqual(config_response.status_code, 200)

        self.student_user.is_staff = True
        self.student_user.save(update_fields=['is_staff'])
        self.client.force_login(self.student_user)
        session = self.client.session
        session['admin_mfa_verified'] = True
        session.save()
        denied_config_response = self.client.get(
            reverse('admin:scoring_riskmodelversion_changelist')
        )
        self.assertEqual(denied_config_response.status_code, 403)

    def test_latest_snapshot_queries_use_computation_time_not_insert_order(self):
        chronology_student = Student.objects.create(
            student_id='S-CHRONOLOGY',
            name='Chronology Student',
            email='chronology@example.edu',
        )
        now = timezone.now()
        latest_computed_at = now.replace(hour=12, minute=0, second=0, microsecond=0)
        if latest_computed_at > now:
            latest_computed_at -= timedelta(days=1)
        score_date = timezone.localdate(latest_computed_at)
        latest_model = RiskModelVersion.objects.create(version_name='v1-latest')
        newest_snapshot = RiskSnapshot.objects.create(
            student=chronology_student,
            model_version=latest_model,
            band=RiskSnapshot.RISK_WATCH,
            score=50,
            score_date=score_date,
            computed_at=latest_computed_at,
        )
        older_snapshot = RiskSnapshot.objects.create(
            student=chronology_student,
            model_version=self.model,
            band=RiskSnapshot.RISK_HIGH,
            score=80,
            score_date=score_date,
            computed_at=latest_computed_at - timedelta(minutes=1),
        )

        latest = list(
            RiskSnapshot.objects.filter(student=chronology_student)
            .latest_per_student()
            .values_list('pk', flat=True)
        )
        latest_for_day = list(
            RiskSnapshot.objects.filter(
                student=chronology_student,
                computed_at__date=score_date,
            ).latest_per_student_per_day().values_list('pk', flat=True)
        )
        from .services import dashboard_summary
        from .views import _latest_snapshots

        dashboard = dashboard_summary(
            Student.objects.filter(pk=chronology_student.pk)
        )
        latest_in_view = list(
            _latest_snapshots(Student.objects.filter(pk=chronology_student.pk))
            .values_list('pk', flat=True)
        )

        self.assertGreater(older_snapshot.pk, newest_snapshot.pk)
        self.assertEqual(latest, [newest_snapshot.pk])
        self.assertEqual(latest_for_day, [newest_snapshot.pk])
        self.assertEqual(latest_in_view, [newest_snapshot.pk])
        self.assertEqual(dashboard['high_risk_students'], 0)
        self.assertEqual(dashboard['watch_students'], 1)
        with self.assertRaises(TypeError):
            RiskSnapshot.objects.filter(
                student=chronology_student
            ).latest_per_student().delete()

    def test_admin_can_register_subject_for_institution_imports(self):
        institution = Institution.objects.create(name='Course catalog tenant')
        self.admin_user.profile.institution = institution
        self.admin_user.profile.save(update_fields=['institution'])
        self.force_admin_login()

        response = self.client.post(reverse('data_imports'), {
            'action': 'add_course',
            'code': 'BIO110',
            'name': 'Biology',
            'department': 'Science',
        })

        self.assertRedirects(response, reverse('data_imports'))
        course = Course.objects.get(code='BIO110')
        self.assertEqual(course.institution_id, institution.pk)
        self.assertEqual(course.name, 'Biology')
        self.student.institution = institution
        self.student.save(update_fields=['institution'])
        self.admin_user.groups.add(Group.objects.get(name='SysAdmin'))

        log = import_source_file(
            SimpleUploadedFile(
                'biology.csv',
                (
                    'student_id,course_code,score,max_score,assessment_name,recorded_on\n'
                    'S001,BIO110,80,100,Quiz 1,2026-12-01\n'
                ).encode(),
                content_type='text/csv',
            ),
            'assessment',
            self.admin_user.username,
            self.admin_user,
        )

        self.assertEqual((log.processed_records, log.quarantined_records), (1, 0))

    def test_model_preview_aggregates_without_writing_and_matches_pure_engine(self):
        RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            band=RiskSnapshot.RISK_HIGH,
            score=80,
            score_date=timezone.localdate() - timedelta(days=1),
            contributing_factors={'ranked': [
                {'name': 'attendance', 'risk_points': 60.0},
                {'name': 'assessment', 'risk_points': 40.0},
                {'name': 'assignment', 'risk_points': 20.0},
                {'name': 'lms_activity', 'risk_points': 10.0},
            ]},
        )
        models_before = RiskModelVersion.objects.count()
        snapshots_before = RiskSnapshot.objects.count()
        expected = score_risk(
            attendance_percentage=40,
            assessment_percentage=60,
            assignment_rate=0.8,
            lms_activity_rate=0.9,
            weights={
                'attendance': 0.35,
                'assessment': 0.35,
                'assignment': 0.20,
                'lms_activity': 0.10,
            },
            low_threshold=35,
            medium_threshold=55,
            high_threshold=75,
        )
        self.force_admin_login()

        response = self.client.post(reverse('model_versions'), {
            'action': 'preview',
            'version_name': 'preview-only',
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['preview']['based_on'], 1)
        self.assertEqual(response.context['preview']['changed'], 1)
        self.assertEqual(response.context['preview']['bands'][expected['band']], 1)
        self.assertEqual(RiskModelVersion.objects.count(), models_before)
        self.assertEqual(RiskSnapshot.objects.count(), snapshots_before)
        self.assertFalse(AuditEntry.objects.filter(action='model.created').exists())

    @patch('riskapp.views.process_import_file.delay')
    def test_admin_can_import_attendance_csv_from_the_workbench(self, enqueue_import):
        institution = Institution.objects.create(name='Attendance import tenant')
        self.admin_user.profile.institution = institution
        self.admin_user.profile.save(update_fields=['institution'])
        self.student.institution = institution
        self.student.save(update_fields=['institution'])
        self.force_admin_login()
        course = Course.objects.create(code='CSE100', name='Foundations', institution=institution)
        csv_file = SimpleUploadedFile(
            'attendance.csv',
            b'student_id,course_code,attended,total,recorded_on\n'
            b'S001,CSE100,8,10,2026-10-01\n',
            content_type='text/csv',
        )
        enqueue_import.side_effect = lambda *args: process_import_file(*args)

        response = self.client.post(reverse('data_imports'), {
            'source_type': 'attendance',
            'file': csv_file,
        })

        self.assertRedirects(response, reverse('data_imports'))
        log = DataImportLog.objects.get(filename='attendance.csv')
        self.assertEqual(log.processed_records, 1)
        self.assertEqual(log.quarantined_records, 0)
        attendance = AttendanceRecord.objects.get(student=self.student, course=course)
        self.assertEqual(attendance.percentage, 80)

    @patch('riskapp.tasks.recompute_institution_risks.delay')
    def test_admin_can_queue_cohort_recomputation(self, enqueue_recompute):
        self.force_admin_login()

        response = self.client.post(reverse('model_versions'), {'action': 'recompute'})

        self.assertRedirects(response, reverse('model_versions'))
        enqueue_recompute.assert_called_once_with(None, None)

    def test_mentor_can_log_intervention_and_follow_up(self):
        self.client.force_login(self.mentor_user)

        created = self.client.post(reverse('record_intervention', args=[self.student.pk]), {
            'summary': 'Discussed study support.',
            'action_type': 'meeting',
        })
        self.assertRedirects(
            created, reverse('student_detail', args=[self.student.pk])
        )
        intervention = Intervention.objects.get(student=self.student)
        self.assertEqual(intervention.mentor, self.mentor)
        self.assertEqual(intervention.action_type, 'meeting')

        followed_up = self.client.post(
            reverse('record_follow_up', args=[self.student.pk, intervention.pk]),
            {'outcome': 'Student agreed to weekly check-ins.'},
        )
        self.assertRedirects(
            followed_up, reverse('student_detail', args=[self.student.pk])
        )
        intervention.refresh_from_db()
        self.assertEqual(intervention.outcome, 'Student agreed to weekly check-ins.')
        self.assertIsNotNone(intervention.followed_up_at)

    def test_admin_and_mentor_pages_are_forbidden_to_students(self):
        self.client.force_login(self.student_user)
        for route_name in (
            'admin_dashboard', 'model_versions', 'data_imports', 'audit_log',
            'admin_users', 'admin_notification_templates',
        ):
            with self.subTest(route=route_name):
                self.assertEqual(self.client.get(reverse(route_name)).status_code, 403)

    def test_admin_can_create_and_update_student_enrolments(self):
        (
            institution,
            course,
            section,
            _parallel_section,
            next_term_section,
            _other_course,
            _other_course_section,
        ) = self.configure_enrolment_tenant()
        self.force_admin_login()

        created = self.client.post(
            reverse('admin_enrolments'),
            {
                'student': self.student.student_id,
                'course': course.pk,
                'section': section.pk,
            },
            follow=True,
        )

        self.assertEqual(created.status_code, 200)
        self.assertContains(created, 'Enrolment created for S001')
        enrolment = Enrolment.objects.get(student=self.student, course=course)
        self.assertEqual(enrolment.institution_id, institution.pk)
        self.assertEqual(enrolment.section_id, section.pk)
        self.assertEqual(enrolment.semester, section.semester)
        created_audit = AuditEntry.objects.get(action='enrolment.created')
        self.assertEqual(created_audit.details['after']['section_id'], section.pk)

        updated = self.client.post(
            reverse('admin_enrolment_edit', args=[enrolment.pk]),
            {
                'student': self.student.student_id,
                'course': course.pk,
                'section': next_term_section.pk,
            },
            follow=True,
        )

        self.assertEqual(updated.status_code, 200)
        self.assertContains(updated, 'Enrolment updated for S001')
        enrolment.refresh_from_db()
        self.assertEqual(enrolment.section_id, next_term_section.pk)
        self.assertEqual(enrolment.semester, next_term_section.semester)
        updated_audit = AuditEntry.objects.get(action='enrolment.updated')
        self.assertEqual(updated_audit.details['before']['semester'], section.semester)
        self.assertEqual(updated_audit.details['after']['semester'], next_term_section.semester)

    def test_admin_cannot_create_duplicate_student_course_term_enrolment(self):
        (
            _institution,
            course,
            section,
            parallel_section,
            _next_term_section,
            _other_course,
            _other_course_section,
        ) = self.configure_enrolment_tenant()
        Enrolment.objects.create(
            student=self.student,
            course=course,
            section=section,
            semester=section.semester,
            institution=self.admin_user.profile.institution,
        )
        self.force_admin_login()

        response = self.client.post(reverse('admin_enrolments'), {
            'student': self.student.student_id,
            'course': course.pk,
            'section': parallel_section.pk,
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'already enrolled in this course')
        self.assertEqual(Enrolment.objects.filter(student=self.student, course=course).count(), 1)

    def test_admin_enrolment_form_rejects_invalid_student_id_and_mismatched_section(self):
        (
            _institution,
            course,
            section,
            _parallel_section,
            _next_term_section,
            _other_course,
            other_course_section,
        ) = self.configure_enrolment_tenant()
        self.force_admin_login()
        foreign_institution = Institution.objects.create(name='Unselectable enrolment institution')
        Student.objects.create(
            student_id='UNSELECTABLE-001',
            name='Unselectable Student',
            email='unselectable@example.edu',
            institution=foreign_institution,
        )

        invalid_student = self.client.post(reverse('admin_enrolments'), {
            'student': 'UNKNOWN-STUDENT-ID',
            'course': course.pk,
            'section': section.pk,
        })
        foreign_student_response = self.client.post(reverse('admin_enrolments'), {
            'student': 'UNSELECTABLE-001',
            'course': course.pk,
            'section': section.pk,
        })
        mismatched_section = self.client.post(reverse('admin_enrolments'), {
            'student': self.student.student_id,
            'course': course.pk,
            'section': other_course_section.pk,
        })

        self.assertEqual(invalid_student.status_code, 200)
        self.assertTrue(invalid_student.context['form'].has_error('student'))
        self.assertEqual(foreign_student_response.status_code, 200)
        self.assertTrue(foreign_student_response.context['form'].has_error('student'))
        self.assertEqual(mismatched_section.status_code, 200)
        self.assertContains(
            mismatched_section,
            'Select a section belonging to the selected course.',
        )
        self.assertEqual(Enrolment.objects.count(), 0)

    def test_admin_cannot_view_or_edit_foreign_institution_enrolment(self):
        (
            _institution,
            _course,
            _section,
            _parallel_section,
            _next_term_section,
            _other_course,
            _other_course_section,
        ) = self.configure_enrolment_tenant()
        foreign_institution = Institution.objects.create(name='Other enrolment institution')
        foreign_student = Student.objects.create(
            student_id='OUTSIDE-001',
            name='Outside Student',
            email='outside@example.edu',
            institution=foreign_institution,
        )
        foreign_course = Course.objects.create(
            code='OUT101',
            name='Outside Course',
            institution=foreign_institution,
        )
        foreign_section = Section.objects.create(
            course=foreign_course,
            name='A',
            semester='Fall 2026',
            institution=foreign_institution,
        )
        foreign_enrolment = Enrolment.objects.create(
            student=foreign_student,
            course=foreign_course,
            section=foreign_section,
            semester=foreign_section.semester,
            institution=foreign_institution,
        )
        self.force_admin_login()

        response = self.client.get(
            reverse('admin_enrolment_edit', args=[foreign_enrolment.pk])
        )

        self.assertEqual(response.status_code, 404)

    def test_only_system_administrator_can_access_enrolment_management(self):
        (
            _institution,
            course,
            section,
            _parallel_section,
            _next_term_section,
            _other_course,
            _other_course_section,
        ) = self.configure_enrolment_tenant()
        enrolment = Enrolment.objects.create(
            student=self.student,
            course=course,
            section=section,
            semester=section.semester,
            institution=self.admin_user.profile.institution,
        )
        payload = {
            'student': self.student.student_id,
            'course': course.pk,
            'section': section.pk,
        }
        for user in (
            self.student_user,
            self.mentor_user,
            self.instructor_user,
            self.hod_user,
            self.dean_user,
        ):
            self.client.force_login(user)
            session = self.client.session
            session['admin_mfa_verified'] = True
            session.save()
            for method, route in (
                ('get', reverse('admin_enrolments')),
                ('post', reverse('admin_enrolments')),
                ('get', reverse('admin_enrolment_edit', args=[enrolment.pk])),
                ('post', reverse('admin_enrolment_edit', args=[enrolment.pk])),
            ):
                with self.subTest(role=user.profile.role, method=method, route=route):
                    response = getattr(self.client, method)(route, payload if method == 'post' else {})
                    self.assertEqual(response.status_code, 403)

        self.assertEqual(Enrolment.objects.count(), 1)

    def test_student_academic_profile_shows_only_own_enrolments(self):
        (
            institution,
            course,
            section,
            _parallel_section,
            _next_term_section,
            other_course,
            other_course_section,
        ) = self.configure_enrolment_tenant()
        Enrolment.objects.create(
            student=self.student,
            course=course,
            section=section,
            semester=section.semester,
            institution=institution,
        )
        Enrolment.objects.create(
            student=self.other_student,
            course=other_course,
            section=other_course_section,
            semester=other_course_section.semester,
            institution=institution,
        )
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('student_profile'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, course.code)
        self.assertNotContains(response, other_course.code)

    def test_admin_can_create_institution_scoped_student_account(self):
        self.force_admin_login()

        response = self.client.post(reverse('admin_users'), {
            'username': 'new-student',
            'email': 'new-student@example.edu',
            'first_name': 'New',
            'last_name': 'Learner',
            'role': 'student',
            'department': 'CSE',
            'student': self.unassigned_student.pk,
            'password': 'Different-safe-pass-481!',
            'is_active': 'on',
        })

        self.assertRedirects(response, reverse('admin_users'))
        created_user = User.objects.get(username='new-student')
        self.assertTrue(created_user.check_password('Different-safe-pass-481!'))
        self.assertEqual(created_user.profile.role, 'student')
        self.unassigned_student.refresh_from_db()
        self.assertEqual(self.unassigned_student.user, created_user)
        audit_entry = AuditEntry.objects.get(action='user.account_created')
        self.assertEqual(audit_entry.ip_address, '127.0.0.1')

    def test_admin_can_create_student_profile_and_account_together(self):
        self.force_admin_login()

        response = self.client.post(reverse('admin_users'), {
            'username': 'brand-new-student',
            'email': 'brand-new-student@example.edu',
            'first_name': 'New',
            'last_name': 'Learner',
            'role': 'student',
            'department': 'CSE',
            'student_profile_action': 'create',
            'student_name': 'New Learner',
            'student_id': 'S-NEW-001',
            'programme': 'B.Tech CSE',
            'year': '2',
            'primary_mentor': self.mentor.pk,
            'student': '',
            'password': 'Different-safe-pass-481!',
            'is_active': 'on',
        })

        self.assertRedirects(response, reverse('admin_users'))
        created_user = User.objects.get(username='brand-new-student')
        created_student = Student.objects.get(student_id='S-NEW-001')
        self.assertEqual(created_student.user, created_user)
        self.assertEqual(created_student.name, 'New Learner')
        self.assertEqual(created_student.email, created_user.email)
        self.assertEqual(created_student.institution_id, self.admin_user.profile.institution_id)
        self.assertEqual(created_student.department, 'CSE')
        self.assertEqual(created_student.year, 2)
        self.assertEqual(created_student.mentor, self.mentor)
        self.assertTrue(MentorAssignment.objects.filter(
            student=created_student,
            mentor=self.mentor,
            institution_id=created_student.institution_id,
            active=True,
        ).exists())
        self.assertTrue(Notification.objects.filter(
            user=self.mentor_user,
            kind='assignment',
            message__contains=created_student.name,
        ).exists())
        audit_entry = AuditEntry.objects.get(action='user.account_created')
        self.assertEqual(audit_entry.details['student_profile_id'], created_student.pk)
        self.assertEqual(audit_entry.details['primary_mentor_id'], self.mentor.pk)

    def test_admin_cannot_create_student_with_duplicate_student_id(self):
        self.force_admin_login()

        response = self.client.post(reverse('admin_users'), {
            'username': 'duplicate-student-id',
            'email': 'duplicate-student-id@example.edu',
            'role': 'student',
            'department': 'CSE',
            'student_profile_action': 'create',
            'student_name': 'Duplicate Learner',
            'student_id': self.student.student_id,
            'programme': 'B.Tech CSE',
            'year': '2',
            'student': '',
            'password': 'Different-safe-pass-481!',
            'is_active': 'on',
        })

        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username='duplicate-student-id').exists())
        self.assertContains(response, 'A student with this ID already exists.')

    def test_creating_mentor_account_does_not_auto_assign_students(self):
        institution = Institution.objects.create(name='Manual mentor assignment')
        admin_profile = self.admin_user.profile
        admin_profile.institution = institution
        admin_profile.save(update_fields=['institution'])
        self.unassigned_student.institution = institution
        self.unassigned_student.department = 'CSE'
        self.unassigned_student.save(update_fields=['institution', 'department'])
        self.force_admin_login()

        response = self.client.post(reverse('admin_users'), {
            'username': 'new-mentor',
            'email': 'new-mentor@example.edu',
            'first_name': 'New',
            'last_name': 'Mentor',
            'role': 'mentor',
            'department': 'CSE',
            'student': '',
            'password': 'Different-safe-pass-481!',
            'is_active': 'on',
        })

        self.assertRedirects(response, reverse('admin_users'))
        self.unassigned_student.refresh_from_db()
        self.assertIsNone(self.unassigned_student.mentor_id)
        self.assertTrue(FacultyMentor.objects.filter(user__username='new-mentor').exists())

    def test_admin_can_assign_and_clear_a_students_primary_mentor(self):
        self.force_admin_login()

        assigned = self.client.post(reverse('admin_users'), {
            'action': 'assign_mentor',
            'student': self.unassigned_student.pk,
            'mentor': self.mentor.pk,
        })

        self.assertRedirects(assigned, reverse('admin_users'))
        self.unassigned_student.refresh_from_db()
        self.assertEqual(self.unassigned_student.mentor, self.mentor)
        self.assertQuerySetEqual(
            MentorAssignment.objects.filter(student=self.unassigned_student, active=True)
            .values_list('mentor_id', flat=True),
            [self.mentor.pk],
        )
        assignment_notification = Notification.objects.get(
            user=self.mentor_user,
            kind='assignment',
        )
        self.assertIn(self.unassigned_student.name, assignment_notification.message)
        assignment_audit = AuditEntry.objects.get(action='student.primary_mentor_assigned')
        self.assertEqual(assignment_audit.details['after_mentor_id'], self.mentor.pk)

        cleared = self.client.post(reverse('admin_users'), {
            'action': 'assign_mentor',
            'student': self.unassigned_student.pk,
            'mentor': '',
        })

        self.assertRedirects(cleared, reverse('admin_users'))
        self.unassigned_student.refresh_from_db()
        self.assertIsNone(self.unassigned_student.mentor)
        self.assertFalse(
            MentorAssignment.objects.filter(student=self.unassigned_student, active=True).exists()
        )

    def test_admin_reassignment_moves_mentor_scope_and_open_chat_request(self):
        institution = Institution.objects.create(name='Mentor reassignment')
        self.admin_user.profile.institution = institution
        self.admin_user.profile.save(update_fields=['institution'])
        self.student_user.profile.institution = institution
        self.student_user.profile.save(update_fields=['institution'])
        self.mentor_user.profile.institution = institution
        self.mentor_user.profile.department = 'CSE'
        self.mentor_user.profile.save(update_fields=['institution', 'department'])
        self.student.institution = institution
        self.student.save(update_fields=['institution'])
        self.mentor.institution = institution
        self.mentor.save(update_fields=['institution'])

        new_mentor_user = User.objects.create_user(
            username='replacement-mentor', password='safe-pass'
        )
        UserProfile.objects.create(
            user=new_mentor_user,
            role='mentor',
            department='CSE',
            institution=institution,
        )
        new_mentor = FacultyMentor.objects.create(
            user=new_mentor_user,
            name='Replacement Mentor',
            email='replacement-mentor@example.edu',
            department='CSE',
            institution=institution,
        )
        MentorAssignment.objects.create(
            student=self.student,
            mentor=self.mentor,
            institution=institution,
            active=True,
        )
        chat_request, created = request_mentor_chat(self.student, 'Please arrange a check-in.')
        self.assertTrue(created)
        self.force_admin_login()

        response = self.client.post(reverse('admin_users'), {
            'action': 'assign_mentor',
            'student': self.student.pk,
            'mentor': new_mentor.pk,
        })

        self.assertRedirects(response, reverse('admin_users'))
        self.student.refresh_from_db()
        chat_request.refresh_from_db()
        self.assertEqual(self.student.mentor, new_mentor)
        self.assertEqual(
            list(MentorAssignment.objects.filter(student=self.student, active=True)
                 .values_list('mentor_id', flat=True)),
            [new_mentor.pk],
        )
        self.assertEqual(chat_request.mentor, new_mentor)
        self.assertFalse(Notification.objects.filter(
            user=self.mentor_user, mentor_chat_request=chat_request
        ).exists())
        self.assertTrue(Notification.objects.filter(
            user=new_mentor_user, mentor_chat_request=chat_request
        ).exists())
        self.assertEqual(
            Message.objects.get(
                category='help_requests', related_object_id=str(chat_request.pk)
            ).recipient,
            new_mentor_user,
        )

    def test_mentor_assignment_choices_follow_account_roles(self):
        unlinked_student = Student.objects.create(
            student_id='S004',
            name='Imported Student',
            email='imported@example.com',
        )
        wrong_role_student = Student.objects.create(
            student_id='S005',
            name='Wrong Role Student',
            email='wrong-role@example.com',
            user=self.mentor_user,
        )
        student_user = User.objects.create_user(username='mentor-role-mismatch')
        UserProfile.objects.create(user=student_user, role='student')
        wrong_role_mentor = FacultyMentor.objects.create(
            user=student_user,
            name='Not a Mentor Account',
            email='not-mentor@example.com',
        )
        mentor_user = User.objects.create_user(username='missing-mentor-profile')
        UserProfile.objects.create(user=mentor_user, role='mentor')

        form = StudentMentorAssignmentForm(institution_id=None)
        self.assertIn(self.student, form.fields['student'].queryset)
        self.assertIn(unlinked_student, form.fields['student'].queryset)
        self.assertNotIn(wrong_role_student, form.fields['student'].queryset)
        self.assertIn(self.mentor, form.fields['mentor'].queryset)
        self.assertNotIn(wrong_role_mentor, form.fields['mentor'].queryset)

        self.force_admin_login()
        response = self.client.get(reverse('admin_users'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'missing-mentor-profile (missing-mentor-profile)')
        self.assertTrue(FacultyMentor.objects.filter(user=mentor_user).exists())

    def test_admin_account_directory_covers_every_role_and_paginates_students(self):
        for index in range(16):
            Student.objects.create(
                student_id=f'DIR-{index:03d}',
                name=f'Directory Student {index}',
                email=f'directory-{index}@example.edu',
            )
        self.force_admin_login()

        response = self.client.get(reverse('admin_users'))

        self.assertEqual(response.status_code, 200)
        role_counts = {
            role['key']: role['count']
            for role in response.context['role_summary']
        }
        self.assertSetEqual(
            set(role_counts),
            {role for role, _label in UserProfile.ROLE_CHOICES},
        )
        self.assertContains(response, 'All institution accounts')
        self.assertContains(response, 'Student-only tools')
        self.assertEqual(response.context['student_page'].paginator.count, 19)
        self.assertEqual(len(response.context['student_page']), 15)

    def test_admin_cannot_assign_a_foreign_institution_mentor(self):
        home = Institution.objects.create(name='Assignment home')
        other = Institution.objects.create(name='Assignment other')
        self.admin_user.profile.institution = home
        self.admin_user.profile.save(update_fields=['institution'])
        self.force_admin_login()
        student = Student.objects.create(
            student_id='ASSIGN-1',
            name='Assignment Student',
            email='assignment-student@example.edu',
            institution=home,
        )
        foreign_mentor = FacultyMentor.objects.create(
            name='Foreign Mentor',
            email='foreign-mentor@example.edu',
            institution=other,
        )

        response = self.client.post(reverse('admin_users'), {
            'action': 'assign_mentor',
            'student': student.pk,
            'mentor': foreign_mentor.pk,
        })

        self.assertEqual(response.status_code, 200)
        student.refresh_from_db()
        self.assertIsNone(student.mentor_id)

    def test_audit_entries_cannot_be_updated_or_deleted(self):
        entry = AuditEntry.objects.create(action='test.audit', details={'state': 'before'})

        entry.details = {'state': 'after'}
        with self.assertRaises(ValueError):
            entry.save()
        with self.assertRaises(ValueError):
            entry.delete()
        entry.refresh_from_db()
        self.assertEqual(entry.details, {'state': 'before'})

    def test_audit_log_filters_are_applied_to_the_export(self):
        AuditEntry.objects.create(action='model.created', actor='admin1')
        AuditEntry.objects.create(action='alert.acknowledged', actor='mentor1')
        self.force_admin_login()

        response = self.client.get(reverse('audit_log'), {
            'action': 'model',
            'actor': 'admin',
        })
        export = self.client.get(reverse('audit_log_export'), {
            'action': 'model',
            'actor': 'admin',
        })
        invalid_date = self.client.get(reverse('audit_log'), {'from': 'not-a-date'})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'model.created')
        self.assertNotContains(response, 'alert.acknowledged')
        self.assertIn('admin1', export.content.decode())
        self.assertNotIn('mentor1', export.content.decode())
        self.assertEqual(invalid_date.status_code, 400)

    def test_admin_can_update_institution_account_role(self):
        self.force_admin_login()

        response = self.client.post(reverse('admin_user_edit', args=[self.mentor_user.pk]), {
            'username': 'mentor1',
            'email': 'mentor@example.com',
            'first_name': 'Mentor',
            'last_name': 'One',
            'role': 'instructor',
            'department': 'CSE',
            'password': '',
            'is_active': 'on',
        })

        self.assertRedirects(response, reverse('admin_users'))
        self.mentor_user.profile.refresh_from_db()
        self.assertEqual(self.mentor_user.profile.role, 'instructor')

    def test_admin_account_management_rejects_invalid_and_foreign_student_links(self):
        home = Institution.objects.create(name='Admin home')
        other = Institution.objects.create(name='Different campus')
        self.admin_user.profile.institution = home
        self.admin_user.profile.save(update_fields=['institution'])
        self.force_admin_login()
        foreign_student = Student.objects.create(
            student_id='FOREIGN', name='Foreign learner', email='foreign@example.edu',
            institution=other,
        )

        response = self.client.post(reverse('admin_users'), {
            'username': 'invalid-student',
            'email': 'invalid-student@example.edu',
            'role': 'student',
            'student': foreign_student.pk,
            'password': 'Different-safe-pass-481!',
            'is_active': 'on',
        })

        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username='invalid-student').exists())
        self.assertIsNone(foreign_student.user_id)

    def test_admin_can_link_an_existing_student_login_to_an_unlinked_profile(self):
        existing_user = User.objects.create_user(
            username='existing-student-login', email='existing-student-login@example.edu',
            password='Different-safe-pass-481!',
        )
        UserProfile.objects.create(user=existing_user, role='student')
        self.force_admin_login()

        response = self.client.post(reverse('admin_user_edit', args=[existing_user.pk]), {
            'username': existing_user.username,
            'email': existing_user.email,
            'first_name': '',
            'last_name': '',
            'role': 'student',
            'department': '',
            'student': self.unassigned_student.pk,
            'password': '',
            'is_active': 'on',
        })

        self.assertRedirects(response, reverse('admin_users'))
        self.unassigned_student.refresh_from_db()
        self.assertEqual(self.unassigned_student.user_id, existing_user.pk)
        self.assertEqual(existing_user.check_password('Different-safe-pass-481!'), True)

    def test_duplicate_username_error_names_already_linked_student(self):
        linked_user = User.objects.create_user(
            username='already-linked-login',
            email='already-linked-login@example.edu',
            password='Different-safe-pass-481!',
        )
        UserProfile.objects.create(
            user=linked_user,
            role='student',
            institution=self.admin_user.profile.institution,
        )
        self.unassigned_student.user = linked_user
        self.unassigned_student.save(update_fields=['user'])
        self.force_admin_login()

        response = self.client.post(reverse('admin_users'), {
            'username': linked_user.username,
            'email': 'new-account@example.edu',
            'first_name': '',
            'last_name': '',
            'role': 'student',
            'department': '',
            'student': self.unassigned_student.pk,
            'password': 'Different-safe-pass-481!',
            'is_active': 'on',
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'That username is already in use and is linked to '
            f'{self.unassigned_student.name} ({self.unassigned_student.student_id}).',
        )

    def test_admin_user_edit_shows_already_linked_student(self):
        linked_user = User.objects.create_user(
            username='linked-account',
            email='linked-account@example.edu',
            password='Different-safe-pass-481!',
        )
        UserProfile.objects.create(
            user=linked_user,
            role='student',
            institution=self.admin_user.profile.institution,
        )
        self.unassigned_student.user = linked_user
        self.unassigned_student.save(update_fields=['user'])
        self.force_admin_login()

        response = self.client.get(reverse('admin_user_edit', args=[linked_user.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Already linked student')
        self.assertContains(response, self.unassigned_student.name)
        self.assertContains(response, self.unassigned_student.student_id)

    def test_admin_can_link_an_available_student_account_from_roster(self):
        institution = Institution.objects.create(name='Account link institution')
        self.admin_user.profile.institution = institution
        self.admin_user.profile.save(update_fields=['institution'])
        self.unassigned_student.institution = institution
        self.unassigned_student.save(update_fields=['institution'])
        available_user = User.objects.create_user(
            username='available-student',
            email='available-student@example.edu',
            password='Different-safe-pass-481!',
        )
        UserProfile.objects.create(
            user=available_user,
            role='student',
            institution=institution,
        )
        self.force_admin_login()

        response = self.client.post(reverse('admin_users'), {
            'action': 'link_student_account',
            'student_id': self.unassigned_student.pk,
            'account': available_user.pk,
        })

        self.assertRedirects(response, reverse('admin_users'))
        self.unassigned_student.refresh_from_db()
        self.assertEqual(self.unassigned_student.user_id, available_user.pk)
        audit = AuditEntry.objects.get(action='student.account_linked')
        self.assertEqual(audit.details['student_reference'], self.unassigned_student.student_id)
        self.assertEqual(audit.details['new_user_id'], available_user.pk)

    def test_admin_cannot_reuse_account_linked_to_another_student(self):
        institution = Institution.objects.create(name='Account link institution')
        self.admin_user.profile.institution = institution
        self.admin_user.profile.save(update_fields=['institution'])
        self.student.institution = institution
        self.student.save(update_fields=['institution'])
        self.unassigned_student.institution = institution
        self.unassigned_student.save(update_fields=['institution'])
        self.student_user.profile.institution = institution
        self.student_user.profile.save(update_fields=['institution'])
        self.force_admin_login()

        response = self.client.post(reverse('admin_users'), {
            'action': 'link_student_account',
            'student_id': self.unassigned_student.pk,
            'account': self.student_user.pk,
        })

        self.assertRedirects(response, reverse('admin_users'))
        self.unassigned_student.refresh_from_db()
        self.student.refresh_from_db()
        self.assertIsNone(self.unassigned_student.user_id)
        self.assertEqual(self.student.user_id, self.student_user.pk)
        self.assertFalse(AuditEntry.objects.filter(action='student.account_linked').exists())

    def test_admin_roster_lists_available_accounts_without_reusing_linked_ones(self):
        institution = Institution.objects.create(name='Account link institution')
        self.admin_user.profile.institution = institution
        self.admin_user.profile.save(update_fields=['institution'])
        self.student.institution = institution
        self.student.save(update_fields=['institution'])
        self.unassigned_student.institution = institution
        self.unassigned_student.save(update_fields=['institution'])
        self.student_user.profile.institution = institution
        self.student_user.profile.save(update_fields=['institution'])
        available_user = User.objects.create_user(
            username='available-student',
            email='available-student@example.edu',
            password='Different-safe-pass-481!',
        )
        UserProfile.objects.create(
            user=available_user,
            role='student',
            institution=institution,
        )
        self.force_admin_login()

        response = self.client.get(reverse('admin_users'))

        self.assertEqual(response.status_code, 200)
        student_page = response.context['student_page']
        target_row = next(
            student for student in student_page
            if student.pk == self.unassigned_student.pk
        )
        account_choices = target_row.account_link_form.fields['account'].queryset
        self.assertIn(available_user, account_choices)
        self.assertNotIn(self.student_user, account_choices)

    def test_student_cannot_access_other_users_notification(self):
        from .models import Notification

        notification = Notification.objects.create(
            user=self.mentor_user,
            kind='alert',
            title='Private notice',
            message='For the mentor only.',
        )
        self.client.force_login(self.student_user)

        response = self.client.post(
            reverse('mark_notification_read', args=[notification.pk])
        )

        self.assertEqual(response.status_code, 404)
        notification.refresh_from_db()
        self.assertIsNone(notification.read_at)

    def test_notification_inbox_shows_only_the_current_users_messages(self):
        own = Notification.objects.create(
            user=self.student_user,
            kind='follow_up',
            title='Your support check-in',
            message='A reminder intended for this account.',
        )
        Notification.objects.create(
            user=self.mentor_user,
            kind='alert',
            title='Private mentor alert',
            message='This message is not for the student.',
        )
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('notification_inbox'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, own.title)
        self.assertNotContains(response, 'Private mentor alert')

    def test_admin_can_create_and_edit_tenant_notification_templates(self):
        self.force_admin_login()
        payload = {
            'key': 'alert',
            'subject': 'Support for {{ student_name }}',
            'body': 'Your current band is {{ risk_band }}.',
            'enabled': 'on',
        }

        created = self.client.post(reverse('admin_notification_templates'), payload)
        template = NotificationTemplate.objects.get(key='alert')
        updated = self.client.post(
            reverse('admin_notification_template_edit', args=[template.pk]),
            {**payload, 'subject': 'A support check-in for {{ student_name }}'},
        )

        self.assertRedirects(created, reverse('admin_notification_templates'))
        self.assertRedirects(updated, reverse('admin_notification_templates'))
        template.refresh_from_db()
        self.assertEqual(template.institution_id, self.admin_user.profile.institution_id)
        self.assertEqual(template.subject, 'A support check-in for {{ student_name }}')
