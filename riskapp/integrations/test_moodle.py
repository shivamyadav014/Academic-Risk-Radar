from unittest.mock import Mock, patch

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, TestCase

from ingestion.models import DataImportLog, LmsActivity, QuarantinedRecord
from profiles.models import (
    Course,
    Institution,
    Student,
)
from riskapp.integrations.moodle import (
    MoodleClient,
    MoodleIntegrationError,
    import_moodle_activity,
)


class MoodleClientTests(SimpleTestCase):
    def test_requires_https_except_local_development(self):
        with self.assertRaises(ImproperlyConfigured):
            MoodleClient('http://moodle.example.edu', 'token')

        client = MoodleClient(
            'http://localhost:8080', 'token', allow_insecure_localhost=True
        )
        self.assertEqual(
            client.endpoint,
            'http://localhost:8080/webservice/rest/server.php',
        )

    @patch('riskapp.integrations.moodle.requests.post')
    def test_posts_token_in_body_and_rejects_moodle_error_payload(self, post):
        response = Mock()
        response.json.return_value = {'exception': 'moodle_exception', 'errorcode': 'invalidtoken'}
        post.return_value = response
        client = MoodleClient('https://moodle.example.edu', 'secret-token')

        with self.assertRaisesRegex(MoodleIntegrationError, 'invalidtoken'):
            client.call('core_webservice_get_site_info')

        args, kwargs = post.call_args
        self.assertNotIn('secret-token', args[0])
        self.assertEqual(kwargs['data']['wstoken'], 'secret-token')
        self.assertEqual(kwargs['timeout'], 15)


class MoodleImportTests(TestCase):
    def setUp(self):
        self.institution = Institution.objects.create(name='Moodle Campus')
        self.student = Student.objects.create(
            student_id='M-100', name='Moodle Student', email='moodle@example.edu',
            institution=self.institution,
        )
        self.course = Course.objects.create(
            code='MTH100', name='Mathematics', institution=self.institution,
        )

    def test_activity_import_is_idempotent_and_quarantines_bad_rows(self):
        rows = [
            {
                'student_id': 'M-100', 'course_code': 'MTH100',
                'activity_date': '2026-10-18', 'login_count': 3, 'resource_views': 12,
            },
            {
                'student_id': 'MISSING', 'course_code': 'MTH100',
                'activity_date': '2026-10-18', 'login_count': 1, 'resource_views': 1,
            },
            {
                'student_id': 'M-100', 'course_code': 'MTH100',
                'activity_date': '2026-10-18', 'login_count': -1, 'resource_views': 1,
            },
        ]

        first = import_moodle_activity(self.institution, rows)
        second = import_moodle_activity(self.institution, rows[:1])

        self.assertEqual(first.status, 'partial')
        self.assertEqual((first.processed_records, first.quarantined_records), (1, 2))
        self.assertEqual(second.processed_records, 1)
        self.assertEqual(LmsActivity.objects.count(), 1)
        self.assertEqual(LmsActivity.objects.get().resource_views, 12)
        self.assertEqual(QuarantinedRecord.objects.filter(import_log=first).count(), 2)
        self.assertEqual(DataImportLog.objects.filter(institution=self.institution).count(), 2)

    def test_activity_import_cannot_cross_institution(self):
        other = Institution.objects.create(name='Other Moodle Campus')
        foreign_student = Student.objects.create(
            student_id='M-200', name='Foreign Student', email='foreign@example.edu',
            institution=other,
        )
        log = import_moodle_activity(self.institution, [{
            'student_id': foreign_student.student_id,
            'course_code': 'MTH100',
            'activity_date': '2026-10-18',
            'login_count': 1,
            'resource_views': 2,
        }])

        self.assertEqual(log.processed_records, 0)
        self.assertEqual(log.quarantined_records, 1)
        self.assertFalse(LmsActivity.objects.exists())
