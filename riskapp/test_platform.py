from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, transaction
from django.db.models import Count
from django.db.models.deletion import ProtectedError
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from alerts.models import Alert
from governance.models import AuditEntry
from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    DataImportLog,
    LmsActivity,
)
from ingestion.services import import_csv
from ingestion.tasks import process_import_file
from interventions.models import Intervention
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
from riskapp.access import visible_students
from riskapp.models import NotificationPreference
from scoring.models import RiskModelVersion, RiskSnapshot, ScoringRun
from scoring.services import run_scoring_cohort
from scoring.tasks import score_cohort

from .models import Message, Notification
from .risk_engine import detect_deterioration, score_risk
from .services import _source_averages, score_student, score_students
from .tasks import (
    escalate_overdue_alerts,
    send_alert_notifications,
    send_follow_up_reminders,
)
from .views import _academic_record_querysets


class RiskEngineTests(TestCase):
    def setUp(self):
        self.weights = {
            'attendance': 0.35,
            'assessment': 0.35,
            'assignment': 0.20,
            'lms_activity': 0.10,
        }

    def test_low_indicators_produce_high_risk_and_ranked_factors(self):
        risk = score_risk(
            attendance_percentage=20,
            assessment_percentage=20,
            assignment_rate=0,
            lms_activity_rate=0,
            weights=self.weights,
            medium_threshold=55,
            high_threshold=75,
        )
        self.assertEqual(risk['band'], 'high')
        self.assertEqual(risk['score'], 86.0)
        self.assertEqual(risk['factors'][0]['name'], 'attendance')
        self.assertEqual(len(risk['factors']), 4)

    def test_strong_indicators_produce_low_risk_and_detects_personal_drop(self):
        risk = score_risk(
            attendance_percentage=98,
            assessment_percentage=95,
            assignment_rate=1,
            lms_activity_rate=1,
            weights=self.weights,
            medium_threshold=55,
            high_threshold=75,
        )
        self.assertEqual(risk['band'], 'low')
        self.assertIsNone(detect_deterioration(85, 90))
        self.assertEqual(detect_deterioration(60, 90)['drop_percentage'], 33.33)

    @override_settings(DEBUG=True)
    def test_demo_seed_command_is_idempotent_and_tenant_scoped(self):
        call_command('seed_demo', verbosity=0)
        call_command('seed_demo', verbosity=0)

        institution = Institution.objects.get(name='Demo University')
        student = Student.objects.get(student_id='S-2024-101')
        self.assertEqual(student.institution, institution)
        self.assertEqual(student.user.profile.institution, institution)
        students = Student.objects.filter(institution=institution)
        self.assertEqual(students.count(), 300)
        self.assertEqual(Course.objects.filter(institution=institution).count(), 4)
        self.assertEqual(Section.objects.filter(institution=institution).count(), 4)
        self.assertEqual(Enrolment.objects.filter(institution=institution).count(), 1200)
        self.assertEqual(MentorAssignment.objects.filter(institution=institution, active=True).count(), 300)
        for model in (AttendanceRecord, AssessmentRecord, AssignmentSubmission, LmsActivity):
            per_student = dict(
                model.objects.filter(student__institution=institution)
                .values('student_id')
                .annotate(rows=Count('pk'))
                .values_list('student_id', 'rows')
            )
            self.assertEqual(len(per_student), 300)
            self.assertEqual(set(per_student.values()), {12})
        for declining_student in students.order_by('student_id')[:15]:
            attendance = list(
                AttendanceRecord.objects.filter(student=declining_student)
                .order_by('recorded_on')
                .values_list('percentage', flat=True)
            )
            marks = list(
                AssessmentRecord.objects.filter(student=declining_student)
                .order_by('recorded_on')
                .values_list('score', flat=True)
            )
            submissions = list(
                AssignmentSubmission.objects.filter(student=declining_student)
                .order_by('due_date')
                .values_list('submitted', flat=True)
            )
            lms_activity = list(
                LmsActivity.objects.filter(student=declining_student)
                .order_by('activity_date')
                .values_list('login_count', 'resource_views')
            )
            self.assertEqual(len(attendance), 12)
            self.assertLess(sum(attendance[-4:]) / 4, sum(attendance[:8]) / 8 - 15)
            self.assertLess(sum(marks[-4:]) / 4, sum(marks[:8]) / 8 - 15)
            self.assertLess(sum(submissions[-4:]) / 4, sum(submissions[:8]) / 8)
            recent_lms = sum(logins + views for logins, views in lms_activity[-4:]) / 4
            baseline_lms = sum(logins + views for logins, views in lms_activity[:8]) / 8
            self.assertLess(recent_lms, baseline_lms / 2)
        role_logins = (
            ('student_demo', 'Student'),
            ('instructor_demo', 'Instructor'),
            ('mentor_demo', 'Mentor'),
            ('hod_demo', 'HoD'),
            ('dean_demo', 'Dean'),
            ('admin_demo', 'SysAdmin'),
        )
        for username, group_name in role_logins:
            with self.subTest(role=group_name):
                demo_user = User.objects.get(username=username)
                self.assertTrue(demo_user.groups.filter(name=group_name).exists())
        self.assertEqual(
            Notification.objects.filter(
                user__username='mentor_demo', kind='alert'
            ).count(),
            15,
        )
        seeded_snapshots = RiskSnapshot.objects.filter(
            student__institution=institution,
            model_version__version_name='v1-demo',
            run_key='seed-demo-v2-2026-11-05',
        )
        alerts = Alert.objects.filter(risk_snapshot__in=seeded_snapshots).select_related(
            'student', 'mentor', 'risk_snapshot'
        )
        self.assertEqual(seeded_snapshots.count(), 300)
        self.assertEqual(alerts.count(), 15)
        alerted_student_ids = set(alerts.values_list('student_id', flat=True))
        deteriorating_ids = set(students.order_by('student_id').values_list('pk', flat=True)[:15])
        self.assertEqual(alerted_student_ids, deteriorating_ids)
        for alert in alerts:
            with self.subTest(student=alert.student.student_id):
                self.assertIn(alert.severity, {'watch', 'elevated', 'high'})
                self.assertIsNotNone(alert.mentor_id)
                self.assertGreaterEqual(
                    len(alert.risk_snapshot.contributing_factors['ranked']),
                    3,
                )

    @override_settings(DEBUG=False)
    def test_demo_seed_refuses_to_run_when_debug_is_disabled(self):
        with self.assertRaisesMessage(CommandError, 'seed_demo is available only when DEBUG is true.'):
            call_command('seed_demo', verbosity=0)

    @override_settings(DEBUG=True)
    def test_mentor_inbox_shows_seeded_deterioration_alerts(self):
        call_command('seed_demo', verbosity=0)
        mentor = User.objects.get(username='mentor_demo')
        self.client.force_login(mentor)

        response = self.client.get(reverse('mentor_inbox'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['page_obj'].paginator.count, 15)
        self.assertContains(response, 'Watch')
        self.assertContains(response, 'Attendance')

    def test_non_finite_model_inputs_are_rejected(self):
        with self.assertRaises(ValueError):
            score_risk(
                attendance_percentage=float('nan'),
                assessment_percentage=50,
                assignment_rate=0.5,
                lms_activity_rate=0.5,
                weights=self.weights,
                medium_threshold=55,
                high_threshold=75,
            )


class RiskScoringWorkflowTests(TestCase):
    def setUp(self):
        self.institution = Institution.objects.create(name='North Campus')
        self.mentor_user = User.objects.create_user(
            username='mentor', password='safe-pass', email='mentor@example.edu'
        )
        UserProfile.objects.create(
            user=self.mentor_user, role='mentor', institution=self.institution, department='CSE'
        )
        self.mentor = FacultyMentor.objects.create(
            user=self.mentor_user,
            name='Dr Mentor',
            email='mentor@example.edu',
            department='CSE',
            institution=self.institution,
        )
        self.student = Student.objects.create(
            student_id='CSE-1',
            name='Student One',
            email='student@example.edu',
            programme='BTech',
            department='CSE',
            institution=self.institution,
            mentor=self.mentor,
        )
        self.course = Course.objects.create(
            code='CSE100', name='Foundations', department='CSE', institution=self.institution
        )
        self.model = RiskModelVersion.objects.create(
            version_name='test-model',
            institution=self.institution,
            attendance_weight=0.35,
            assessment_weight=0.35,
            assignment_weight=0.2,
            lms_weight=0.1,
            medium_threshold=55,
            high_threshold=75,
            is_active=True,
        )

    def add_bad_indicators(self):
        today = timezone.localdate()
        AttendanceRecord.objects.create(
            student=self.student, course=self.course, attended=2, total=10,
            percentage=20, recorded_on=today,
        )
        AssessmentRecord.objects.create(
            student=self.student, course=self.course, score=20, max_score=100,
            assessment_name='Quiz', recorded_on=today,
        )
        AssignmentSubmission.objects.create(
            student=self.student, course=self.course, assignment_name='Lab',
            submitted=False, due_date=today,
        )
        LmsActivity.objects.create(
            student=self.student, course=self.course, login_count=0,
            resource_views=0, activity_date=today,
        )

    def test_scoring_creates_explained_high_snapshot_and_alert(self):
        self.add_bad_indicators()
        snapshot = score_student(self.student, self.model)
        self.assertEqual(snapshot.band, RiskSnapshot.RISK_HIGH)
        self.assertEqual(len(snapshot.contributing_factors['ranked']), 4)
        self.assertEqual(snapshot.contributing_factors['ranked'][0]['source']['model'], 'AttendanceRecord')
        self.assertEqual(snapshot.contributing_factors['ranked'][0]['source_record_count'], 1)
        source_refs = {
            factor['name']: factor['source_refs']
            for factor in snapshot.contributing_factors['ranked']
        }
        for model, factor_name in (
            (AttendanceRecord, 'attendance'),
            (AssessmentRecord, 'assessment'),
            (AssignmentSubmission, 'assignment'),
            (LmsActivity, 'lms_activity'),
        ):
            record = model.objects.get(student=self.student)
            self.assertIn(f'{model._meta.label}:{record.pk}', source_refs[factor_name])
        self.assertGreaterEqual(
            sum(bool(references) for references in source_refs.values()),
            3,
        )
        source_window = snapshot.contributing_factors['source_window']
        self.assertEqual(
            source_window['start'],
            (timezone.localdate() - timedelta(days=29)).isoformat(),
        )
        self.assertEqual(
            source_window['end'],
            (timezone.localdate() + timedelta(days=1)).isoformat(),
        )
        self.assertEqual(
            source_window['baseline_start'],
            (timezone.localdate() - timedelta(days=59)).isoformat(),
        )
        self.assertEqual(
            source_window['baseline_end'],
            (timezone.localdate() - timedelta(days=29)).isoformat(),
        )
        self.assertFalse(snapshot.contributing_factors['source_window']['all_history'])
        alert = Alert.objects.get(student=self.student, risk_snapshot=snapshot)
        self.assertEqual(alert.mentor, self.mentor)
        self.assertGreater(alert.breach_at, timezone.now())
        notification = Notification.objects.get(user=self.mentor_user, alert=alert)
        self.assertEqual(notification.kind, 'alert')
        self.assertIn(self.student.name, notification.message)

    def test_assessment_averages_normalize_each_record_before_averaging(self):
        today = timezone.localdate()
        AssessmentRecord.objects.create(
            student=self.student,
            course=self.course,
            score=80,
            max_score=100,
            assessment_name='Quiz',
            recorded_on=today,
        )
        AssessmentRecord.objects.create(
            student=self.student,
            course=self.course,
            score=80,
            max_score=200,
            assessment_name='Project',
            recorded_on=today,
        )

        metrics = _source_averages(
            self.student,
            today - timedelta(days=30),
            today + timedelta(days=1),
        )

        self.assertEqual(metrics['recent']['assessment']['value'], 60)

    def test_student_dashboard_shows_own_mentorship_schedule(self):
        fixed_now = timezone.now()
        session_date = timezone.localdate(fixed_now) + timedelta(days=2)
        Intervention.objects.create(
            student=self.student,
            mentor=self.mentor,
            summary='Private mentor summary',
            action_type='academic_counselling',
            status=Intervention.STATUS_PLANNED,
            intervention_date=session_date,
            follow_up_due_at=None,
        )
        student_user = User.objects.create_user(
            username='student', password='safe-pass'
        )
        UserProfile.objects.create(
            user=student_user, role='student', institution=self.institution
        )
        self.student.user = student_user
        self.student.save(update_fields=['user'])
        self.client.force_login(student_user)

        with (
            patch('riskapp.views.timezone.now', return_value=fixed_now),
            patch('riskapp.student_mentoring.timezone.now', return_value=fixed_now),
        ):
            response = self.client.get(reverse('dashboard'))
            mentoring_response = self.client.get(reverse('student_mentoring'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(mentoring_response.status_code, 200)
        next_session = response.context['student_dashboard_next_session']
        self.assertEqual(next_session['date'], session_date)
        self.assertEqual(
            mentoring_response.context['upcoming_sessions'][0]['date'],
            next_session['date'],
        )
        self.assertContains(response, 'Next session')
        self.assertNotContains(response, 'Private mentor summary')

    def test_attendance_database_constraint_rejects_impossible_totals(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            AttendanceRecord.objects.create(
                student=self.student,
                course=self.course,
                attended=11,
                total=10,
                percentage=110,
                recorded_on=timezone.localdate(),
            )

    def test_mentor_inbox_filters_alerts_by_time_remaining(self):
        now = timezone.now()
        for index, days_until_due in enumerate((-1, 0.5, 2)):
            snapshot = RiskSnapshot.objects.create(
                student=self.student,
                model_version=self.model,
                band=RiskSnapshot.RISK_MEDIUM,
                score=60,
                score_date=timezone.localdate() - timedelta(days=index),
            )
            Alert.objects.create(
                student=self.student,
                mentor=self.mentor,
                risk_snapshot=snapshot,
                message='Support follow-up',
                breach_at=now + timedelta(days=days_until_due),
            )
        self.client.force_login(self.mentor_user)

        response = self.client.get(reverse('mentor_inbox'), {'sla': 'due_24h'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['page_obj'].paginator.count, 1)
        self.assertContains(response, 'Acknowledgement SLA')

    def test_mentor_student_detail_traces_ranked_factors_to_source_records(self):
        self.add_bad_indicators()
        snapshot = score_student(self.student, self.model)
        self.client.force_login(self.mentor_user)

        response = self.client.get(reverse('student_detail', args=[self.student.pk]))

        self.assertEqual(response.status_code, 200)
        evidence = response.context['source_evidence']
        self.assertEqual(len(evidence), 4)
        attendance = next(item for item in evidence if item['name'] == 'Attendance')
        self.assertEqual(attendance['source_model'], 'AttendanceRecord')
        self.assertEqual(attendance['source_record_count'], 1)
        self.assertEqual(attendance['records'][0]['course'], self.course.code)
        source_ref = snapshot.contributing_factors['ranked'][0]['source_refs'][0]
        self.assertTrue(source_ref.startswith('ingestion.AttendanceRecord:'))
        self.assertIn(str(AttendanceRecord.objects.get(student=self.student).pk), source_ref)
        self.assertContains(response, 'Source-record evidence')
        self.assertContains(response, '2/10 attended (20.0%)')
        self.assertEqual(response.context['snapshot'], snapshot)

    def test_batch_scoring_is_grouped_and_does_not_repeat_same_band_alert(self):
        self.add_bad_indicators()
        first = score_students(Student.objects.filter(pk=self.student.pk), self.model)
        second = score_students(Student.objects.filter(pk=self.student.pk), self.model)
        self.assertEqual(first, {'scored': 1, 'insufficient': 0, 'skipped': 0, 'alerts': 1})
        self.assertEqual(second, {'scored': 0, 'insufficient': 0, 'skipped': 1, 'alerts': 0})
        self.assertEqual(RiskSnapshot.objects.filter(student=self.student).count(), 1)
        self.assertEqual(Alert.objects.filter(student=self.student).count(), 1)
        self.assertEqual(
            Notification.objects.filter(user=self.mentor_user, kind='alert').count(), 1
        )

    def test_same_day_rescore_appends_a_snapshot_and_audit_without_resolving_old_alert(self):
        self.add_bad_indicators()
        original = score_student(self.student, self.model)
        old_alert = Alert.objects.get(risk_snapshot=original)
        AttendanceRecord.objects.filter(student=self.student).update(
            attended=9,
            total=10,
            percentage=90,
        )
        AssessmentRecord.objects.filter(student=self.student).update(score=90)
        AssignmentSubmission.objects.filter(student=self.student).update(submitted=True)
        LmsActivity.objects.filter(student=self.student).update(login_count=10, resource_views=20)

        call_command(
            'rescore_student',
            self.student.student_id,
            '--actor',
            'test-operator',
            '--reason',
            'New source records were imported.',
            verbosity=0,
        )

        original.refresh_from_db()
        latest = RiskSnapshot.objects.filter(student=self.student).order_by('-computed_at', '-pk').first()
        old_alert.refresh_from_db()
        audit = AuditEntry.objects.get(action='risk.same_day_rescore')
        self.assertEqual(RiskSnapshot.objects.filter(student=self.student).count(), 2)
        self.assertEqual(original.score, 86.0)
        self.assertEqual(original.band, RiskSnapshot.RISK_HIGH)
        self.assertGreater(latest.pk, original.pk)
        self.assertLess(latest.score, original.score)
        self.assertEqual(latest.band, RiskSnapshot.RISK_LOW)
        self.assertEqual(old_alert.status, Alert.STATUS_PENDING)
        self.assertEqual(old_alert.risk_snapshot_id, original.pk)
        self.assertEqual(audit.actor, 'test-operator')
        self.assertEqual(audit.details['previous_snapshot_id'], original.pk)
        self.assertEqual(audit.details['new_snapshot_id'], latest.pk)

    def test_scoring_does_not_automatically_assign_an_unassigned_mentor(self):
        self.student.mentor = None
        self.student.save(update_fields=['mentor'])

        score_students(students=[self.student.pk], model=self.model)

        self.student.refresh_from_db()
        self.assertIsNone(self.student.mentor_id)

    def test_scoring_run_tracks_progress_and_reuses_completed_run(self):
        self.add_bad_indicators()

        result = run_scoring_cohort(
            self.institution.pk,
            run_key='test-scoring-run',
        )
        run = ScoringRun.objects.get(run_key='test-scoring-run')
        repeated_result = run_scoring_cohort(
            self.institution.pk,
            run_key='test-scoring-run',
        )

        self.assertEqual(result['status'], ScoringRun.STATUS_COMPLETED)
        self.assertEqual(result['scored'], 1)
        self.assertEqual(run.total_students, 1)
        self.assertEqual(run.processed_students, 1)
        self.assertEqual(run.scored_students, 1)
        self.assertEqual(repeated_result['run_id'], run.pk)
        self.assertEqual(repeated_result['scored'], 1)
        self.assertEqual(RiskSnapshot.objects.filter(student=self.student).count(), 1)

    def test_sudden_drop_moves_low_score_to_watch_and_creates_alert(self):
        today = timezone.localdate()
        dates = [today - timedelta(days=7 * index) for index in reversed(range(7))]
        for recorded_on in dates[:-1]:
            AttendanceRecord.objects.create(
                student=self.student,
                course=self.course,
                attended=10,
                total=10,
                percentage=100,
                recorded_on=recorded_on,
                institution=self.institution,
            )
        AttendanceRecord.objects.create(
            student=self.student,
            course=self.course,
            attended=8,
            total=10,
            percentage=80,
            recorded_on=today,
            institution=self.institution,
        )
        AssessmentRecord.objects.create(
            student=self.student,
            course=self.course,
            score=90,
            max_score=100,
            assessment_name='Current assessment',
            recorded_on=today,
            institution=self.institution,
        )
        AssignmentSubmission.objects.create(
            student=self.student,
            course=self.course,
            assignment_name='Current assignment',
            submitted=True,
            due_date=today,
            institution=self.institution,
        )
        LmsActivity.objects.create(
            student=self.student,
            course=self.course,
            login_count=10,
            resource_views=10,
            activity_date=today,
            institution=self.institution,
        )

        snapshot = score_student(self.student, self.model)
        alert = Alert.objects.get(student=self.student, risk_snapshot=snapshot)

        self.assertEqual(snapshot.band, RiskSnapshot.RISK_WATCH)
        self.assertTrue(
            snapshot.contributing_factors['rolling_trends']['attendance']['sudden_drop']
        )
        self.assertEqual(alert.severity, RiskSnapshot.RISK_WATCH)

    def test_score_cohort_task_runs_and_returns_tenant_progress(self):
        self.add_bad_indicators()

        result = score_cohort.run(
            institution_id=self.institution.pk,
            run_key='task-scoring-run',
        )

        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['scored'], 1)
        self.assertEqual(len(result['run_ids']), 1)
        run = ScoringRun.objects.get(pk=result['run_ids'][0])
        self.assertEqual(run.institution_id, self.institution.pk)
        self.assertEqual(run.processed_students, 1)

    def test_scoring_query_count_is_constant_as_cohort_grows(self):
        cohort = []
        for index in range(4):
            cohort.append(Student.objects.create(
                student_id=f'CSE-{index + 2}',
                name=f'Student {index + 2}',
                email=f'student{index + 2}@example.edu',
                programme='BTech',
                department='CSE',
                institution=self.institution,
                mentor=self.mentor,
            ))
        for student in cohort:
            today = timezone.localdate()
            AttendanceRecord.objects.create(
                student=student, course=self.course, attended=2, total=10,
                percentage=20, recorded_on=today,
            )
            AssessmentRecord.objects.create(
                student=student, course=self.course, score=20, max_score=100,
                assessment_name='Quiz', recorded_on=today,
            )
            AssignmentSubmission.objects.create(
                student=student, course=self.course, assignment_name='Lab',
                submitted=False, due_date=today,
            )
            LmsActivity.objects.create(
                student=student, course=self.course, login_count=0,
                resource_views=0, activity_date=today,
            )

        with CaptureQueriesContext(connection) as one_student_queries:
            score_students([cohort[0].pk], self.model)
        with CaptureQueriesContext(connection) as three_student_queries:
            score_students([student.pk for student in cohort[1:]], self.model)

        self.assertEqual(len(one_student_queries), len(three_student_queries))

    def test_risk_snapshots_reject_instance_and_queryset_updates_and_deletes(self):
        self.add_bad_indicators()
        snapshot = score_student(self.student, self.model)

        with self.assertRaises(TypeError):
            RiskSnapshot.objects.filter(pk=snapshot.pk).update(score=1)
        snapshot.score = 1
        with self.assertRaises(TypeError):
            snapshot.save()
        with self.assertRaises(TypeError):
            snapshot.delete()
        with self.assertRaises(TypeError):
            RiskSnapshot.objects.filter(pk=snapshot.pk).delete()
        with self.assertRaises(ProtectedError):
            self.student.delete()
        with self.assertRaises(ProtectedError):
            self.model.delete()

    def test_scoring_does_not_create_alert_with_fewer_than_three_traceable_factors(self):
        today = timezone.localdate()
        AttendanceRecord.objects.create(
            student=self.student, course=self.course, attended=1, total=10,
            percentage=10, recorded_on=today,
        )
        AssessmentRecord.objects.create(
            student=self.student, course=self.course, score=10, max_score=100,
            assessment_name='Quiz', recorded_on=today,
        )

        snapshot = score_student(self.student, self.model)

        self.assertEqual(snapshot.status, RiskSnapshot.STATUS_INSUFFICIENT_DATA)
        self.assertIsNone(snapshot.band)
        self.assertIsNone(snapshot.score)
        self.assertEqual(
            snapshot.contributing_factors['coverage_summary']['available_factor_count'],
            2,
        )
        self.assertFalse(Alert.objects.filter(student=self.student).exists())


class IngestionAndAccessTests(TestCase):
    def setUp(self):
        self.institution = Institution.objects.create(name='South Campus')
        self.admin = User.objects.create_user(username='admin', password='safe-pass')
        UserProfile.objects.create(user=self.admin, role='admin', institution=self.institution)
        self.student = Student.objects.create(
            student_id='S200', name='Learner', email='learner@example.edu',
            institution=self.institution,
        )
        self.course = Course.objects.create(
            code='BIO100', name='Biology', institution=self.institution,
        )

    def test_recruiter_cannot_access_student_or_cohort_risk_data(self):
        recruiter = User.objects.create_user(username='recruiter', password='safe-pass')
        UserProfile.objects.create(
            user=recruiter,
            role='recruiter',
            institution=self.institution,
        )
        self.client.force_login(recruiter)

        responses = [
            self.client.get(reverse('student_detail', args=[self.student.pk])),
            self.client.get(reverse('api_student_risk', args=[self.student.pk])),
            self.client.get(reverse('analytics')),
            self.client.get(reverse('analytics_export')),
            self.client.get(reverse('api_analytics')),
        ]

        self.assertTrue(all(response.status_code == 403 for response in responses))
        self.assertTrue(all(b'Risk band' not in response.content for response in responses))

    def test_csv_import_processes_valid_rows_and_quarantines_bad_rows(self):
        csv_data = (
            'student_id,course_code,attended,total,recorded_on\n'
            'S200,BIO100,8,10,2026-10-01\n'
            'MISSING,BIO100,5,10,2026-10-01\n'
        )
        uploaded = SimpleUploadedFile('attendance.csv', csv_data.encode(), content_type='text/csv')
        log = import_csv(uploaded, 'attendance', self.admin.username, self.admin)
        self.assertEqual(log.processed_records, 1)
        self.assertEqual(log.quarantined_records, 1)
        self.assertEqual(log.quarantined_rows.get().row_number, 3)
        self.assertEqual(self.student.attendance_records.get().percentage, 80)

    def test_attendance_import_quarantines_unknown_student_and_course_ids(self):
        csv_data = (
            'student_id,course_code,attended,total,recorded_on\n'
            'UNKNOWN,BIO100,8,10,2026-10-10\n'
            'S200,UNKNOWN,8,10,2026-10-11\n'
        )
        upload = SimpleUploadedFile('unknown.csv', csv_data.encode(), content_type='text/csv')

        log = import_csv(upload, 'attendance', self.admin.username, self.admin)

        self.assertEqual((log.processed_records, log.quarantined_records), (0, 2))
        self.assertEqual(
            list(log.quarantined_rows.order_by('row_number').values_list('error_message', flat=True)),
            [
                'Unknown student_id in your institution.',
                'Unknown course_code in your institution.',
            ],
        )

    def test_attendance_rejects_invalid_counts_and_invalid_dates_per_row(self):
        csv_data = (
            'student_id,course_code,attended,total,recorded_on\n'
            'S200,BIO100,11,10,2026-10-10\n'
            'S200,BIO100,-1,10,2026-10-11\n'
            'S200,BIO100,1,0,2026-10-12\n'
            'S200,BIO100,4,10,13/13/2026\n'
            'S200,BIO100,4,10,2026-02-30\n'
            'S200,BIO100,,10,2026-10-16\n'
        )
        upload = SimpleUploadedFile('invalid.csv', csv_data.encode(), content_type='text/csv')

        log = import_csv(upload, 'attendance', self.admin.username, self.admin)

        self.assertEqual((log.processed_records, log.quarantined_records), (0, 6))
        errors = list(log.quarantined_rows.order_by('row_number').values_list('error_message', flat=True))
        self.assertIn('attended cannot exceed total.', errors)
        self.assertIn('attended must be at least 0.', errors)
        self.assertIn('total must be at least 1.', errors)
        self.assertIn(
            'recorded_on must be a valid calendar date in MM/DD/YYYY, '
            'unambiguous DD/MM/YYYY, DD-MM-YYYY, or YYYY-MM-DD format.',
            errors,
        )
        self.assertIn('attended is required.', errors)

    def test_duplicate_attendance_import_updates_existing_source_key(self):
        for attended in (8, 6):
            csv_data = (
                'student_id,course_code,attended,total,recorded_on\n'
                f'S200,BIO100,{attended},10,2026-10-10\n'
            )
            upload = SimpleUploadedFile('attendance.csv', csv_data.encode(), content_type='text/csv')
            log = import_csv(upload, 'attendance', self.admin.username, self.admin)
            self.assertEqual(log.processed_records, 1)
        records = self.student.attendance_records.filter(course=self.course, recorded_on='2026-10-10')
        self.assertEqual(records.count(), 1)
        self.assertEqual(records.get().attended, 6)

    def test_malformed_and_missing_header_files_are_failed_audited_batches(self):
        malformed = SimpleUploadedFile(
            'malformed.csv', b'student_id,course_code\n"broken', content_type='text/csv'
        )
        with self.assertRaisesMessage(ValueError, 'Could not parse CSV file.'):
            import_csv(malformed, 'attendance', self.admin.username, self.admin)
        malformed_log = DataImportLog.objects.get(filename='malformed.csv')
        self.assertEqual(malformed_log.status, 'failed')
        self.assertTrue(AuditEntry.objects.filter(
            action='import.failed', details__import_id=malformed_log.pk,
        ).exists())

        missing_headers = SimpleUploadedFile(
            'missing.csv', b'student_id,course_code\nS200,BIO100\n', content_type='text/csv'
        )
        with self.assertRaisesMessage(ValueError, 'Missing CSV columns: attended, recorded_on, total'):
            import_csv(missing_headers, 'attendance', self.admin.username, self.admin)
        missing_log = DataImportLog.objects.get(filename='missing.csv')
        self.assertEqual(missing_log.status, 'failed')
        self.assertEqual(missing_log.notes, 'Missing CSV columns: attended, recorded_on, total')

    @patch('riskapp.views.process_import_file.delay')
    def test_import_page_displays_failed_batch_validation_note(self, enqueue_import):
        self.client.force_login(self.admin)
        session = self.client.session
        session['admin_mfa_verified'] = True
        session.save()
        upload = SimpleUploadedFile(
            'missing-headers.csv',
            b'student_id,course_code\nS200,BIO100\n',
            content_type='text/csv',
        )

        def execute_invalid_import(*args):
            try:
                return process_import_file(*args)
            except ValueError:
                return None

        enqueue_import.side_effect = execute_invalid_import
        posted = self.client.post(reverse('data_imports'), {
            'source_type': 'attendance', 'file': upload,
        })
        page = self.client.get(reverse('data_imports'))

        self.assertRedirects(posted, reverse('data_imports'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Failed')
        self.assertContains(page, 'Missing CSV columns: attended, recorded_on, total')

    def test_csv_import_accepts_assessment_assignment_and_lms_records(self):
        uploads = {
            'assessment': (
                'student_id,course_code,score,max_score,assessment_name,recorded_on\n'
                'S200,BIO100,75,100,Midterm,2026-10-01\n'
            ),
            'assignment': (
                'student_id,course_code,assignment_name,submitted,due_date,submitted_on\n'
                'S200,BIO100,Lab 1,yes,2026-10-01,2026-09-30\n'
            ),
            'lms': (
                'student_id,course_code,login_count,resource_views,activity_date\n'
                'S200,BIO100,4,12,2026-10-01\n'
            ),
        }

        for source_type, csv_text in uploads.items():
            with self.subTest(source_type=source_type):
                uploaded = SimpleUploadedFile(
                    f'{source_type}.csv',
                    csv_text.encode(),
                    content_type='text/csv',
                )
                log = import_csv(uploaded, source_type, self.admin.username, self.admin)
                self.assertEqual(log.processed_records, 1)
                self.assertEqual(log.quarantined_records, 0)
        self.assertEqual(self.student.assessment_records.get().score, 75)
        self.assertTrue(self.student.assignments.get().submitted)
        self.assertEqual(self.student.lms_activity.get().resource_views, 12)

    def test_imported_records_score_and_render_only_for_the_linked_student(self):
        learner = User.objects.create_user(username='learner-login', password='safe-pass')
        UserProfile.objects.create(user=learner, role='student', institution=self.institution)
        self.student.user = learner
        self.student.save(update_fields=['user'])
        other_learner = User.objects.create_user(username='other-learner-login', password='safe-pass')
        UserProfile.objects.create(user=other_learner, role='student', institution=self.institution)
        other_student = Student.objects.create(
            student_id='S201', name='Other Learner', email='other@example.edu',
            institution=self.institution, user=other_learner,
        )
        recorded_on = timezone.localdate().isoformat()
        uploads = {
            'attendance': (
                'student_id,course_code,attended,total,recorded_on\n'
                f'S200,BIO100,8,10,{recorded_on}\n'
                f'S201,BIO100,2,10,{recorded_on}\n'
            ),
            'assessment': (
                'student_id,course_code,score,max_score,assessment_name,recorded_on\n'
                f'S200,BIO100,75,100,My Midterm,{recorded_on}\n'
                f'S201,BIO100,10,100,Other Learner Exam,{recorded_on}\n'
            ),
            'assignment': (
                'student_id,course_code,assignment_name,submitted,due_date,submitted_on\n'
                f'S200,BIO100,My Lab,yes,{recorded_on},{recorded_on}\n'
                f'S201,BIO100,Other Learner Lab,no,{recorded_on},\n'
            ),
            'lms': (
                'student_id,course_code,login_count,resource_views,activity_date\n'
                f'S200,BIO100,4,12,{recorded_on}\n'
                f'S201,BIO100,99,99,{recorded_on}\n'
            ),
        }

        for source_type, csv_data in uploads.items():
            with self.subTest(source_type=source_type):
                upload = SimpleUploadedFile(
                    f'{source_type}.csv', csv_data.encode(), content_type='text/csv',
                )
                log = import_csv(upload, source_type, self.admin.username, self.admin)
                self.assertEqual((log.processed_records, log.quarantined_records), (2, 0))

        self.assertFalse(RiskSnapshot.objects.filter(student__in=[self.student, other_student]).exists())
        self.assertEqual(len(score_student(self.student).contributing_factors['ranked']), 4)
        self.assertEqual(len(score_student(other_student).contributing_factors['ranked']), 4)
        self.assertEqual(RiskSnapshot.objects.filter(student=self.student).count(), 1)
        self.assertEqual(RiskSnapshot.objects.filter(student=other_student).count(), 1)
        self.assertFalse(User.objects.filter(username__in=['S200', 'S201']).exists())
        self.client.force_login(learner)

        assessment_records, attendance_records, _ = _academic_record_querysets(
            visible_students(learner)
        )
        self.assertSetEqual(
            set(attendance_records.values_list('student_id', flat=True)),
            {self.student.pk},
        )
        self.assertSetEqual(
            set(assessment_records.values_list('student_id', flat=True)),
            {self.student.pk},
        )
        dashboard = self.client.get(reverse('dashboard'))
        other_profile = self.client.get(reverse('student_detail', args=[other_student.pk]))

        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, 'My Midterm')
        self.assertContains(dashboard, 'My Lab')
        self.assertContains(dashboard, '8 / 10')
        # The middle dot separator matches the recent-activity feed.
        self.assertContains(dashboard, '4 logins · 12 resource views')
        self.assertNotContains(dashboard, 'Other Learner Exam')
        self.assertNotContains(dashboard, 'Other Learner Lab')
        self.assertNotContains(dashboard, '99 logins')
        self.assertEqual(dashboard.context['average_attendance'], 80)
        self.assertEqual(dashboard.context['student_record'], self.student)
        self.assertEqual(other_profile.status_code, 403)

    @override_settings(DEBUG=True)
    def test_seeded_demo_examples_import_using_actual_enrolled_identifiers(self):
        call_command('seed_demo', verbosity=0)
        admin = User.objects.get(username='admin_demo')
        demo_student = Student.objects.get(student_id='S-2024-101')
        self.assertEqual(demo_student.institution_id, admin.profile.institution_id)
        self.assertEqual(
            set(demo_student.enrolments.values_list('course__code', flat=True)),
            {'CSE101', 'CSE205', 'CSE210', 'CSE220'},
        )
        self.client.force_login(admin)
        session = self.client.session
        session['admin_mfa_verified'] = True
        session.save()

        for source_type in ('attendance', 'assessment', 'assignment', 'lms'):
            with self.subTest(source_type=source_type):
                response = self.client.get(reverse('data_import_example', args=[source_type]))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response['Content-Type'], 'text/csv; charset=utf-8')
                self.assertIn(b'S-2024-101,CSE101', response.content)
                self.assertRegex(response.content.decode(), r'\d{2}-\d{2}-\d{4}')
                upload = SimpleUploadedFile(
                    f'{source_type}-example.csv', response.content, content_type='text/csv'
                )
                log = import_csv(upload, source_type, admin.username, admin)
                self.assertEqual(log.status, 'success')
                self.assertEqual((log.processed_records, log.quarantined_records), (1, 0))

    @override_settings(DEBUG=True)
    def test_corrected_demo_attendance_csv_imports_both_seeded_enrollments(self):
        call_command('seed_demo', verbosity=0)
        admin = User.objects.get(username='admin_demo')
        csv_data = (
            'student_id,course_code,attended,total,recorded_on\n'
            'S-2024-101,CSE101,18,20,2026-10-20\n'
            'S-2024-101,CSE205,15,20,2026-10-21\n'
        )
        upload = SimpleUploadedFile(
            'corrected-attendance.csv', csv_data.encode(), content_type='text/csv'
        )

        log = import_csv(upload, 'attendance', admin.username, admin)

        self.assertEqual(log.status, 'success')
        self.assertEqual((log.processed_records, log.quarantined_records), (2, 0))
        student = Student.objects.get(student_id='S-2024-101')
        percentages = list(
            student.attendance_records.filter(
                recorded_on__in=['2026-10-20', '2026-10-21'],
            )
            .order_by('recorded_on')
            .values_list('percentage', flat=True)
        )
        self.assertEqual(percentages, [90.0, 75.0])

    def test_non_admin_cannot_download_institution_import_examples(self):
        learner = User.objects.create_user(username='import-example-learner', password='safe-pass')
        UserProfile.objects.create(user=learner, role='student', institution=self.institution)
        self.client.force_login(learner)

        response = self.client.get(reverse('data_import_example', args=['attendance']))

        self.assertEqual(response.status_code, 403)

    def test_text_source_fields_cannot_be_blank_and_failed_rows_remain_quarantined(self):
        uploads = {
            'assessment': (
                'student_id,course_code,score,max_score,assessment_name,recorded_on\n'
                'S200,BIO100,75,100,,2026-10-01\n'
            ),
            'assignment': (
                'student_id,course_code,assignment_name,submitted,due_date,submitted_on\n'
                'S200,BIO100,,yes,2026-10-01,\n'
            ),
        }
        for source_type, csv_data in uploads.items():
            with self.subTest(source_type=source_type):
                upload = SimpleUploadedFile(
                    f'{source_type}-blank.csv', csv_data.encode(), content_type='text/csv'
                )
                log = import_csv(upload, source_type, self.admin.username, self.admin)
                self.assertEqual((log.processed_records, log.quarantined_records), (0, 1))
                self.assertIn('is required', log.quarantined_rows.get().error_message)

    def test_student_scope_does_not_cross_institution(self):
        first_user = User.objects.create_user(username='learner-one', password='safe-pass')
        second_tenant = Institution.objects.create(name='West Campus')
        second_user = User.objects.create_user(username='learner-two', password='safe-pass')
        UserProfile.objects.create(user=first_user, role='student', institution=self.institution)
        UserProfile.objects.create(user=second_user, role='student', institution=second_tenant)
        self.student.user = first_user
        self.student.save(update_fields=['user'])
        foreign_student = Student.objects.create(
            student_id='S300', name='Foreign learner', email='foreign@example.edu',
            institution=second_tenant, user=second_user,
        )
        self.client.force_login(first_user)
        response = self.client.get(reverse('student_detail', args=[foreign_student.pk]))
        self.assertEqual(response.status_code, 403)

    def test_csv_import_cannot_resolve_another_tenant_student(self):
        foreign_institution = Institution.objects.create(name='East Campus')
        foreign_student = Student.objects.create(
            student_id='S400', name='Other learner', email='other@example.edu',
            institution=foreign_institution,
        )
        csv_data = (
            'student_id,course_code,attended,total,recorded_on\n'
            f'{foreign_student.student_id},BIO100,8,10,2026-10-01\n'
        )
        uploaded = SimpleUploadedFile('attendance.csv', csv_data.encode(), content_type='text/csv')
        log = import_csv(uploaded, 'attendance', self.admin.username, self.admin)
        self.assertEqual(log.processed_records, 0)
        self.assertEqual(log.quarantined_records, 1)
        self.assertFalse(foreign_student.attendance_records.exists())

    def test_csv_import_cannot_resolve_another_tenant_course(self):
        foreign_institution = Institution.objects.create(name='West Course Campus')
        foreign_course = Course.objects.create(
            code='BIO200', name='Foreign Biology', institution=foreign_institution,
        )
        csv_data = (
            'student_id,course_code,attended,total,recorded_on\n'
            f'{self.student.student_id},{foreign_course.code},8,10,2026-10-01\n'
        )
        uploaded = SimpleUploadedFile('attendance.csv', csv_data.encode(), content_type='text/csv')

        log = import_csv(uploaded, 'attendance', self.admin.username, self.admin)

        self.assertEqual((log.processed_records, log.quarantined_records), (0, 1))
        self.assertEqual(log.quarantined_rows.get().error_message, 'Unknown course_code in your institution.')
        self.assertFalse(AttendanceRecord.objects.filter(course=foreign_course).exists())


class MentorAndApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='mentor-api', password='safe-pass', email='mentor@example.edu')
        UserProfile.objects.create(user=self.user, role='mentor')
        self.mentor = FacultyMentor.objects.create(
            user=self.user, name='Assigned mentor', email='mentor@example.edu', department='CSE'
        )
        self.student = Student.objects.create(
            student_id='API-1', name='API Student', email='api@example.edu', mentor=self.mentor
        )
        self.model = RiskModelVersion.objects.create(
            version_name='api-model', is_active=True, attendance_weight=1.0,
            assessment_weight=0.0, assignment_weight=0.0, lms_weight=0.0,
            medium_threshold=40, high_threshold=70,
        )
        snapshot = RiskSnapshot.objects.create(
            student=self.student, model_version=self.model, band='watch', score=60,
            contributing_factors={'ranked': []},
        )
        self.alert = Alert.objects.create(
            student=self.student, mentor=self.mentor, risk_snapshot=snapshot,
            message='Support alert',
            breach_at=timezone.now() + timedelta(hours=24),
        )
        self.client.force_login(self.user)

    def test_mentor_can_acknowledge_only_assigned_alert(self):
        response = self.client.post(reverse('acknowledge_alert', args=[self.alert.pk]))
        self.alert.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.alert.status, Alert.STATUS_ACKNOWLEDGED)
        self.assertIsNotNone(self.alert.acknowledged_at)

    def test_mentor_alert_drawer_is_scoped_and_contains_support_details(self):
        response = self.client.get(
            reverse('mentor_alert_drawer', args=[self.alert.pk]),
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Leading factors')
        self.assertContains(response, 'Log an intervention')
        self.assertContains(response, reverse('flag_false_positive', args=[self.alert.pk]))

        other_user = User.objects.create_user(username='other-drawer-mentor', password='safe-pass')
        other_mentor = FacultyMentor.objects.create(
            user=other_user, name='Other mentor', email='other-drawer@example.edu'
        )
        other_student = Student.objects.create(
            student_id='DRAWER-OTHER',
            name='Other student',
            email='other-drawer-student@example.edu',
            mentor=other_mentor,
        )
        other_snapshot = RiskSnapshot.objects.create(
            student=other_student,
            model_version=self.model,
            band=RiskSnapshot.RISK_WATCH,
            score=60,
        )
        other_alert = Alert.objects.create(
            student=other_student,
            mentor=other_mentor,
            risk_snapshot=other_snapshot,
            message='Private alert',
        )
        self.assertEqual(
            self.client.get(reverse('mentor_alert_drawer', args=[other_alert.pk])).status_code,
            404,
        )

    def test_mentor_can_flag_only_an_assigned_alert_as_a_false_positive(self):
        flagged = self.client.post(reverse('flag_false_positive', args=[self.alert.pk]))

        self.assertRedirects(flagged, reverse('mentor_inbox'))
        self.alert.refresh_from_db()
        self.assertEqual(self.alert.status, Alert.STATUS_RESOLVED)
        self.assertIsNotNone(self.alert.false_positive_flagged_at)
        self.assertEqual(self.alert.false_positive_flagged_by, self.user)
        self.assertIsNotNone(self.alert.resolved_at)
        self.assertTrue(AuditEntry.objects.filter(action='alert.flagged_false_positive').exists())

        other_user = User.objects.create_user(username='other-false-positive-mentor', password='safe-pass')
        UserProfile.objects.create(user=other_user, role='mentor')
        other_mentor = FacultyMentor.objects.create(
            user=other_user, name='Other mentor', email='other-false-positive@example.edu'
        )
        other_student = Student.objects.create(
            student_id='FALSE-POSITIVE-OTHER',
            name='Other student',
            email='other-false-positive-student@example.edu',
            mentor=other_mentor,
        )
        other_snapshot = RiskSnapshot.objects.create(
            student=other_student,
            model_version=self.model,
            band=RiskSnapshot.RISK_WATCH,
            score=60,
        )
        other_alert = Alert.objects.create(
            student=other_student,
            mentor=other_mentor,
            risk_snapshot=other_snapshot,
            message='Another mentor alert',
        )

        hidden_alert = self.client.post(reverse('flag_false_positive', args=[other_alert.pk]))

        self.assertEqual(hidden_alert.status_code, 404)
        other_alert.refresh_from_db()
        self.assertEqual(other_alert.status, Alert.STATUS_PENDING)
        self.assertIsNone(other_alert.false_positive_flagged_at)

    def test_mentor_can_undo_bulk_acknowledgement_without_overwriting_other_changes(self):
        acknowledged = self.client.post(
            reverse('acknowledge_alerts'),
            {'alert_ids': [self.alert.pk]},
        )
        self.assertRedirects(acknowledged, reverse('mentor_inbox'))
        self.alert.refresh_from_db()
        self.assertEqual(self.alert.status, Alert.STATUS_ACKNOWLEDGED)
        self.assertIsNotNone(self.alert.acknowledged_at)

        undone = self.client.post(reverse('undo_bulk_acknowledgements'))

        self.assertRedirects(undone, reverse('mentor_inbox'))
        self.alert.refresh_from_db()
        self.assertEqual(self.alert.status, Alert.STATUS_PENDING)
        self.assertIsNone(self.alert.acknowledged_at)
        self.assertTrue(
            AuditEntry.objects.filter(action='alerts.bulk_acknowledgement_undone').exists()
        )

    def test_mentor_inbox_filters_by_status_band_review_state_and_student(self):
        snapshot = RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            band=RiskSnapshot.RISK_HIGH,
            score=90,
            score_date=timezone.localdate() - timedelta(days=1),
            contributing_factors={'ranked': []},
        )
        flagged_alert = Alert.objects.create(
            student=self.student,
            mentor=self.mentor,
            risk_snapshot=snapshot,
            message='Flagged support signal',
            status=Alert.STATUS_ESCALATED,
            false_positive_flagged_at=timezone.now(),
        )

        response = self.client.get(reverse('mentor_inbox'), {
            'status': Alert.STATUS_ESCALATED,
            'band': RiskSnapshot.RISK_HIGH,
            'false_positive': 'flagged',
            'q': 'API-1',
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context['alerts']), [flagged_alert])
        self.assertContains(response, 'data-alert-view="table"')
        self.assertContains(response, 'data-alert-view="cards"')
        self.assertContains(response, 'Alert snapshot band')
        self.assertContains(response, 'the mentee’s current band may differ')
        self.assertContains(response, 'Details')
        self.assertEqual(
            self.client.get(reverse('mentor_inbox'), {'status': 'invalid'}).status_code,
            400,
        )
        self.assertEqual(
            self.client.get(reverse('mentor_inbox'), {'band': 'invalid'}).status_code,
            400,
        )

    def test_mentor_inbox_paginates_alerts_without_losing_filter_state(self):
        snapshots = RiskSnapshot.objects.bulk_create([
            RiskSnapshot(
                student=self.student,
                model_version=self.model,
                band=RiskSnapshot.RISK_WATCH,
                score=60,
                score_date=timezone.localdate() - timedelta(days=index + 1),
                contributing_factors={'ranked': []},
            )
            for index in range(25)
        ])
        Alert.objects.bulk_create([
            Alert(
                student=self.student,
                mentor=self.mentor,
                risk_snapshot=snapshot,
                message=f'Support alert {index}',
            )
            for index, snapshot in enumerate(snapshots)
        ])

        first_page = self.client.get(reverse('mentor_inbox'), {
            'status': Alert.STATUS_PENDING,
            'q': 'API',
        })
        second_page = self.client.get(reverse('mentor_inbox'), {
            'status': Alert.STATUS_PENDING,
            'q': 'API',
            'page': 2,
        })

        self.assertEqual(first_page.context['page_obj'].paginator.count, 26)
        self.assertContains(first_page, 'Page 1 of 2')
        self.assertContains(first_page, 'status=pending')
        self.assertEqual(second_page.context['page_obj'].number, 2)
        self.assertEqual(len(second_page.context['alerts']), 1)
        self.assertEqual(
            self.client.get(reverse('mentor_inbox'), {'false_positive': 'invalid'}).status_code,
            400,
        )

    def test_mentor_can_bulk_resolve_only_selected_owned_alerts(self):
        other_mentor_user = User.objects.create_user(
            username='resolve-other-mentor', password='safe-pass'
        )
        other_mentor = FacultyMentor.objects.create(
            user=other_mentor_user,
            name='Other mentor',
            email='resolve-other@example.edu',
        )
        other_student = Student.objects.create(
            student_id='RESOLVE-OTHER',
            name='Other mentee',
            email='resolve-other-student@example.edu',
            mentor=other_mentor,
        )
        other_snapshot = RiskSnapshot.objects.create(
            student=other_student,
            model_version=self.alert.risk_snapshot.model_version,
            band=RiskSnapshot.RISK_WATCH,
            score=60,
        )
        other_alert = Alert.objects.create(
            student=other_student,
            mentor=other_mentor,
            risk_snapshot=other_snapshot,
            message='Another mentor alert',
        )
        response = self.client.post(reverse('resolve_alerts'), {
            'alert_ids': [self.alert.pk, other_alert.pk],
        })

        self.assertRedirects(response, reverse('mentor_inbox'))
        self.alert.refresh_from_db()
        other_alert.refresh_from_db()
        self.assertEqual(self.alert.status, Alert.STATUS_RESOLVED)
        self.assertIsNotNone(self.alert.resolved_at)
        self.assertEqual(other_alert.status, Alert.STATUS_PENDING)
        self.assertTrue(AuditEntry.objects.filter(action='alerts.bulk_resolved').exists())

    def test_mentor_can_acknowledge_alert_through_api(self):
        response = self.client.post(reverse('api_acknowledge_alert', args=[self.alert.pk]))
        self.alert.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], Alert.STATUS_ACKNOWLEDGED)
        self.assertIsNotNone(self.alert.acknowledged_at)

    def test_mentor_can_create_intervention_through_api(self):
        primary_mentor = FacultyMentor.objects.create(
            name='Primary mentor',
            email='primary-mentor@example.edu',
        )
        self.student.mentor = primary_mentor
        self.student.save(update_fields=['mentor'])
        MentorAssignment.objects.create(
            student=self.student,
            mentor=self.mentor,
            active=True,
        )
        due_at = (timezone.now() + timedelta(days=2)).isoformat()
        response = self.client.post(
            reverse('api_interventions'),
            data={
                'student_id': self.student.pk,
                'summary': 'Discussed study support.',
                'action_type': 'meeting',
                'follow_up_due_at': due_at,
            },
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 201)
        intervention = self.student.interventions.get()
        self.assertEqual(intervention.mentor, self.mentor)
        self.assertEqual(intervention.action_type, 'meeting')
        self.assertEqual(intervention.summary, 'Discussed study support.')
        self.assertIsNotNone(intervention.follow_up_due_at)

    def test_mentor_can_save_intervention_from_htmx_alert_drawer(self):
        response = self.client.post(
            reverse('record_intervention', args=[self.student.pk]),
            {
                'alert_id': self.alert.pk,
                'action_type': 'mentoring',
                'summary': 'Discussed a practical study plan.',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Discussed a practical study plan.')
        self.assertEqual(
            Intervention.objects.filter(
                student=self.student,
                summary='Discussed a practical study plan.',
            ).count(),
            1,
        )
        self.assertTrue(AuditEntry.objects.filter(action='intervention.created').exists())

    def test_intervention_api_rejects_invalid_json_and_unassigned_student(self):
        invalid_json = self.client.post(
            reverse('api_interventions'), data='{bad json', content_type='application/json'
        )
        self.assertEqual(invalid_json.status_code, 400)
        invalid_action_type = self.client.post(
            reverse('api_interventions'),
            data={
                'student_id': self.student.pk,
                'summary': 'Support action with an invalid type.',
                'action_type': 'unrecognized-action',
            },
            content_type='application/json',
        )
        self.assertEqual(invalid_action_type.status_code, 400)
        self.assertFalse(self.student.interventions.exists())
        other_student = Student.objects.create(
            student_id='API-2', name='Unassigned student', email='other@example.edu'
        )
        forbidden = self.client.post(
            reverse('api_interventions'),
            data={'student_id': other_student.pk, 'summary': 'Not authorized.'},
            content_type='application/json',
        )
        self.assertEqual(forbidden.status_code, 403)
        self.assertFalse(other_student.interventions.exists())

    def test_mentor_can_bulk_acknowledge_only_selected_owned_alerts(self):
        other_mentor_user = User.objects.create_user(
            username='other-mentor', password='safe-pass', email='other-mentor@example.edu'
        )
        UserProfile.objects.create(user=other_mentor_user, role='mentor')
        other_mentor = FacultyMentor.objects.create(
            user=other_mentor_user, name='Other mentor', email='other-mentor@example.edu'
        )
        other_student = Student.objects.create(
            student_id='API-3', name='Other mentee', email='other-mentee@example.edu',
            mentor=other_mentor,
        )
        other_snapshot = RiskSnapshot.objects.create(
            student=other_student,
            model_version=self.alert.risk_snapshot.model_version,
            band=RiskSnapshot.RISK_WATCH,
            score=60,
        )
        other_alert = Alert.objects.create(
            student=other_student,
            mentor=other_mentor,
            risk_snapshot=other_snapshot,
            message='A different mentor’s alert.',
        )

        response = self.client.post(reverse('acknowledge_alerts'), {
            'alert_ids': [self.alert.pk, other_alert.pk],
        })

        self.assertRedirects(response, reverse('mentor_inbox'))
        self.alert.refresh_from_db()
        other_alert.refresh_from_db()
        self.assertEqual(self.alert.status, Alert.STATUS_ACKNOWLEDGED)
        self.assertEqual(other_alert.status, Alert.STATUS_PENDING)

    def test_alert_api_is_paginated_and_rejects_bad_pagination(self):
        response = self.client.get(reverse('api_alerts'), {'page': 1, 'page_size': 1})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['pagination']['total'], 1)
        invalid = self.client.get(reverse('api_alerts'), {'page': 'bad'})
        self.assertEqual(invalid.status_code, 400)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_alert_notification_obeys_user_preferences_and_is_idempotent(self):
        NotificationPreference.objects.create(
            user=self.user, email_enabled=True, digest_frequency='immediate'
        )
        result = send_alert_notifications.apply()
        self.alert.refresh_from_db()
        self.assertEqual(result.get(), {'emails_sent': 1})
        self.assertIsNotNone(self.alert.notification_sent_at)
        self.assertEqual(send_alert_notifications.apply().get(), {'emails_sent': 0})

    def test_alert_notifications_skip_inactive_mentor_accounts(self):
        self.user.is_active = False
        self.user.save(update_fields=['is_active'])
        self.assertEqual(send_alert_notifications.apply().get(), {'emails_sent': 0})
        self.alert.refresh_from_db()
        self.assertIsNone(self.alert.notification_sent_at)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_overdue_alert_escalation_notifies_department_head_in_app_and_email(self):
        hod_user = User.objects.create_user(
            username='department-head', password='safe-pass', email='hod@example.edu'
        )
        UserProfile.objects.create(
            user=hod_user, role='hod', department='CSE',
        )
        self.alert.breach_at = timezone.now() - timedelta(minutes=1)
        self.alert.save(update_fields=['breach_at'])

        result = escalate_overdue_alerts.apply()

        self.alert.refresh_from_db()
        self.assertEqual(result.get()['escalated'], 1)
        self.assertEqual(self.alert.status, Alert.STATUS_ESCALATED)
        notice = Notification.objects.get(user=hod_user, alert=self.alert)
        self.assertEqual(notice.kind, 'escalation')
        hod_message = Message.objects.get(
            recipient=hod_user,
            category='escalated_cases',
            group_key=f'unacknowledged-alert-{self.alert.pk}',
        )
        self.assertTrue(hod_message.is_mandatory)
        audit_count = AuditEntry.objects.filter(action='alert.escalated').count()

        repeated_result = escalate_overdue_alerts.apply()

        self.assertEqual(repeated_result.get(), {'escalated': 0, 'emails_sent': 0})
        self.assertEqual(
            Notification.objects.filter(user=hod_user, alert=self.alert).count(),
            1,
        )
        self.assertEqual(
            AuditEntry.objects.filter(action='alert.escalated').count(),
            audit_count,
        )

    def test_intervention_effectiveness_uses_band_improvement_not_score_reduction(self):
        now = timezone.now()
        RiskSnapshot.objects.create(
            student=self.student,
            model_version=self.model,
            band=RiskSnapshot.RISK_ELEVATED,
            score=50,
            score_date=timezone.localdate() - timedelta(days=2),
            computed_at=now - timedelta(days=2),
            contributing_factors={'ranked': []},
        )
        Intervention.objects.create(
            student=self.student,
            mentor=self.mentor,
            summary='Study-support meeting',
            created_at=now - timedelta(days=1),
            followed_up_at=now - timedelta(hours=1),
            outcome='Agreed on weekly study sessions',
        )

        response = self.client.get(reverse('analytics'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['outcome_metrics']['evaluable'], 1)
        self.assertEqual(response.context['outcome_metrics']['improved'], 1)
        self.assertEqual(response.context['outcome_metrics']['average_risk_reduction'], -10)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_due_follow_up_creates_in_app_reminder(self):
        intervention = Intervention.objects.create(
            student=self.student,
            mentor=self.mentor,
            summary='Study-support meeting',
            follow_up_due_at=timezone.now() - timedelta(minutes=1),
        )
        completed_without_timestamp = Intervention.objects.create(
            student=self.student,
            mentor=self.mentor,
            summary='Completed follow-up must not be reminded.',
            status=Intervention.STATUS_COMPLETED,
            follow_up_due_at=timezone.now() - timedelta(minutes=1),
        )

        result = send_follow_up_reminders.apply()

        self.assertEqual(result.get()['reminders_sent'], 1)
        self.assertTrue(
            Notification.objects.filter(
                user=self.user, intervention=intervention, kind='follow_up'
            ).exists()
        )
        self.assertFalse(
            Notification.objects.filter(
                user=self.user,
                intervention=completed_without_timestamp,
                kind='follow_up',
            ).exists()
        )
