from datetime import datetime
from datetime import timezone as datetime_timezone

from django.test import TestCase, override_settings

from governance.models import AuditEntry
from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    DataImportLog,
    LmsActivity,
)
from profiles.models import Course, Institution, Student
from riskapp.retention import purge_retained_academic_data
from scoring.models import RiskModelVersion, RiskSnapshot


@override_settings(DATA_RETENTION_YEARS=7)
class RetentionTests(TestCase):
    def setUp(self):
        self.institution = Institution.objects.create(name='Retention Campus')
        self.student = Student.objects.create(
            student_id='RET-1', name='Retention Student', email='retention@example.edu',
            institution=self.institution,
        )
        self.course = Course.objects.create(
            code='RET100', name='Retention Course', institution=self.institution,
        )
        self.model = RiskModelVersion.objects.create(
            version_name='retention-model', institution=self.institution,
        )

    def test_dry_run_reports_eligible_records_without_deleting_them(self):
        cutoff_old_date = datetime(2018, 12, 31).date()
        AttendanceRecord.objects.create(
            student=self.student, course=self.course, attended=1, total=2,
            percentage=50, recorded_on=cutoff_old_date,
        )

        result = purge_retained_academic_data(
            now=datetime(2026, 1, 1, tzinfo=datetime_timezone.utc)
        )

        self.assertEqual(result['attendance_records'], 1)
        self.assertEqual(result['cutoff_date'], '2019-01-01')
        self.assertEqual(result['applied'], 0)
        self.assertEqual(AttendanceRecord.objects.count(), 1)

    def test_apply_removes_only_eligible_academic_data_and_audits_counts(self):
        AttendanceRecord.objects.create(
            student=self.student, course=self.course, attended=1, total=2,
            percentage=50, recorded_on='2018-12-31',
        )
        AttendanceRecord.objects.create(
            student=self.student, course=self.course, attended=2, total=2,
            percentage=100, recorded_on='2019-01-01',
        )
        AssessmentRecord.objects.create(
            student=self.student, course=self.course, score=50, max_score=100,
            assessment_name='old test', recorded_on='2018-12-31',
        )
        AssignmentSubmission.objects.create(
            student=self.student, course=self.course, assignment_name='old assignment',
            due_date='2018-12-31',
        )
        LmsActivity.objects.create(
            student=self.student, course=self.course, login_count=1, resource_views=2,
            activity_date='2018-12-31',
        )
        RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            computed_at=datetime(2018, 12, 31, tzinfo=datetime_timezone.utc),
        )
        DataImportLog.objects.create(
            source_type='lms',
            institution=self.institution,
            uploaded_at=datetime(2018, 12, 31, tzinfo=datetime_timezone.utc),
        )

        result = purge_retained_academic_data(
            apply=True,
            now=datetime(2026, 1, 1, tzinfo=datetime_timezone.utc),
        )

        self.assertEqual(result['applied'], 1)
        self.assertEqual(AttendanceRecord.objects.count(), 1)
        self.assertEqual(AssessmentRecord.objects.count(), 0)
        self.assertEqual(AssignmentSubmission.objects.count(), 0)
        self.assertEqual(LmsActivity.objects.count(), 0)
        self.assertEqual(RiskSnapshot.objects.count(), 0)
        self.assertEqual(DataImportLog.objects.count(), 0)
        audit = AuditEntry.objects.get(action='retention.academic_data_purged')
        self.assertEqual(audit.details['retention_years'], 7)
