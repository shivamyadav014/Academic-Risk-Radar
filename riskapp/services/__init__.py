from __future__ import annotations

import math
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Avg, Count, ExpressionWrapper, F, FloatField, Q, Sum, Window
from django.db.models.functions import RowNumber
from django.utils import timezone

from alerts.models import Alert
from governance.models import AuditEntry
from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    LmsActivity,
)
from profiles.models import FacultyMentor, Student, UserProfile
from scoring.models import RiskModelVersion, RiskSnapshot

from ..models import (
    Message,
    Notification,
)
from ..request_context import current_request_ip
from ..risk_engine import detect_deterioration, score_risk

LMS_EXPECTED_MONTHLY_ACTIVITY = 20
SCORING_BATCH_SIZE = 500
ATTENDANCE_FOLLOW_UP_THRESHOLD = 75.0


def create_in_app_notification(
    user, kind: str, title: str, message: str, *, alert=None, intervention=None,
    mentor_chat_request=None, inbox_message=None,
) -> Notification | None:
    if user is None:
        return None
    notification, _ = Notification.objects.get_or_create(
        user=user,
        kind=kind,
        alert=alert,
        intervention=intervention,
        mentor_chat_request=mentor_chat_request,
        inbox_message=inbox_message,
        defaults={'title': title, 'message': message},
    )
    return notification


def notify_low_attendance_students(student_ids: set[int]) -> int:
    if not student_ids:
        return 0

    from django.contrib.contenttypes.models import ContentType

    from ..inbox import _create_inbox_message

    attendance_totals = AttendanceRecord.objects.filter(
        student_id__in=student_ids,
    ).values('student_id').annotate(
        attended=Sum('attended'),
        total=Sum('total'),
    )
    attendance_by_student = {
        row['student_id']: row
        for row in attendance_totals
        if row['total']
    }
    students = Student.objects.filter(pk__in=attendance_by_student).select_related(
        'mentor__user',
    )
    student_content_type = ContentType.objects.get_for_model(Student)
    notified = 0

    for student in students:
        totals = attendance_by_student[student.pk]
        percentage = totals['attended'] * 100.0 / totals['total']
        mentor_user = student.mentor.user if student.mentor_id else None
        if percentage >= ATTENDANCE_FOLLOW_UP_THRESHOLD:
            if mentor_user is not None:
                message = Message.objects.filter(
                    recipient=mentor_user,
                    category='support_flags',
                    related_content_type=student_content_type,
                    related_object_id=str(student.pk),
                    group_key=f'attendance-follow-up-{student.pk}',
                ).first()
                if message and message.action_state != 'resolved':
                    message.action_state = 'resolved'
                    message.save(update_fields=['action_state'])
                    Notification.objects.filter(
                        user=mentor_user,
                        kind='attendance_follow_up',
                        inbox_message=message,
                        read_at__isnull=True,
                    ).update(read_at=timezone.now())
            continue

        if mentor_user is None or not mentor_user.is_active:
            continue

        group_key = f'attendance-follow-up-{student.pk}'
        body = (
            f'{student.name} currently has {percentage:.1f}% attendance, below the '
            f'{ATTENDANCE_FOLLOW_UP_THRESHOLD:.0f}% follow-up threshold. '
            'Please check in and offer support.'
        )
        message = Message.objects.filter(
            recipient=mentor_user,
            category='support_flags',
            related_content_type=student_content_type,
            related_object_id=str(student.pk),
            group_key=group_key,
        ).first()
        new_activity = False
        if message is None:
            message = _create_inbox_message(
                mentor_user,
                None,
                'support_flags',
                'Attendance follow-up needed',
                body,
                related=student,
                group_key=group_key,
                institution_id=student.institution_id,
            )
            new_activity = True
            notified += 1
        elif message.action_state == 'resolved':
            message.subject = 'Attendance follow-up needed'
            message.body = body
            message.created_at = timezone.now()
            message.read_at = None
            message.action_state = ''
            message.acknowledged_at = None
            message.save(update_fields=[
                'subject', 'body', 'created_at', 'read_at', 'action_state', 'acknowledged_at',
            ])
            new_activity = True
            notified += 1
        else:
            message.body = body
            message.save(update_fields=['body'])

        notification = create_in_app_notification(
            mentor_user,
            'attendance_follow_up',
            'Attendance needs a follow-up',
            'An assigned student’s attendance is below the follow-up threshold. Open the support flag.',
            inbox_message=message,
        )
        if notification is not None and new_activity:
            notification.read_at = None
            notification.created_at = message.created_at
            notification.save(update_fields=['read_at', 'created_at'])

    return notified


def auto_assign_unassigned_mentors(institution_id: int | None) -> list[tuple[int, int]]:
    if institution_id is None:
        return []

    mentors = list(
        FacultyMentor.objects.select_for_update().filter(
            institution_id=institution_id,
            user__is_active=True,
            user__profile__role='mentor',
            user__profile__institution_id=institution_id,
        ).order_by('pk')
    )
    mentors_by_department: dict[str, list[FacultyMentor]] = {}
    for mentor in mentors:
        department = mentor.department.strip().casefold()
        if department:
            mentors_by_department.setdefault(department, []).append(mentor)
    if not mentors_by_department:
        return []

    students = list(
        Student.objects.select_for_update().filter(
            institution_id=institution_id,
            mentor__isnull=True,
        ).exclude(department='').order_by('pk')
    )
    if not students:
        return []

    mentor_ids = [mentor.pk for group in mentors_by_department.values() for mentor in group]
    assignments_per_mentor = {
        row['mentor_id']: row['count']
        for row in Student.objects.filter(mentor_id__in=mentor_ids)
        .values('mentor_id')
        .annotate(count=Count('pk'))
    }
    assignments = []
    students_to_update = []
    for student in students:
        eligible_mentors = mentors_by_department.get(student.department.strip().casefold(), [])
        if not eligible_mentors:
            continue
        mentor = min(
            eligible_mentors,
            key=lambda candidate: (assignments_per_mentor.get(candidate.pk, 0), candidate.pk),
        )
        student.mentor = mentor
        students_to_update.append(student)
        assignments_per_mentor[mentor.pk] = assignments_per_mentor.get(mentor.pk, 0) + 1
        assignments.append((student.pk, mentor.pk))
    if students_to_update:
        Student.objects.bulk_update(students_to_update, ['mentor'], batch_size=SCORING_BATCH_SIZE)
    return assignments


def active_risk_model(institution_id=None) -> RiskModelVersion:
    models = RiskModelVersion.objects.filter(is_active=True)
    if institution_id is None:
        model = models.filter(institution__isnull=True).order_by('-effective_from').first()
    else:
        model = models.filter(institution_id=institution_id).order_by('-effective_from').first()
        if model is None:
            model = models.filter(institution__isnull=True).order_by('-effective_from').first()
    if model:
        return model
    version_name = 'v1-default' if institution_id is None else f'v1-default-{institution_id}'
    model, _ = RiskModelVersion.objects.get_or_create(
        version_name=version_name,
        institution_id=institution_id,
        defaults={
            'attendance_weight': 0.35,
            'assessment_weight': 0.35,
            'assignment_weight': 0.20,
            'lms_weight': 0.10,
            'low_threshold': 35.0,
            'medium_threshold': 55.0,
            'high_threshold': 75.0,
            'sudden_drop_k': 3.0,
            'is_active': True,
        },
    )
    if not model.is_active:
        model.is_active = True
        model.save(update_fields=['is_active'])
    return model


def _source_averages(student: Student, start, end) -> dict[str, Any]:
    attendance = student.attendance_records.all()
    assessment = student.assessment_records.all()
    assignments = student.assignments.all()
    lms = student.lms_activity.all()
    windowed = [
        (attendance, 'recorded_on'),
        (assessment, 'recorded_on'),
        (assignments, 'due_date'),
        (lms, 'activity_date'),
    ]

    def in_window(queryset, field, lower, upper):
        if lower is not None and upper is not None:
            return queryset.filter(**{f'{field}__gte': lower, f'{field}__lt': upper})
        return queryset

    recent = []
    baseline = []
    if start is None:
        baseline_start = timezone.localdate() - timedelta(days=60)
        baseline_end = timezone.localdate() - timedelta(days=30)
    else:
        baseline_start, baseline_end = start - timedelta(days=30), start
    for queryset, field in windowed:
        recent.append(in_window(queryset, field, start, end))
        baseline.append(in_window(queryset, field, baseline_start, baseline_end))

    recent_attendance = recent[0].aggregate(value=Avg('percentage'), count=Count('id'))
    recent_assessment = recent[1].aggregate(
        value=Avg(
            ExpressionWrapper(
                F('score') * 100.0 / F('max_score'),
                output_field=FloatField(),
            )
        ),
        count=Count('id'),
    )
    recent_assignments = recent[2].aggregate(
        submitted=Count('id', filter=Q(submitted=True)), count=Count('id')
    )
    recent_lms = recent[3].aggregate(value=Sum('login_count') + Sum('resource_views'), count=Count('id'))

    baseline_attendance = baseline[0].aggregate(value=Avg('percentage'), count=Count('id'))
    baseline_assessment = baseline[1].aggregate(
        value=Avg(
            ExpressionWrapper(
                F('score') * 100.0 / F('max_score'),
                output_field=FloatField(),
            )
        ),
        count=Count('id'),
    )
    baseline_assignments = baseline[2].aggregate(
        submitted=Count('id', filter=Q(submitted=True)), count=Count('id')
    )
    baseline_lms = baseline[3].aggregate(value=Sum('login_count') + Sum('resource_views'), count=Count('id'))
    recent_metrics = {
        'attendance': recent_attendance,
        'assessment': recent_assessment,
        'assignment': recent_assignments,
        'lms_activity': recent_lms,
    }
    baseline_metrics = {
        'attendance': baseline_attendance,
        'assessment': baseline_assessment,
        'assignment': baseline_assignments,
        'lms_activity': baseline_lms,
    }
    return {'recent': recent_metrics, 'baseline': baseline_metrics}


def _metric_values(data: dict[str, Any]) -> tuple[dict[str, float], dict[str, float]]:
    values: dict[str, float] = {}
    coverage: dict[str, float] = {}
    for name in ('attendance', 'assessment', 'assignment', 'lms_activity'):
        entry = data[name]
        if not entry['count']:
            continue
        coverage[name] = float(entry['count'])
        if name == 'assignment':
            values[name] = float(entry['submitted']) / entry['count']
        elif name == 'lms_activity':
            values[name] = min(
                float(entry['value'] or 0) / LMS_EXPECTED_MONTHLY_ACTIVITY, 1.0
            )
        else:
            values[name] = max(0.0, min(100.0, float(entry['value'] or 0)))
    return values, coverage


def compute_risk_score(
    student,
    attendance_percentage,
    assessment_average,
    assignment_rate,
    lms_activity,
    model: RiskModelVersion | None = None,
) -> dict[str, object]:
    model = model or active_risk_model(student.institution_id)
    weights = {
        'attendance': model.attendance_weight,
        'assessment': model.assessment_weight,
        'assignment': model.assignment_weight,
        'lms_activity': model.lms_weight,
    }
    result = score_risk(
        attendance_percentage=attendance_percentage,
        assessment_percentage=assessment_average,
        assignment_rate=assignment_rate,
        lms_activity_rate=lms_activity,
        weights=weights,
        medium_threshold=model.medium_threshold,
        high_threshold=model.high_threshold,
        low_threshold=model.low_threshold,
    )
    return result


def _trend_factors(window_data: dict[str, Any]) -> dict[str, dict[str, object]]:
    recent, _ = _metric_values(window_data['recent'])
    baseline, _ = _metric_values(window_data['baseline'])
    factors = {}
    for name, current_value in recent.items():
        old_value = baseline.get(name)
        if old_value is None:
            continue
        deterioration = detect_deterioration(current_value, old_value)
        if deterioration:
            factors[name] = deterioration
    return factors


def _explain_factors(result, values, coverage, source_refs_by_name):
    sources = {
        'attendance': ('AttendanceRecord', 'percentage'),
        'assessment': ('AssessmentRecord', 'score / max_score'),
        'assignment': ('AssignmentSubmission', 'submitted / due assignments'),
        'lms_activity': ('LmsActivity', 'login_count + resource_views'),
    }
    for factor in result['factors']:
        name = factor['name']
        source_model, source_field = sources[name]
        factor['source'] = {'model': source_model, 'field': source_field}
        factor['source_record_count'] = int(coverage[name])
        factor['source_refs'] = source_refs_by_name.get(name, [])
        observed = values[name]
        factor['observed_value'] = round(
            observed * 100 if name in {'assignment', 'lms_activity'} else observed, 2
        )
        factor['observed_unit'] = 'reference percent' if name == 'lms_activity' else 'percent'
    return result['factors']


def _source_record_refs(model, date_field, student_ids, recent_start, recent_end, aggregates):
    """Return at most five scoring-window source record identifiers per student."""
    students_with_records = {
        student_id
        for student_id, record in aggregates.items()
        if record.get('recent_count')
    }
    if not students_with_records:
        return {}

    recent_students = {
        student_id
        for student_id, record in aggregates.items()
        if record.get('recent_count')
    }
    conditions = Q(
        student_id__in=recent_students,
        **{
            f'{date_field}__gte': recent_start,
            f'{date_field}__lt': recent_end,
        },
    )
    if model is AttendanceRecord:
        conditions &= Q(total__gt=0)
    elif model is AssessmentRecord:
        conditions &= Q(max_score__gt=0)

    references = {}
    rows = model.objects.filter(
        student_id__in=student_ids,
    ).filter(conditions).annotate(
        reference_rank=Window(
            expression=RowNumber(),
            partition_by=[F('student_id')],
            order_by=[F(date_field).desc(nulls_last=True), F('pk').desc()],
        ),
    ).filter(
        reference_rank__lte=5,
    ).order_by(
        'student_id', 'reference_rank',
    ).values_list('student_id', 'pk')
    for student_id, record_id in rows:
        references.setdefault(student_id, []).append(
            f'{model._meta.label}:{record_id}'
        )
    return references


def score_student(student: Student, model: RiskModelVersion | None = None) -> RiskSnapshot:
    model = model or active_risk_model(student.institution_id)
    today = timezone.localdate()
    score_students(students=[student.pk], model=model)
    snapshot = RiskSnapshot.objects.filter(
        student_id=student.pk,
        model_version=model,
        score_date=today,
    ).first()
    if snapshot is None:
        raise ValueError(f'Cannot score {student.student_id}: no source records are available.')
    return snapshot


@transaction.atomic
def score_students(
    students=None,
    model: RiskModelVersion | None = None,
    run_key: str | None = None,
    *,
    allow_same_day: bool = False,
) -> dict[str, int]:
    """Score a cohort; same-day rescoring is opt-in and limited to one student."""
    now = timezone.now()
    today = timezone.localdate()
    recent_start = today - timedelta(days=29)
    recent_end = today + timedelta(days=1)
    baseline_start = recent_start - timedelta(days=30)
    roster = Student.objects.select_for_update(of=('self',)).select_related('mentor')
    if students is not None:
        roster = roster.filter(pk__in=students)
    roster_rows = list(roster.only(
        'id', 'student_id', 'name', 'mentor_id', 'mentor__user_id', 'institution_id'
    ))
    if not roster_rows:
        return {'scored': 0, 'insufficient': 0, 'skipped': 0, 'alerts': 0}
    if allow_same_day and (students is None or len(roster_rows) != 1):
        raise ValueError('Same-day rescoring requires exactly one explicitly selected student.')
    mentor_user_ids = {
        student.pk: student.mentor.user_id if student.mentor_id else None
        for student in roster_rows
    }
    requested_count = len(roster_rows)
    if model is None:
        institution_ids = {student.institution_id for student in roster_rows}
        if len(institution_ids) > 1:
            totals = {'scored': 0, 'insufficient': 0, 'skipped': 0, 'alerts': 0}
            for institution_id in institution_ids:
                result = score_students(
                    roster.filter(institution_id=institution_id),
                    model=active_risk_model(institution_id),
                    run_key=f'{run_key}:{institution_id}' if run_key else None,
                )
                for key in totals:
                    totals[key] += result[key]
            return totals
        model = active_risk_model(next(iter(institution_ids)))
    previously_scored = (
        RiskSnapshot.objects.filter(
            student_id__in=[student.pk for student in roster_rows],
            model_version=model,
            score_date=today,
        ).values_list('student_id', flat=True)
        if not allow_same_day else ()
    )
    already_scored = set(previously_scored)
    roster_rows = [student for student in roster_rows if student.pk not in already_scored]
    if not roster_rows:
        return {
            'scored': 0,
            'insufficient': 0,
            'skipped': requested_count,
            'alerts': 0,
        }
    student_ids = [student.pk for student in roster_rows]
    rolling_trends_by_student = {}
    if model.institution_id is not None:
        from trends.services import calculate_rolling_baselines, refresh_weekly_signals

        refresh_weekly_signals(
            model.institution_id,
            student_ids=set(student_ids),
            as_of=today,
        )
        rolling_trends_by_student = calculate_rolling_baselines(
            model.institution_id,
            student_ids=set(student_ids),
            sudden_drop_k=model.sudden_drop_k,
            minimum_observations=model.minimum_weekly_observations,
        )
    normalized_score = ExpressionWrapper(F('score') * 100.0 / F('max_score'), output_field=FloatField())
    attendance = {
        row['student_id']: row for row in AttendanceRecord.objects.filter(student_id__in=student_ids)
        .values('student_id').annotate(
            recent=Avg(
                'percentage',
                filter=Q(
                    recorded_on__gte=recent_start,
                    recorded_on__lt=recent_end,
                    total__gt=0,
                ),
            ),
            baseline=Avg(
                'percentage',
                filter=Q(
                    recorded_on__gte=baseline_start,
                    recorded_on__lt=recent_start,
                    total__gt=0,
                ),
            ),
            recent_count=Count(
                'id',
                filter=Q(
                    recorded_on__gte=recent_start,
                    recorded_on__lt=recent_end,
                    total__gt=0,
                ),
            ),
            recent_observation_count=Count(
                'recorded_on',
                distinct=True,
                filter=Q(
                    recorded_on__gte=recent_start,
                    recorded_on__lt=recent_end,
                    total__gt=0,
                ),
            ),
            baseline_observation_count=Count(
                'recorded_on',
                distinct=True,
                filter=Q(
                    recorded_on__gte=baseline_start,
                    recorded_on__lt=recent_start,
                    total__gt=0,
                ),
            ),
        )
    }
    assessment = {
        row['student_id']: row for row in AssessmentRecord.objects.filter(student_id__in=student_ids)
        .values('student_id').annotate(
            recent=Avg(normalized_score, filter=Q(recorded_on__gte=recent_start, recorded_on__lt=recent_end)),
            baseline=Avg(normalized_score, filter=Q(recorded_on__gte=baseline_start, recorded_on__lt=recent_start)),
            recent_count=Count('id', filter=Q(recorded_on__gte=recent_start, recorded_on__lt=recent_end)),
            recent_observation_count=Count(
                'recorded_on',
                distinct=True,
                filter=Q(recorded_on__gte=recent_start, recorded_on__lt=recent_end),
            ),
            baseline_observation_count=Count(
                'recorded_on',
                distinct=True,
                filter=Q(recorded_on__gte=baseline_start, recorded_on__lt=recent_start),
            ),
        )
    }
    assignments = {
        row['student_id']: row for row in AssignmentSubmission.objects.filter(student_id__in=student_ids)
        .values('student_id').annotate(
            recent_count=Count(
                'id', filter=Q(due_date__gte=recent_start, due_date__lt=recent_end)
            ),
            recent_submitted=Count(
                'id', filter=Q(due_date__gte=recent_start, due_date__lt=recent_end, submitted=True)
            ),
            baseline_count=Count('id', filter=Q(due_date__gte=baseline_start, due_date__lt=recent_start)),
            baseline_submitted=Count(
                'id', filter=Q(due_date__gte=baseline_start, due_date__lt=recent_start, submitted=True)
            ),
            recent_observation_count=Count(
                'due_date',
                distinct=True,
                filter=Q(due_date__gte=recent_start, due_date__lt=recent_end),
            ),
            baseline_observation_count=Count(
                'due_date',
                distinct=True,
                filter=Q(due_date__gte=baseline_start, due_date__lt=recent_start),
            ),
        )
    }
    lms = {
        row['student_id']: row for row in LmsActivity.objects.filter(student_id__in=student_ids)
        .values('student_id').annotate(
            recent=Sum(
                F('login_count') + F('resource_views'),
                filter=Q(activity_date__gte=recent_start, activity_date__lt=recent_end),
            ),
            baseline=Sum(
                F('login_count') + F('resource_views'),
                filter=Q(activity_date__gte=baseline_start, activity_date__lt=recent_start),
            ),
            recent_count=Count('id', filter=Q(activity_date__gte=recent_start, activity_date__lt=recent_end)),
            recent_observation_count=Count(
                'activity_date',
                distinct=True,
                filter=Q(activity_date__gte=recent_start, activity_date__lt=recent_end),
            ),
            baseline_observation_count=Count(
                'activity_date',
                distinct=True,
                filter=Q(activity_date__gte=baseline_start, activity_date__lt=recent_start),
            ),
        )
    }
    source_refs = {
        'attendance': _source_record_refs(
            AttendanceRecord, 'recorded_on', student_ids, recent_start, recent_end, attendance,
        ),
        'assessment': _source_record_refs(
            AssessmentRecord, 'recorded_on', student_ids, recent_start, recent_end, assessment,
        ),
        'assignment': _source_record_refs(
            AssignmentSubmission, 'due_date', student_ids, recent_start, recent_end, assignments,
        ),
        'lms_activity': _source_record_refs(
            LmsActivity, 'activity_date', student_ids, recent_start, recent_end, lms,
        ),
    }
    previous_snapshots = {
        row['student_id']: row
        for row in RiskSnapshot.objects.filter(student_id__in=student_ids)
        .latest_per_student().values(
            'student_id', 'status', 'band', 'contributing_factors'
        )
    }
    prior = {
        student_id: row['band']
        for student_id, row in previous_snapshots.items()
        if row['status'] == RiskSnapshot.STATUS_SCORED
    }
    snapshots = []
    alerts = []
    for student in roster_rows:
        sid = student.pk
        records = {
            'attendance': attendance.get(sid, {}),
            'assessment': assessment.get(sid, {}),
            'assignment': assignments.get(sid, {}),
            'lms_activity': lms.get(sid, {}),
        }
        values = {}
        coverage = {}
        weights = {
            'attendance': model.attendance_weight, 'assessment': model.assessment_weight,
            'assignment': model.assignment_weight, 'lms_activity': model.lms_weight,
        }
        observation_counts = {}
        for name, record in records.items():
            recent_count = record.get('recent_count') or 0
            recent_observations = record.get('recent_observation_count') or 0
            baseline_observations = record.get('baseline_observation_count') or 0
            observation_counts[name] = {
                'recent_records': recent_count,
                'recent_valid_dates': recent_observations,
                'baseline_valid_dates': baseline_observations,
            }
            if not recent_count:
                continue
            if name in {'attendance', 'assessment'}:
                value = record.get('recent')
                if value is not None:
                    values[name] = max(0.0, min(100.0, float(value)))
                    coverage[name] = recent_count
            elif name == 'assignment':
                submitted_count = record.get('recent_submitted') or 0
                values[name] = submitted_count / recent_count
                coverage[name] = recent_count
            else:
                activity_value = record.get('recent')
                if activity_value is not None:
                    values[name] = min(
                        float(activity_value) / LMS_EXPECTED_MONTHLY_ACTIVITY,
                        1.0,
                    )
                    coverage[name] = recent_count

        enabled_weight = sum(weight for weight in weights.values() if weight > 0)
        if not math.isfinite(enabled_weight) or enabled_weight <= 0:
            raise ValueError('The active risk model must have finite positive factor weights.')
        enabled_factor_count = sum(weight > 0 for weight in weights.values())
        available_weights = {
            name: weights[name]
            for name in values
            if weights[name] > 0
        }
        available_weight = sum(available_weights.values())
        weight_coverage = available_weight / enabled_weight
        factor_coverage = len(available_weights)
        sufficient_coverage = (
            factor_coverage >= model.minimum_factor_count
            and weight_coverage >= model.minimum_weight_coverage
        )
        coverage_summary = {
            'enabled_factor_count': enabled_factor_count,
            'available_factor_count': factor_coverage,
            'factor_coverage': (
                round(factor_coverage / enabled_factor_count, 4)
                if enabled_factor_count else 0.0
            ),
            'configured_weight_coverage': round(weight_coverage, 4),
            'minimum_factor_count': model.minimum_factor_count,
            'minimum_weight_coverage': model.minimum_weight_coverage,
            'sufficient': sufficient_coverage,
            'by_factor': {
                name: {
                    **observation_counts[name],
                    'enabled': weights[name] > 0,
                    'configured_weight': weights[name],
                }
                for name in weights
            },
        }
        trends = {}
        for name, record, transform in [
            ('attendance', records['attendance'], lambda value: float(value)),
            ('assessment', records['assessment'], lambda value: float(value)),
            (
                'assignment',
                records['assignment'],
                lambda value: value['recent_submitted'] / value['recent_count'],
            ),
            (
                'lms_activity',
                records['lms_activity'],
                lambda value: float(value) / LMS_EXPECTED_MONTHLY_ACTIVITY,
            ),
        ]:
            if (
                observation_counts[name]['recent_valid_dates']
                < model.minimum_comparison_observations
                or observation_counts[name]['baseline_valid_dates']
                < model.minimum_comparison_observations
            ):
                continue
            current = record.get('recent')
            base = record.get('baseline')
            if name == 'assignment':
                if record.get('recent_count') and record.get('recent_submitted') is not None:
                    current = {'recent_count': record['recent_count'], 'recent_submitted': record['recent_submitted']}
                if record.get('baseline_count'):
                    base = {'recent_count': record['baseline_count'], 'recent_submitted': record['baseline_submitted']}
            elif name == 'lms_activity':
                base = record.get('baseline')
            if current is not None and base is not None:
                trend = detect_deterioration(transform(current), transform(base))
                if trend:
                    trends[name] = trend
        rolling_trends = rolling_trends_by_student.get(sid, {})
        sudden_drops = {
            name: signal for name, signal in rolling_trends.items()
            if signal['sudden_drop']
        }
        result = None
        explained_factors = []
        if sufficient_coverage:
            result = score_risk(
                attendance_percentage=values.get('attendance', 50.0),
                assessment_percentage=values.get('assessment', 50.0),
                assignment_rate=values.get('assignment', 0.5),
                lms_activity_rate=values.get('lms_activity', 0.5),
                weights={
                    key: weight if key in available_weights else 0
                    for key, weight in weights.items()
                },
                medium_threshold=model.medium_threshold,
                high_threshold=model.high_threshold,
                low_threshold=model.low_threshold,
            )
            explained_factors = _explain_factors(
                result,
                values,
                coverage,
                {
                    name: references.get(sid, [])
                    for name, references in source_refs.items()
                },
            )
            if sudden_drops and result['band'] == RiskSnapshot.RISK_LOW:
                result['band'] = RiskSnapshot.RISK_WATCH
        snapshot = RiskSnapshot(
            student_id=sid,
            model_version=model,
            status=(
                RiskSnapshot.STATUS_SCORED
                if sufficient_coverage else RiskSnapshot.STATUS_INSUFFICIENT_DATA
            ),
            band=result['band'] if result else None,
            score=result['score'] if result else None,
            contributing_factors={
                'ranked': explained_factors,
                'coverage': coverage,
                'coverage_summary': coverage_summary,
                'observation_counts': observation_counts,
                'trends': trends,
                'rolling_trends': rolling_trends,
                'source_window': {
                    'start': recent_start.isoformat(),
                    'end': recent_end.isoformat(),
                    'baseline_start': baseline_start.isoformat(),
                    'baseline_end': recent_start.isoformat(),
                    'all_history': False,
                },
            },
            score_date=today,
            computed_at=now,
            run_key=run_key,
        )
        snapshots.append(snapshot)
        previous_snapshot = previous_snapshots.get(sid)
        previous_trends = (
            previous_snapshot['contributing_factors'].get('trends', {})
            if previous_snapshot else {}
        )
        new_trends = set(trends) - set(previous_trends)
        previous_rolling = (
            previous_snapshot['contributing_factors'].get('rolling_trends', {})
            if previous_snapshot else {}
        )
        previous_drops = {
            name for name, signal in previous_rolling.items()
            if signal.get('sudden_drop')
        }
        new_sudden_drops = set(sudden_drops) - previous_drops
        risk_band_requires_alert = snapshot.status == RiskSnapshot.STATUS_SCORED and snapshot.band in {
            RiskSnapshot.RISK_WATCH,
            RiskSnapshot.RISK_ELEVATED,
            RiskSnapshot.RISK_HIGH,
        }
        band_changed = prior.get(sid) != snapshot.band
        if snapshot.status == RiskSnapshot.STATUS_SCORED and student.mentor_id and len(explained_factors) >= 3 and (
            (risk_band_requires_alert and band_changed) or new_trends or new_sudden_drops
        ):
            new_signals = sorted(new_trends | new_sudden_drops)
            trend_text = f' New deterioration detected in: {", ".join(new_signals)}.' if new_signals else ''
            alerts.append(Alert(
                student_id=sid, mentor_id=student.mentor_id, risk_snapshot=snapshot,
                message=(
                    f'{snapshot.band.title()} support signal for {student.name}; '
                    f'see ranked factors and trends.{trend_text}'
                ),
                breach_at=now + timedelta(hours=settings.ALERT_ACK_SLA_HOURS),
            ))
    try:
        with transaction.atomic():
            RiskSnapshot.objects.bulk_create(snapshots, batch_size=SCORING_BATCH_SIZE)
    except IntegrityError:
        return {
            'scored': 0,
            'insufficient': 0,
            'skipped': requested_count,
            'alerts': 0,
        }
    Alert.objects.bulk_create(alerts, batch_size=1000)
    Notification.objects.bulk_create([
        Notification(
            user_id=mentor_user_ids[alert.student_id],
            kind='alert',
            title=f'{alert.risk_snapshot.band.title()} support alert',
            message=alert.message,
            alert=alert,
        )
        for alert in alerts if mentor_user_ids[alert.student_id] is not None
    ], batch_size=1000, ignore_conflicts=True)
    scored_count = sum(
        snapshot.status == RiskSnapshot.STATUS_SCORED for snapshot in snapshots
    )
    insufficient_count = sum(
        snapshot.status == RiskSnapshot.STATUS_INSUFFICIENT_DATA for snapshot in snapshots
    )
    skipped_count = requested_count - len(snapshots)
    record_audit('risk.batch_scored', details={
        'model_version': model.version_name,
        'institution_id': model.institution_id,
        'scored': scored_count,
        'insufficient_data': insufficient_count,
        'skipped': skipped_count,
        'alerts': len(alerts),
    }, institution_id=model.institution_id)
    return {
        'scored': scored_count,
        'insufficient': insufficient_count,
        'skipped': skipped_count,
        'alerts': len(alerts),
    }


def record_audit(
    action: str,
    actor: str = 'system',
    details: dict | None = None,
    institution_id: int | None = None,
) -> AuditEntry:
    if institution_id is None and actor != 'system':
        institution_id = UserProfile.objects.filter(user__username=actor).values_list(
            'institution_id', flat=True
        ).first()
    if institution_id is None and details:
        institution_id = details.get('institution_id')
    return AuditEntry.objects.create(
        action=action,
        actor=actor,
        details=details or {},
        ip_address=current_request_ip.get(),
        institution_id=institution_id,
    )


def dashboard_summary(students=None):
    snapshots = RiskSnapshot.objects.all()
    if students is not None:
        snapshots = snapshots.filter(student__in=students)
    latest = snapshots.latest_per_student()
    scored = latest.filter(status=RiskSnapshot.STATUS_SCORED)
    return {
        'total_students': latest.values('student_id').distinct().count(),
        'scored_students': scored.count(),
        'insufficient_data_students': latest.filter(
            status=RiskSnapshot.STATUS_INSUFFICIENT_DATA
        ).count(),
        'high_risk_students': scored.filter(band=RiskSnapshot.RISK_HIGH).count(),
        'medium_risk_students': scored.filter(band=RiskSnapshot.RISK_WATCH).count(),
        'watch_students': scored.filter(band=RiskSnapshot.RISK_WATCH).count(),
        'elevated_students': scored.filter(band=RiskSnapshot.RISK_ELEVATED).count(),
        'mentor_count': (
            students.exclude(mentor_id=None).values('mentor_id').distinct().count()
            if students is not None else FacultyMentor.objects.count()
        ),
    }
