import json

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from alerts.models import Alert
from governance.models import AuditEntry
from ingestion.models import (
    AssessmentRecord,
    AttendanceRecord,
    DataImportLog,
    QuarantinedRecord,
)
from interventions.models import Intervention
from profiles.models import (
    Course,
    FacultyMentor,
    Institution,
    Student,
    UserProfile,
)
from scoring.models import RiskModelVersion, RiskSnapshot

from .models import (
    PrivacyNoticeAcknowledgement,
    PrivacyRequest,
)


class StudentDataExportTests(TestCase):
    def setUp(self):
        self.institution = Institution.objects.create(name='Privacy Campus')
        self.user = User.objects.create_user(
            username='privacy-student', password='safe-password-123',
            email='privacy@example.edu', first_name='Student', last_name='One',
        )
        UserProfile.objects.create(
            user=self.user, role='student', institution=self.institution, department='CSE'
        )
        self.student = Student.objects.create(
            student_id='PRIV-1', name='Student One', email='student@example.edu',
            institution=self.institution, programme='BTech', department='CSE',
            user=self.user,
        )
        self.course = Course.objects.create(
            code='PRIV100', name='Privacy Course', institution=self.institution,
        )
        AttendanceRecord.objects.create(
            student=self.student, course=self.course, attended=9, total=10,
            percentage=90, recorded_on='2026-10-01',
        )
        AssessmentRecord.objects.create(
            student=self.student, course=self.course, score=88, max_score=100,
            assessment_name='Midterm', recorded_on='2026-10-02',
        )
        self.model = RiskModelVersion.objects.create(
            version_name='privacy-model', institution=self.institution,
        )
        mentor = FacultyMentor.objects.create(
            name='Privacy Mentor', email='mentor@example.edu', institution=self.institution,
        )
        snapshot = RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            band=RiskSnapshot.RISK_LOW,
            score=12,
            contributing_factors={'ranked': [{'name': 'attendance'}]},
        )
        Alert.objects.create(
            student=self.student,
            mentor=mentor,
            risk_snapshot=snapshot,
            message='This alert belongs to the export owner.',
        )
        Intervention.objects.create(
            student=self.student,
            mentor=mentor,
            summary='Support plan',
            action_type='meeting',
        )

    def test_student_can_download_complete_self_scoped_json_export(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('export_my_student_data'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/json; charset=utf-8')
        self.assertIn('attachment;', response['Content-Disposition'])
        payload = json.loads(response.content)
        self.assertEqual(payload['student']['student_id'], 'PRIV-1')
        self.assertEqual(payload['attendance'][0]['percentage'], 90)
        self.assertEqual(payload['assessments'][0]['assessment_name'], 'Midterm')
        self.assertEqual(payload['risk_snapshots'][0]['model_version__version_name'], 'privacy-model')
        self.assertEqual(len(payload['alerts']), 1)
        self.assertTrue(AuditEntry.objects.filter(
            action='privacy.student_data_exported', actor=self.user.username
        ).exists())

    def test_non_student_cannot_use_student_data_export(self):
        mentor = User.objects.create_user(username='privacy-mentor', password='safe-pass')
        UserProfile.objects.create(user=mentor, role='mentor', institution=self.institution)
        self.client.force_login(mentor)

        response = self.client.get(reverse('export_my_student_data'))

        self.assertEqual(response.status_code, 403)

    def test_versioned_notice_acknowledgement_is_recorded_without_gating_risk_access(self):
        self.client.force_login(self.user)
        dashboard = self.client.get(reverse('dashboard'))
        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, 'Privacy notice 2026-10-v1')
        notice = self.client.get(reverse('privacy_notice'))
        self.assertContains(notice, 'does not itself constitute consent')

        acknowledged = self.client.post(
            reverse('privacy_notice'),
            {'acknowledge': 'yes'},
        )
        self.assertRedirects(acknowledged, reverse('privacy_requests'))
        self.assertTrue(PrivacyNoticeAcknowledgement.objects.filter(
            user=self.user, notice_version='2026-10-v1'
        ).exists())
        self.assertTrue(AuditEntry.objects.filter(action='privacy.notice_acknowledged').exists())
        receipt = PrivacyNoticeAcknowledgement.objects.get(
            user=self.user, notice_version='2026-10-v1'
        )
        receipt.notice_version = 'edited'
        with self.assertRaisesMessage(ValueError, 'Privacy notice acknowledgements are immutable.'):
            receipt.save()
        receipt.refresh_from_db()
        with self.assertRaisesMessage(ValueError, 'Privacy notice acknowledgements are immutable.'):
            receipt.delete()
        self.assertEqual(self.client.get(reverse('dashboard')).status_code, 200)

        with override_settings(PRIVACY_NOTICE_VERSION='2026-11-v2'):
            updated_notice = self.client.get(reverse('privacy_notice'))
            self.assertContains(updated_notice, '2026-11-v2')
            self.client.post(reverse('privacy_notice'), {'acknowledge': 'yes'})
            self.assertTrue(PrivacyNoticeAcknowledgement.objects.filter(
                user=self.user, notice_version='2026-11-v2'
            ).exists())

    def test_erasure_request_requires_confirmation_and_admin_review(self):
        student_client = Client()
        student_client.force_login(self.user)
        missing_confirmation = student_client.post(reverse('privacy_requests'))
        self.assertEqual(missing_confirmation.status_code, 400)

        submitted = student_client.post(reverse('privacy_requests'), {'confirm_request': 'yes'})
        self.assertRedirects(submitted, reverse('privacy_requests'))
        privacy_request = PrivacyRequest.objects.get(requester=self.user)
        self.assertEqual(privacy_request.status, PrivacyRequest.STATUS_REQUESTED)
        acknowledgement = PrivacyNoticeAcknowledgement.objects.create(
            user=self.user,
            subject_reference=f'user:{self.user.pk}',
            notice_version='2026-10-v1',
        )

        admin = User.objects.create_user(username='privacy-admin', password='admin-password')
        UserProfile.objects.create(user=admin, role='admin', institution=self.institution)
        admin_client = Client()
        admin_client.force_login(admin)
        admin_session = admin_client.session
        admin_session['admin_mfa_verified'] = True
        admin_session.save()

        review = admin_client.post(
            reverse('review_privacy_request', args=[privacy_request.pk]),
            {'status': PrivacyRequest.STATUS_IN_REVIEW, 'review_note': 'Identity verified.'},
        )
        self.assertRedirects(review, reverse('privacy_requests'))
        privacy_request.refresh_from_db()
        self.assertEqual(privacy_request.status, PrivacyRequest.STATUS_IN_REVIEW)

        log = DataImportLog.objects.create(
            source_type='lms',
            institution=self.institution,
            quarantined_records=1,
        )
        QuarantinedRecord.objects.create(
            source_type='lms',
            raw_payload={'student_id': self.student.student_id, 'course_code': self.course.code},
            error_message='Unresolved student reference',
            import_log=log,
            row_number=2,
        )
        incomplete = admin_client.post(
            reverse('review_privacy_request', args=[privacy_request.pk]),
            {'status': PrivacyRequest.STATUS_FULFILLED},
        )
        self.assertRedirects(incomplete, reverse('privacy_requests'))
        self.assertTrue(Student.objects.filter(pk=self.student.pk).exists())

        fulfilled = admin_client.post(
            reverse('review_privacy_request', args=[privacy_request.pk]),
            {'status': PrivacyRequest.STATUS_FULFILLED, 'confirm_erasure': 'yes'},
        )

        self.assertRedirects(fulfilled, reverse('privacy_requests'))
        self.assertFalse(Student.objects.filter(pk=self.student.pk).exists())
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())
        self.assertFalse(AttendanceRecord.objects.filter(student_id=self.student.pk).exists())
        self.assertFalse(AssessmentRecord.objects.filter(student_id=self.student.pk).exists())
        self.assertFalse(RiskSnapshot.objects.filter(student_id=self.student.pk).exists())
        self.assertFalse(Intervention.objects.filter(student_id=self.student.pk).exists())
        self.assertFalse(QuarantinedRecord.objects.filter(import_log=log).exists())
        log.refresh_from_db()
        self.assertEqual(log.quarantined_records, 0)
        privacy_request.refresh_from_db()
        self.assertEqual(privacy_request.status, PrivacyRequest.STATUS_FULFILLED)
        self.assertIsNone(privacy_request.requester_id)
        self.assertTrue(AuditEntry.objects.filter(
            action='privacy.student_erasure_fulfilled',
            details__subject_reference=f'user:{self.user.pk}',
        ).exists())
        self.assertTrue(AuditEntry.objects.filter(
            action='privacy.student_erasure_requested',
        ).exists())
        acknowledgement.refresh_from_db()
        self.assertIsNone(acknowledgement.user_id)
        self.assertEqual(acknowledgement.subject_reference, f'user:{self.user.pk}')
