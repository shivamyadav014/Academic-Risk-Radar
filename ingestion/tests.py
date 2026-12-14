import base64
import json
from io import BytesIO
from unittest.mock import patch

import pandas as pd
from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from governance.models import AuditEntry
from profiles.models import Course, FacultyMentor, Institution, Student, UserProfile
from riskapp.models import Message, Notification

from .models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    DataImportLog,
    LmsActivity,
    QuarantinedRecord,
)
from .services import connector_health, import_source_file, reprocess_quarantined_record
from .tasks import process_import_file


class ImportServiceTests(TestCase):
    def setUp(self):
        self.institution = Institution.objects.create(name='Ingestion Test University')
        self.admin = User.objects.create_user(
            username='ingestion-admin', password='safe-password', is_staff=True,
        )
        UserProfile.objects.create(
            user=self.admin, role='admin', institution=self.institution,
        )
        Group.objects.get(name='SysAdmin').user_set.add(self.admin)
        self.student = Student.objects.create(
            student_id='ING-001',
            name='Import Student',
            email='import-student@example.edu',
            institution=self.institution,
            department='CSE',
        )
        self.course = Course.objects.create(
            code='ING101',
            name='Import Course',
            institution=self.institution,
            department='CSE',
        )

    def upload(self, filename, content):
        return SimpleUploadedFile(filename, content.encode(), content_type='text/csv')

    def test_source_adapters_import_valid_rows_and_quarantine_bad_rows(self):
        inputs = {
            'attendance': (
                'student_id,course_code,attended,total,recorded_on\n'
                'ING-001,ING101,8,10,2026-10-01\n'
                'MISSING,ING101,5,10,2026-10-01\n',
                AttendanceRecord,
            ),
            'assessment': (
                'student_id,course_code,score,max_score,assessment_name,recorded_on\n'
                'ING-001,ING101,80,100,Quiz 1,2026-10-01\n'
                'ING-001,ING101,101,100,Quiz 2,2026-10-02\n',
                AssessmentRecord,
            ),
            'assignment': (
                'student_id,course_code,assignment_name,submitted,due_date,submitted_on\n'
                'ING-001,ING101,Lab 1,yes,2026-10-02,2026-10-01\n'
                'ING-001,ING101,Lab 2,maybe,2026-10-03,\n',
                AssignmentSubmission,
            ),
            'lms': (
                'student_id,course_code,login_count,resource_views,activity_date\n'
                'ING-001,ING101,4,8,2026-10-01\n'
                'ING-001,ING101,-1,8,2026-10-02\n',
                LmsActivity,
            ),
        }
        for source_type, (content, model) in inputs.items():
            with self.subTest(source_type=source_type):
                log = import_source_file(
                    self.upload(f'{source_type}.csv', content),
                    source_type,
                    self.admin.username,
                    self.admin,
                )
                self.assertEqual((log.processed_records, log.quarantined_records), (1, 1))
                self.assertEqual(model.objects.filter(student=self.student).count(), 1)
                self.assertEqual(log.quarantined_rows.get().status, QuarantinedRecord.STATUS_PENDING)

    @patch('riskapp.lms_activity.invalidate_summary_for_user')
    def test_lms_csv_import_invalidates_the_student_summary(self, invalidate_summary):
        student_user = User.objects.create_user(
            username='lms-import-student',
            password='safe-password',
        )
        self.student.user = student_user
        self.student.save(update_fields=['user'])

        log = import_source_file(
            self.upload(
                'lms.csv',
                'student_id,course_code,login_count,resource_views,activity_date\n'
                'ING-001,ING101,4,8,2026-10-01\n',
            ),
            'lms',
            self.admin.username,
            self.admin,
        )

        self.assertEqual(log.processed_records, 1)
        invalidate_summary.assert_called_once_with(student_user.pk)

    @patch('riskapp.lms_activity.invalidate_summary_for_user')
    def test_moodle_activity_import_invalidates_the_student_summary(self, invalidate_summary):
        from riskapp.integrations.moodle import import_moodle_activity

        student_user = User.objects.create_user(
            username='moodle-import-student',
            password='safe-password',
        )
        self.student.user = student_user
        self.student.save(update_fields=['user'])

        log = import_moodle_activity(
            self.institution,
            [{
                'student_id': self.student.student_id,
                'course_code': self.course.code,
                'login_count': 4,
                'resource_views': 8,
                'activity_date': '2026-10-01',
            }],
        )

        self.assertEqual(log.processed_records, 1)
        invalidate_summary.assert_called_once_with(student_user.pk)

    def test_csv_import_accepts_day_first_dates(self):
        upload = self.upload(
            'day-first.csv',
            'student_id,course_code,attended,total,recorded_on\n'
            'ING-001,ING101,8,10,01-12-2026\n',
        )

        log = import_source_file(upload, 'attendance', self.admin.username, self.admin)

        self.assertEqual((log.processed_records, log.quarantined_records), (1, 0))
        record = AttendanceRecord.objects.get(student=self.student, course=self.course)
        self.assertEqual(record.recorded_on.isoformat(), '2026-12-01')

    def test_csv_import_accepts_unambiguous_slash_dates(self):
        upload = self.upload(
            'slash-date.csv',
            'student_id,course_code,attended,total,recorded_on\n'
            'ING-001,ING101,8,10,10/28/2026\n'
            'ING-001,ING101,9,10,28/10/2026\n',
        )

        log = import_source_file(upload, 'attendance', self.admin.username, self.admin)

        self.assertEqual((log.processed_records, log.quarantined_records), (2, 0))
        record = AttendanceRecord.objects.get(student=self.student, course=self.course)
        self.assertEqual(record.recorded_on.isoformat(), '2026-10-28')

    def test_csv_import_accepts_requested_month_first_slash_dates(self):
        upload = self.upload(
            'month-first-slash-date.csv',
            'student_id,course_code,attended,total,recorded_on\n'
            'ING-001,ING101,8,10,10/21/2026\n'
            'ING-001,ING101,9,10,10/28/2026\n'
            'ING-001,ING101,7,10,11/4/2026\n'
            'ING-001,ING101,6,10,11/11/2026\n',
        )

        log = import_source_file(upload, 'attendance', self.admin.username, self.admin)

        self.assertEqual((log.processed_records, log.quarantined_records), (4, 0))
        dates = list(
            AttendanceRecord.objects.filter(student=self.student, course=self.course)
            .order_by('recorded_on')
            .values_list('recorded_on', flat=True)
        )
        self.assertEqual(
            [recorded_on.isoformat() for recorded_on in dates],
            ['2026-10-21', '2026-10-28', '2026-11-04', '2026-11-11'],
        )

    def test_csv_import_interprets_ambiguous_slash_dates_as_month_first(self):
        upload = self.upload(
            'ambiguous-slash-date.csv',
            'student_id,course_code,attended,total,recorded_on\n'
            'ING-001,ING101,8,10,01/12/2026\n',
        )

        log = import_source_file(upload, 'attendance', self.admin.username, self.admin)

        self.assertEqual((log.processed_records, log.quarantined_records), (1, 0))
        record = AttendanceRecord.objects.get(student=self.student, course=self.course)
        self.assertEqual(record.recorded_on.isoformat(), '2026-01-12')

    def test_csv_import_rejects_invalid_day_first_calendar_dates(self):
        upload = self.upload(
            'invalid-day-first.csv',
            'student_id,course_code,attended,total,recorded_on\n'
            'ING-001,ING101,8,10,32-12-2026\n',
        )

        log = import_source_file(upload, 'attendance', self.admin.username, self.admin)

        self.assertEqual((log.processed_records, log.quarantined_records), (0, 1))
        self.assertEqual(
            log.quarantined_rows.get().error_message,
            'recorded_on must be a valid calendar date in DD-MM-YYYY format.',
        )

    def test_reimporting_the_same_invalid_row_does_not_duplicate_quarantine(self):
        content = (
            'student_id,course_code,attended,total,recorded_on\n'
            'MISSING,ING101,5,10,2026-10-01\n'
        )

        first = import_source_file(
            self.upload('attendance.csv', content), 'attendance', self.admin.username, self.admin
        )
        second = import_source_file(
            self.upload('attendance.csv', content), 'attendance', self.admin.username, self.admin
        )

        self.assertEqual((first.quarantined_records, second.quarantined_records), (1, 1))
        self.assertEqual(
            QuarantinedRecord.objects.filter(
                source_type='attendance',
                institution=self.institution,
                status=QuarantinedRecord.STATUS_PENDING,
            ).count(),
            1,
        )

    def test_excel_import_uses_source_adapter_and_accepts_excel_dates(self):
        frame = pd.DataFrame([{
            'student_id': self.student.student_id,
            'course_code': self.course.code,
            'attended': 8,
            'total': 10,
            'recorded_on': pd.Timestamp('2026-10-03'),
        }])
        content = BytesIO()
        with pd.ExcelWriter(content, engine='openpyxl') as writer:
            frame.to_excel(writer, index=False)
        upload = SimpleUploadedFile(
            'attendance.xlsx', content.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )

        log = import_source_file(upload, 'attendance', self.admin.username, self.admin)

        self.assertEqual((log.processed_records, log.quarantined_records), (1, 0))
        record = AttendanceRecord.objects.get(student=self.student, course=self.course)
        self.assertEqual(record.recorded_on.isoformat(), '2026-10-03')
        self.assertEqual(record.percentage, 80)

    def test_duplicate_rows_in_one_file_are_bulk_upserted_last_value_wins(self):
        content = (
            'student_id,course_code,attended,total,recorded_on\n'
            'ING-001,ING101,8,10,2026-10-04\n'
            'ING-001,ING101,6,10,2026-10-04\n'
        )

        log = import_source_file(self.upload('duplicates.csv', content), 'attendance', 'tester', self.admin)

        self.assertEqual(log.processed_records, 2)
        self.assertEqual(log.quarantined_records, 0)
        self.assertEqual(AttendanceRecord.objects.filter(student=self.student).count(), 1)
        self.assertEqual(AttendanceRecord.objects.get(student=self.student).attended, 6)

    def test_low_attendance_import_notifies_assigned_mentor_and_resets_after_recovery(self):
        mentor_user = User.objects.create_user(username='attendance-mentor', password='safe-password')
        UserProfile.objects.create(
            user=mentor_user,
            role='mentor',
            institution=self.institution,
            department='CSE',
        )
        mentor = FacultyMentor.objects.create(
            user=mentor_user,
            name='Attendance Mentor',
            email='attendance-mentor@example.edu',
            institution=self.institution,
            department='CSE',
        )
        self.student.mentor = mentor
        self.student.save(update_fields=['mentor'])

        low_attendance = self.upload(
            'attendance.csv',
            'student_id,course_code,attended,total,recorded_on\n'
            'ING-001,ING101,6,10,2026-10-01\n',
        )
        import_source_file(low_attendance, 'attendance', self.admin.username, self.admin)

        flag = Message.objects.get(
            recipient=mentor_user,
            category='support_flags',
            related_object_id=str(self.student.pk),
            related_content_type__model='student',
        )
        notification = Notification.objects.get(
            user=mentor_user,
            kind='attendance_follow_up',
            inbox_message=flag,
        )
        self.assertIn('60.0%', flag.body)
        self.assertIsNone(notification.read_at)

        other_mentor_user = User.objects.create_user(
            username='other-attendance-mentor',
            password='safe-password',
        )
        UserProfile.objects.create(
            user=other_mentor_user,
            role='mentor',
            institution=self.institution,
            department='CSE',
        )
        FacultyMentor.objects.create(
            user=other_mentor_user,
            name='Other Mentor',
            email='other-mentor@example.edu',
            institution=self.institution,
            department='CSE',
        )
        self.client.force_login(other_mentor_user)
        other_dropdown = self.client.get(reverse('notification_dropdown'))
        self.assertNotContains(other_dropdown, notification.title)
        denied = self.client.post(reverse('mark_notification_read', args=[notification.pk]))
        self.assertEqual(denied.status_code, 404)

        self.client.force_login(mentor_user)
        dropdown = self.client.get(reverse('notification_dropdown'))
        self.assertContains(dropdown, notification.title)
        self.assertContains(dropdown, reverse('inbox_detail', args=[flag.pk]))
        detail = self.client.get(reverse('inbox_detail', args=[flag.pk]))
        self.assertEqual(detail.status_code, 200)
        notification.refresh_from_db()
        self.assertIsNotNone(notification.read_at)

        recovered_attendance = self.upload(
            'attendance-recovered.csv',
            'student_id,course_code,attended,total,recorded_on\n'
            'ING-001,ING101,8,10,2026-10-01\n',
        )
        import_source_file(
            recovered_attendance,
            'attendance',
            self.admin.username,
            self.admin,
        )
        flag.refresh_from_db()
        self.assertEqual(flag.action_state, 'resolved')

        low_again = self.upload(
            'attendance-low-again.csv',
            'student_id,course_code,attended,total,recorded_on\n'
            'ING-001,ING101,6,10,2026-10-01\n',
        )
        import_source_file(low_again, 'attendance', self.admin.username, self.admin)
        flag.refresh_from_db()
        notification.refresh_from_db()
        self.assertEqual(flag.action_state, '')
        self.assertIsNone(flag.read_at)
        self.assertIsNone(notification.read_at)

    def test_quarantined_row_can_be_corrected_and_is_audited(self):
        original = self.upload(
            'unknown.csv',
            'student_id,course_code,attended,total,recorded_on\n'
            'MISSING,ING101,8,10,2026-10-05\n',
        )
        import_log = import_source_file(original, 'attendance', self.admin.username, self.admin)
        quarantined = import_log.quarantined_rows.get()

        repaired_log = reprocess_quarantined_record(
            quarantined.pk,
            self.institution.pk,
            self.admin,
            {
                'student_id': self.student.student_id,
                'course_code': self.course.code,
                'attended': '8',
                'total': '10',
                'recorded_on': '11/4/2026',
            },
        )

        quarantined.refresh_from_db()
        self.assertEqual((repaired_log.processed_records, repaired_log.quarantined_records), (1, 0))
        self.assertEqual(quarantined.status, QuarantinedRecord.STATUS_RESOLVED)
        self.assertEqual(quarantined.reprocessed_log, repaired_log)
        self.assertTrue(AuditEntry.objects.filter(action='quarantine.reprocessed').exists())
        record = AttendanceRecord.objects.get(student=self.student, attended=8)
        self.assertEqual(record.recorded_on.isoformat(), '2026-11-04')

    def test_quarantine_review_view_is_mfa_and_tenant_scoped(self):
        import_log = import_source_file(
            self.upload(
                'unknown.csv',
                'student_id,course_code,attended,total,recorded_on\n'
                'MISSING,ING101,8,10,2026-10-08\n',
            ),
            'attendance',
            self.admin.username,
            self.admin,
        )
        quarantined = import_log.quarantined_rows.get()
        foreign_institution = Institution.objects.create(name='Foreign Review University')
        foreign_log = DataImportLog.objects.create(
            source_type='attendance',
            status='partial',
            institution=foreign_institution,
        )
        foreign_row = QuarantinedRecord.objects.create(
            source_type='attendance',
            raw_payload={},
            error_message='foreign tenant row',
            import_log=foreign_log,
            institution=foreign_institution,
        )
        self.client.force_login(self.admin)
        session = self.client.session
        session['admin_mfa_verified'] = True
        session.save()

        denied = self.client.post(
            reverse('reprocess_quarantined', args=[foreign_row.pk]),
            {'payload': '{}'},
        )
        self.assertEqual(denied.status_code, 404)

        response = self.client.post(
            reverse('reprocess_quarantined', args=[quarantined.pk]),
            {'payload': json.dumps({
                'student_id': self.student.student_id,
                'course_code': self.course.code,
                'attended': '8',
                'total': '10',
                'recorded_on': '2026-10-08',
            })},
        )

        self.assertEqual(response.status_code, 302)
        quarantined.refresh_from_db()
        self.assertEqual(quarantined.status, QuarantinedRecord.STATUS_RESOLVED)

    def test_connector_health_is_aggregated_and_institution_scoped(self):
        content = (
            'student_id,course_code,attended,total,recorded_on\n'
            'ING-001,ING101,7,10,2026-10-06\n'
        )
        import_source_file(self.upload('healthy.csv', content), 'attendance', 'tester', self.admin)

        health = {item['source_type']: item for item in connector_health(self.institution.pk)}

        self.assertEqual(health['attendance']['batches'], 1)
        self.assertEqual(health['attendance']['processed'], 1)
        self.assertEqual(health['attendance']['status'], 'success')
        self.assertEqual(health['assessment']['status'], 'not_connected')

    def test_celery_task_imports_encoded_file_and_returns_batch_summary(self):
        content = (
            'student_id,course_code,attended,total,recorded_on\n'
            'ING-001,ING101,9,10,2026-10-07\n'
        )
        result = process_import_file(
            base64.b64encode(content.encode()).decode('ascii'),
            'task-import.csv',
            'text/csv',
            'attendance',
            self.admin.pk,
        )

        self.assertEqual(result['status'], 'success')
        self.assertEqual(result['processed_records'], 1)
        self.assertEqual(AttendanceRecord.objects.filter(student=self.student).count(), 1)


class ImportSampleCommandTests(TestCase):
    @override_settings(DEBUG=True)
    def test_import_sample_imports_all_sources_and_quarantines_fixture_errors(self):
        institution = Institution.objects.create(name='Demo University')
        user = User.objects.create_user(username='admin_demo', password='safe-password', is_staff=True)
        UserProfile.objects.create(user=user, role='admin', institution=institution)
        Group.objects.get(name='SysAdmin').user_set.add(user)
        student = Student.objects.create(
            student_id='S-2024-101',
            name='Demo Student',
            email='demo-student@example.edu',
            institution=institution,
        )
        course = Course.objects.create(code='CSE101', name='Demo Course', institution=institution)
        self.assertIsNotNone(student.pk)
        self.assertIsNotNone(course.pk)

        call_command('import_sample', verbosity=0)

        logs = DataImportLog.objects.order_by('source_type')
        self.assertEqual(logs.count(), 4)
        self.assertEqual(set(logs.values_list('source_type', flat=True)), {
            'attendance', 'assessment', 'assignment', 'lms',
        })
        self.assertEqual(
            list(logs.values_list('processed_records', 'quarantined_records')),
            [(1, 1)] * 4,
        )

    @override_settings(DEBUG=False)
    def test_import_sample_refuses_to_run_outside_debug(self):
        with self.assertRaisesMessage(CommandError, 'available only when DEBUG is true'):
            call_command('import_sample')
