import json

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from alerts.models import Alert
from governance.models import AuditEntry
from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    DataImportLog,
    QuarantinedRecord,
)
from interventions.models import Intervention, MentorChatRequest
from profiles.models import (
    Course,
    FacultyMentor,
    Institution,
    Student,
    UserProfile,
)
from scoring.models import RiskModelVersion, RiskSnapshot

from .models import (
    ActionNote,
    DataReviewRequest,
    ExtensionRequest,
    PrivacyNoticeAcknowledgement,
    PrivacyRequest,
    StudentActionProgress,
    StudentAssignmentNote,
)


class StudentDataExportTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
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
            {
                'status': PrivacyRequest.STATUS_FULFILLED,
                'confirm_erasure': 'yes',
                'confirm_subject': self.student.student_id,
            },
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

    def test_second_open_request_is_rejected_without_creating_a_row(self):
        self.client.force_login(self.user)
        first = self.client.post(reverse('privacy_requests'), {'confirm_request': 'yes'})
        self.assertEqual(first.status_code, 302)
        count = PrivacyRequest.objects.filter(requester=self.user).count()

        second = self.client.post(reverse('privacy_requests'), {'confirm_request': 'yes'})

        self.assertEqual(second.status_code, 302)
        self.assertEqual(PrivacyRequest.objects.filter(requester=self.user).count(), count)
        self.assertEqual(count, 1)

    def test_owner_can_withdraw_requested_request_but_not_another_student_request(self):
        student_request = PrivacyRequest.objects.create(
            requester=self.user,
            subject_reference=f'user:{self.user.pk}',
            institution=self.institution,
            status=PrivacyRequest.STATUS_REQUESTED,
        )
        other_user = User.objects.create_user(username='privacy-other', password='safe-password')
        UserProfile.objects.create(user=other_user, role='student', institution=self.institution)
        other_student = Student.objects.create(
            student_id='PRIV-2',
            name='Student Two',
            institution=self.institution,
            user=other_user,
        )
        other_request = PrivacyRequest.objects.create(
            requester=other_user,
            subject_reference=f'user:{other_user.pk}',
            institution=self.institution,
            status=PrivacyRequest.STATUS_REQUESTED,
        )
        self.client.force_login(self.user)

        withdrawn = self.client.post(
            reverse('withdraw_privacy_request', args=[student_request.pk])
        )
        self.assertEqual(withdrawn.status_code, 302)
        student_request.refresh_from_db()
        self.assertEqual(student_request.status, PrivacyRequest.STATUS_WITHDRAWN)
        self.assertIsNotNone(student_request.resolved_at)
        self.assertTrue(AuditEntry.objects.filter(
            action='privacy.student_erasure_withdrawn',
        ).exists())

        denied = self.client.post(
            reverse('withdraw_privacy_request', args=[other_request.pk])
        )
        self.assertEqual(denied.status_code, 404)
        other_request.refresh_from_db()
        self.assertEqual(other_request.status, PrivacyRequest.STATUS_REQUESTED)
        self.assertTrue(Student.objects.filter(pk=other_student.pk).exists())

    def test_student_only_withdraw_and_in_review_message(self):
        privacy_request = PrivacyRequest.objects.create(
            requester=self.user,
            subject_reference=f'user:{self.user.pk}',
            institution=self.institution,
            status=PrivacyRequest.STATUS_REQUESTED,
        )
        privacy_request.status = PrivacyRequest.STATUS_IN_REVIEW
        privacy_request.save(update_fields=['status'])
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('withdraw_privacy_request', args=[privacy_request.pk])
        )

        self.assertEqual(response.status_code, 302)
        privacy_request.refresh_from_db()
        self.assertEqual(privacy_request.status, PrivacyRequest.STATUS_IN_REVIEW)

    def test_admin_fulfilment_rejects_registration_number_mismatch(self):
        privacy_request = PrivacyRequest.objects.create(
            requester=self.user,
            subject_reference=f'user:{self.user.pk}',
            institution=self.institution,
            status=PrivacyRequest.STATUS_REQUESTED,
        )
        admin = User.objects.create_user(username='privacy-admin-mismatch', password='safe-pass')
        UserProfile.objects.create(user=admin, role='admin', institution=self.institution)
        self.client.force_login(admin)
        session = self.client.session
        session['admin_mfa_verified'] = True
        session.save()

        response = self.client.post(
            reverse('review_privacy_request', args=[privacy_request.pk]),
            {
                'status': PrivacyRequest.STATUS_FULFILLED,
                'confirm_erasure': 'yes',
                'confirm_subject': 'WRONG-ID',
            },
        )

        self.assertEqual(response.status_code, 400)
        privacy_request.refresh_from_db()
        self.assertEqual(privacy_request.status, PrivacyRequest.STATUS_REQUESTED)
        self.assertTrue(Student.objects.filter(pk=self.student.pk).exists())
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    def test_export_is_scoped_complete_logged_and_rate_limited(self):
        from django.core.cache import cache

        cache.clear()
        other_user = User.objects.create_user(username='privacy-second', password='safe-password')
        UserProfile.objects.create(
            user=other_user,
            role='student',
            institution=self.institution,
        )
        other_student = Student.objects.create(
            student_id='PRIV-2',
            name='Student Two',
            institution=self.institution,
            user=other_user,
        )
        AttendanceRecord.objects.create(
            student=other_student,
            course=self.course,
            attended=1,
            total=10,
            percentage=10,
            recorded_on='2026-10-03',
        )
        assignment = AssignmentSubmission.objects.create(
            student=self.student,
            course=self.course,
            assignment_name='Owner assignment',
            submitted=True,
        )
        StudentAssignmentNote.objects.create(
            user=self.user,
            assignment=assignment,
            text='Student assignment note',
        )
        action = StudentActionProgress.objects.create(
            student=self.student,
            action_key='attendance-support',
            status=StudentActionProgress.STATUS_IN_PROGRESS,
        )
        ActionNote.objects.create(
            user=self.user,
            action=action,
            text='Student action note',
        )
        MentorChatRequest.objects.create(
            student=self.student,
            mentor=FacultyMentor.objects.first(),
            institution=self.institution,
            message='My own chat message',
        )
        DataReviewRequest.objects.create(
            user=self.user,
            factor='attendance',
            message='Please review my attendance.',
        )
        ExtensionRequest.objects.create(
            student=self.student,
            assignment=assignment,
            status=ExtensionRequest.STATUS_PENDING,
        )
        PrivacyRequest.objects.create(
            requester=self.user,
            subject_reference=f'user:{self.user.pk}',
            institution=self.institution,
            status=PrivacyRequest.STATUS_DECLINED,
        )

        intervention = Intervention.objects.filter(student=self.student).first()
        intervention.identified_issue = 'Attendance concern'
        intervention.action_agreed = 'Weekly check-in'
        intervention.save(update_fields=['identified_issue', 'action_agreed'])

        self.client.force_login(self.user)
        for index in range(5):
            response = self.client.get(reverse('export_my_student_data'))
            self.assertEqual(response.status_code, 200)
            if index == 0:
                payload = json.loads(response.content)
                self.assertEqual(payload['student']['student_id'], 'PRIV-1')
                self.assertNotIn('PRIV-2', str(payload))
                self.assertEqual(payload['interventions'][0]['identified_issue'], 'Attendance concern')
                self.assertEqual(payload['interventions'][0]['action_agreed'], 'Weekly check-in')
                self.assertEqual(payload['assignment_notes'][0]['text'], 'Student assignment note')
                self.assertEqual(payload['action_notes'][0]['text'], 'Student action note')
                self.assertEqual(payload['mentor_chat_requests'][0]['message'], 'My own chat message')
                self.assertEqual(payload['data_review_requests'][0]['factor'], 'attendance')
                self.assertEqual(payload['extension_requests'][0]['status'], 'pending')
                self.assertIn('my-data-', response['Content-Disposition'])
                self.assertTrue(response['Content-Disposition'].endswith('.json"'))

        limited = self.client.get(reverse('export_my_student_data'))
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(
            AuditEntry.objects.filter(
                action='privacy.student_data_exported',
                actor=self.user.username,
            ).count(),
            5,
        )

    def test_request_history_pills_dates_and_empty_state(self):
        states = [
            (PrivacyRequest.STATUS_REQUESTED, 'Pending review'),
            (PrivacyRequest.STATUS_FULFILLED, 'Approved'),
            (PrivacyRequest.STATUS_DECLINED, 'Declined'),
            (PrivacyRequest.STATUS_WITHDRAWN, 'Withdrawn'),
        ]
        for status, _label in states:
            PrivacyRequest.objects.create(
                requester=self.user,
                subject_reference=f'user:{self.user.pk}',
                institution=self.institution,
                status=status,
                resolved_at=None if status in {
                    PrivacyRequest.STATUS_REQUESTED,
                    PrivacyRequest.STATUS_IN_REVIEW,
                } else timezone.now(),
            )
        self.client.force_login(self.user)

        response = self.client.get(reverse('privacy_requests'))

        self.assertEqual(response.status_code, 200)
        for label in ('Pending review', 'Approved', 'Declined', 'Withdrawn'):
            self.assertContains(response, label)
        self.assertContains(response, 'Your requests')
        self.assertContains(response, 'Requested:')
        self.assertContains(response, 'Decided:')
