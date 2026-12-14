from datetime import date, timedelta

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    LmsActivity,
)
from profiles.models import Course, Institution, Student

from .models import WeeklySignal
from .services import calculate_rolling_baselines, refresh_weekly_signals


class WeeklySignalTests(TestCase):
    def setUp(self):
        self.institution = Institution.objects.create(name='Trend Test University')
        self.course = Course.objects.create(
            code='TREND100',
            name='Trend Signals',
            department='CSE',
            institution=self.institution,
        )
        self.student = Student.objects.create(
            student_id='TREND-1',
            name='Trend Student',
            email='trend@example.edu',
            programme='BTech',
            department='CSE',
            institution=self.institution,
        )

    def test_weekly_sources_are_aggregated_and_upserted(self):
        signal_date = date(2026, 11, 4)
        second_course = Course.objects.create(
            code='TREND101',
            name='Second Trend Course',
            department='CSE',
            institution=self.institution,
        )
        AttendanceRecord.objects.bulk_create([
            AttendanceRecord(
                student=self.student, course=self.course, attended=8, total=10,
                percentage=80, recorded_on=signal_date, institution=self.institution,
            ),
            AttendanceRecord(
                student=self.student, course=second_course, attended=10, total=10,
                percentage=100, recorded_on=signal_date, institution=self.institution,
            ),
        ])
        AssessmentRecord.objects.bulk_create([
            AssessmentRecord(
                student=self.student, course=self.course, score=70, max_score=100,
                assessment_name='Quiz A', recorded_on=signal_date, institution=self.institution,
            ),
            AssessmentRecord(
                student=self.student, course=self.course, score=80, max_score=100,
                assessment_name='Quiz B', recorded_on=signal_date, institution=self.institution,
            ),
        ])
        AssignmentSubmission.objects.bulk_create([
            AssignmentSubmission(
                student=self.student, course=self.course, assignment_name='Lab A',
                submitted=True, due_date=signal_date, institution=self.institution,
            ),
            AssignmentSubmission(
                student=self.student, course=self.course, assignment_name='Lab B',
                submitted=False, due_date=signal_date, institution=self.institution,
            ),
        ])
        LmsActivity.objects.bulk_create([
            LmsActivity(
                student=self.student, course=self.course, login_count=4,
                resource_views=12, activity_date=signal_date, institution=self.institution,
            ),
            LmsActivity(
                student=self.student, course=second_course, login_count=2,
                resource_views=8, activity_date=signal_date, institution=self.institution,
            ),
        ])

        self.assertEqual(refresh_weekly_signals(self.institution.pk), 4)
        self.assertEqual(refresh_weekly_signals(self.institution.pk), 4)
        signals = {
            signal.source: signal
            for signal in WeeklySignal.objects.filter(student=self.student)
        }

        self.assertEqual(len(signals), 4)
        self.assertEqual(signals[WeeklySignal.SOURCE_ATTENDANCE].value, 90)
        self.assertEqual(signals[WeeklySignal.SOURCE_ATTENDANCE].source_record_count, 2)
        self.assertEqual(signals[WeeklySignal.SOURCE_ASSESSMENT].value, 75)
        self.assertEqual(signals[WeeklySignal.SOURCE_ASSIGNMENT].value, 50)
        self.assertEqual(signals[WeeklySignal.SOURCE_LMS_ACTIVITY].value, 65)
        self.assertEqual(WeeklySignal.objects.filter(student=self.student).count(), 4)

    def test_rolling_window_lag_and_sudden_drop_use_expected_values(self):
        first_week = date(2026, 9, 28)
        WeeklySignal.objects.bulk_create([
            WeeklySignal(
                student=self.student,
                institution=self.institution,
                source=WeeklySignal.SOURCE_ATTENDANCE,
                week_start=first_week + timedelta(weeks=index),
                value=value,
                source_record_count=1,
            )
            for index, value in enumerate([100, 100, 100, 100, 100, 100, 10])
        ])

        results = calculate_rolling_baselines(
            self.institution.pk,
            student_ids={self.student.pk},
            sudden_drop_k=1,
            as_of=first_week + timedelta(weeks=6),
        )
        signal = WeeklySignal.objects.get(
            student=self.student,
            source=WeeklySignal.SOURCE_ATTENDANCE,
            week_start=first_week + timedelta(weeks=6),
        )
        feature = results[self.student.pk][WeeklySignal.SOURCE_ATTENDANCE]

        self.assertEqual(signal.baseline, 100)
        self.assertEqual(signal.baseline_stddev, 0)
        self.assertEqual(signal.previous_value, 100)
        self.assertTrue(signal.sudden_drop)
        self.assertTrue(feature['sudden_drop'])
        self.assertEqual(feature['baseline'], 100)
        self.assertEqual(feature['observation_count'], 6)

    def test_sudden_drop_requires_six_prior_observations_and_ten_percent_drop(self):
        first_week = date(2026, 9, 28)
        WeeklySignal.objects.bulk_create([
            WeeklySignal(
                student=self.student,
                institution=self.institution,
                source=WeeklySignal.SOURCE_ATTENDANCE,
                week_start=first_week + timedelta(weeks=index),
                value=value,
                source_record_count=1,
            )
            for index, value in enumerate([100, 100, 100, 100, 100, 100, 95])
        ])

        calculate_rolling_baselines(
            self.institution.pk,
            student_ids={self.student.pk},
            sudden_drop_k=1,
            as_of=first_week + timedelta(weeks=6),
        )
        signal = WeeklySignal.objects.get(
            student=self.student,
            source=WeeklySignal.SOURCE_ATTENDANCE,
            week_start=first_week + timedelta(weeks=6),
        )

        self.assertFalse(signal.sudden_drop)

    def test_sudden_drop_is_suppressed_without_six_prior_observations(self):
        first_week = date(2026, 9, 28)
        WeeklySignal.objects.bulk_create([
            WeeklySignal(
                student=self.student,
                institution=self.institution,
                source=WeeklySignal.SOURCE_ATTENDANCE,
                week_start=first_week + timedelta(weeks=index),
                value=value,
                source_record_count=1,
            )
            for index, value in enumerate([100, 100, 100, 100, 100, 10])
        ])

        calculate_rolling_baselines(
            self.institution.pk,
            student_ids={self.student.pk},
            sudden_drop_k=1,
            as_of=first_week + timedelta(weeks=5),
        )
        signal = WeeklySignal.objects.get(
            student=self.student,
            source=WeeklySignal.SOURCE_ATTENDANCE,
            week_start=first_week + timedelta(weeks=5),
        )

        self.assertFalse(signal.sudden_drop)

    def test_signal_refresh_and_window_query_counts_do_not_grow_per_student(self):
        students = [self.student]
        for index in range(2):
            students.append(Student.objects.create(
                student_id=f'TREND-{index + 2}',
                name=f'Trend Student {index + 2}',
                email=f'trend{index + 2}@example.edu',
                programme='BTech',
                department='CSE',
                institution=self.institution,
            ))
        for student in students:
            AttendanceRecord.objects.create(
                student=student, course=self.course, attended=8, total=10,
                percentage=80, recorded_on=date(2026, 11, 4), institution=self.institution,
            )
            AssessmentRecord.objects.create(
                student=student, course=self.course, score=75, max_score=100,
                assessment_name='Quiz', recorded_on=date(2026, 11, 4),
                institution=self.institution,
            )
            AssignmentSubmission.objects.create(
                student=student, course=self.course, assignment_name='Lab',
                submitted=True, due_date=date(2026, 11, 4), institution=self.institution,
            )
            LmsActivity.objects.create(
                student=student, course=self.course, login_count=4,
                resource_views=12, activity_date=date(2026, 11, 4),
                institution=self.institution,
            )

        with CaptureQueriesContext(connection) as one_student_refresh:
            refresh_weekly_signals(self.institution.pk, student_ids={students[0].pk})
        with CaptureQueriesContext(connection) as three_student_refresh:
            refresh_weekly_signals(
                self.institution.pk,
                student_ids={student.pk for student in students},
            )
        with CaptureQueriesContext(connection) as one_student_windows:
            calculate_rolling_baselines(self.institution.pk, student_ids={students[0].pk})
        with CaptureQueriesContext(connection) as three_student_windows:
            calculate_rolling_baselines(
                self.institution.pk,
                student_ids={student.pk for student in students},
            )

        self.assertEqual(len(one_student_refresh), len(three_student_refresh))
        self.assertEqual(len(one_student_windows), len(three_student_windows))
