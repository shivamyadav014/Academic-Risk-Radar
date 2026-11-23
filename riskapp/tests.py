import re
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from redis.exceptions import RedisError

from alerts.models import Alert
from governance.models import AuditEntry
from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    DataImportLog,
    LmsActivity,
)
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

from .forms import StudentMentorAssignmentForm
from .models import (
    Message,
    Notification,
    NotificationTemplate,
    StudentActionProgress,
)
from .risk_engine import score_risk


class RoleAccessTests(TestCase):
    def setUp(self):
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

    def test_authenticated_shell_includes_accessible_command_palette(self):
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="command-palette"')
        self.assertContains(response, 'aria-labelledby="command-palette-title"')
        self.assertContains(response, 'data-command-students')
        self.assertContains(response, 'aria-label="Breadcrumb"')
        self.assertContains(response, 'data-shortcuts-open')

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

        self.client.force_login(self.student_user)
        denied = self.client.get(reverse('mentor_reports'))
        self.assertEqual(denied.status_code, 403)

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
        self.assertEqual(intervention.status, Intervention.STATUS_FOLLOW_UP)

        follow_up = self.client.post(
            reverse('record_follow_up', args=[self.student.pk, intervention.pk]),
            {'outcome': 'Transport plan confirmed.'},
        )
        intervention.refresh_from_db()
        self.assertEqual(intervention.status, Intervention.STATUS_COMPLETED)
        self.assertIsNotNone(intervention.followed_up_at)
        self.assertRedirects(follow_up, reverse('student_detail', args=[self.student.pk]))

        denied = self.client.post(reverse('mentor_record_intervention'), {
            **form_data, 'student_id': str(self.other_student.pk),
        })
        self.assertEqual(denied.status_code, 404)
        self.assertEqual(Intervention.objects.filter(student=self.other_student).count(), 0)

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

        self.client.force_login(self.mentor_user)
        denied = self.client.get(reverse('student_profile'))
        self.assertEqual(denied.status_code, 403)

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
        self.assertContains(response, 'Enrolled courses')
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
        self.assertContains(planner_response, 'Mentor check-ins')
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
        self.assertIn('SUMMARY:Mentor check-in', calendar)
        self.assertIn(
            'DESCRIPTION:Discuss progress\\, set next steps\\nReview study resources',
            calendar,
        )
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
        self.assertFalse(StudentActionProgress.objects.filter(pk=progress.pk).exists())

        StudentActionProgress.objects.create(student=self.student, action_key='attendance')
        self.client.force_login(self.other_student_user)
        denied = self.client.post(action_url, {'completed': 'false'})
        self.assertEqual(denied.status_code, 404)
        self.assertTrue(StudentActionProgress.objects.filter(student=self.student).exists())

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
        self.assertContains(response, 'LMS activity days')
        self.assertContains(response, 'Assignment completion')
        self.assertContains(response, 'Your support updates')
        self.assertNotContains(response, 'My alerts')
        self.assertNotContains(response, 'Alert queue')
        self.assertEqual(response.context['lms_summary']['active_days'], 1)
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
