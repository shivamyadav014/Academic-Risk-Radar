from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    LmsActivity,
)
from profiles.models import Course, Institution, Student
from riskapp.services import score_students
from scoring.models import RiskModelVersion, RiskSnapshot


class RiskScoringCoverageTests(TestCase):
    def setUp(self):
        self.institution = Institution.objects.create(name='Coverage Campus')
        self.student = Student.objects.create(
            student_id='COVERAGE-1',
            name='Coverage Student',
            email='coverage@example.edu',
            institution=self.institution,
        )
        self.course = Course.objects.create(
            code='COVERAGE-101',
            name='Coverage Course',
            institution=self.institution,
        )
        self.model = RiskModelVersion.objects.create(
            version_name='coverage-model',
            institution=self.institution,
        )
        self.today = timezone.localdate()

    def add_factor(self, factor, *, date=None, value=50):
        date = date or self.today
        if factor == 'attendance':
            return AttendanceRecord.objects.create(
                student=self.student,
                course=self.course,
                attended=value,
                total=100,
                percentage=value,
                recorded_on=date,
                institution=self.institution,
            )
        if factor == 'assessment':
            return AssessmentRecord.objects.create(
                student=self.student,
                course=self.course,
                score=value,
                max_score=100,
                assessment_name=f'Assessment {date} {value}',
                recorded_on=date,
                institution=self.institution,
            )
        if factor == 'assignment':
            return AssignmentSubmission.objects.create(
                student=self.student,
                course=self.course,
                assignment_name=f'Assignment {date} {value}',
                submitted=bool(value),
                due_date=date,
                institution=self.institution,
            )
        if factor == 'lms_activity':
            return LmsActivity.objects.create(
                student=self.student,
                course=self.course,
                login_count=value,
                resource_views=0,
                activity_date=date,
                institution=self.institution,
            )
        raise AssertionError(f'Unsupported factor: {factor}')

    def test_historical_records_do_not_fill_missing_recent_factors(self):
        old_date = self.today - timedelta(days=35)
        for factor in ('assessment', 'assignment', 'lms_activity'):
            self.add_factor(factor, date=old_date)
        self.add_factor('attendance')

        result = score_students(students=[self.student.pk], model=self.model)
        snapshot = RiskSnapshot.objects.get(student=self.student)

        self.assertEqual(result['scored'], 0)
        self.assertEqual(result['insufficient'], 1)
        self.assertEqual(snapshot.status, RiskSnapshot.STATUS_INSUFFICIENT_DATA)
        self.assertIsNone(snapshot.score)
        self.assertIsNone(snapshot.band)
        self.assertEqual(
            snapshot.contributing_factors['coverage_summary']['available_factor_count'],
            1,
        )
        self.assertFalse(snapshot.contributing_factors['source_window']['all_history'])

    def test_three_factors_with_sufficient_weight_coverage_are_scored(self):
        for factor in ('attendance', 'assessment', 'assignment'):
            self.add_factor(factor)

        result = score_students(students=[self.student.pk], model=self.model)
        snapshot = RiskSnapshot.objects.get(student=self.student)
        factors = {
            factor['name']: factor
            for factor in snapshot.contributing_factors['ranked']
        }

        self.assertEqual(result['scored'], 1)
        self.assertEqual(snapshot.status, RiskSnapshot.STATUS_SCORED)
        self.assertEqual(
            snapshot.contributing_factors['coverage_summary']['available_factor_count'],
            3,
        )
        self.assertEqual(
            snapshot.contributing_factors['coverage_summary']['configured_weight_coverage'],
            0.9,
        )
        self.assertAlmostEqual(factors['attendance']['effective_weight'], 0.35 / 0.9, places=4)
        self.assertAlmostEqual(factors['assessment']['effective_weight'], 0.35 / 0.9, places=4)
        self.assertAlmostEqual(factors['assignment']['effective_weight'], 0.2 / 0.9, places=4)

    def test_two_factors_fail_the_minimum_count_even_when_weight_coverage_passes(self):
        for factor in ('attendance', 'assessment'):
            self.add_factor(factor)

        result = score_students(students=[self.student.pk], model=self.model)
        snapshot = RiskSnapshot.objects.get(student=self.student)

        self.assertEqual(result['insufficient'], 1)
        self.assertEqual(snapshot.status, RiskSnapshot.STATUS_INSUFFICIENT_DATA)
        self.assertGreaterEqual(
            snapshot.contributing_factors['coverage_summary']['configured_weight_coverage'],
            self.model.minimum_weight_coverage,
        )
        self.assertEqual(snapshot.contributing_factors['ranked'], [])

    def test_three_factors_fail_when_their_configured_weight_is_below_threshold(self):
        self.model.attendance_weight = 0.1
        self.model.assessment_weight = 0.1
        self.model.assignment_weight = 0.1
        self.model.lms_weight = 0.7
        self.model.save()
        for factor in ('attendance', 'assessment', 'assignment'):
            self.add_factor(factor)

        result = score_students(students=[self.student.pk], model=self.model)
        snapshot = RiskSnapshot.objects.get(student=self.student)

        self.assertEqual(result['insufficient'], 1)
        self.assertEqual(snapshot.status, RiskSnapshot.STATUS_INSUFFICIENT_DATA)
        self.assertEqual(
            snapshot.contributing_factors['coverage_summary']['configured_weight_coverage'],
            0.3,
        )

    def test_genuine_zero_values_remain_valid_observations(self):
        self.add_factor('attendance', value=0)
        self.add_factor('assessment', value=0)
        self.add_factor('assignment', value=0)
        self.add_factor('lms_activity', value=0)

        result = score_students(students=[self.student.pk], model=self.model)
        snapshot = RiskSnapshot.objects.get(student=self.student)

        self.assertEqual(result['scored'], 1)
        self.assertEqual(snapshot.status, RiskSnapshot.STATUS_SCORED)
        self.assertEqual(snapshot.contributing_factors['coverage'], {
            'attendance': 1,
            'assessment': 1,
            'assignment': 1,
            'lms_activity': 1,
        })

    def test_model_validation_rejects_too_few_enabled_factors(self):
        self.model.attendance_weight = 1
        self.model.assessment_weight = 0
        self.model.assignment_weight = 0
        self.model.lms_weight = 0

        with self.assertRaises(ValidationError):
            self.model.full_clean()

    def test_database_rejects_insufficient_snapshot_with_numeric_score(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            RiskSnapshot.objects.create(
                student=self.student,
                model_version=self.model,
                status=RiskSnapshot.STATUS_INSUFFICIENT_DATA,
                score=50,
                band=RiskSnapshot.RISK_HIGH,
            )

    def test_latest_insufficient_snapshot_is_not_replaced_by_older_scored_snapshot(self):
        from riskapp.views import _current_student_snapshot

        older = timezone.now() - timedelta(days=1)
        RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            status=RiskSnapshot.STATUS_SCORED,
            score=90,
            band=RiskSnapshot.RISK_HIGH,
            computed_at=older,
            contributing_factors={'ranked': []},
        )
        current = RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            status=RiskSnapshot.STATUS_INSUFFICIENT_DATA,
            score=None,
            band=None,
            computed_at=timezone.now(),
            contributing_factors={
                'ranked': [],
                'coverage_summary': {'sufficient': False},
            },
        )

        result = _current_student_snapshot(self.student)

        self.assertEqual(result.pk, current.pk)
        self.assertEqual(result.status, RiskSnapshot.STATUS_INSUFFICIENT_DATA)

    def test_date_filtered_current_selector_never_falls_back_to_old_score(self):
        from riskapp.views import _latest_snapshots

        yesterday = self.today - timedelta(days=1)
        RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            status=RiskSnapshot.STATUS_SCORED,
            score=90,
            band=RiskSnapshot.RISK_HIGH,
            computed_at=timezone.now() - timedelta(days=1),
        )
        RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            status=RiskSnapshot.STATUS_INSUFFICIENT_DATA,
            score=None,
            band=None,
            computed_at=timezone.now(),
            contributing_factors={'ranked': []},
        )

        result = _latest_snapshots(
            Student.objects.filter(pk=self.student.pk),
            start_date=yesterday,
            end_date=yesterday,
        )

        self.assertFalse(result.exists())
