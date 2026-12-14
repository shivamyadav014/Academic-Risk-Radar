import base64
import csv
import json
import math
import sys
import uuid
from datetime import datetime, timedelta
from datetime import timezone as datetime_timezone
from html import escape
from io import BytesIO
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, connection, transaction
from django.db.models import (
    Avg,
    Case,
    CharField,
    Count,
    DurationField,
    Exists,
    ExpressionWrapper,
    F,
    FloatField,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Value,
    When,
    Window,
)
from django.db.models.functions import Cast, Round, RowNumber, TruncDate, TruncMonth
from django.db.utils import DatabaseError
from django.http import (
    FileResponse,
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.text import slugify
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from redis.exceptions import RedisError

from alerts.models import Alert
from governance.models import AuditEntry
from governance.permissions import InstitutionRoleQuerysetMixin, role_required
from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    DataImportLog,
    LmsActivity,
    QuarantinedRecord,
)
from ingestion.services import (
    MAX_IMPORT_SIZE,
    SOURCE_ADAPTERS,
    connector_health,
    reprocess_quarantined_record,
)
from ingestion.tasks import process_import_file
from interventions.models import Intervention, MentorChatRequest
from interventions.services import (
    close_mentor_chat_request,
    reassign_open_mentor_chat_requests,
)
from interventions.services import (
    request_mentor_chat as create_mentor_chat_request,
)
from profiles.models import (
    Course,
    Enrolment,
    FacultyMentor,
    MentorAssignment,
    Section,
    Student,
    UserProfile,
)
from scoring.models import RiskModelVersion, RiskSnapshot

from . import attendance_logic
from .access import (
    can_export_risk_bands,
    can_manage_student,
    can_view_raw_assessments,
    institution_students,
    instructor_course_ids,
    user_role,
    visible_students,
)
from .ai_assistant import generate_support_guidance
from .forms import (
    AiSupportAssistantForm,
    CourseCatalogForm,
    EnrolmentProvisioningForm,
    InstitutionUserForm,
    NotificationTemplateForm,
    StudentAccountLinkForm,
    StudentMentorAssignmentForm,
)
from .models import (
    ActionNote,
    DataReviewRequest,
    ExtensionRequest,
    Message,
    Notification,
    NotificationPreference,
    NotificationTemplate,
    PrivacyNoticeAcknowledgement,
    PrivacyRequest,
    StudentActionProgress,
    StudentAssignmentNote,
)
from .privacy import fulfill_student_erasure
from .recommended_actions import transition_action_status
from .risk_analysis import risk_snapshot_quality_data
from .risk_engine import recommended_actions
from .services import (
    active_risk_model,
    auto_assign_unassigned_mentors,
    dashboard_summary,
    record_audit,
    score_student,
)
from .services.bands import LABEL as BAND_LABELS
from .services.bands import TARGET as ACADEMIC_TARGET
from .services.bands import band as academic_band
from .student_planner import student_planner_data


def get_user_role(request):
    return user_role(request.user)


def _intervention_mentor_for_user(user, student):
    """Attribute a mentor's intervention to the mentor who actually recorded it."""
    if user_role(user) == 'mentor':
        return FacultyMentor.objects.filter(user=user).first() or student.mentor
    return student.mentor


MENTOR_INTERVENTION_TYPES = Intervention.ACTION_TYPE_CHOICES
MENTOR_INTERVENTION_TYPE_VALUES = {
    value for value, _label in MENTOR_INTERVENTION_TYPES
} | {'meeting'}


@require_GET
def component_gallery(request):
    if not settings.DEBUG:
        raise Http404
    return render(
        request,
        'riskapp/dev/components.html',
        {
            'preview_headers': ('Student', 'Next step'),
            'preview_rows': (('Sample student', 'Offer a check-in'),),
            'chart_headers': ('Week', 'Signal'),
            'chart_rows': (('Week 1', 'Steady'), ('Week 2', 'Improving')),
        },
    )


@require_GET
def health_check(_request):
    return JsonResponse({'status': 'ok'})




@require_GET
def readiness_check(_request):
    dependencies = {'database': 'ok'}
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()

        if settings.REDIS_URL:
            cache_key = f'readiness:{uuid.uuid4().hex}'
            cache.set(cache_key, 'ok', timeout=5)

            if cache.get(cache_key) != 'ok':
                raise RedisError(
                    'Readiness cache write/read did not round-trip.'
                )

            cache.delete(cache_key)
            dependencies['cache'] = 'ok'
        else:
            dependencies['cache'] = 'process-local'

    except (DatabaseError, RedisError, OSError, TimeoutError):
        dependencies.setdefault('cache', 'unavailable')
        return JsonResponse(
            {'status': 'not_ready', 'dependencies': dependencies},
            status=503,
        )

    return JsonResponse(
        {'status': 'ready', 'dependencies': dependencies}
    )


@require_GET
def api_schema(_request):
    schema_file = (settings.BASE_DIR / 'openapi.yaml').open('rb')
    return FileResponse(schema_file, content_type='application/vnd.oai.openapi')


@require_GET
def api_docs(request):
    return render(request, 'riskapp/api_docs.html', {
        'user_role': get_user_role(request),
    })


def _latest_snapshots(students, start_date=None, end_date=None):
    snapshots = RiskSnapshot.objects.filter(student__in=students)
    snapshots = snapshots.latest_per_student()
    if start_date:
        snapshots = snapshots.filter(computed_at__date__gte=start_date)
    if end_date:
        snapshots = snapshots.filter(computed_at__date__lte=end_date)
    return snapshots


def _student_portal_chart_data(student, course_ids=None):
    today = timezone.localdate()
    month_index = today.year * 12 + today.month - 1
    months = []
    for offset in range(5, -1, -1):
        year, month = divmod(month_index - offset, 12)
        months.append(datetime(year, month + 1, 1).date())
    start_date = months[0]
    month_labels = [month.strftime('%b') for month in months]

    attendance_queryset = AttendanceRecord.objects.filter(
        student=student, recorded_on__gte=start_date,
    )
    assessment_queryset = AssessmentRecord.objects.filter(
        student=student, recorded_on__gte=start_date,
    )
    assignment_queryset = AssignmentSubmission.objects.filter(
        student=student, due_date__gte=start_date,
    )
    lms_queryset = LmsActivity.objects.filter(
        student=student, activity_date__gte=start_date,
    )
    if course_ids is not None:
        attendance_queryset = attendance_queryset.filter(course_id__in=course_ids)
        assessment_queryset = assessment_queryset.filter(course_id__in=course_ids)
        assignment_queryset = assignment_queryset.filter(course_id__in=course_ids)
        lms_queryset = lms_queryset.filter(course_id__in=course_ids)
    attendance_rows = attendance_queryset.annotate(month=TruncMonth('recorded_on')).values('month').annotate(
        average=Avg('percentage'),
    )
    assessment_rows = assessment_queryset.annotate(month=TruncMonth('recorded_on')).values('month').annotate(
        average=Avg(ExpressionWrapper(
            F('score') * 100.0 / F('max_score'), output_field=FloatField(),
        )),
    )
    assignment_rows = assignment_queryset.annotate(month=TruncMonth('due_date')).values('month').annotate(
        total=Count('pk'), submitted=Count('pk', filter=Q(submitted=True)),
    )
    lms_rows = lms_queryset.annotate(month=TruncMonth('activity_date')).values('month').annotate(
        logins=Sum('login_count'), resource_views=Sum('resource_views'),
    )

    def keyed(rows):
        return {row['month'].date() if hasattr(row['month'], 'date') else row['month']: row for row in rows}

    attendance_by_month = keyed(attendance_rows)
    assessment_by_month = keyed(assessment_rows)
    assignment_by_month = keyed(assignment_rows)
    lms_by_month = keyed(lms_rows)
    attendance_values = [
        round(float(attendance_by_month[month]['average']), 1)
        if month in attendance_by_month and attendance_by_month[month]['average'] is not None else None
        for month in months
    ]
    assessment_values = [
        round(float(assessment_by_month[month]['average']), 1)
        if month in assessment_by_month and assessment_by_month[month]['average'] is not None else None
        for month in months
    ]
    assignment_values = [
        assignment_by_month[month]['submitted'] if month in assignment_by_month else None
        for month in months
    ]
    assignment_remaining = [
        assignment_by_month[month]['total'] - assignment_by_month[month]['submitted']
        if month in assignment_by_month else None
        for month in months
    ]
    assignment_percentages = [
        round(assignment_by_month[month]['submitted'] * 100 / assignment_by_month[month]['total'], 1)
        if month in assignment_by_month and assignment_by_month[month]['total'] else None
        for month in months
    ]
    lms_logins = [lms_by_month[month]['logins'] or 0 if month in lms_by_month else None for month in months]
    lms_views = [lms_by_month[month]['resource_views'] or 0 if month in lms_by_month else None for month in months]
    lms_activity_totals = [
        lms_logins[index] + lms_views[index] if months[index] in lms_by_month else None
        for index in range(len(months))
    ]

    def month_change(values):
        if len(values) < 2 or values[-1] is None or values[-2] is None:
            return None
        return round(values[-1] - values[-2], 1)

    performance_values = [
        round(sum(values) / len(values), 1) if values else None
        for values in (
            [value for value in (attendance_values[index], assessment_values[index]) if value is not None]
            for index in range(len(months))
        )
    ]
    latest_daily_score_ids = RiskSnapshot.objects.filter(
        student=student,
        score_date__gte=start_date,
        score_date__lte=today,
    ).annotate(
        _daily_rank=Window(
            expression=RowNumber(),
            partition_by=[F('score_date')],
            order_by=[F('computed_at').desc(), F('pk').desc()],
        ),
    ).filter(
        _daily_rank=1,
    ).order_by().values('pk')
    risk_score_rows = list(
        RiskSnapshot.objects.filter(
            pk__in=Subquery(latest_daily_score_ids),
            status=RiskSnapshot.STATUS_SCORED,
        )
        .order_by('score_date')
        .values_list('score_date', 'score')
    )
    risk_score_labels = [day.strftime('%b %d') for day, _score in risk_score_rows]
    risk_score_values = [round(float(score), 2) for _day, score in risk_score_rows]
    subject_queryset = AssessmentRecord.objects.filter(student=student)
    if course_ids is not None:
        subject_queryset = subject_queryset.filter(course_id__in=course_ids)
    subjects = list(
        subject_queryset
        .values('course__code')
        .annotate(average=Avg(ExpressionWrapper(
            F('score') * 100.0 / F('max_score'), output_field=FloatField(),
        )))
        .order_by('course__code')[:8]
    )
    return {
        'attendance': {
            'type': 'line', 'labels': month_labels,
            'datasets': [
                {'label': 'Attendance', 'data': attendance_values, 'color': 'primary'},
                {'label': 'Internal marks', 'data': assessment_values, 'color': 'info'},
            ],
        },
        'assessments': {
            'type': 'bar', 'labels': [row['course__code'] for row in subjects],
            'datasets': [{'label': 'Average marks (%)', 'data': [
                round(float(row['average']), 1) if row['average'] is not None else None for row in subjects
            ], 'color': 'info'}],
        },
        'assignments': {
            'type': 'bar', 'labels': month_labels, 'integerAxis': True,
            'datasets': [
                {'label': 'Submitted', 'data': assignment_values, 'color': 'low'},
                {'label': 'Not submitted', 'data': assignment_remaining, 'color': 'watch'},
            ],
        },
        'lms': {
            'type': 'line', 'labels': month_labels,
            'datasets': [
                {'label': 'Logins', 'data': lms_logins, 'color': 'primary'},
                {'label': 'Resource views', 'data': lms_views, 'color': 'info'},
            ],
        },
        'performance': {
            'type': 'line', 'labels': month_labels,
            'datasets': [{'label': 'Mean of available attendance and marks (%)',
                          'data': performance_values, 'color': 'low'}],
        },
        'risk_scores': {
            'type': 'line', 'labels': risk_score_labels,
            'yAxisTitle': 'Risk score (0-100)', 'tooltipSuffix': ' points',
            'datasets': [{'label': 'Risk score', 'data': risk_score_values, 'color': 'primary'}],
        },
        'attendance_rows': [[
            month_labels[index],
            attendance_values[index] if attendance_values[index] is not None else 'Not recorded',
            assessment_values[index] if assessment_values[index] is not None else 'Not recorded',
        ] for index in range(len(months))],
        'assessment_rows': [[row['course__code'], round(float(row['average']), 1)] for row in subjects],
        'assignment_rows': [[
            month_labels[index],
            assignment_values[index] if assignment_values[index] is not None else 'Not recorded',
            assignment_remaining[index] if assignment_remaining[index] is not None else 'Not recorded',
        ] for index in range(len(months))],
        'lms_rows': [[
            month_labels[index],
            lms_logins[index] if lms_logins[index] is not None else 'Not recorded',
            lms_views[index] if lms_views[index] is not None else 'Not recorded',
        ] for index in range(len(months))],
        'performance_rows': [[
            month_labels[index],
            performance_values[index] if performance_values[index] is not None else 'Not recorded',
        ] for index in range(len(months))],
        'risk_score_rows': [
            [label, score] for label, score in zip(risk_score_labels, risk_score_values, strict=True)
        ],
        'has_attendance': any(value is not None for value in attendance_values),
        'has_assessments': bool(subjects),
        'has_assignments': bool(assignment_by_month),
        'has_lms': bool(lms_by_month),
        'has_performance': any(value is not None for value in performance_values),
        'has_risk_scores': bool(risk_score_rows),
        'month_changes': {
            'attendance': month_change(attendance_values),
            'assessment': month_change(assessment_values),
            'assignments': month_change(assignment_percentages),
            'lms': month_change(lms_activity_totals),
        },
    }


def _student_recommendation_items(student, snapshot):
    if snapshot is None:
        return []
    completed_keys = set(
        StudentActionProgress.objects.filter(
            student=student,
            status=StudentActionProgress.STATUS_DONE,
        ).values_list('action_key', flat=True)
    )
    return [
        {
            **item,
            'key': slugify(item['factor']),
            'completed': slugify(item['factor']) in completed_keys,
            'deadline': timezone.localdate() + timedelta(days=7),
        }
        for item in recommended_actions(snapshot.contributing_factors.get('ranked', []))
    ]


def _records_in_semester(queryset, semester):
    if not semester:
        return queryset
    semester_enrolments = Enrolment.objects.filter(
        student_id=OuterRef('student_id'),
        course_id=OuterRef('course_id'),
        semester=semester,
    )
    return queryset.annotate(
        _is_enrolled_in_selected_semester=Exists(semester_enrolments),
    ).filter(_is_enrolled_in_selected_semester=True)


def _academic_record_querysets(students):
    return (
        AssessmentRecord.objects.filter(student__in=students),
        AttendanceRecord.objects.filter(student__in=students),
        AssignmentSubmission.objects.filter(student__in=students),
    )


def _mentor_workspace_data(students, mentor_user_id, semester=None):
    snapshot_cutoff = timezone.now()
    now = timezone.localdate(snapshot_cutoff)
    month_index = now.year * 12 + now.month - 1
    months = []
    for offset in range(5, -1, -1):
        year, zero_based_month = divmod(month_index - offset, 12)
        months.append(datetime(year, zero_based_month + 1, 1).date())
    month_start = months[0]
    student_ids = students.values('pk')
    snapshots = RiskSnapshot.objects.filter(
        student_id__in=student_ids,
        computed_at__lte=snapshot_cutoff,
    ).annotate(
        rank=Window(
            expression=RowNumber(),
            partition_by=[F('student_id')],
            order_by=[F('computed_at').desc(), F('pk').desc()],
        ),
    ).filter(rank__lte=2).select_related('student').order_by('student_id', 'rank')
    snapshots_by_student = {}
    for snapshot in snapshots:
        snapshots_by_student.setdefault(snapshot.student_id, []).append(snapshot)

    attendance_records = _records_in_semester(
        AttendanceRecord.objects.filter(student_id__in=student_ids),
        semester,
    )
    attendance = dict(
        attendance_records.values('student_id')
        .annotate(average=Avg('percentage'))
        .values_list('student_id', 'average')
    )
    assessment_records = _records_in_semester(
        AssessmentRecord.objects.filter(student_id__in=student_ids),
        semester,
    )
    assessments = dict(
        assessment_records.values('student_id').annotate(average=Avg(ExpressionWrapper(
            F('score') * 100.0 / F('max_score'), output_field=FloatField(),
        ))).values_list('student_id', 'average')
    )
    assignments = {
        row['student_id']: row
        for row in _records_in_semester(
            AssignmentSubmission.objects.filter(student_id__in=student_ids),
            semester,
        )
        .values('student_id').annotate(
            total=Count('pk'), submitted=Count('pk', filter=Q(submitted=True)),
        )
    }
    last_sessions = Intervention.objects.filter(student_id__in=student_ids).annotate(
        rank=Window(
            expression=RowNumber(),
            partition_by=[F('student_id')],
            order_by=[F('created_at').desc(), F('pk').desc()],
        ),
    ).filter(rank=1).values('student_id', 'created_at')
    session_dates = {row['student_id']: row['created_at'] for row in last_sessions}

    rows = []
    bands = {'low': 0, 'watch': 0, 'elevated': 0, 'high': 0}
    improving_count = 0
    for student in students.select_related('mentor'):
        student_id = student.pk
        history = snapshots_by_student.get(student_id, [])
        current = history[0] if history else None
        previous = history[1] if len(history) > 1 else None
        if current and current.status == RiskSnapshot.STATUS_SCORED:
            bands[current.band] = bands.get(current.band, 0) + 1
        trend = 'Not available' if current is None else 'Steady'
        if (
            current
            and current.status == RiskSnapshot.STATUS_SCORED
            and previous
            and previous.status == RiskSnapshot.STATUS_SCORED
            and current.model_version_id == previous.model_version_id
        ):
            if current.score < previous.score:
                trend = 'Improving'
                improving_count += 1
            elif current.score > previous.score:
                trend = 'Worsening'
        assignment = assignments.get(student_id, {})
        factor_rows = current.contributing_factors.get('ranked', []) if current else []
        actions = recommended_actions(factor_rows)
        rows.append({
            'student': student,
            'snapshot': current,
            'risk_band': (
                current.band
                if current and current.status == RiskSnapshot.STATUS_SCORED
                else 'insufficient_data' if current else ''
            ),
            'attendance': attendance.get(student_id),
            'assessment': assessments.get(student_id),
            'assignment_completion': (
                round(assignment['submitted'] * 100 / assignment['total'], 1)
                if assignment.get('total') else None
            ),
            'trend': trend,
            'factors': factor_rows[:3],
            'next_action': actions[0]['action'] if actions else 'Review the latest academic information together.',
            'last_session': session_dates.get(student_id),
        })
    band_order = {'high': 0, 'elevated': 1, 'watch': 2, 'low': 3, '': 4}
    rows.sort(key=lambda row: (band_order.get(row['risk_band'], 4), row['student'].name.casefold()))

    monthly_latest_ids = RiskSnapshot.objects.filter(
        student_id__in=student_ids,
        computed_at__date__gte=month_start,
        computed_at__lte=snapshot_cutoff,
    ).annotate(
        month=TruncMonth('computed_at'),
        rank=Window(
            expression=RowNumber(),
            partition_by=[F('student_id'), TruncMonth('computed_at')],
            order_by=[F('computed_at').desc(), F('pk').desc()],
        ),
    ).filter(rank=1).order_by().values('pk')
    monthly_latest = RiskSnapshot.objects.filter(
        pk__in=Subquery(monthly_latest_ids),
        status=RiskSnapshot.STATUS_SCORED,
    ).annotate(
        month=TruncMonth('computed_at'),
    ).order_by().values('month').annotate(
        high=Count('student_id', filter=Q(band=RiskSnapshot.RISK_HIGH), distinct=True),
        medium=Count(
            'student_id',
            filter=Q(band__in=(RiskSnapshot.RISK_WATCH, RiskSnapshot.RISK_ELEVATED)),
            distinct=True,
        ),
        low=Count('student_id', filter=Q(band=RiskSnapshot.RISK_LOW), distinct=True),
    )
    trend_by_month = {
        row['month'].date() if hasattr(row['month'], 'date') else row['month']: row
        for row in monthly_latest
    }
    risk_distribution = [
        {'band': 'low', 'label': 'Low support signal', 'count': bands['low']},
        {'band': 'watch', 'label': 'Medium support signal', 'count': bands['watch'] + bands['elevated']},
        {'band': 'high', 'label': 'High support signal', 'count': bands['high']},
    ]
    total_with_snapshot = sum(item['count'] for item in risk_distribution)
    for item in risk_distribution:
        item['share'] = round(item['count'] * 100 / total_with_snapshot, 1) if total_with_snapshot else 0
    trend_data = {
        'type': 'line',
        'labels': [month.strftime('%b %Y') for month in months],
        'integerAxis': True,
        'yAxisTitle': 'Mentees with high support signal',
        'tooltipSuffix': ' mentees',
        'datasets': [{
            'label': 'High support signal',
            'data': [trend_by_month[month]['high'] if month in trend_by_month else None for month in months],
            'color': 'high',
        }],
    }
    trend_rows = [
        [
            month.strftime('%b %Y'),
            trend_by_month[month]['high'] if month in trend_by_month else 'Not recorded',
        ]
        for month in months
    ]
    distribution_rows = [[item['label'], item['count'], item['share']] for item in risk_distribution]
    distribution_data = {
        'type': 'doughnut',
        'tooltipSuffix': ' mentees',
        'labels': [item['label'] for item in risk_distribution],
        'datasets': [{
            'label': 'Assigned mentees',
            'data': [item['count'] for item in risk_distribution],
            'colors': ['low', 'watch', 'high'],
        }],
    }
    active_alerts = Alert.objects.filter(
        student__in=students,
        mentor__user_id=mentor_user_id,
        status__in=(
            Alert.STATUS_PENDING,
            Alert.STATUS_ACKNOWLEDGED,
            Alert.STATUS_ESCALATED,
        ),
    ).select_related('student', 'risk_snapshot').order_by(
        F('breach_at').asc(nulls_last=True),
        '-created_at',
    )
    mentor_total = students.count()
    return {
        'mentee_rows': rows,
        'mentor_alert_rows': list(active_alerts[:6]),
        'mentor_alert_count': active_alerts.count(),
        'mentor_risk_distribution': risk_distribution,
        'mentor_snapshot_count': total_with_snapshot,
        'mentor_missing_snapshot_count': mentor_total - total_with_snapshot,
        'mentor_distribution_has_data': total_with_snapshot > 0,
        'mentor_distribution_chart': distribution_data,
        'mentor_distribution_headers': ['Risk band', 'Mentees', 'Share (%)'],
        'mentor_distribution_rows': distribution_rows,
        'mentor_trend_chart': trend_data,
        'mentor_trend_headers': ['Month', 'High support signal mentees'],
        'mentor_trend_rows': trend_rows,
        'mentor_trend_month_count': len(trend_by_month),
        'mentor_trend_has_data': len(trend_by_month) >= 2,
        'mentor_total': mentor_total,
        'mentor_high_count': bands['high'],
        'mentor_medium_count': bands['watch'] + bands['elevated'],
        'mentor_at_risk_count': bands['high'] + bands['watch'] + bands['elevated'],
        'mentor_improving_count': improving_count,
        'mentor_last_six_months': months,
    }


def _intervention_outcome_metrics(students):
    interventions = Intervention.objects.filter(student__in=students)
    before_snapshot = RiskSnapshot.objects.filter(
        student_id=OuterRef('student_id'),
        computed_at__lte=OuterRef('created_at'),
        status=RiskSnapshot.STATUS_SCORED,
    ).order_by('-computed_at')
    after_snapshot = RiskSnapshot.objects.filter(
        student_id=OuterRef('student_id'),
        computed_at__gte=OuterRef('followed_up_at'),
        status=RiskSnapshot.STATUS_SCORED,
    ).order_by('computed_at')
    outcomes = interventions.filter(followed_up_at__isnull=False).annotate(
        before_score=Subquery(before_snapshot.values('score')[:1]),
        after_score=Subquery(after_snapshot.values('score')[:1]),
        before_band=Subquery(before_snapshot.values('band')[:1]),
        after_band=Subquery(after_snapshot.values('band')[:1]),
        before_model=Subquery(before_snapshot.values('model_version_id')[:1]),
        after_model=Subquery(after_snapshot.values('model_version_id')[:1]),
    ).filter(
        before_score__isnull=False,
        after_score__isnull=False,
        before_band__isnull=False,
        after_band__isnull=False,
        before_model=F('after_model'),
    )
    return outcomes.aggregate(
        evaluable=Count('id'),
        improved=Count('id', filter=(
            Q(before_band=RiskSnapshot.RISK_WATCH, after_band=RiskSnapshot.RISK_LOW)
            | Q(
                before_band=RiskSnapshot.RISK_ELEVATED,
                after_band__in=(RiskSnapshot.RISK_LOW, RiskSnapshot.RISK_WATCH),
            )
            | Q(
                before_band=RiskSnapshot.RISK_HIGH,
                after_band__in=(
                    RiskSnapshot.RISK_LOW,
                    RiskSnapshot.RISK_WATCH,
                    RiskSnapshot.RISK_ELEVATED,
                ),
            )
        )),
        average_risk_reduction=Avg(
            ExpressionWrapper(F('before_score') - F('after_score'), output_field=FloatField())
        ),
    )


def _current_student_snapshot(student):
    snapshot = student.risk_snapshots.select_related('model_version').order_by(
        '-computed_at', '-pk'
    ).first()
    if snapshot and 'ranked' in snapshot.contributing_factors:
        return snapshot
    try:
        return score_student(student)
    except ValueError:
        return None


def _factor_source_evidence(student, snapshot, allowed_course_ids=None):
    factors = snapshot.contributing_factors
    source_window = factors.get('source_window', {})
    start = parse_date(source_window.get('start', '') or '')
    end = parse_date(source_window.get('end', '') or '')
    all_history = source_window.get('all_history', False)
    legacy_window = 'source_window' not in factors
    if legacy_window:
        all_history = True
        end = snapshot.computed_at.date() + timedelta(days=1)

    sources = {
        'attendance': (
            student.attendance_records.select_related('course'),
            AttendanceRecord,
            'recorded_on',
            lambda row: f'{row.attended}/{row.total} attended ({row.percentage}%)',
        ),
        'assessment': (
            student.assessment_records.select_related('course'),
            AssessmentRecord,
            'recorded_on',
            lambda row: f'{row.assessment_name}: {row.score}/{row.max_score}',
        ),
        'assignment': (
            student.assignments.select_related('course'),
            AssignmentSubmission,
            'due_date',
            lambda row: f'{row.assignment_name}: {"submitted" if row.submitted else "not submitted"}',
        ),
        'lms_activity': (
            student.lms_activity.select_related('course'),
            LmsActivity,
            'activity_date',
            lambda row: f'{row.login_count} logins, {row.resource_views} resource views',
        ),
    }
    evidence = []
    for factor in factors.get('ranked', []):
        source = sources.get(factor.get('name'))
        if source is None:
            continue
        queryset, model, date_field, describe = source
        if allowed_course_ids is not None:
            queryset = queryset.filter(course_id__in=allowed_course_ids)
        if not all_history and start and end:
            queryset = queryset.filter(**{
                f'{date_field}__gte': start,
                f'{date_field}__lt': end,
            })
        source_record_count = (
            queryset.count()
            if allowed_course_ids is not None
            else factor.get('source_record_count', 0)
        )
        source_refs = factor.get('source_refs')
        if source_refs is not None:
            reference_prefix = f'{model._meta.label}:'
            record_ids = [
                int(reference[len(reference_prefix):])
                for reference in source_refs
                if isinstance(reference, str)
                and reference.startswith(reference_prefix)
                and reference[len(reference_prefix):].isdigit()
            ]
            queryset = queryset.filter(pk__in=record_ids)
        records = queryset.order_by(f'-{date_field}', 'course__code')[:5]
        evidence.append({
            'name': factor.get('name', '').replace('_', ' ').title(),
            'source_model': factor.get('source', {}).get('model', model.__name__),
            'source_field': factor.get('source', {}).get('field', ''),
            'source_record_count': source_record_count,
            'scope': (
                'Source window not recorded on this legacy snapshot; showing records up to its scoring date.'
                if legacy_window else
                'All available source history used for this scoring run.'
                if all_history else
                'Source records used within the 30-day scoring window.'
            ),
            'records': [
                {
                    'course': row.course.code,
                    'date': getattr(row, date_field),
                    'summary': describe(row),
                }
                for row in records
            ],
        })
    return evidence


def _risk_distribution(snapshots, *fields):
    return list(
        snapshots.values(*fields, 'band')
        .annotate(count=Count('student_id', distinct=True))
        .order_by(*fields, 'band')[:300]
    )


def _analytics_scope(request):
    role = get_user_role(request)
    students = (
        institution_students(request.user)
        if role == 'admin' else visible_students(request.user)
    )
    if role == 'instructor':
        assigned_course_codes = set(Section.objects.filter(
            instructor=request.user,
        ).values_list('course__code', flat=True))
        students = students.filter(
            enrolments__course_id__in=instructor_course_ids(request.user)
        ).distinct()
    filters = {
        key: request.GET.get(key, '').strip()
        for key in ('band', 'department', 'programme', 'course', 'from', 'to')
    }
    if role == 'instructor' and filters['course'] and filters['course'] not in assigned_course_codes:
        students = students.none()
    if filters['band'] and filters['band'] not in {
        RiskSnapshot.RISK_LOW,
        RiskSnapshot.RISK_WATCH,
        RiskSnapshot.RISK_ELEVATED,
        RiskSnapshot.RISK_HIGH,
    }:
        return None, None, None, HttpResponseBadRequest('Invalid risk band filter.')
    student_filters = {}
    for key in ('department', 'programme'):
        if filters[key]:
            student_filters[key] = filters[key]
    if filters['course']:
        student_filters['enrolments__course__code'] = filters['course']
    if student_filters:
        students = students.filter(**student_filters).distinct()
    start_date = parse_date(filters['from']) if filters['from'] else None
    end_date = parse_date(filters['to']) if filters['to'] else None
    if (filters['from'] and start_date is None) or (filters['to'] and end_date is None):
        return None, None, None, HttpResponseBadRequest('Report dates must use YYYY-MM-DD.')
    if start_date and end_date and start_date > end_date:
        return None, None, None, HttpResponseBadRequest('The start date must be on or before the end date.')
    return role, students, filters, None


def _pdf_download(title, headers, rows, filename):
    if sys.platform == 'win32':
        return _reportlab_pdf_download(title, headers, rows, filename)

    from django.template.loader import render_to_string
    from weasyprint import CSS, HTML

    report_html = render_to_string('riskapp/pdf_report.html', {
        'title': title,
        'headers': headers,
        'rows': rows,
    })
    stylesheet = settings.BASE_DIR / 'riskapp' / 'static' / 'riskapp' / 'css' / 'components.css'
    pdf_content = HTML(
        string=report_html,
        base_url=settings.BASE_DIR.as_uri(),
    ).write_pdf(stylesheets=[CSS(filename=str(stylesheet))])
    response = HttpResponse(pdf_content, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


def _reportlab_pdf_download(title, headers, rows, filename):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import landscape, letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import (
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer, pagesize=landscape(letter), rightMargin=0.4 * inch,
        leftMargin=0.4 * inch, topMargin=0.5 * inch, bottomMargin=0.5 * inch,
    )
    styles = getSampleStyleSheet()
    data = [[Paragraph(escape(str(value)), styles['BodyText']) for value in headers]]
    for row in rows:
        data.append([Paragraph(escape(str(value)), styles['BodyText']) for value in row])
    table = Table(data, repeatRows=1)
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0f172a')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('GRID', (0, 0), (-1, -1), 0.25, colors.HexColor('#cbd5e1')),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fafc')]),
        ('PADDING', (0, 0), (-1, -1), 5),
    ]))
    document.build([Paragraph(escape(title), styles['Title']), Spacer(1, 10), table])
    response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


def _csv_safe(value):
    if isinstance(value, str) and (
        value.startswith(('\t', '\r', '\n'))
        or value.lstrip(' \u00a0').startswith(('=', '+', '-', '@'))
    ):
        return f"'{value}"
    return value


def _model_preview(model, students=None):
    latest = _latest_snapshots(students if students is not None else Student.objects.all())
    weights = {
        'attendance': model.attendance_weight,
        'assessment': model.assessment_weight,
        'assignment': model.assignment_weight,
        'lms_activity': model.lms_weight,
    }
    factor_paths = [
        (
            f'contributing_factors__ranked__{index}__name',
            f'contributing_factors__ranked__{index}__risk_points',
        )
        for index in range(len(weights))
    ]
    applicable = Q(pk__in=[])
    total_weight = Value(0.0, output_field=FloatField())
    contributions = []
    for factor_name, weight in weights.items():
        if weight <= 0:
            continue
        present = Q()
        points = []
        for name_path, points_path in factor_paths:
            present |= Q(**{name_path: factor_name})
            points.append(When(
                **{name_path: factor_name},
                then=Cast(F(points_path), FloatField()),
            ))
        applicable |= present
        total_weight += Case(
            When(present, then=Value(weight, output_field=FloatField())),
            default=Value(0.0, output_field=FloatField()),
            output_field=FloatField(),
        )
        factor_points = Case(
            *points,
            default=Value(0.0, output_field=FloatField()),
            output_field=FloatField(),
        )
        contributions.append(Round(
            factor_points * Value(weight, output_field=FloatField()) / F('_preview_weight_total'),
            precision=2,
        ))

    if not contributions:
        return {
            'changed': 0,
            'bands': {'low': 0, 'watch': 0, 'elevated': 0, 'high': 0},
            'based_on': 0,
        }

    scored = latest.filter(applicable).annotate(
        _preview_weight_total=total_weight,
    ).annotate(
        _preview_score=Round(
            sum(contributions, Value(0.0, output_field=FloatField())),
            precision=2,
        ),
    ).annotate(
        _preview_band=Case(
            When(_preview_score__lt=model.low_threshold, then=Value(RiskSnapshot.RISK_LOW)),
            When(_preview_score__lt=model.medium_threshold, then=Value(RiskSnapshot.RISK_WATCH)),
            When(_preview_score__lt=model.high_threshold, then=Value(RiskSnapshot.RISK_ELEVATED)),
            default=Value(RiskSnapshot.RISK_HIGH),
            output_field=CharField(),
        ),
    )
    summary = scored.aggregate(
        changed=Count('pk', filter=~Q(_preview_band=F('band'))),
        low=Count('pk', filter=Q(_preview_band=RiskSnapshot.RISK_LOW)),
        watch=Count('pk', filter=Q(_preview_band=RiskSnapshot.RISK_WATCH)),
        elevated=Count('pk', filter=Q(_preview_band=RiskSnapshot.RISK_ELEVATED)),
        high=Count('pk', filter=Q(_preview_band=RiskSnapshot.RISK_HIGH)),
        based_on=Count('pk'),
    )
    return {
        'changed': summary['changed'],
        'bands': {
            'low': summary['low'],
            'watch': summary['watch'],
            'elevated': summary['elevated'],
            'high': summary['high'],
        },
        'based_on': summary['based_on'],
    }


def _model_from_post(data, version_name):
    try:
        values = {
            'attendance_weight': float(data.get('attendance_weight', 0.35)),
            'assessment_weight': float(data.get('assessment_weight', 0.35)),
            'assignment_weight': float(data.get('assignment_weight', 0.20)),
            'lms_weight': float(data.get('lms_weight', 0.10)),
            'low_threshold': float(data.get('low_threshold', 35)),
            'medium_threshold': float(data.get('medium_threshold', 55)),
            'high_threshold': float(data.get('high_threshold', 75)),
            'sudden_drop_k': float(data.get('sudden_drop_k', 3.0)),
        }
    except (TypeError, ValueError) as exc:
        raise ValidationError('Weights and thresholds must be valid numbers.') from exc
    if not all(math.isfinite(value) for value in values.values()):
        raise ValidationError('Weights and thresholds must be finite numbers.')
    weights = [values[key] for key in (
        'attendance_weight', 'assessment_weight', 'assignment_weight', 'lms_weight'
    )]
    if any(weight < 0 for weight in weights) or sum(weights) <= 0:
        raise ValidationError('Weights must be non-negative and at least one must be positive.')
    if not 0 <= values['low_threshold'] < values['medium_threshold'] < values['high_threshold'] <= 100:
        raise ValidationError('Risk thresholds must satisfy 0 <= low < watch < elevated < high <= 100.')
    if values['sudden_drop_k'] <= 0:
        raise ValidationError('The sudden-drop standard deviation multiplier must be positive.')
    return RiskModelVersion(version_name=version_name, **values)


@require_POST
def logout_view(request):
    logout(request)
    return redirect('login')


@role_required()
def index(request):
    role = get_user_role(request)
    students = visible_students(request.user).select_related('mentor').order_by('name')
    if role in {'dean', 'admin'}:
        students = students.none()
    page_obj = Paginator(students, 25).get_page(request.GET.get('page'))
    return render(request, 'riskapp/index.html', {
        'page_obj': page_obj,
        'user_role': role,
    })


@role_required()
def search(request):
    role = get_user_role(request)
    if role == 'admin':
        return HttpResponseForbidden('System administrators cannot search individual student records.')
    query = request.GET.get('q', '').strip()[:100]
    students = visible_students(request.user).select_related('mentor').order_by('name')
    if query:
        students = students.filter(
            Q(name__icontains=query) | Q(student_id__icontains=query)
        )
    page_obj = Paginator(students, 20).get_page(request.GET.get('page'))
    return render(request, 'riskapp/search_results.html', {
        'query': query,
        'page_obj': page_obj,
        'user_role': role,
    })


@role_required()
@require_GET
def command_palette_students(request):
    query = request.GET.get('q', '').strip()[:100]
    students = visible_students(request.user)
    if get_user_role(request) == 'admin' or len(query) < 2:
        students = students.none()
    else:
        students = students.filter(
            Q(name__icontains=query) | Q(student_id__icontains=query)
        ).order_by('name', 'pk')[:10]
    return JsonResponse({
        'results': [
            {
                'label': f'{student.name} · {student.student_id}',
                'url': reverse('student_detail', args=[student.pk]),
            }
            for student in students
        ],
    })


@role_required()
def dashboard(request):
    role = get_user_role(request)
    if role == 'admin':
        return admin_dashboard(request)
    filter_values = {
        'from': request.GET.get('from', '').strip(),
        'to': request.GET.get('to', '').strip(),
        'course': request.GET.get('course', '').strip(),
    }
    try:
        start_date = parse_date(filter_values['from']) if filter_values['from'] else None
        end_date = parse_date(filter_values['to']) if filter_values['to'] else None
    except (TypeError, ValueError):
        start_date = end_date = None
    if filter_values['from'] and start_date is None or filter_values['to'] and end_date is None:
        messages.error(request, 'Dashboard dates must use YYYY-MM-DD.')
        return redirect('dashboard')
    if start_date and end_date and start_date > end_date:
        messages.error(request, 'The dashboard start date must be on or before its end date.')
        return redirect('dashboard')
    now = timezone.now()
    today = timezone.localdate(now)

    scoped_students = (
        institution_students(request.user)
        if role == 'admin' else visible_students(request.user)
    )
    mentor_semesters = []
    selected_mentor_semester = ''
    if role == 'mentor':
        mentor_semesters = list(
            Enrolment.objects.filter(student__in=scoped_students)
            .order_by().values_list('semester', flat=True).distinct().order_by('semester')
        )
        selected_mentor_semester = request.GET.get('semester', '').strip()
        if selected_mentor_semester not in mentor_semesters:
            selected_mentor_semester = ''
    student_record = scoped_students.first() if role == 'student' else None
    courses = scoped_students.values_list(
        'enrolments__course__code', flat=True
    ).exclude(enrolments__course__code__isnull=True).distinct().order_by(
        'enrolments__course__code'
    )
    allowed_course_ids = None
    if role == 'instructor':
        assigned_sections = InstitutionRoleQuerysetMixin.scope_queryset(
            Section.objects.all(),
            request.user,
        )
        courses = assigned_sections.values_list(
            'course__code', flat=True
        ).distinct().order_by('course__code')
        allowed_course_ids = assigned_sections.values_list('course_id', flat=True)
        if filter_values['course']:
            if not assigned_sections.filter(course__code=filter_values['course']).exists():
                scoped_students = scoped_students.none()
                allowed_course_ids = []
            else:
                scoped_students = scoped_students.filter(
                    enrolments__course__code=filter_values['course']
                ).distinct()
                allowed_course_ids = assigned_sections.filter(
                    course__code=filter_values['course']
                ).values_list('course_id', flat=True)
    elif filter_values['course']:
        scoped_students = scoped_students.filter(
            enrolments__course__code=filter_values['course']
        ).distinct()
    summary = dashboard_summary(scoped_students)
    snapshots = _latest_snapshots(
        scoped_students, start_date, end_date
    ).select_related('student', 'model_version')
    alerts = Alert.objects.filter(student__in=scoped_students)
    if start_date:
        alerts = alerts.filter(created_at__date__gte=start_date)
    if end_date:
        alerts = alerts.filter(created_at__date__lte=end_date)
    if role == 'admin':
        snapshots = RiskSnapshot.objects.none()
        alerts = Alert.objects.none()
    else:
        alerts = alerts.select_related('student', 'mentor')
    all_alerts = Alert.objects.filter(student__in=scoped_students)
    if start_date:
        all_alerts = all_alerts.filter(created_at__date__gte=start_date)
    if end_date:
        all_alerts = all_alerts.filter(created_at__date__lte=end_date)
    open_alerts = all_alerts.exclude(status=Alert.STATUS_RESOLVED)
    overdue_follow_ups = Intervention.objects.filter(
        student__in=scoped_students,
        follow_up_due_at__lte=now,
        followed_up_at__isnull=True,
    )
    if start_date:
        overdue_follow_ups = overdue_follow_ups.filter(
            follow_up_due_at__date__gte=start_date
        )
    if end_date:
        overdue_follow_ups = overdue_follow_ups.filter(
            follow_up_due_at__date__lte=end_date
        )
    all_latest = _latest_snapshots(scoped_students, start_date, end_date)
    scored_latest = all_latest.filter(status=RiskSnapshot.STATUS_SCORED)
    distribution_rows = {
        row['band']: row['count']
        for row in scored_latest.values('band').annotate(count=Count('pk'))
    }
    risk_distribution = [
        {
            'band': band,
            'count': distribution_rows.get(band, 0),
            'share': (
                round(
                    distribution_rows.get(band, 0) * 100 / sum(distribution_rows.values()),
                    1,
                )
                if distribution_rows else 0
            ),
        }
        for band in (
            RiskSnapshot.RISK_LOW,
            RiskSnapshot.RISK_WATCH,
            RiskSnapshot.RISK_ELEVATED,
            RiskSnapshot.RISK_HIGH,
        )
    ]
    summary['total_students'] = all_latest.values('student_id').distinct().count()
    summary['scored_students'] = scored_latest.count()
    summary['insufficient_data_students'] = all_latest.filter(
        status=RiskSnapshot.STATUS_INSUFFICIENT_DATA,
    ).count()
    summary['high_risk_students'] = distribution_rows.get(RiskSnapshot.RISK_HIGH, 0)
    summary['medium_risk_students'] = distribution_rows.get(RiskSnapshot.RISK_WATCH, 0)
    summary['watch_students'] = distribution_rows.get(RiskSnapshot.RISK_WATCH, 0)
    summary['elevated_students'] = distribution_rows.get(RiskSnapshot.RISK_ELEVATED, 0)
    trend_end = end_date or timezone.localdate()
    trend_start = start_date or trend_end - timedelta(days=29)
    if trend_start > trend_end:
        trend_start = trend_end
    if (trend_end - trend_start).days > 89:
        trend_start = trend_end - timedelta(days=89)
    assessment_records, attendance_records, assignment_records = (
        _academic_record_querysets(scoped_students)
    )
    if role == 'mentor':
        assessment_records = _records_in_semester(
            assessment_records,
            selected_mentor_semester,
        )
        attendance_records = _records_in_semester(
            attendance_records,
            selected_mentor_semester,
        )
        assignment_records = _records_in_semester(
            assignment_records,
            selected_mentor_semester,
        )
    if role == 'student':
        metric_start_date = start_date
        metric_end_date = end_date
        metric_start_date = max(
            filter(None, (metric_start_date, settings.CURRENT_TERM_START)),
        )
        metric_end_date = min(
            filter(None, (metric_end_date, today)),
        )
    else:
        metric_start_date = start_date
        metric_end_date = end_date
    if allowed_course_ids is not None:
        assessment_records = assessment_records.filter(course_id__in=allowed_course_ids)
        attendance_records = attendance_records.filter(course_id__in=allowed_course_ids)
        assignment_records = assignment_records.filter(course_id__in=allowed_course_ids)
    if metric_start_date:
        assessment_records = assessment_records.filter(recorded_on__gte=metric_start_date)
        attendance_records = attendance_records.filter(recorded_on__gte=metric_start_date)
        assignment_records = assignment_records.filter(due_date__gte=metric_start_date)
    if metric_end_date:
        assessment_records = assessment_records.filter(recorded_on__lte=metric_end_date)
        attendance_records = attendance_records.filter(recorded_on__lte=metric_end_date)
        assignment_records = assignment_records.filter(due_date__lte=metric_end_date)
    daily_assessments = list(
        assessment_records.filter(
            recorded_on__gte=trend_start,
            recorded_on__lte=trend_end,
        ).values(day=F('recorded_on')).annotate(
            average=Avg(ExpressionWrapper(
                F('score') * 100.0 / F('max_score'),
                output_field=FloatField(),
            ))
        ).order_by('day')
    )
    assessment_by_day = {
        row['day']: float(row['average']) for row in daily_assessments
        if row['average'] is not None
    }
    daily_attendance = list(
        attendance_records.filter(
            recorded_on__gte=trend_start,
            recorded_on__lte=trend_end,
        ).values(day=F('recorded_on')).annotate(
            average=Avg('percentage')
        ).order_by('day')
    )
    attendance_by_day = {
        row['day']: float(row['average']) for row in daily_attendance
        if row['average'] is not None
    }
    trend_points = []
    day_count = (trend_end - trend_start).days
    chart_span = max(day_count, 1)
    for offset in range(day_count + 1):
        day = trend_start + timedelta(days=offset)
        trend_points.append({
            'day': day,
            'attendance': attendance_by_day.get(day),
            'assessment': assessment_by_day.get(day),
        })
    series_values = [
        value
        for point in trend_points
        for value in (point['attendance'], point['assessment'])
        if value is not None
    ]
    if series_values:
        min_value = min(series_values)
        max_value = max(series_values)
        spread = max(max_value - min_value, 1.0)
        for index, point in enumerate(trend_points):
            point['x'] = round(index * 1000 / chart_span, 2)
            for name in ('attendance', 'assessment'):
                value = point[name]
                point[name + '_y'] = (
                    round(160 - ((value - min_value) / spread * 130), 2)
                    if value is not None else None
                )
    else:
        for index, point in enumerate(trend_points):
            point['x'] = round(index * 1000 / chart_span, 2)
            point['attendance_y'] = point['assessment_y'] = None
    attendance_line = ' '.join(
        f"{point['x']},{point['attendance_y']}"
        for point in trend_points if point['attendance_y'] is not None
    )
    assessment_line = ' '.join(
        f"{point['x']},{point['assessment_y']}"
        for point in trend_points if point['assessment_y'] is not None
    )
    trend_chart_data = {
        'type': 'line',
        'labels': [point['day'].isoformat() for point in trend_points],
        'datasets': [
            {
                'label': 'Attendance',
                'data': [point['attendance'] for point in trend_points],
                'color': 'low',
            },
            {
                'label': 'Assessment',
                'data': [point['assessment'] for point in trend_points],
                'color': 'info',
            },
        ],
    }
    trend_chart_rows = [
        [
            point['day'].isoformat(),
            point['attendance'] if point['attendance'] is not None else 'Not available',
            point['assessment'] if point['assessment'] is not None else 'Not available',
        ]
        for point in trend_points
    ]
    band_chart_data = {
        'type': 'bar',
        'stacked': True,
        'labels': ['Students'],
        'datasets': [
            {
                'label': band['band'].title(),
                'data': [band['count']],
                'color': band['band'],
            }
            for band in risk_distribution
        ],
    }
    band_chart_rows = [
        [band['band'].title(), band['count'], band['share']]
        for band in risk_distribution
    ]
    averages = attendance_records.aggregate(value=Avg('percentage'))['value']
    performance_average = assessment_records.aggregate(
        value=Avg(ExpressionWrapper(
            F('score') * 100.0 / F('max_score'), output_field=FloatField()
        ))
    )['value']
    student_dashboard = {}
    if student_record is not None:
        from .student_dashboard import student_dashboard_data

        student_dashboard = student_dashboard_data(
            student_record,
            today,
            now,
        )
        assignment_completion_rate = student_dashboard[
            'assignment_summary'
        ]['submission_rate']
        assignment_total = student_dashboard['assignment_summary']['total_count']
        lms_summary = student_dashboard['lms_summary']
    else:
        assignment_counts = assignment_records.aggregate(
            total=Count('pk'),
            submitted=Count('pk', filter=Q(submitted=True)),
        )
        assignment_completion_rate = (
            round(assignment_counts['submitted'] * 100 / assignment_counts['total'], 1)
            if assignment_counts['total'] else None
        )
        assignment_total = assignment_counts['total']
    average_attendance_band = (
        academic_band(averages) if averages is not None and averages > 0 else None
    )
    average_assessment_band = (
        academic_band(performance_average)
        if performance_average is not None and performance_average > 0 else None
    )
    assignment_completion_band = (
        academic_band(assignment_completion_rate)
        if assignment_completion_rate is not None and assignment_completion_rate > 0 else None
    )
    lms_records = LmsActivity.objects.filter(student__in=scoped_students)
    if allowed_course_ids is not None:
        lms_records = lms_records.filter(course_id__in=allowed_course_ids)
    if metric_start_date:
        lms_records = lms_records.filter(activity_date__gte=metric_start_date)
    if metric_end_date:
        lms_records = lms_records.filter(activity_date__lte=metric_end_date)
    if student_record is None:
        lms_summary = lms_records.aggregate(
            active_days=Count('activity_date', distinct=True),
            logins=Sum('login_count'),
            resource_views=Sum('resource_views'),
        )
    student_snapshot = snapshots.first() if role == 'student' else None
    student_historical_snapshot = None
    if (
        student_record is not None
        and student_snapshot is not None
        and student_snapshot.status == RiskSnapshot.STATUS_INSUFFICIENT_DATA
    ):
        student_historical_snapshot = RiskSnapshot.objects.filter(
            student_id=student_record.pk,
            status=RiskSnapshot.STATUS_SCORED,
        ).filter(
            Q(computed_at__lt=student_snapshot.computed_at)
            | Q(computed_at=student_snapshot.computed_at, pk__lt=student_snapshot.pk)
        ).order_by('-computed_at', '-pk').first()
    student_risk_quality = (
        risk_snapshot_quality_data(student_record, student_snapshot, now=now)
        if student_record is not None and student_snapshot is not None
        else {'notice': False, 'factors': [], 'computed_at_label': ''}
    )
    student_history = (
        student_record.risk_snapshots.select_related('model_version').order_by('-computed_at')[:6]
        if student_record else []
    )
    open_chat_request = None
    if student_record is not None:
        open_chat_request = MentorChatRequest.objects.filter(
            student=student_record,
            status__in=MentorChatRequest.OPEN_STATUSES,
        ).first()
    support_actions = student_dashboard.get('support_actions', [])
    student_recent_activity = student_dashboard.get('activity_feed', [])
    student_chart_data = (
        _student_portal_chart_data(student_record)
        if student_record else {}
    )
    teaching_sections = []
    if role == 'instructor':
        teaching_sections = Section.objects.filter(
            instructor=request.user,
            enrolments__student__in=scoped_students,
        ).annotate(
            student_count=Count('enrolments__student', distinct=True),
        ).select_related('course').order_by('course__code', 'semester', 'name')[:20]
    department_sections = []
    if role == 'hod':
        department_sections = Section.objects.filter(
            enrolments__student__in=scoped_students,
        ).annotate(
            student_count=Count('enrolments__student', distinct=True),
        ).select_related('course').order_by('course__code', 'semester', 'name')[:30]
    follow_up_items = Intervention.objects.filter(
        student__in=scoped_students,
        follow_up_due_at__isnull=False,
    )
    if role == 'mentor':
        follow_up_items = follow_up_items.filter(
            status__in=(Intervention.STATUS_PLANNED, Intervention.STATUS_FOLLOW_UP),
            follow_up_due_at__gte=now,
            followed_up_at__isnull=True,
        )
    if role == 'student':
        follow_up_items = Intervention.objects.none()
    else:
        follow_up_items = follow_up_items.select_related('student').order_by('follow_up_due_at')[:10]
    intervention_count = Intervention.objects.filter(student__in=scoped_students).count()
    department_distribution = []
    if role == 'dean':
        department_distribution = list(
            scoped_students.order_by().values('department')
            .annotate(student_count=Count('pk', distinct=True))
            .order_by('department')[:30]
        )
    course_heatmap = []
    if role == 'hod':
        heatmap_rows = snapshots.order_by().values(
            'band',
            course=F('student__enrolments__course__code'),
        ).annotate(
            student_count=Count('student_id', distinct=True),
        ).exclude(course__isnull=True).order_by('course', 'band')
        heatmap = {}
        for row in heatmap_rows:
            course = heatmap.setdefault(
                row['course'],
                {
                    'course': row['course'],
                    'low': 0,
                    'watch': 0,
                    'elevated': 0,
                    'high': 0,
                },
            )
            course[row['band']] = row['student_count']
        course_heatmap = list(heatmap.values())
    mentor_response_rows = []
    if role == 'hod':
        mentor_response_rows = list(
            all_alerts.filter(mentor__isnull=False).order_by().values(
                'mentor_id',
                'mentor__name',
            ).annotate(
                alert_count=Count('pk'),
                acknowledged_count=Count(
                    'pk', filter=Q(acknowledged_at__isnull=False)
                ),
                open_count=Count(
                    'pk', filter=~Q(status=Alert.STATUS_RESOLVED)
                ),
                average_response=Avg(ExpressionWrapper(
                    F('acknowledged_at') - F('created_at'),
                    output_field=DurationField(),
                )),
            ).order_by('mentor__name')
        )
    aggregate_alert_metrics = all_alerts.aggregate(
        count=Count('pk'),
        resolved=Count('pk', filter=Q(status=Alert.STATUS_RESOLVED)),
        average_response=Avg(ExpressionWrapper(
            F('acknowledged_at') - F('created_at'),
            output_field=DurationField(),
        )),
    )
    institution_audit_count = (
        AuditEntry.objects.filter(
            institution_id=request.user.profile.institution_id,
            created_at__gte=now - timedelta(days=30),
        ).count()
        if role == 'dean' else 0
    )
    intervention_outcomes = (
        _intervention_outcome_metrics(scoped_students)
        if role in {'hod', 'dean'} else None
    )
    mentor_data = {}
    mentor_profile = FacultyMentor.objects.filter(user=request.user).first() if role == 'mentor' else None
    if role == 'mentor':
        mentor_data = _mentor_workspace_data(
            scoped_students,
            request.user.pk,
            selected_mentor_semester,
        )
        mentor_data['mentor_semesters'] = mentor_semesters
        mentor_data['selected_mentor_semester'] = selected_mentor_semester
    dashboard_templates = {
        'student': 'riskapp/student/dashboard.html',
        'instructor': 'riskapp/dashboard_instructor.html',
        'mentor': 'riskapp/mentor/dashboard.html',
        'hod': 'riskapp/dashboard_hod.html',
        'dean': 'riskapp/dashboard_dean.html',
    }
    return render(request, dashboard_templates.get(role, 'riskapp/dashboard.html'), {
        'snapshots': snapshots.order_by('-computed_at')[:20],
        'alerts': alerts.order_by('-created_at')[:20],
        'mentor_count': summary['mentor_count'],
        'summary': summary,
        'open_alert_count': open_alerts.count(),
        'overdue_follow_up_count': overdue_follow_ups.count(),
        'now': now,
        'risk_distribution': risk_distribution,
        'trend_points': trend_points,
        'trend_has_data': bool(series_values),
        'attendance_line': attendance_line,
        'assessment_line': assessment_line,
        'trend_chart_data': trend_chart_data,
        'trend_chart_rows': trend_chart_rows,
        'trend_chart_headers': ['Date', 'Attendance average', 'Assessment average'],
        'band_chart_data': band_chart_data,
        'band_chart_rows': band_chart_rows,
        'band_chart_headers': ['Support band', 'Students', 'Share (%)'],
        'trend_start': trend_start,
        'trend_end': trend_end,
        'average_attendance': averages,
        'average_attendance_band': average_attendance_band,
        'average_attendance_label': (
            BAND_LABELS[average_attendance_band] if average_attendance_band else None
        ),
        'average_assessment': performance_average,
        'average_assessment_band': average_assessment_band,
        'average_assessment_label': (
            BAND_LABELS[average_assessment_band] if average_assessment_band else None
        ),
        'assignment_total': assignment_total,
        'assignment_completion_rate': assignment_completion_rate,
        'assignment_completion_band': assignment_completion_band,
        'assignment_completion_label': (
            BAND_LABELS[assignment_completion_band] if assignment_completion_band else None
        ),
        'academic_target': ACADEMIC_TARGET,
        'lms_summary': lms_summary,
        'student_record': student_record,
        'student_recent_activity': student_recent_activity,
        'student_dashboard_data': student_dashboard,
        'student_dashboard_next_session': student_dashboard.get('next_session'),
        'student_mentor_initials': student_dashboard.get('mentor_initials', ''),
        'student_data_stale_sources': student_dashboard.get('stale_sources', []),
        'student_snapshot': student_snapshot,
        'student_historical_snapshot': student_historical_snapshot,
        'student_risk_quality': student_risk_quality,
        'student_history': student_history,
        'open_chat_request': open_chat_request,
        'support_actions': support_actions,
        'student_charts': student_chart_data,
        'student_chart_headers': {
            'attendance': ['Month', 'Attendance (%)', 'Internal marks (%)'],
            'assessments': ['Course', 'Average marks (%)'],
            'assignments': ['Month', 'Submitted', 'Not submitted'],
            'lms': ['Month', 'Logins', 'Resource views'],
            'performance': ['Month', 'Mean recorded percentage'],
            'risk_scores': ['Date', 'Risk score'],
        },
        'current_term_start': settings.CURRENT_TERM_START,
        'teaching_sections': teaching_sections,
        'department_sections': department_sections,
        'follow_up_items': follow_up_items,
        'intervention_count': intervention_count,
        'department_distribution': department_distribution,
        'course_heatmap': course_heatmap,
        'mentor_response_rows': mentor_response_rows,
        'intervention_outcomes': intervention_outcomes,
        'aggregate_alert_metrics': aggregate_alert_metrics,
        'institution_audit_count': institution_audit_count,
        'visible_student_count': scoped_students.count(),
        'filter_values': filter_values,
        'courses': courses,
        'is_aggregate_admin': role == 'admin',
        'user_role': role,
        'mentor_profile': mentor_profile,
        **mentor_data,
    })


@role_required()
@require_POST
def request_mentor_chat(request):
    if get_user_role(request) != 'student':
        return HttpResponseForbidden('Only students can request a mentor conversation.')
    student = get_object_or_404(
        visible_students(request.user).select_related('mentor__user'),
        user=request.user,
    )
    note = request.POST.get('message', '').strip()
    try:
        with transaction.atomic():
            chat_request, created = create_mentor_chat_request(student, note)
            if created:
                record_audit(
                    'mentor_chat.requested',
                    actor=request.user.username,
                    institution_id=student.institution_id,
                    details={'request_id': chat_request.pk},
                )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        if created:
            messages.success(request, 'Your mentor will be notified that you would like to talk.')
        elif note:
            messages.success(request, 'Your note has been sent to your mentor.')
        else:
            messages.success(request, 'Your mentor has been reminded about your open request.')
    return redirect('dashboard')


@role_required('student')
@require_GET
def student_portal_section(request, section):
    from .inbox import _legacy_scope_queryset
    from .student_mentoring import mentor_initials

    student = get_object_or_404(
        visible_students(request.user)
        .select_related('mentor', 'institution')
        .prefetch_related('enrolments__course', 'enrolments__section'),
        user=request.user,
    )
    profile_programme = ''
    profile_department = ''
    mentor_avatar_initials = ''
    if section == 'profile':
        profile_programme = (student.programme or '').strip()
        profile_department = (student.department or '').strip()
        if profile_programme and profile_department:
            if profile_programme.casefold() == profile_department.casefold():
                profile_department = ''
            elif profile_programme.casefold().endswith(profile_department.casefold()):
                programme_prefix = profile_programme[:-len(profile_department)]
                if programme_prefix and programme_prefix[-1] in ' \t-/·':
                    profile_programme = programme_prefix.rstrip(' \t-/·')
        if student.mentor:
            mentor_avatar_initials = mentor_initials(student.mentor.name, student.mentor.email)
    attendance_courses = []
    attendance_history = []
    attendance_trend = {
        'labels': [],
        'datasets': [],
        'date_range': '',
        'target': attendance_logic.TARGET,
        'target_label': attendance_logic.TARGET_LABEL,
        'percent_min': attendance_logic.PERCENT_MIN,
        'percent_max': attendance_logic.PERCENT_MAX,
        'band_ranges': attendance_logic.BAND_RANGES,
        'band_legend': attendance_logic.BAND_LEGEND,
    }
    if section == 'attendance':
        attendance_rows = list(
            student.attendance_records.values(
                'pk',
                'course_id',
                'attended',
                'total',
                'recorded_on',
                course_code=F('course__code'),
                course_name=F('course__name'),
            )
            .order_by('recorded_on', 'pk')
        )
        attendance_courses = attendance_logic.summarize(attendance_rows)
        attendance_history = attendance_logic.add_deltas(attendance_rows)[:50]
        attendance_trend = attendance_logic.chart_payload(
            attendance_rows,
            timezone.localdate() - timedelta(days=365),
        )
    assessment_records = student.assessment_records.select_related('course').order_by('-recorded_on')[:50]
    assignment_records = (
        student.assignments.select_related('course').order_by('-due_date')[:50]
        if section == 'assignments' else []
    )
    lms_records = student.lms_activity.select_related('course').order_by('-activity_date')[:50]
    snapshot = student.risk_snapshots.select_related('model_version').order_by(
        '-computed_at', '-pk'
    ).first()
    interventions = (
        Intervention.objects.filter(student=student).select_related('mentor').order_by('-created_at')[:20]
        if section != 'planner' else []
    )
    notifications = _legacy_scope_queryset(request.user, 'student').order_by('-created_at')[:20]
    open_chat_request = MentorChatRequest.objects.filter(
        student=student,
        status__in=MentorChatRequest.OPEN_STATUSES,
    ).exists()
    section_context = {
        'profile': {
            'title': 'My academic profile',
            'template': 'profile.html',
            'description': 'Your enrolment and academic record in one place.',
        },
        'planner': {
            'title': 'My academic planner',
            'template': 'planner.html',
            'description': 'Upcoming assignment deadlines and scheduled mentor check-ins.',
        },
        'attendance': {
            'title': 'My attendance',
            'template': 'attendance.html',
            'description': 'Attendance records for your enrolled courses.',
        },
        'assessments': {
            'title': 'My assessments',
            'template': 'assessments.html',
            'description': 'Published internal assessment results by course.',
        },
        'assignments': {
            'title': 'Assignment tracker',
            'template': 'assignment_tracker.html',
            'description': 'Submitted work and upcoming due dates.',
        },
        'lms': {
            'title': 'LMS activity',
            'template': 'lms_activity.html',
            'description': 'Your recent learning-platform activity.',
        },
        'risk': {
            'title': 'My risk analysis',
            'template': 'risk_analysis.html',
            'description': 'A transparent, supportive explanation of your current indicators.',
        },
        'recommendations': {
            'title': 'Recommended actions',
            'template': 'recommendations.html',
            'description': 'Practical ideas based on your recorded academic indicators.',
        },
        'mentoring': {
            'title': 'Mentoring sessions',
            'template': 'mentor.html',
            'description': 'Your assigned mentor and scheduled follow-ups.',
        },
        'notifications': {
            'title': 'Notifications',
            'template': 'notifications.html',
            'description': 'Updates and reminders sent to your account.',
        },
        'progress': {
            'title': 'My progress',
            'template': 'progress.html',
            'description': 'Your academic history and support check-ins over time.',
        },
        'support': {
            'title': 'Help & support',
            'template': 'support.html',
            'description': 'Privacy, support contacts, and ways to get help.',
        },
    }
    if section not in section_context:
        raise Http404
    profile_courses = []
    if section == 'profile':
        enrolments_by_course = {}
        course_ids = set()
        for enrolment in student.enrolments.all():
            course_ids.add(enrolment.course_id)
            enrolments_by_course.setdefault(enrolment.course_id, []).append(enrolment)

        for records in (
            student.attendance_records,
            student.assessment_records,
            student.assignments,
            student.lms_activity,
        ):
            course_ids.update(records.values_list('course_id', flat=True))

        institution_courses = Course.objects.filter(pk__in=course_ids).filter(
            Q(institution_id=student.institution_id) | Q(institution__isnull=True)
        ).order_by('code')
        profile_courses = [
            {
                'course': course,
                'enrolments': enrolments_by_course.get(course.pk, []),
            }
            for course in institution_courses
        ]
    support_actions = _student_recommendation_items(student, snapshot)
    planner_data = (
        student_planner_data(
            student,
            today=timezone.localdate(),
            now=timezone.now(),
        )
        if section == 'planner'
        else {}
    )
    return render(request, f"riskapp/student/{section_context[section]['template']}", {
        'student': student,
        'today': timezone.localdate(),
        'section': section,
        'section_page': section_context[section],
        'profile_programme': profile_programme,
        'profile_department': profile_department,
        'mentor_avatar_initials': mentor_avatar_initials,
        'profile_courses': profile_courses,
        'attendance_history': attendance_history,
        'attendance_courses': attendance_courses,
        'attendance_trend': attendance_trend,
        'assessment_records': assessment_records,
        'assignment_records': assignment_records,
        'planner_data': planner_data,
        'lms_records': lms_records,
        'snapshot': snapshot,
        'risk_history': student.risk_snapshots.select_related('model_version').order_by('-computed_at')[:12],
        'support_actions': support_actions,
        'interventions': interventions,
        'notifications': notifications,
        'student_alerts': Alert.objects.filter(student=student).order_by('-created_at')[:10],
        'open_chat_request': open_chat_request,
    })


def _ical_escape(value):
    return (
        str(value)
        .replace('\\', '\\\\')
        .replace('\r\n', '\n')
        .replace('\r', '\n')
        .replace('\n', '\\n')
        .replace(';', '\\;')
        .replace(',', '\\,')
    )


def _ical_fold_line(line):
    folded = []
    current = ''
    byte_count = 0
    for character in line:
        character_bytes = len(character.encode('utf-8'))
        if current and byte_count + character_bytes > 75:
            folded.append(current)
            current = character
            byte_count = 1 + character_bytes
        else:
            current += character
            byte_count += character_bytes
    folded.append(current)
    return '\r\n '.join(folded)


@role_required('student')
@require_GET
def student_calendar_export(request):
    student = get_object_or_404(visible_students(request.user), user=request.user)
    now = timezone.now()
    today = timezone.localdate(now)
    planner_data = student_planner_data(student, today=today, now=now)
    stamp = now.astimezone(datetime_timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    lines = [
        'BEGIN:VCALENDAR',
        'VERSION:2.0',
        'PRODID:-//Academic Risk Radar//Student Planner//EN',
        'CALSCALE:GREGORIAN',
        'X-WR-CALNAME:Academic Risk Radar Student Planner',
        'X-WR-TIMEZONE:Asia/Kolkata',
        'BEGIN:VTIMEZONE',
        'TZID:Asia/Kolkata',
        'X-LIC-LOCATION:Asia/Kolkata',
        'BEGIN:STANDARD',
        'DTSTART:19700101T000000',
        'TZOFFSETFROM:+0530',
        'TZOFFSETTO:+0530',
        'TZNAME:IST',
        'END:STANDARD',
        'END:VTIMEZONE',
    ]
    for item in planner_data['calendar_items']:
        if item['kind'] == 'follow_up':
            local_due_at = timezone.localtime(item['due_at'])
            start_line = (
                f'DTSTART;TZID=Asia/Kolkata:'
                f'{local_due_at.strftime("%Y%m%dT%H%M%S")}'
            )
            end_line = 'DURATION:PT30M'
        else:
            start = item['date'].strftime('%Y%m%d')
            end = (item['date'] + timedelta(days=1)).strftime('%Y%m%d')
            start_line = f'DTSTART;VALUE=DATE:{start}'
            end_line = f'DTEND;VALUE=DATE:{end}'
        lines.extend((
            'BEGIN:VEVENT',
            f'UID:planner-{item["kind"]}-{item["id"]}@academic-risk-radar',
            f'DTSTAMP:{stamp}',
            start_line,
            end_line,
            f'SUMMARY:{_ical_escape(item["title"])}',
            f'DESCRIPTION:{_ical_escape(item["description"])}',
            'END:VEVENT',
        ))
    lines.append('END:VCALENDAR')
    response = HttpResponse(
        '\r\n'.join(_ical_fold_line(line) for line in lines) + '\r\n',
        content_type='text/calendar; charset=utf-8',
    )
    response['Content-Disposition'] = 'attachment; filename="academic-planner.ics"'
    return response


@role_required('student')
@require_POST
def complete_student_action(request, action_key):
    student = get_object_or_404(visible_students(request.user), user=request.user)
    snapshot = student.risk_snapshots.order_by('-computed_at', '-pk').first()
    valid_keys = {item['key'] for item in _student_recommendation_items(student, snapshot)}
    if action_key not in valid_keys:
        raise Http404
    completed_value = request.POST.get('completed', 'true')
    if completed_value not in {'true', 'false'}:
        return HttpResponseBadRequest('completed must be true or false.')
    completed = completed_value == 'true'
    if completed:
        progress, created = StudentActionProgress.objects.get_or_create(
            student=student,
            action_key=action_key,
            defaults={
                'status': StudentActionProgress.STATUS_DONE,
                'due_date': timezone.localdate() + timedelta(days=7),
            },
        )
        changed = created
        if not created and progress.status != StudentActionProgress.STATUS_DONE:
            now = timezone.now()
            if progress.status in {
                StudentActionProgress.STATUS_TODO,
                StudentActionProgress.STATUS_SKIPPED,
            }:
                if progress.status == StudentActionProgress.STATUS_SKIPPED:
                    transition_action_status(progress, StudentActionProgress.STATUS_TODO, now=now)
                transition_action_status(
                    progress,
                    StudentActionProgress.STATUS_IN_PROGRESS,
                    now=now,
                )
            transition_action_status(progress, StudentActionProgress.STATUS_DONE, now=now)
            changed = True
    else:
        progress = StudentActionProgress.objects.filter(
            student=student,
            action_key=action_key,
        ).first()
        if progress is None:
            changed = False
        elif progress.status in {
            StudentActionProgress.STATUS_DONE,
            StudentActionProgress.STATUS_SKIPPED,
        }:
            transition_action_status(
                progress,
                StudentActionProgress.STATUS_TODO,
                now=timezone.now(),
            )
            changed = True
        else:
            return HttpResponseBadRequest('Only a completed or skipped action can be reopened.')
    if changed:
        record_audit(
            'student.recommendation.completed' if completed else 'student.recommendation.reopened',
            actor=request.user.username,
            details={'action_key': action_key},
            institution_id=student.institution_id,
        )
    return redirect(
        'student_recommendations'
        if request.POST.get('return_to') == 'recommendations' else 'dashboard'
    )


@role_required('mentor')
@require_GET
def mentor_section(request, section):
    mentor = FacultyMentor.objects.filter(user=request.user).first()
    if mentor is None:
        raise Http404
    students = visible_students(request.user).select_related('mentor', 'institution')
    data = _mentor_workspace_data(students, request.user.pk)
    interventions = Intervention.objects.filter(
        student__in=students,
    ).select_related('student', 'mentor').order_by('-created_at')[:100]
    pending_follow_up_queryset = Intervention.objects.filter(
        student__in=students,
        follow_up_due_at__isnull=False,
        status__in=(Intervention.STATUS_PLANNED, Intervention.STATUS_FOLLOW_UP),
        followed_up_at__isnull=True,
    ).select_related('student').order_by('follow_up_due_at')
    pending_follow_up_count = pending_follow_up_queryset.count()
    pending_follow_ups = pending_follow_up_queryset[:50]
    sessions = MentorChatRequest.objects.filter(
        mentor=mentor,
        status__in=MentorChatRequest.OPEN_STATUSES,
    ).select_related('student').order_by('-created_at')[:50]
    section_pages = {
        'interventions': ('Intervention records', 'Review support provided and record the next step.'),
        'sessions': ('Mentoring sessions', 'Review requested check-ins and scheduled follow-ups.'),
        'progress': ('Progress tracking', 'Compare recent risk indicators and mentoring outcomes.'),
        'reports': ('Mentor reports', 'Export reports for your assigned mentees only.'),
        'profile': ('Mentor profile', 'Your mentoring account and assigned student scope.'),
    }
    if section not in section_pages:
        raise Http404
    return render(request, 'riskapp/mentor/section.html', {
        **data,
        'section': section,
        'section_title': section_pages[section][0],
        'section_description': section_pages[section][1],
        'mentor_profile': mentor,
        'now': timezone.localtime(),
        'intervention_types': MENTOR_INTERVENTION_TYPES,
        'interventions': interventions,
        'pending_follow_ups': pending_follow_ups,
        'pending_follow_up_count': pending_follow_up_count,
        'mentor_sessions': sessions,
        'mentor_outcomes': _intervention_outcome_metrics(students),
        'mentor_alert_count': Alert.objects.filter(student__in=students).count(),
        'mentor_open_alert_count': Alert.objects.filter(
            student__in=students,
            mentor=mentor,
        ).exclude(status=Alert.STATUS_RESOLVED).count(),
    })


@role_required('mentor')
@require_POST
def mentor_close_session_request(request, request_id):
    mentor = FacultyMentor.objects.filter(user=request.user).first()
    if mentor is None:
        raise Http404
    chat_request = get_object_or_404(
        MentorChatRequest.objects.filter(
            mentor=mentor,
            student__in=visible_students(request.user),
            status__in=MentorChatRequest.OPEN_STATUSES,
        ).select_related('student'),
        pk=request_id,
    )
    try:
        close_mentor_chat_request(chat_request)
    except ValidationError as error:
        messages.error(request, '; '.join(error.messages))
        return redirect('mentor_sessions')
    record_audit(
        'mentor_chat.closed',
        request.user.username,
        {'request_id': chat_request.pk, 'student_id': chat_request.student_id},
        institution_id=chat_request.institution_id,
    )
    messages.success(
        request,
        'The session request was closed. The student can request another session if needed.',
    )
    return redirect('mentor_sessions')


@role_required()
def analytics(request):
    if not can_export_risk_bands(request.user):
        return HttpResponseForbidden('Cohort risk analytics are not available to this account.')
    role, students, filters, error = _analytics_scope(request)
    if error:
        return error
    if role == 'student':
        return HttpResponseForbidden('Students can view their individual risk profile, not cohort analytics.')
    current_snapshots = _latest_snapshots(students)
    if filters['from']:
        current_snapshots = current_snapshots.filter(
            computed_at__date__gte=parse_date(filters['from'])
        )
    if filters['to']:
        current_snapshots = current_snapshots.filter(
            computed_at__date__lte=parse_date(filters['to'])
        )
    insufficient_data_count = current_snapshots.filter(
        status=RiskSnapshot.STATUS_INSUFFICIENT_DATA,
    ).count()
    snapshots = current_snapshots.filter(
        status=RiskSnapshot.STATUS_SCORED,
    )
    allowed_course_ids = instructor_course_ids(request.user) if role == 'instructor' else None
    if filters['band']:
        snapshots = snapshots.filter(band=filters['band'])
    if filters['from']:
        snapshots = snapshots.filter(computed_at__date__gte=parse_date(filters['from']))
    if filters['to']:
        snapshots = snapshots.filter(computed_at__date__lte=parse_date(filters['to']))
    by_band = list(snapshots.values('band').annotate(count=Count('id')).order_by('band'))
    band_total = sum(item['count'] for item in by_band)
    for item in by_band:
        item['percentage'] = round(item['count'] * 100.0 / band_total, 1) if band_total else 0
    average_score = snapshots.aggregate(avg_score=Avg('score'))['avg_score'] or 0
    course_snapshots = snapshots
    if allowed_course_ids is not None:
        course_snapshots = snapshots.filter(
            student__enrolments__course_id__in=allowed_course_ids
        )
    course_distribution = _risk_distribution(course_snapshots, 'student__enrolments__course__code')
    programme_distribution = _risk_distribution(snapshots, 'student__programme')
    department_distribution = _risk_distribution(snapshots, 'student__department')
    trend_snapshots = RiskSnapshot.objects.filter(student__in=students)
    trend_snapshots = trend_snapshots.filter(status=RiskSnapshot.STATUS_SCORED)
    if filters['band']:
        trend_snapshots = trend_snapshots.filter(band=filters['band'])
    if filters['from']:
        trend_snapshots = trend_snapshots.filter(
            computed_at__date__gte=parse_date(filters['from'])
        )
    elif filters['to']:
        trend_snapshots = trend_snapshots.filter(
            computed_at__date__gte=parse_date(filters['to']) - timedelta(days=89)
        )
    else:
        trend_snapshots = trend_snapshots.filter(
            computed_at__gte=timezone.now() - timedelta(days=90)
        )
    if filters['to']:
        trend_snapshots = trend_snapshots.filter(
            computed_at__date__lte=parse_date(filters['to'])
        )
    trend_over_time = list(
        trend_snapshots
        .annotate(day=TruncDate('computed_at')).values('day', 'band')
        .annotate(count=Count('id'), average_score=Avg('score')).order_by('day')[:500]
    )
    daily_scores = list(
        trend_snapshots.annotate(day=TruncDate('computed_at')).values('day')
        .annotate(average=Avg('score')).order_by('day')[:500]
    )
    trend_line = ''
    if daily_scores:
        scores = [float(row['average']) for row in daily_scores if row['average'] is not None]
        if scores:
            low, high = min(scores), max(scores)
            spread = max(high - low, 1.0)
            first_day = daily_scores[0]['day']
            last_day = daily_scores[-1]['day']
            day_span = max((last_day - first_day).days, 1)
            trend_line = ' '.join(
                f"{round((row['day'] - first_day).days * 1000 / day_span, 2)},"
                f"{round(160 - ((float(row['average']) - low) / spread * 130), 2)}"
                for row in daily_scores
                if row['average'] is not None
            )
    alerts = Alert.objects.filter(student__in=students)
    response_time = alerts.filter(acknowledged_at__isnull=False).aggregate(
        average=Avg(ExpressionWrapper(
            F('acknowledged_at') - F('created_at'), output_field=DurationField()
        ))
    )['average']
    acknowledged = alerts.filter(acknowledged_at__isnull=False).count()
    overdue = alerts.filter(
        breach_at__lt=timezone.now(), acknowledged_at__isnull=True
    ).count()
    interventions = Intervention.objects.filter(student__in=students)
    outcome_metrics = _intervention_outcome_metrics(students)
    resolved_count = alerts.filter(status=Alert.STATUS_RESOLVED).count()
    alert_count = alerts.count()
    return render(request, 'riskapp/analytics.html', {
        'band_breakdown': by_band,
        'average_score': average_score,
        'insufficient_data_count': insufficient_data_count,
        'course_distribution': course_distribution,
        'programme_distribution': programme_distribution,
        'department_distribution': department_distribution,
        'trend_over_time': trend_over_time,
        'trend_line': trend_line,
        'trend_has_data': bool(trend_line),
        'average_response_time': response_time,
        'acknowledgement_rate': round(acknowledged * 100.0 / (acknowledged + overdue), 1)
        if acknowledged + overdue else 0,
        'closure_rate': round(resolved_count * 100.0 / alert_count, 1) if alert_count else 0,
        'intervention_count': interventions.count(),
        'outcome_metrics': outcome_metrics,
        'false_positive_queue': alerts.filter(false_positive_flagged_at__isnull=False).count(),
        'show_students': role in {'mentor', 'instructor', 'hod'},
        'students': students.select_related('mentor')[:20],
        'user_role': role,
        'report_filters': filters,
        'departments': students.order_by().values_list('department', flat=True).distinct(),
        'programmes': students.order_by().values_list('programme', flat=True).distinct(),
        'courses': list(
            Section.objects.filter(instructor=request.user)
            .values_list('course__code', flat=True).distinct()
            if role == 'instructor' else
            students.values_list('enrolments__course__code', flat=True).distinct()
        ),
    })


@role_required()
def admin_dashboard(request):
    if get_user_role(request) != 'admin':
        return HttpResponseForbidden('Only system administrators can access this dashboard.')
    institution_id = request.user.profile.institution_id
    alerts = Alert.objects.filter(student__institution_id=institution_id)
    now = timezone.now()
    alert_metrics = alerts.aggregate(
        volume=Count('pk'),
        acknowledged=Count('pk', filter=Q(acknowledged_at__isnull=False)),
        overdue=Count(
            'pk',
            filter=Q(breach_at__lt=now, acknowledged_at__isnull=True),
        ),
    )
    evaluated_sla_alerts = alerts.filter(breach_at__isnull=False).filter(
        Q(acknowledged_at__isnull=False) | Q(breach_at__lt=now)
    )
    evaluated_sla_count = evaluated_sla_alerts.count()
    acknowledged_on_time_count = evaluated_sla_alerts.filter(
        acknowledged_at__lte=F('breach_at'),
    ).count()
    versions = RiskModelVersion.objects.filter(institution_id=institution_id).order_by('-effective_from')
    imports = DataImportLog.objects.filter(institution_id=institution_id).order_by('-uploaded_at')[:10]
    quarantined = QuarantinedRecord.objects.filter(
        import_log__institution_id=institution_id
    ).order_by('-created_at')[:10]
    context = {
        'versions': versions,
        'imports': imports,
        'quarantined': quarantined,
        'role_account_counts': UserProfile.objects.filter(
            institution_id=institution_id,
        ).values('role').annotate(count=Count('user_id')).order_by('role'),
        'active_account_count': User.objects.filter(
            profile__institution_id=institution_id,
            is_active=True,
        ).count(),
        'total_account_count': UserProfile.objects.filter(
            institution_id=institution_id,
        ).count(),
        'student_count': Student.objects.filter(institution_id=institution_id).count(),
        'faculty_count': UserProfile.objects.filter(
            institution_id=institution_id,
            role__in=('instructor', 'mentor', 'hod', 'dean'),
        ).count(),
        'department_count': Student.objects.filter(
            institution_id=institution_id,
        ).exclude(department='').values('department').distinct().count(),
        'failed_import_count': DataImportLog.objects.filter(
            institution_id=institution_id, status='failed',
        ).count(),
        'alert_volume': alert_metrics['volume'],
        'acknowledged_alert_count': alert_metrics['acknowledged'],
        'overdue_alert_count': alert_metrics['overdue'],
        'acknowledgement_sla_rate': (
            round(acknowledged_on_time_count * 100.0 / evaluated_sla_count, 1)
            if evaluated_sla_count else None
        ),
        'quarantined_count': QuarantinedRecord.objects.filter(
            import_log__institution_id=institution_id,
        ).count(),
        'recent_audit_entries': AuditEntry.objects.filter(
            institution_id=institution_id,
        ).order_by('-created_at')[:8],
        'recent_imports': imports,
    }
    return render(request, 'riskapp/admin_dashboard.html', context)


@role_required()
def model_versions(request):
    if get_user_role(request) != 'admin':
        return HttpResponseForbidden('Only system administrators can manage model versions.')
    institution_id = request.user.profile.institution_id
    versions = RiskModelVersion.objects.filter(institution_id=institution_id).order_by('-effective_from')
    if request.method == 'POST':
        action = request.POST.get('action', 'create')
        if action == 'recompute':
            department = request.POST.get('department', '').strip()
            departments = set(
                institution_students(request.user).exclude(department='').values_list(
                    'department', flat=True
                ).distinct()
            )
            if department and department not in departments:
                messages.error(request, 'Choose a department in your institution.')
                return redirect('model_versions')
            from .tasks import recompute_institution_risks

            recompute_institution_risks.delay(institution_id, department or None)
            record_audit(
                'risk.recompute_requested', request.user.username, {},
                institution_id=institution_id,
            )
            messages.success(request, 'Cohort recomputation has been queued.')
            return redirect('model_versions')
        if action == 'activate':
            version = get_object_or_404(versions, pk=request.POST.get('version_id'))
            with transaction.atomic():
                previous_versions = list(
                    versions.filter(is_active=True).values_list('version_name', flat=True)
                )
                RiskModelVersion.objects.filter(institution_id=institution_id).exclude(
                    pk=version.pk
                ).update(is_active=False)
                version.is_active = True
                version.effective_from = timezone.now()
                version.save(update_fields=['is_active', 'effective_from'])
                record_audit(
                    'model.activated',
                    request.user.username,
                    {
                        'before': {'active_versions': previous_versions},
                        'after': {'active_version': version.version_name},
                    },
                    institution_id=institution_id,
                )
            messages.success(request, f'Model version {version.version_name} activated.')
            return redirect('model_versions')
        try:
            version_name = (request.POST.get('version_name') or '').strip()
            if not version_name:
                raise ValidationError('A model version name is required.')
            if RiskModelVersion.objects.filter(
                version_name=version_name, institution_id=institution_id,
            ).exists():
                raise ValidationError('That version name already exists in your institution.')
            model = _model_from_post(request.POST, version_name)
            model.institution_id = institution_id
            if request.POST.get('action') == 'preview':
                preview = _model_preview(model, institution_students(request.user))
                return render(request, 'riskapp/model_versions.html', {
                    'versions': versions, 'preview': preview, 'form_values': request.POST,
                })
            with transaction.atomic():
                RiskModelVersion.objects.filter(institution_id=institution_id).update(is_active=False)
                model.is_active = True
                model.full_clean()
                model.save()
                record_audit('model.created', request.user.username, {
                    'version': model.version_name,
                    'weights': {
                        'attendance': model.attendance_weight,
                        'assessment': model.assessment_weight,
                        'assignment': model.assignment_weight,
                        'lms': model.lms_weight,
                    },
                    'thresholds': {
                        'watch': model.low_threshold,
                        'elevated': model.medium_threshold,
                        'high': model.high_threshold,
                    },
                    'sudden_drop_k': model.sudden_drop_k,
                }, institution_id=institution_id)
            messages.success(request, f'Model version {model.version_name} created and activated.')
            return redirect('model_versions')
        except ValidationError as exc:
            messages.error(request, '; '.join(exc.messages))
    model = active_risk_model(institution_id)
    return render(request, 'riskapp/model_versions.html', {
        'versions': versions,
        'preview': _model_preview(model, institution_students(request.user)),
        'form_values': model,
        'departments': institution_students(request.user).exclude(
            department=''
        ).order_by().values_list('department', flat=True).distinct(),
    })


@role_required()
def data_imports(request):
    if get_user_role(request) != 'admin':
        return HttpResponseForbidden('Only system administrators can manage data imports.')
    profile = getattr(request.user, 'profile', None)
    if profile is None or profile.institution_id is None:
        return HttpResponseForbidden('An institution assignment is required to manage imports.')
    if request.method == 'POST':
        if request.POST.get('action') == 'add_course':
            form = CourseCatalogForm(request.POST)
            if form.is_valid():
                course = form.save(commit=False)
                course.institution_id = profile.institution_id
                try:
                    with transaction.atomic():
                        course.save()
                except IntegrityError:
                    if Course.objects.filter(code=course.code).exists():
                        messages.error(request, 'That course code is already registered. Use a unique course code.')
                    else:
                        raise
                else:
                    record_audit(
                        'course.created',
                        actor=request.user.username,
                        institution_id=profile.institution_id,
                        details={'course_id': course.pk, 'code': course.code},
                    )
                    messages.success(
                        request,
                        'Subject added. You can now upload the file or reprocess matching quarantined rows.',
                    )
            else:
                messages.error(request, f'Could not add subject: {form.errors.as_text()}')
            return redirect('data_imports')
        uploaded_file = request.FILES.get('file')
        source_type = request.POST.get('source_type', '')
        if not uploaded_file:
            messages.error(request, 'Choose a CSV or Excel file to import.')
        elif source_type not in SOURCE_ADAPTERS:
            messages.error(request, 'Choose a supported import source.')
        elif uploaded_file.size > MAX_IMPORT_SIZE:
            messages.error(request, 'Import files must be 10 MB or smaller.')
        else:
            process_import_file.delay(
                base64.b64encode(uploaded_file.read()).decode('ascii'),
                uploaded_file.name,
                uploaded_file.content_type or 'application/octet-stream',
                source_type,
                request.user.pk,
            )
            messages.success(request, 'Import queued. Refresh this page to see the batch result.')
        return redirect('data_imports')
    institution_id = profile.institution_id
    quarantine_queryset = QuarantinedRecord.objects.filter(
        institution_id=institution_id,
        status=QuarantinedRecord.STATUS_PENDING,
    ).only(
        'pk', 'source_type', 'row_number', 'error_message', 'raw_payload', 'created_at'
    ).order_by('-created_at')
    quarantined_rows = Paginator(quarantine_queryset, 10).get_page(
        request.GET.get('review_page')
    )
    for row in quarantined_rows:
        row.payload_json = json.dumps(row.raw_payload, ensure_ascii=False, indent=2)
        row.expected_fields = sorted(SOURCE_ADAPTERS[row.source_type].required_columns)
    logs = Paginator(
        DataImportLog.objects.filter(institution_id=institution_id).order_by('-uploaded_at'),
        10,
    ).get_page(request.GET.get('batch_page'))
    return render(request, 'riskapp/data_imports.html', {
        'logs': logs,
        'quarantined': quarantined_rows,
        'pending_review_count': quarantined_rows.paginator.count,
        'connector_health': connector_health(institution_id),
        'course_count': Course.objects.filter(institution_id=institution_id).count(),
        'course_form': CourseCatalogForm(),
    })


@role_required()
@require_POST
def reprocess_quarantined(request, record_id):
    profile = getattr(request.user, 'profile', None)
    if get_user_role(request) != 'admin' or profile is None or profile.institution_id is None:
        return HttpResponseForbidden('Only institution administrators can review quarantined rows.')
    try:
        payload = json.loads(request.POST.get('payload', ''))
    except json.JSONDecodeError:
        messages.error(request, 'Corrected row must be valid JSON.')
        return redirect('data_imports')
    if not isinstance(payload, dict):
        messages.error(request, 'Corrected row must be a JSON object.')
        return redirect('data_imports')
    try:
        log = reprocess_quarantined_record(
            record_id, profile.institution_id, request.user, payload,
        )
    except QuarantinedRecord.DoesNotExist as exc:
        raise Http404('Pending quarantined row not found.') from exc
    except PermissionError as exc:
        return HttpResponseForbidden(str(exc))
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect('data_imports')
    if log.processed_records == 1 and log.quarantined_records == 0:
        messages.success(request, 'Corrected row was reprocessed successfully.')
    else:
        messages.error(request, 'The corrected row still needs attention; it remains in quarantine.')
    return redirect('data_imports')


@role_required()
@require_GET
def data_import_example(request, source_type):
    if get_user_role(request) != 'admin':
        return HttpResponseForbidden('Only institution administrators can download import examples.')
    institution_id = getattr(getattr(request.user, 'profile', None), 'institution_id', None)
    if institution_id is None:
        return HttpResponseForbidden('An institution assignment is required to download import examples.')
    headers = {
        'attendance': ['student_id', 'course_code', 'attended', 'total', 'recorded_on'],
        'assessment': ['student_id', 'course_code', 'score', 'max_score', 'assessment_name', 'recorded_on'],
        'assignment': ['student_id', 'course_code', 'assignment_name', 'submitted', 'due_date', 'submitted_on'],
        'lms': ['student_id', 'course_code', 'login_count', 'resource_views', 'activity_date'],
    }
    if source_type not in headers:
        return HttpResponseBadRequest('Unsupported CSV example source.')
    enrolment = Enrolment.objects.filter(
        student__institution_id=institution_id,
        course__institution_id=institution_id,
    ).select_related('student', 'course').order_by(
        'student__student_id', 'course__code', 'pk'
    ).first()
    if enrolment is None:
        return HttpResponseBadRequest(
            'No same-institution student/course enrolment is available for an example row.'
        )

    sample_date = timezone.localdate() - timedelta(days=60)
    while True:
        if source_type == 'attendance':
            key_exists = AttendanceRecord.objects.filter(
                student=enrolment.student, course=enrolment.course, recorded_on=sample_date,
            ).exists()
        elif source_type == 'assessment':
            key_exists = AssessmentRecord.objects.filter(
                student=enrolment.student, course=enrolment.course,
                assessment_name=f'ARR import example {sample_date.isoformat()}',
                recorded_on=sample_date,
            ).exists()
        elif source_type == 'assignment':
            key_exists = AssignmentSubmission.objects.filter(
                student=enrolment.student, course=enrolment.course,
                assignment_name=f'ARR import example {sample_date.isoformat()}',
            ).exists()
        else:
            key_exists = LmsActivity.objects.filter(
                student=enrolment.student, course=enrolment.course, activity_date=sample_date,
            ).exists()
        if not key_exists:
            break
        sample_date -= timedelta(days=1)

    date_value = sample_date.strftime('%d-%m-%Y')
    date_label = sample_date.isoformat()
    rows = {
        'attendance': [[enrolment.student.student_id, enrolment.course.code, 8, 10, date_value]],
        'assessment': [[
            enrolment.student.student_id, enrolment.course.code, 75, 100,
            f'ARR import example {date_label}', date_value,
        ]],
        'assignment': [[
            enrolment.student.student_id, enrolment.course.code,
            f'ARR import example {date_label}', 'true', date_value, date_value,
        ]],
        'lms': [[enrolment.student.student_id, enrolment.course.code, 2, 5, date_value]],
    }
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{source_type}-example.csv"'
    writer = csv.writer(response)
    writer.writerow(headers[source_type])
    writer.writerows(rows[source_type])
    return response


@role_required()
@require_http_methods(['GET', 'POST'])
def student_detail(request, student_id):
    student = visible_students(request.user).select_related('mentor').filter(pk=student_id).first()
    if student is None:
        return HttpResponseForbidden('You do not have permission to view this student profile.')
    role = get_user_role(request)
    snapshot = _current_student_snapshot(student)
    interventions = student.interventions.order_by('-created_at')[:10]
    can_intervene = can_manage_student(request.user, student)
    can_view_sources = can_view_raw_assessments(request.user)
    allowed_course_ids = instructor_course_ids(request.user) if role == 'instructor' else None
    assessment_records = student.assessment_records.select_related('course')
    attendance_records = student.attendance_records.select_related('course')
    assignment_records = student.assignments.select_related('course')
    lms_activity_records = student.lms_activity.select_related('course')
    if allowed_course_ids is not None:
        assessment_records = assessment_records.filter(course_id__in=allowed_course_ids)
        attendance_records = attendance_records.filter(course_id__in=allowed_course_ids)
        assignment_records = assignment_records.filter(course_id__in=allowed_course_ids)
        lms_activity_records = lms_activity_records.filter(course_id__in=allowed_course_ids)
    ai_response = None
    ai_form = AiSupportAssistantForm()
    ai_assistant_available = settings.AI_ASSISTANT_ENABLED and snapshot is not None
    ai_assistant_available = (
        ai_assistant_available
        and snapshot.status == RiskSnapshot.STATUS_SCORED
    )
    if request.method == 'POST':
        if role not in {'student', 'mentor', 'instructor', 'hod', 'dean'}:
            return HttpResponseForbidden('AI support guidance is not available to this account.')
        if not ai_assistant_available:
            return HttpResponseBadRequest('AI support guidance requires a current risk snapshot.')
        ai_form = AiSupportAssistantForm(request.POST)
        if ai_form.is_valid():
            ai_response = generate_support_guidance(
                snapshot,
                question=ai_form.cleaned_data['question'],
                focus_area=ai_form.cleaned_data['focus_area'],
                use_external_ai=ai_form.cleaned_data['use_external_ai'],
            )
            record_audit(
                'ai_support_guidance.generated',
                actor=request.user.username,
                details={
                    'student_id': student.pk,
                    'snapshot_id': snapshot.pk,
                    'provider': ai_response.provider,
                    'used_external_provider': ai_response.used_external_provider,
                    'focus_area': ai_form.cleaned_data['focus_area'],
                    'question_supplied': bool(ai_form.cleaned_data['question']),
                },
                institution_id=student.institution_id,
            )
    return render(request, 'riskapp/student_detail.html', {
        'student': student,
        'now': timezone.localtime(),
        'snapshot': snapshot,
        'user_role': role,
        'interventions': interventions,
        'intervention_types': MENTOR_INTERVENTION_TYPES,
        'can_intervene': can_intervene,
        'read_only': role == 'dean',
        'assessment_records': (
            assessment_records.order_by('-recorded_on')[:20]
            if can_view_sources else []
        ),
        'attendance_records': (
            attendance_records.order_by('-recorded_on')[:20]
            if can_view_sources else []
        ),
        'assignment_records': (
            assignment_records.order_by('-due_date')[:20]
            if can_view_sources else []
        ),
        'lms_activity_records': (
            lms_activity_records.order_by('-activity_date')[:20]
            if can_view_sources else []
        ),
        'risk_history': student.risk_snapshots.select_related(
            'model_version'
        ).order_by('-computed_at')[:10],
        'source_records_visible': can_view_sources,
        'source_evidence': (
            _factor_source_evidence(student, snapshot, allowed_course_ids)
            if snapshot and can_view_sources else []
        ),
        'recommended_actions': recommended_actions(
            snapshot.contributing_factors.get('ranked', [])
        ) if snapshot else [],
        'mentor_charts': _student_portal_chart_data(student) if role == 'mentor' else {},
        'mentor_chart_headers': {
            'attendance': ['Month', 'Attendance (%)', 'Internal marks (%)'],
            'assessments': ['Course', 'Average marks (%)'],
            'assignments': ['Month', 'Submitted', 'Not submitted'],
            'lms': ['Month', 'Logins', 'Resource views'],
        },
        'ai_assistant_available': ai_assistant_available,
        'ai_external_available': settings.AI_OPENAI_ENABLED,
        'ai_assistant_form': ai_form,
        'ai_response': ai_response,
    })


@role_required()
@require_GET
def export_my_student_data(request):
    if get_user_role(request) != 'student':
        return HttpResponseForbidden('Only student accounts can use the self-service data export.')
    student = get_object_or_404(
        Student.objects.select_related('institution', 'mentor'),
        user=request.user,
    )
    export_limit_key = f'privacy-export-count:{request.user.pk}'
    export_count = cache.get(export_limit_key, 0)
    if export_count >= 5:
        return HttpResponse(
            'You have reached the limit of 5 data exports per hour.',
            status=429,
            content_type='text/plain',
        )
    if export_count == 0:
        cache.add(export_limit_key, 0, timeout=3600)
    cache.incr(export_limit_key)
    profile = UserProfile.objects.filter(user=request.user).values('department').first()
    payload = {
        'exported_at': timezone.now(),
        'sections': {
            'included': [
                'Account and student profile',
                'Enrolments',
                'Attendance',
                'Assessments',
                'Assignments',
                'LMS activity',
                'Risk snapshots',
                'Alerts',
                'Interventions',
                'Student assignment notes',
                'Student action notes',
                'Student action progress',
                'Mentor chat requests',
                'Privacy request history',
                'Data review requests',
                'Assignment extension requests',
            ],
            'not_included': [
                'Other students data',
                'Mentor-only private staff notes',
                'Administrator-only erasure and audit records',
            ],
        },
        'account': {
            'username': request.user.username,
            'email': request.user.email,
            'first_name': request.user.first_name,
            'last_name': request.user.last_name,
            'role': get_user_role(request),
            'department': profile['department'] if profile else '',
        },
        'student': {
            'student_id': student.student_id,
            'name': student.name,
            'email': student.email,
            'institution': student.institution.name if student.institution_id else None,
            'programme': student.programme,
            'department': student.department,
            'year': student.year,
            'mentor': student.mentor.name if student.mentor_id else None,
        },
        'enrolments': list(student.enrolments.select_related('course').values(
            'course__code', 'course__name', 'semester', 'section'
        )),
        'attendance': list(student.attendance_records.select_related('course').values(
            'course__code', 'attended', 'total', 'percentage', 'recorded_on'
        )),
        'assessments': list(student.assessment_records.select_related('course').values(
            'course__code', 'assessment_name', 'score', 'max_score', 'recorded_on'
        )),
        'assignments': list(student.assignments.select_related('course').values(
            'course__code', 'assignment_name', 'submitted', 'due_date', 'submitted_on'
        )),
        'lms_activity': list(student.lms_activity.select_related('course').values(
            'course__code', 'login_count', 'resource_views', 'activity_date'
        )),
        'risk_snapshots': list(student.risk_snapshots.select_related('model_version').values(
            'band', 'score', 'contributing_factors', 'computed_at', 'model_version__version_name'
        )),
        'alerts': list(student.alerts.values(
            'message', 'status', 'created_at', 'acknowledged_at', 'resolved_at'
        )),
        'interventions': list(student.interventions.values(
            'summary', 'action_type', 'identified_issue', 'action_agreed', 'outcome',
            'intervention_date', 'status', 'created_at', 'follow_up_due_at', 'followed_up_at'
        )),
        'assignment_notes': list(StudentAssignmentNote.objects.filter(
            user=request.user,
            assignment__student=student,
        ).values(
            'assignment__course__code', 'assignment__assignment_name', 'text', 'updated_at'
        )),
        'action_notes': list(ActionNote.objects.filter(
            user=request.user,
            action__student=student,
        ).values(
            'action__action_key', 'action__status', 'text', 'updated_at'
        )),
        'action_progress': list(student.action_progress.values(
            'action_key', 'status', 'due_date', 'created_at', 'updated_at', 'completed_at'
        )),
        'mentor_chat_requests': list(student.mentor_chat_requests.filter(
            institution=student.institution,
        ).values(
            'message', 'reason', 'preferred_time', 'status', 'created_at', 'resolved_at', 'last_reminded_at'
        )),
        'privacy_requests': list(PrivacyRequest.objects.filter(
            subject_reference=f'user:{request.user.pk}',
        ).values(
            'status', 'created_at', 'resolved_at', 'review_note'
        )),
        'data_review_requests': list(DataReviewRequest.objects.filter(
            user=request.user,
        ).values(
            'factor', 'message', 'status', 'created_at'
        )),
        'extension_requests': list(ExtensionRequest.objects.filter(
            student=student,
        ).values(
            'assignment__course__code', 'assignment__assignment_name', 'status', 'created_at'
        )),
    }
    response = HttpResponse(
        json.dumps(payload, cls=DjangoJSONEncoder, indent=2),
        content_type='application/json; charset=utf-8',
    )
    export_date = timezone.localdate()
    response['Content-Disposition'] = (
        f'attachment; filename="my-data-{export_date.isoformat()}.json"'
    )
    record_audit('privacy.student_data_exported', actor=request.user.username)
    return response


@role_required()
@require_http_methods(['GET', 'POST'])
def privacy_notice(request):
    if get_user_role(request) != 'student':
        return HttpResponseForbidden('The student privacy notice is only available to student accounts.')
    acknowledged = PrivacyNoticeAcknowledgement.objects.filter(
        user=request.user,
        notice_version=settings.PRIVACY_NOTICE_VERSION,
    ).exists()
    if request.method == 'POST':
        if request.POST.get('acknowledge') != 'yes':
            return HttpResponseBadRequest('Explicit notice acknowledgement is required.')
        acknowledgement, created = PrivacyNoticeAcknowledgement.objects.get_or_create(
            user=request.user,
            notice_version=settings.PRIVACY_NOTICE_VERSION,
            defaults={'subject_reference': f'user:{request.user.pk}'},
        )
        if created:
            record_audit(
                'privacy.notice_acknowledged',
                actor=request.user.username,
                details={
                    'notice_version': acknowledgement.notice_version,
                    'acknowledgement_id': acknowledgement.pk,
                },
            )
            messages.success(request, 'Privacy notice acknowledgement recorded.')
        return redirect('privacy_requests')
    return render(request, 'riskapp/privacy_notice.html', {
        'user_role': 'student',
        'notice_version': settings.PRIVACY_NOTICE_VERSION,
        'notice_text': settings.PRIVACY_NOTICE_TEXT,
        'acknowledged': acknowledged,
    })


@role_required()
@require_http_methods(['GET', 'POST'])
def privacy_requests(request):
    role = get_user_role(request)
    profile = UserProfile.objects.filter(user=request.user).first()
    if role == 'student':
        student = Student.objects.filter(user=request.user).first()
        if student is None:
            return HttpResponseForbidden('A linked student profile is required for privacy requests.')
        if request.method == 'POST':
            if request.POST.get('confirm_request') != 'yes':
                return HttpResponseBadRequest('Explicit confirmation is required to submit an erasure request.')
            if student.institution_id is None:
                return HttpResponseBadRequest('Your account is missing an institution assignment.')
            subject_reference = f'user:{request.user.pk}'
            if PrivacyRequest.objects.filter(
                subject_reference=subject_reference,
                status__in=[PrivacyRequest.STATUS_REQUESTED, PrivacyRequest.STATUS_IN_REVIEW],
            ).exists():
                messages.info(request, 'An erasure request is already open for your account.')
            else:
                try:
                    with transaction.atomic():
                        privacy_request = PrivacyRequest.objects.create(
                            requester=request.user,
                            subject_reference=subject_reference,
                            institution_id=student.institution_id,
                        )
                except IntegrityError:
                    messages.info(request, 'An erasure request is already open for your account.')
                else:
                    record_audit(
                        'privacy.student_erasure_requested',
                        actor=request.user.username,
                        institution_id=student.institution_id,
                        details={'privacy_request_id': privacy_request.pk},
                    )
                    messages.success(request, 'Your erasure request was sent to your institution administrator.')
            return redirect('privacy_requests')
        requests = PrivacyRequest.objects.filter(requester=request.user).select_related(
            'reviewed_by', 'institution'
        )
        open_request = requests.filter(
            status__in=[PrivacyRequest.STATUS_REQUESTED, PrivacyRequest.STATUS_IN_REVIEW]
        ).exists()
        open_request_obj = requests.filter(
            status__in=[PrivacyRequest.STATUS_REQUESTED, PrivacyRequest.STATUS_IN_REVIEW]
        ).first()
        for item in requests:
            if item.status in {
                PrivacyRequest.STATUS_REQUESTED,
                PrivacyRequest.STATUS_IN_REVIEW,
            }:
                item.status_label = 'Pending review'
            elif item.status == PrivacyRequest.STATUS_FULFILLED:
                item.status_label = 'Approved'
            elif item.status == PrivacyRequest.STATUS_DECLINED:
                item.status_label = 'Declined'
            elif item.status == PrivacyRequest.STATUS_WITHDRAWN:
                item.status_label = 'Withdrawn'
            item.requested_at_display = timezone.localtime(item.created_at).strftime('%Y-%m-%d %H:%M')
            item.decided_at_display = (
                timezone.localtime(item.resolved_at).strftime('%Y-%m-%d %H:%M')
                if item.resolved_at else '—'
            )
        return render(request, 'riskapp/privacy_requests.html', {
            'user_role': role,
            'page_title': 'My data & privacy',
            'privacy_requests': requests,
            'open_request': open_request,
            'open_request_obj': open_request_obj,
        })
    if role == 'admin':
        if profile is None or profile.institution_id is None:
            return HttpResponseForbidden('An institution assignment is required to review privacy requests.')
        requests = PrivacyRequest.objects.filter(
            institution_id=profile.institution_id
        ).select_related('requester', 'reviewed_by')
        return render(request, 'riskapp/privacy_requests.html', {
            'user_role': role,
            'privacy_requests': requests,
            'is_admin': True,
        })
    return HttpResponseForbidden('You do not have permission to view privacy requests.')


@role_required()
@require_POST
@transaction.atomic
def withdraw_privacy_request(request, request_id):
    if get_user_role(request) != 'student':
        return HttpResponseForbidden('Only student accounts can withdraw erasure requests.')
    student = Student.objects.filter(user=request.user).first()
    if student is None:
        return HttpResponseForbidden('A linked student profile is required.')
    privacy_request = get_object_or_404(
        PrivacyRequest.objects.select_for_update(),
        pk=request_id,
        requester=request.user,
        subject_reference=f'user:{request.user.pk}',
    )
    if privacy_request.status == PrivacyRequest.STATUS_IN_REVIEW:
        messages.error(request, 'An administrator has started review. Contact support to change this request.')
        return redirect('privacy_requests')
    if privacy_request.status != PrivacyRequest.STATUS_REQUESTED:
        messages.error(request, 'This request can no longer be withdrawn.')
        return redirect('privacy_requests')
    privacy_request.status = PrivacyRequest.STATUS_WITHDRAWN
    privacy_request.resolved_at = timezone.now()
    privacy_request.save(update_fields=['status', 'resolved_at'])
    record_audit(
        'privacy.student_erasure_withdrawn',
        actor=request.user.username,
        institution_id=student.institution_id,
        details={'privacy_request_id': privacy_request.pk},
    )
    messages.success(request, 'Your erasure request was withdrawn.')
    return redirect('privacy_requests')


@role_required()
@require_POST
def review_privacy_request(request, request_id):
    if get_user_role(request) != 'admin':
        return HttpResponseForbidden('Only institution administrators can review privacy requests.')
    profile = UserProfile.objects.filter(user=request.user).only('institution_id').first()
    if profile is None or profile.institution_id is None:
        return HttpResponseForbidden('An institution assignment is required to review privacy requests.')
    privacy_request = get_object_or_404(
        PrivacyRequest.objects.filter(institution_id=profile.institution_id),
        pk=request_id,
    )
    next_status = request.POST.get('status', '')
    note = request.POST.get('review_note', '').strip()
    if next_status not in {
        PrivacyRequest.STATUS_IN_REVIEW,
        PrivacyRequest.STATUS_FULFILLED,
        PrivacyRequest.STATUS_DECLINED,
    }:
        return HttpResponseBadRequest('Invalid privacy request status.')
    if next_status == PrivacyRequest.STATUS_DECLINED and not note:
        messages.error(request, 'Add a reason before declining a request.')
        return redirect('privacy_requests')
    if next_status == PrivacyRequest.STATUS_FULFILLED:
        if request.POST.get('confirm_erasure') != 'yes':
            messages.error(request, 'Explicit confirmation is required before permanent erasure.')
            return redirect('privacy_requests')
        requester = privacy_request.requester
        subject_student = (
            Student.objects.filter(user=requester, institution_id=profile.institution_id).first()
            if requester is not None else None
        )
        confirm_subject = request.POST.get('confirm_subject', '').strip()
        if subject_student is None or confirm_subject != subject_student.student_id:
            return HttpResponseBadRequest(
                'The typed registration number does not match the student subject.'
            )
        try:
            fulfill_student_erasure(privacy_request.pk, request.user)
        except ValidationError as exc:
            messages.error(request, 'The request could not be fulfilled: ' + '; '.join(exc.messages))
            return redirect('privacy_requests')
        messages.success(request, 'The linked student data and account were permanently deleted.')
        return redirect('privacy_requests')
    if privacy_request.status not in {
        PrivacyRequest.STATUS_REQUESTED,
        PrivacyRequest.STATUS_IN_REVIEW,
    }:
        messages.error(request, 'This request has already been resolved.')
        return redirect('privacy_requests')
    privacy_request.status = next_status
    privacy_request.reviewed_by = request.user
    privacy_request.review_note = note
    privacy_request.resolved_at = (
        timezone.now() if next_status == PrivacyRequest.STATUS_DECLINED else None
    )
    privacy_request.save(update_fields=[
        'status', 'reviewed_by', 'review_note', 'resolved_at',
    ])
    record_audit(
        'privacy.student_erasure_reviewed',
        actor=request.user.username,
        institution_id=profile.institution_id,
        details={
            'privacy_request_id': privacy_request.pk,
            'status': next_status,
        },
    )
    messages.success(request, 'Privacy request status updated.')
    return redirect('privacy_requests')


@role_required()
@require_POST
def record_intervention(request, student_id):
    student = get_object_or_404(Student, pk=student_id)
    if not can_manage_student(request.user, student):
        return HttpResponseForbidden('Only the assigned mentor can record interventions.')
    summary = (request.POST.get('summary') or '').strip()
    if not summary:
        messages.error(request, 'Intervention summary is required.')
        return redirect('student_detail', student_id=student.pk)
    intervention_date_value = request.POST.get('intervention_date', '').strip()
    intervention_date = parse_date(intervention_date_value) if intervention_date_value else timezone.localdate()
    if intervention_date is None:
        messages.error(request, 'Intervention date must use YYYY-MM-DD format.')
        return redirect('student_detail', student_id=student.pk)
    status = request.POST.get('status', Intervention.STATUS_PLANNED).strip()
    if status not in {
        Intervention.STATUS_PLANNED,
        Intervention.STATUS_FOLLOW_UP,
        Intervention.STATUS_COMPLETED,
    }:
        messages.error(request, 'Select a valid intervention status.')
        return redirect('student_detail', student_id=student.pk)
    due_value = request.POST.get('follow_up_due_at', '').strip()
    try:
        follow_up_due_at = (
            timezone.make_aware(datetime.fromisoformat(due_value)) if due_value else None
        )
    except ValueError:
        messages.error(request, 'Follow-up date must be a valid ISO date and time.')
        return redirect('student_detail', student_id=student.pk)
    if status == Intervention.STATUS_FOLLOW_UP and follow_up_due_at is None:
        messages.error(request, 'Add a follow-up date before scheduling the intervention.')
        return redirect('student_detail', student_id=student.pk)
    outcome = (request.POST.get('outcome') or '').strip()
    if status == Intervention.STATUS_COMPLETED and not outcome:
        messages.error(request, 'Record a follow-up outcome before completing the intervention.')
        return redirect('student_detail', student_id=student.pk)
    action_type = request.POST.get('action_type', 'mentoring').strip()[:50] or 'mentoring'
    if action_type not in MENTOR_INTERVENTION_TYPE_VALUES:
        messages.error(request, 'Select a valid intervention type.')
        return redirect('student_detail', student_id=student.pk)
    identified_issue = request.POST.get('identified_issue', '').strip()
    action_agreed = (request.POST.get('action_agreed') or '').strip()
    if status != Intervention.STATUS_COMPLETED and not action_agreed:
        action_agreed = outcome
    with transaction.atomic():
        intervention = Intervention.objects.create(
            student=student,
            mentor=_intervention_mentor_for_user(request.user, student),
            summary=summary,
            action_type=action_type,
            intervention_date=intervention_date,
            identified_issue=identified_issue,
            action_agreed=action_agreed,
            outcome=outcome if status == Intervention.STATUS_COMPLETED else '',
            status=status,
            followed_up_at=timezone.now() if status == Intervention.STATUS_COMPLETED else None,
            follow_up_due_at=follow_up_due_at,
        )
        record_audit('intervention.created', request.user.username, {
            'student_id': student.pk,
            'intervention_id': intervention.pk,
            'after': {
                'action_type': intervention.action_type,
                'status': intervention.status,
                'intervention_date': intervention.intervention_date.isoformat(),
                'follow_up_due_at': (
                    intervention.follow_up_due_at.isoformat()
                    if intervention.follow_up_due_at else None
                ),
                'has_outcome': bool(intervention.outcome),
            },
        }, institution_id=student.institution_id)
    if request.headers.get('HX-Request') == 'true':
        alert_id = request.POST.get('alert_id')
        if alert_id:
            alert = get_object_or_404(
                Alert.objects.filter(
                    mentor__user=request.user,
                    student=student,
                ).select_related('student', 'student__mentor', 'risk_snapshot'),
                pk=alert_id,
            )
            return _render_mentor_alert_drawer(request, alert)
    messages.success(request, f'Intervention logged for {student.name}.')
    return redirect('student_detail', student_id=student.id)


@role_required('mentor')
@require_POST
def mentor_record_intervention(request):
    student_id = request.POST.get('student_id', '').strip()
    if not student_id.isdigit():
        return HttpResponseBadRequest('Select an assigned mentee.')
    student = visible_students(request.user).filter(pk=student_id).first()
    if student is None:
        raise Http404
    return record_intervention(request, student.pk)


@role_required()
@require_POST
def record_follow_up(request, student_id, intervention_id):
    student = get_object_or_404(Student, pk=student_id)
    if not can_manage_student(request.user, student):
        return HttpResponseForbidden('Only the assigned mentor can record follow-up.')
    intervention = get_object_or_404(Intervention, pk=intervention_id, student=student)
    if (
        intervention.status == Intervention.STATUS_COMPLETED
        or intervention.followed_up_at is not None
    ):
        messages.error(request, 'A follow-up outcome has already been recorded for this intervention.')
        return redirect('student_detail', student_id=student.pk)
    outcome = (request.POST.get('outcome') or '').strip()
    if not outcome:
        messages.error(request, 'Follow-up outcome is required.')
        return redirect('student_detail', student_id=student.pk)
    previous_outcome = intervention.outcome
    intervention.outcome = outcome
    intervention.followed_up_at = timezone.now()
    intervention.status = Intervention.STATUS_COMPLETED
    with transaction.atomic():
        intervention.save(update_fields=['outcome', 'followed_up_at', 'status'])
        record_audit('intervention.followed_up', request.user.username, {
            'student_id': student.pk,
            'intervention_id': intervention.pk,
            'before': {'has_outcome': bool(previous_outcome)},
            'after': {
                'has_outcome': True,
                'followed_up_at': intervention.followed_up_at.isoformat(),
            },
        }, institution_id=student.institution_id)
    messages.success(request, 'Follow-up outcome recorded.')
    return redirect('student_detail', student_id=student.pk)


@role_required()
def mentor_inbox(request):
    if get_user_role(request) != 'mentor':
        return HttpResponseForbidden('Only mentors can access the mentor inbox.')
    now = timezone.now()
    alerts = Alert.objects.filter(
        mentor__user=request.user, student__in=visible_students(request.user)
    ).select_related(
        'student', 'risk_snapshot'
    ).order_by('status', '-created_at')
    status = request.GET.get('status', 'all')
    band = request.GET.get('band', 'all')
    sla = request.GET.get('sla', 'all')
    false_positive = request.GET.get('false_positive', 'all')
    search = request.GET.get('q', '').strip()
    try:
        page_size = int(request.GET.get('page_size', '25'))
    except ValueError:
        return HttpResponseBadRequest('Invalid alert page size.')
    if page_size not in {10, 25, 50, 100}:
        return HttpResponseBadRequest('Invalid alert page size.')
    valid_statuses = {
        Alert.STATUS_PENDING,
        Alert.STATUS_ACKNOWLEDGED,
        Alert.STATUS_ESCALATED,
        Alert.STATUS_RESOLVED,
    }
    if status != 'all' and status not in valid_statuses:
        return HttpResponseBadRequest('Invalid alert status filter.')
    if band != 'all' and band not in {choice[0] for choice in RiskSnapshot.RISK_BANDS}:
        return HttpResponseBadRequest('Invalid risk band filter.')
    if sla not in {'all', 'overdue', 'due_24h', 'on_track', 'no_deadline'}:
        return HttpResponseBadRequest('Invalid SLA filter.')
    if false_positive not in {'all', 'flagged', 'unflagged'}:
        return HttpResponseBadRequest('Invalid false-positive filter.')
    if status != 'all':
        alerts = alerts.filter(status=status)
    if band != 'all':
        alerts = alerts.filter(risk_snapshot__band=band)
    if sla != 'all':
        actionable = alerts.filter(
            status__in=[Alert.STATUS_PENDING, Alert.STATUS_ESCALATED]
        )
        if sla == 'overdue':
            alerts = actionable.filter(breach_at__lt=now)
        elif sla == 'due_24h':
            alerts = actionable.filter(
                breach_at__gte=now,
                breach_at__lte=now + timedelta(hours=24),
            )
        elif sla == 'on_track':
            alerts = actionable.filter(breach_at__gt=now + timedelta(hours=24))
        else:
            alerts = actionable.filter(breach_at__isnull=True)
    if false_positive == 'flagged':
        alerts = alerts.filter(false_positive_flagged_at__isnull=False)
    elif false_positive == 'unflagged':
        alerts = alerts.filter(false_positive_flagged_at__isnull=True)
    if search:
        alerts = alerts.filter(
            Q(student__name__icontains=search) | Q(student__student_id__icontains=search)
        )
    page_obj = Paginator(alerts, page_size).get_page(request.GET.get('page'))
    selectable_alert_count = sum(
        alert.status != Alert.STATUS_RESOLVED for alert in page_obj.object_list
    )
    filter_query = urlencode({
        'q': search,
        'status': status,
        'band': band,
        'sla': sla,
        'false_positive': false_positive,
        'page_size': page_size,
    })
    return render(request, 'riskapp/mentor_inbox.html', {
        'alerts': page_obj,
        'page_obj': page_obj,
        'selectable_alert_count': selectable_alert_count,
        'now': now,
        'page_sizes': (10, 25, 50, 100),
        'filter_query': filter_query,
        'filters': {
            'status': status,
            'band': band,
            'sla': sla,
            'false_positive': false_positive,
            'q': search,
            'page_size': page_size,
        },
    })


def _render_mentor_alert_drawer(request, alert):
    student = alert.student
    snapshot = alert.risk_snapshot
    alert_history = list(AuditEntry.objects.filter(
        institution_id=student.institution_id,
        details__alert_id=alert.pk,
        action__in={
            'alert.acknowledged',
            'alert.resolved',
            'alert.flagged_false_positive',
            'alert.escalated',
            'alert.bulk_acknowledged',
            'alert.bulk_resolved',
            'alert.bulk_acknowledgement_undone',
            'inbox.flag_escalated_to_hod',
        },
    ).order_by('-created_at')[:30])
    alert_history.reverse()
    return render(request, 'riskapp/partials/mentor_alert_drawer_content.html', {
        'alert': alert,
        'student': student,
        'snapshot': snapshot,
        'source_evidence': _factor_source_evidence(student, snapshot),
        'weekly_signals': student.weekly_signals.filter(
            week_start__gte=timezone.localdate() - timedelta(days=84),
        ).order_by('-week_start', 'source')[:48],
        'interventions': student.interventions.select_related('mentor').order_by(
            '-created_at'
        )[:8],
        'alert_history': alert_history,
    })


@role_required()
def mentor_alert_drawer(request, alert_id):
    if get_user_role(request) != 'mentor':
        return HttpResponseForbidden('Only mentors can view alert details.')
    alert = get_object_or_404(
        Alert.objects.filter(
            mentor__user=request.user,
            student__in=visible_students(request.user),
        ).select_related('student', 'student__mentor', 'risk_snapshot'),
        pk=alert_id,
    )
    return _render_mentor_alert_drawer(request, alert)


@role_required()
@require_POST
def acknowledge_alerts(request):
    if get_user_role(request) != 'mentor':
        return HttpResponseForbidden('Only mentors can acknowledge alerts.')
    alert_ids = request.POST.getlist('alert_ids')
    if not alert_ids:
        messages.error(request, 'Select at least one alert to acknowledge.')
        return redirect('mentor_inbox')
    if len(alert_ids) > 200:
        messages.error(request, 'Select no more than 200 alerts at a time.')
        return redirect('mentor_inbox')
    now = timezone.now()
    with transaction.atomic():
        alerts = Alert.objects.select_for_update().filter(
            pk__in=alert_ids,
            mentor__user=request.user,
            student__in=visible_students(request.user),
            status__in=[Alert.STATUS_PENDING, Alert.STATUS_ESCALATED],
        )
        acknowledged_rows = list(alerts.values_list('pk', 'status'))
        updated = alerts.update(
            status=Alert.STATUS_ACKNOWLEDGED,
            acknowledged_at=now,
        )
        if updated:
            for alert_id, previous_status in acknowledged_rows:
                record_audit(
                    'alert.bulk_acknowledged',
                    request.user.username,
                    {
                        'alert_id': alert_id,
                        'before': {'status': previous_status},
                        'after': {
                            'status': Alert.STATUS_ACKNOWLEDGED,
                            'acknowledged_at': now.isoformat(),
                        },
                    },
                    institution_id=request.user.profile.institution_id,
                )
            request.session['bulk_ack_undo'] = {
                'acknowledged_at': now.isoformat(),
                'alerts': acknowledged_rows,
            }
            record_audit(
                'alerts.bulk_acknowledged',
                request.user.username,
                {
                    'count': updated,
                    'before': {'alert_ids_and_statuses': acknowledged_rows},
                    'after': {
                        'status': Alert.STATUS_ACKNOWLEDGED,
                        'acknowledged_at': now.isoformat(),
                    },
                },
                institution_id=request.user.profile.institution_id,
            )
    if updated:
        messages.success(
            request,
            f'{updated} alert(s) acknowledged. Undo is available for five minutes.',
            extra_tags='bulk-ack',
        )
    else:
        messages.info(request, 'No selected alerts were available to acknowledge.')
    return redirect('mentor_inbox')


@role_required()
@require_POST
def undo_bulk_acknowledgements(request):
    if get_user_role(request) != 'mentor':
        return HttpResponseForbidden('Only mentors can undo alert acknowledgements.')
    undo_data = request.session.pop('bulk_ack_undo', None)
    if not undo_data:
        messages.info(request, 'There are no recent alert acknowledgements to undo.')
        return redirect('mentor_inbox')
    try:
        acknowledged_at = datetime.fromisoformat(undo_data['acknowledged_at'])
    except (KeyError, TypeError, ValueError):
        messages.error(request, 'The saved acknowledgement cannot be restored.')
        return redirect('mentor_inbox')
    if timezone.is_naive(acknowledged_at):
        acknowledged_at = timezone.make_aware(acknowledged_at)
    if timezone.now() - acknowledged_at > timedelta(minutes=5):
        messages.info(request, 'The alert acknowledgement undo period has expired.')
        return redirect('mentor_inbox')
    previous_states = [
        (int(alert_id), status)
        for alert_id, status in undo_data['alerts']
        if status in {Alert.STATUS_PENDING, Alert.STATUS_ESCALATED}
    ]
    if not previous_states:
        messages.info(request, 'No acknowledgement could be restored.')
        return redirect('mentor_inbox')
    with transaction.atomic():
        alerts = Alert.objects.select_for_update().filter(
            pk__in=[alert_id for alert_id, _ in previous_states],
            mentor__user=request.user,
            student__in=visible_students(request.user),
            status=Alert.STATUS_ACKNOWLEDGED,
            acknowledged_at=acknowledged_at,
        )
        matched_ids = list(alerts.values_list('pk', flat=True))
        matched_id_set = set(matched_ids)
        matched_states = [
            (alert_id, status)
            for alert_id, status in previous_states
            if alert_id in matched_id_set
        ]
        restore_status = Case(
            *[
                When(pk=alert_id, then=Value(status))
                for alert_id, status in previous_states
            ],
            output_field=CharField(),
        )
        updated = alerts.update(status=restore_status, acknowledged_at=None)
        if updated:
            for alert_id, previous_status in matched_states:
                record_audit(
                    'alert.bulk_acknowledgement_undone',
                    request.user.username,
                    {
                        'alert_id': alert_id,
                        'before': {'status': Alert.STATUS_ACKNOWLEDGED},
                        'after': {'status': previous_status},
                    },
                    institution_id=request.user.profile.institution_id,
                )
            record_audit(
                'alerts.bulk_acknowledgement_undone',
                request.user.username,
                {
                    'before': {
                        'alert_ids': matched_ids,
                        'status': Alert.STATUS_ACKNOWLEDGED,
                    },
                    'after': {'alert_ids_and_statuses': matched_states},
                },
                institution_id=request.user.profile.institution_id,
            )
    if updated:
        messages.success(request, f'{updated} alert acknowledgement(s) undone.')
    else:
        messages.info(request, 'The selected alerts changed and could not be restored.')
    return redirect('mentor_inbox')


@role_required()
@require_POST
def resolve_alerts(request):
    if get_user_role(request) != 'mentor':
        return HttpResponseForbidden('Only mentors can resolve alerts.')
    alert_ids = request.POST.getlist('alert_ids')
    if not alert_ids:
        messages.error(request, 'Select at least one alert to resolve.')
        return redirect('mentor_inbox')
    if len(alert_ids) > 200:
        messages.error(request, 'Select no more than 200 alerts at a time.')
        return redirect('mentor_inbox')
    alerts = Alert.objects.select_for_update().filter(
        pk__in=alert_ids,
        mentor__user=request.user,
        student__in=visible_students(request.user),
        status__in=[
            Alert.STATUS_PENDING,
            Alert.STATUS_ACKNOWLEDGED,
            Alert.STATUS_ESCALATED,
        ],
    )
    now = timezone.now()
    with transaction.atomic():
        resolved_rows = list(alerts.values_list('pk', 'status'))
        updated = alerts.update(status=Alert.STATUS_RESOLVED, resolved_at=now)
        if updated:
            for alert_id, previous_status in resolved_rows:
                record_audit(
                    'alert.bulk_resolved',
                    request.user.username,
                    {
                        'alert_id': alert_id,
                        'before': {'status': previous_status},
                        'after': {
                            'status': Alert.STATUS_RESOLVED,
                            'resolved_at': now.isoformat(),
                        },
                    },
                    institution_id=request.user.profile.institution_id,
                )
            record_audit(
                'alerts.bulk_resolved',
                request.user.username,
                {
                    'count': updated,
                    'before': {'alert_ids_and_statuses': resolved_rows},
                    'after': {
                        'status': Alert.STATUS_RESOLVED,
                        'resolved_at': now.isoformat(),
                    },
                },
                institution_id=request.user.profile.institution_id,
            )
    messages.success(request, f'{updated} alert(s) resolved.')
    return redirect('mentor_inbox')


@role_required()
@require_POST
def acknowledge_alert(request, alert_id):
    if get_user_role(request) != 'mentor':
        return HttpResponseForbidden('Only mentors can acknowledge alerts.')
    alert = get_object_or_404(
        Alert.objects.select_related('mentor').filter(
            mentor__user=request.user,
            student__in=visible_students(request.user),
        ),
        pk=alert_id,
    )
    if not can_manage_student(request.user, alert.student):
        return HttpResponseForbidden('Only the assigned mentor can acknowledge this alert.')
    if alert.status in {Alert.STATUS_PENDING, Alert.STATUS_ESCALATED}:
        old_status = alert.status
        alert.status = Alert.STATUS_ACKNOWLEDGED
        alert.acknowledged_at = timezone.now()
        with transaction.atomic():
            alert.save(update_fields=['status', 'acknowledged_at'])
            record_audit(
                'alert.acknowledged',
                request.user.username,
                {
                    'alert_id': alert.pk,
                    'before': {'status': old_status},
                    'after': {'status': alert.status},
                },
                institution_id=alert.student.institution_id,
            )
        messages.success(request, 'The alert has been acknowledged.')
    else:
        messages.info(request, 'This alert can no longer be acknowledged.')
    return redirect('mentor_inbox')


@role_required()
@require_POST
def api_acknowledge_alert(request, alert_id):
    if get_user_role(request) != 'mentor':
        return HttpResponseForbidden('Only mentors can acknowledge alerts.')
    alert = get_object_or_404(
        Alert.objects.select_related('mentor', 'student').filter(
            mentor__user=request.user,
            student__in=visible_students(request.user),
        ),
        pk=alert_id,
    )
    if not can_manage_student(request.user, alert.student):
        return HttpResponseForbidden('Only the assigned mentor can acknowledge this alert.')
    if alert.status in {Alert.STATUS_PENDING, Alert.STATUS_ESCALATED}:
        old_status = alert.status
        alert.status = Alert.STATUS_ACKNOWLEDGED
        alert.acknowledged_at = timezone.now()
        with transaction.atomic():
            alert.save(update_fields=['status', 'acknowledged_at'])
            record_audit(
                'alert.acknowledged',
                request.user.username,
                {
                    'alert_id': alert.pk,
                    'source': 'api',
                    'before': {'status': old_status},
                    'after': {'status': alert.status},
                },
                institution_id=alert.student.institution_id,
            )
    else:
        return JsonResponse({'error': 'This alert can no longer be acknowledged.'}, status=409)
    return JsonResponse({'id': alert.pk, 'status': alert.status})


@role_required()
@require_POST
def resolve_alert(request, alert_id):
    if get_user_role(request) != 'mentor':
        return HttpResponseForbidden('Only mentors can resolve alerts.')
    alert = get_object_or_404(
        Alert.objects.select_related('mentor').filter(
            mentor__user=request.user,
            student__in=visible_students(request.user),
        ),
        pk=alert_id,
    )
    if not can_manage_student(request.user, alert.student):
        return HttpResponseForbidden('Only the assigned mentor can resolve this alert.')
    if alert.status in {Alert.STATUS_PENDING, Alert.STATUS_ACKNOWLEDGED, Alert.STATUS_ESCALATED}:
        old_status = alert.status
        alert.status = Alert.STATUS_RESOLVED
        alert.resolved_at = timezone.now()
        with transaction.atomic():
            alert.save(update_fields=['status', 'resolved_at'])
            record_audit(
                'alert.resolved',
                request.user.username,
                {
                    'alert_id': alert.pk,
                    'before': {'status': old_status},
                    'after': {'status': alert.status},
                },
                institution_id=alert.student.institution_id,
            )
        messages.success(request, 'The alert has been resolved.')
    else:
        messages.info(request, 'This alert is already resolved.')
    return redirect('mentor_inbox')


@role_required()
@require_POST
def flag_false_positive(request, alert_id):
    if get_user_role(request) != 'mentor':
        return HttpResponseForbidden('Only mentors can flag alerts for review.')
    alert = get_object_or_404(
        Alert.objects.select_related('mentor', 'student').filter(
            mentor__user=request.user,
            student__in=visible_students(request.user),
        ),
        pk=alert_id,
    )
    if not can_manage_student(request.user, alert.student):
        return HttpResponseForbidden('Only the assigned mentor can flag this alert for review.')
    if alert.false_positive_flagged_at is None and alert.status != Alert.STATUS_RESOLVED:
        now = timezone.now()
        old_status = alert.status
        alert.false_positive_flagged_at = now
        alert.false_positive_flagged_by = request.user
        alert.status = Alert.STATUS_RESOLVED
        alert.resolved_at = now
        with transaction.atomic():
            alert.save(update_fields=[
                'false_positive_flagged_at', 'false_positive_flagged_by', 'status', 'resolved_at'
            ])
            record_audit('alert.flagged_false_positive', request.user.username, {
                'alert_id': alert.pk,
                'before': {'status': old_status, 'flagged': False},
                'after': {'status': alert.status, 'flagged': True},
            }, institution_id=alert.student.institution_id)
        messages.success(request, 'The alert was flagged for false-positive review and resolved.')
    else:
        messages.info(request, 'This alert is already closed or flagged for review.')
    return redirect('mentor_inbox')


def _paginate(request, queryset, page_size=20):
    try:
        page = max(1, int(request.GET.get('page', '1')))
        page_size = min(100, max(1, int(request.GET.get('page_size', page_size))))
    except ValueError:
        return None, None, JsonResponse({'error': 'page and page_size must be integers.'}, status=400)
    total = queryset.count()
    results = list(queryset[(page - 1) * page_size:page * page_size])
    return results, {
        'page': page,
        'page_size': page_size,
        'total': total,
        'pages': (total + page_size - 1) // page_size,
    }, None


@role_required()
@require_GET
def api_health(_request):
    return JsonResponse({'status': 'ok', 'project': 'Academic Risk Radar'})


@role_required()
@require_GET
def api_student_risk(request, student_id):
    student = visible_students(request.user).filter(pk=student_id).first()
    if student is None:
        return HttpResponseForbidden('Access denied.')
    snapshot = _current_student_snapshot(student)
    if snapshot is None:
        return JsonResponse({'error': 'No source records are available for a risk assessment.'}, status=409)
    if snapshot.status == RiskSnapshot.STATUS_INSUFFICIENT_DATA:
        return JsonResponse({
            'student_id': student.id,
            'student_name': student.name,
            'status': 'insufficient_data',
            'band': None,
            'score': None,
            'factors': snapshot.contributing_factors,
            'recommended_actions': [],
            'model_version': snapshot.model_version.version_name,
            'computed_at': snapshot.computed_at.isoformat(),
            'message': 'Insufficient data for a current risk score.',
        }, status=200)
    return JsonResponse({
        'student_id': student.id,
        'student_name': student.name,
        'band': snapshot.band,
        'score': snapshot.score,
        'factors': snapshot.contributing_factors,
        'recommended_actions': recommended_actions(snapshot.contributing_factors.get('ranked', [])),
        'model_version': snapshot.model_version.version_name,
        'computed_at': snapshot.computed_at.isoformat(),
    })


@role_required()
@require_GET
def api_alerts(request):
    alerts = Alert.objects.filter(student__in=visible_students(request.user)).select_related(
        'student', 'mentor'
    ).order_by('-created_at')
    if get_user_role(request) == 'mentor':
        alerts = alerts.filter(mentor__user=request.user)
    paginated, metadata, error = _paginate(request, alerts)
    if error:
        return error
    payload = [{
        'id': alert.id, 'student': alert.student.name, 'mentor': alert.mentor.name,
        'status': alert.status, 'message': alert.message,
        'created_at': alert.created_at.isoformat(),
        'breach_at': alert.breach_at.isoformat() if alert.breach_at else None,
        'acknowledgement_due_at': alert.breach_at.isoformat() if alert.breach_at else None,
    } for alert in paginated]
    return JsonResponse({'alerts': payload, 'pagination': metadata})


@role_required()
def api_interventions(request):
    if request.method == 'POST':
        if get_user_role(request) != 'mentor':
            return HttpResponseForbidden('Only mentors can create interventions.')
        try:
            payload = json.loads(request.body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse({'error': 'Request body must be valid JSON.'}, status=400)
        if not isinstance(payload, dict):
            return JsonResponse({'error': 'Request body must be a JSON object.'}, status=400)
        try:
            student = Student.objects.get(pk=int(payload.get('student_id')))
        except (Student.DoesNotExist, TypeError, ValueError):
            return JsonResponse({'error': 'A valid student_id is required.'}, status=400)
        if not can_manage_student(request.user, student):
            return HttpResponseForbidden('You can only intervene with your assigned mentees.')
        summary_value = payload.get('summary')
        if not isinstance(summary_value, str):
            return JsonResponse({'error': 'summary must be a string.'}, status=400)
        summary = summary_value.strip()
        if not summary:
            return JsonResponse({'error': 'summary is required.'}, status=400)
        if len(summary) > 5000:
            return JsonResponse({'error': 'summary must be 5000 characters or fewer.'}, status=400)
        action_type = payload.get('action_type', 'mentoring')
        if not isinstance(action_type, str) or len(action_type) > 50:
            return JsonResponse({'error': 'action_type must be a string of 50 characters or fewer.'}, status=400)
        if action_type not in MENTOR_INTERVENTION_TYPE_VALUES:
            return JsonResponse({'error': 'action_type must be a supported intervention type.'}, status=400)
        outcome = payload.get('outcome', '')
        if not isinstance(outcome, str) or len(outcome) > 100:
            return JsonResponse({'error': 'outcome must be a string of 100 characters or fewer.'}, status=400)
        follow_up_due_at = None
        due_value = payload.get('follow_up_due_at')
        if due_value not in (None, ''):
            if not isinstance(due_value, str):
                return JsonResponse({'error': 'follow_up_due_at must be an ISO-8601 string.'}, status=400)
            try:
                follow_up_due_at = datetime.fromisoformat(due_value)
                if timezone.is_naive(follow_up_due_at):
                    follow_up_due_at = timezone.make_aware(follow_up_due_at)
            except ValueError:
                return JsonResponse({'error': 'follow_up_due_at must be ISO-8601.'}, status=400)
        intervention = Intervention.objects.create(
            student=student,
            mentor=_intervention_mentor_for_user(request.user, student),
            summary=summary,
            action_type=action_type or 'mentoring',
            outcome=outcome,
            follow_up_due_at=follow_up_due_at,
        )
        record_audit('intervention.created', request.user.username, {
            'student_id': student.pk, 'intervention_id': intervention.pk,
            'source': 'api',
        }, institution_id=student.institution_id)
        return JsonResponse({'id': intervention.pk, 'status': 'created'}, status=201)
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed.'}, status=405)
    interventions = Intervention.objects.filter(
        student__in=visible_students(request.user)
    ).select_related('student', 'mentor').order_by('-created_at')
    paginated, metadata, error = _paginate(request, interventions)
    if error:
        return error
    payload = [{
        'id': item.id, 'student': item.student.name, 'mentor': item.mentor.name,
        'summary': item.summary, 'action_type': item.action_type, 'outcome': item.outcome,
        'created_at': item.created_at.isoformat(),
        'follow_up_due_at': item.follow_up_due_at.isoformat() if item.follow_up_due_at else None,
        'followed_up_at': item.followed_up_at.isoformat() if item.followed_up_at else None,
    } for item in paginated]
    return JsonResponse({'interventions': payload, 'pagination': metadata})


@role_required()
@require_GET
def api_analytics(request):
    role = get_user_role(request)
    if not can_export_risk_bands(request.user):
        return HttpResponseForbidden('Cohort risk analytics are not available to this account.')
    students = institution_students(request.user) if role == 'admin' else visible_students(request.user)
    snapshots = _latest_snapshots(students).order_by('student_id')
    scored_snapshots = snapshots.filter(status=RiskSnapshot.STATUS_SCORED)
    paginated, metadata, error = _paginate(request, snapshots, page_size=50)
    if error:
        return error
    breakdown = list(scored_snapshots.values('band').annotate(count=Count('id')).order_by('band'))
    return JsonResponse({
        'risk_distribution': breakdown,
        'insufficient_data_students': snapshots.filter(
            status=RiskSnapshot.STATUS_INSUFFICIENT_DATA,
        ).count(),
        'students': ([{
            'student_id': snapshot.student_id,
            'name': snapshot.student.name,
            'status': snapshot.status,
            'band': snapshot.band,
            'score': snapshot.score,
        } for snapshot in paginated] if role not in {'dean', 'admin'} else []),
        'pagination': metadata,
    })


@role_required()
@require_GET
def api_analytics_trends(request):
    role = get_user_role(request)
    if not can_export_risk_bands(request.user):
        return HttpResponseForbidden('Cohort risk analytics are not available to this account.')
    today = timezone.localdate()
    start_value = request.GET.get('from', '').strip()
    end_value = request.GET.get('to', '').strip()
    start_date = parse_date(start_value) if start_value else today - timedelta(days=29)
    end_date = parse_date(end_value) if end_value else today
    if start_date is None or end_date is None:
        return JsonResponse({'error': 'from and to must be ISO dates.'}, status=400)
    if end_date < start_date or (end_date - start_date).days > 89:
        return JsonResponse({'error': 'The date range must be ordered and no longer than 90 days.'}, status=400)

    students = institution_students(request.user) if role == 'admin' else visible_students(request.user)
    snapshots = RiskSnapshot.objects.filter(
        student__in=students,
        computed_at__date__gte=start_date,
        computed_at__date__lte=end_date,
    )
    trend_rows = snapshots.latest_per_student_per_day().values(
        'day', 'status', 'band'
    ).annotate(
        student_count=Count('student_id', distinct=True),
    ).order_by('day', 'band')
    paginated, metadata, error = _paginate(request, trend_rows, page_size=50)
    if error:
        return error
    return JsonResponse({
        'trend': [{
            'date': row['day'].isoformat(),
            'status': row['status'],
            'band': row['band'],
            'student_count': row['student_count'],
        } for row in paginated],
        'from': start_date.isoformat(),
        'to': end_date.isoformat(),
        'pagination': metadata,
    })


@role_required()
def analytics_export(request):
    if not can_export_risk_bands(request.user):
        return HttpResponseForbidden('Cohort risk exports are not available to this account.')
    role, students, filters, error = _analytics_scope(request)
    if error:
        return error
    if role == 'student':
        return HttpResponseForbidden('Students cannot export cohort analytics.')
    snapshots = _latest_snapshots(students).select_related('student')
    snapshots = snapshots.filter(status=RiskSnapshot.STATUS_SCORED)
    if filters['band']:
        snapshots = snapshots.filter(band=filters['band'])
    if filters['from']:
        snapshots = snapshots.filter(computed_at__date__gte=parse_date(filters['from']))
    if filters['to']:
        snapshots = snapshots.filter(computed_at__date__lte=parse_date(filters['to']))
    if role in {'admin', 'dean'}:
        headers = ['Risk band', 'Student count']
        rows = [
            [row['band'], row['count']]
            for row in snapshots.values('band').annotate(count=Count('id')).order_by('band')
        ]
    else:
        headers = ['Student ID', 'Student', 'Programme', 'Department', 'Risk band', 'Risk score']
        rows = [[
                snapshot.student.student_id, snapshot.student.name,
                snapshot.student.programme, snapshot.student.department,
                snapshot.band, snapshot.score,
            ] for snapshot in snapshots.iterator()]
    if request.GET.get('format') == 'pdf' or request.path.endswith('.pdf'):
        response = _pdf_download('Academic Risk Radar analytics', headers, rows[:5000], 'risk-analytics.pdf')
    else:
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="risk-analytics.csv"'
        writer = csv.writer(response)
        writer.writerow(headers)
        writer.writerows(
            [_csv_safe(value) for value in row]
            for row in rows
        )
    record_audit(
        'analytics.exported', request.user.username, {'rows': snapshots.count()},
        institution_id=request.user.profile.institution_id,
    )
    return response


@role_required()
def audit_log(request):
    if get_user_role(request) not in {'admin', 'dean'}:
        return HttpResponseForbidden('Audit reports are restricted to administrators and the dean.')
    institution_id = request.user.profile.institution_id
    entries = AuditEntry.objects.filter(institution_id=institution_id)
    action_filter = request.GET.get('action', '').strip()
    actor_filter = request.GET.get('actor', '').strip()
    start_date = request.GET.get('from', '').strip()
    end_date = request.GET.get('to', '').strip()
    parsed_start = parse_date(start_date) if start_date else None
    parsed_end = parse_date(end_date) if end_date else None
    if (start_date and parsed_start is None) or (end_date and parsed_end is None):
        return HttpResponseBadRequest('Audit date filters must use YYYY-MM-DD.')
    if parsed_start and parsed_end and parsed_start > parsed_end:
        return HttpResponseBadRequest('The start date must be on or before the end date.')
    if action_filter:
        entries = entries.filter(action__icontains=action_filter)
    if actor_filter:
        entries = entries.filter(actor__icontains=actor_filter)
    if parsed_start:
        entries = entries.filter(created_at__date__gte=parsed_start)
    if parsed_end:
        entries = entries.filter(created_at__date__lte=parsed_end)
    if request.GET.get('format') == 'csv' or request.path.endswith('export.csv'):
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="audit-log.csv"'
        writer = csv.writer(response)
        writer.writerow(['Timestamp', 'Action', 'Actor', 'IP address', 'Details'])
        for entry in entries.iterator():
            writer.writerow([
                _csv_safe(entry.created_at.isoformat()), _csv_safe(entry.action),
                _csv_safe(entry.actor), _csv_safe(entry.ip_address or ''),
                _csv_safe(json.dumps(entry.details, sort_keys=True)),
            ])
        record_audit('audit.exported', request.user.username, {
            'exported_rows': entries.count(),
        }, institution_id=institution_id)
        return response
    if request.GET.get('format') == 'pdf' or request.path.endswith('export.pdf'):
        rows = [
            [
                entry.created_at.isoformat(), entry.action, entry.actor,
                entry.ip_address or '', entry.details,
            ]
            for entry in entries[:5000]
        ]
        response = _pdf_download(
            'Academic Risk Radar audit log',
            ['Timestamp', 'Action', 'Actor', 'IP address', 'Details'],
            rows, 'audit-log.pdf',
        )
        record_audit('audit.exported', request.user.username, {
            'exported_rows': min(entries.count(), 5000),
        }, institution_id=institution_id)
        return response
    paginated, metadata, error = _paginate(request, entries)
    if error:
        return error
    return render(request, 'riskapp/audit_log.html', {
        'entries': paginated,
        'pagination': metadata,
        'audit_filters': {
            'action': action_filter,
            'actor': actor_filter,
            'from': start_date,
            'to': end_date,
        },
    })


@role_required()
def notification_preferences(request):
    preference, _ = NotificationPreference.objects.get_or_create(user=request.user)
    if request.method == 'POST':
        frequency = request.POST.get('digest_frequency', 'immediate')
        if frequency not in dict(NotificationPreference.FREQUENCIES):
            messages.error(request, 'Choose a supported email notification frequency.')
        else:
            old_email_enabled = preference.email_enabled
            old_digest_frequency = preference.digest_frequency
            preference.email_enabled = request.POST.get('email_enabled') == 'on'
            preference.digest_frequency = frequency
            preference.save(update_fields=['email_enabled', 'digest_frequency'])
            record_audit('notification.preferences_updated', request.user.username, {
                'before': {
                    'email_enabled': old_email_enabled,
                    'digest_frequency': old_digest_frequency,
                },
                'after': {
                    'email_enabled': preference.email_enabled,
                    'digest_frequency': preference.digest_frequency,
                },
            })
            messages.success(request, 'Notification preferences saved.')
            return redirect('notification_preferences')
    return render(request, 'riskapp/notification_preferences.html', {
        'preference': preference,
        'user_role': get_user_role(request),
    })


@role_required()
def notification_inbox(request):
    from .inbox import inbox_page

    return inbox_page(request)


@role_required()
@require_GET
def notification_dropdown(request):
    from .inbox import _legacy_scope_queryset

    scoped_notifications = _legacy_scope_queryset(request.user, get_user_role(request))
    notifications = scoped_notifications.select_related(
        'alert', 'intervention', 'inbox_message'
    )[:5]
    unread_count = scoped_notifications.filter(read_at__isnull=True).count()
    return render(request, 'riskapp/partials/notification_dropdown.html', {
        'notifications': notifications,
        'unread_notification_count': unread_count,
        'notification_oob': request.headers.get('HX-Request') == 'true',
    })


@role_required()
@require_GET
def notification_updates(request):
    from .inbox import _legacy_scope_queryset

    try:
        after_id = int(request.GET.get('after', '0'))
    except (TypeError, ValueError):
        return JsonResponse({'error': 'after must be a non-negative integer.'}, status=400)
    if after_id < 0:
        return JsonResponse({'error': 'after must be a non-negative integer.'}, status=400)

    scoped_notifications = _legacy_scope_queryset(request.user, get_user_role(request))
    new_notifications = list(
        scoped_notifications.filter(pk__gt=after_id)
        .order_by('pk')
        .values('pk', 'title', 'message')[:5]
    )
    latest_id = new_notifications[-1]['pk'] if new_notifications else after_id
    return JsonResponse({
        'notifications': new_notifications,
        'latest_id': latest_id,
        'unread_count': scoped_notifications.filter(read_at__isnull=True).count(),
        'inbox_url': reverse('notification_inbox'),
    })


@role_required()
@require_POST
def mark_notification_read(request, notification_id):
    from .inbox import _legacy_scope_queryset

    notification = get_object_or_404(
        _legacy_scope_queryset(request.user, get_user_role(request)), pk=notification_id
    )
    if notification.read_at is None:
        notification.read_at = timezone.now()
        notification.save(update_fields=['read_at'])
        if notification.inbox_message_id:
            Message.objects.filter(
                pk=notification.inbox_message_id,
                recipient=request.user,
                read_at__isnull=True,
            ).update(read_at=notification.read_at)
    if request.headers.get('HX-Request') == 'true':
        scoped_notifications = _legacy_scope_queryset(request.user)
        notifications = scoped_notifications.select_related(
            'alert', 'intervention', 'inbox_message'
        )[:5]
        unread_count = scoped_notifications.filter(read_at__isnull=True).count()
        response = render(request, 'riskapp/partials/notification_dropdown.html', {
            'notifications': notifications,
            'unread_notification_count': unread_count,
            'notification_oob': True,
        })
        response['HX-Trigger'] = 'notificationsUpdated'
        return response
    if notification.kind == 'mentor_chat_request':
        return redirect(f"{reverse('inbox')}?category=help_requests")
    if notification.kind in {'attendance_follow_up', 'staff_update'} and notification.inbox_message_id:
        return redirect('inbox_detail', message_id=notification.inbox_message_id)
    if notification.kind == 'mentor_message' and notification.inbox_message_id:
        return redirect('inbox_detail', message_id=notification.inbox_message_id)
    if notification.alert_id:
        return redirect('mentor_inbox')
    return redirect('notification_inbox')


@role_required()
@require_http_methods(['GET', 'POST'])
def admin_enrolments(request, enrolment_id=None):
    if get_user_role(request) != 'admin':
        return HttpResponseForbidden('Only system administrators can manage enrolments.')
    institution_id = request.user.profile.institution_id
    if institution_id is None:
        return HttpResponseForbidden('Assign this administrator to an institution first.')

    tenant_enrolments = Enrolment.objects.filter(
        student__institution_id=institution_id,
        course__institution_id=institution_id,
    ).filter(
        Q(institution_id=institution_id) | Q(institution__isnull=True)
    ).filter(
        Q(section__isnull=True)
        | Q(section__institution_id=institution_id)
        | Q(section__institution__isnull=True)
    )
    enrolment = None
    if enrolment_id is not None:
        enrolment = get_object_or_404(
            tenant_enrolments.select_related('student', 'course', 'section'),
            pk=enrolment_id,
        )

    if request.method == 'POST':
        form = EnrolmentProvisioningForm(
            request.POST,
            institution_id=institution_id,
            instance=enrolment,
        )
        if form.is_valid():
            creating = enrolment is None
            before_state = None if creating else {
                'student_record_id': enrolment.student_id,
                'course_id': enrolment.course_id,
                'section_id': enrolment.section_id,
                'semester': enrolment.semester,
            }
            student = form.cleaned_data['student']
            course = form.cleaned_data['course']
            section = form.cleaned_data['section']
            try:
                with transaction.atomic():
                    saved_enrolment = form.save()
                    record_audit(
                        'enrolment.created' if creating else 'enrolment.updated',
                        actor=request.user.username,
                        details={
                            'enrolment_id': saved_enrolment.pk,
                            'before': before_state,
                            'after': {
                                'student_record_id': saved_enrolment.student_id,
                                'course_id': saved_enrolment.course_id,
                                'section_id': saved_enrolment.section_id,
                                'semester': saved_enrolment.semester,
                            },
                        },
                        institution_id=institution_id,
                    )
            except IntegrityError:
                conflicting_enrolments = Enrolment.objects.filter(
                    student=student,
                    course=course,
                    semester=section.semester,
                )
                if enrolment is not None:
                    conflicting_enrolments = conflicting_enrolments.exclude(pk=enrolment.pk)
                if not conflicting_enrolments.exists():
                    raise
                form.add_error(
                    None,
                    'A matching enrolment was saved by another administrator. Refresh and review the list.',
                )
            else:
                action = 'updated' if not creating else 'created'
                messages.success(
                    request,
                    f'Enrolment {action} for {student.student_id} in {course.code} '
                    f'({section.semester}).',
                )
                return redirect('admin_enrolments')
    else:
        form = EnrolmentProvisioningForm(
            institution_id=institution_id,
            instance=enrolment,
        )

    enrolment_page = Paginator(
        tenant_enrolments.select_related(
            'student', 'course', 'section',
        ).order_by('student__student_id', 'course__code', 'semester', 'section__name'),
        25,
    ).get_page(request.GET.get('page'))
    return render(request, 'riskapp/admin_enrolments.html', {
        'form': form,
        'enrolment_page': enrolment_page,
        'editing_enrolment': enrolment,
    })


@role_required()
def admin_users(request):
    if get_user_role(request) != 'admin':
        return HttpResponseForbidden('Only system administrators can manage accounts.')
    institution_id = request.user.profile.institution_id
    mentor_accounts = User.objects.filter(
        is_active=True,
        profile__role='mentor',
        profile__institution_id=institution_id,
    ).select_related('profile')
    for mentor_user in mentor_accounts:
        FacultyMentor.objects.get_or_create(
            user=mentor_user,
            defaults={
                'name': mentor_user.get_full_name() or mentor_user.username,
                'email': mentor_user.email,
                'institution_id': institution_id,
                'department': mentor_user.profile.department,
            },
        )
    mentor_assignment_form = StudentMentorAssignmentForm(institution_id=institution_id)
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'link_student_account':
            student_id = request.POST.get('student_id', '').strip()
            student = Student.objects.filter(
                institution_id=institution_id,
                pk=student_id,
            ).first()
            if student is None:
                messages.error(request, 'Choose a student in your institution.')
                return redirect('admin_users')
            link_form = StudentAccountLinkForm(
                request.POST,
                institution_id=institution_id,
                student=student,
            )
            if link_form.is_valid():
                with transaction.atomic():
                    student = Student.objects.select_for_update().get(
                        institution_id=institution_id,
                        pk=student.pk,
                    )
                    account = User.objects.select_for_update().filter(
                        pk=link_form.cleaned_data['account'].pk,
                        profile__role='student',
                        profile__institution_id=institution_id,
                    ).first()
                    if account is None or Student.objects.filter(
                        user=account
                    ).exclude(pk=student.pk).exists():
                        messages.error(
                            request,
                            'That login is no longer available. Refresh and choose an unlinked student account.',
                        )
                        return redirect('admin_users')
                    previous_user_id = student.user_id
                    student.user = account
                    student.save(update_fields=['user'])
                    record_audit(
                        'student.account_linked',
                        request.user.username,
                        {
                            'student_id': student.pk,
                            'student_reference': student.student_id,
                            'previous_user_id': previous_user_id,
                            'new_user_id': account.pk,
                        },
                        institution_id=institution_id,
                    )
                messages.success(
                    request,
                    f'Student login updated for {student.name} ({student.student_id}).',
                )
            else:
                messages.error(
                    request,
                    'Choose an available student login. Accounts already linked to another student cannot be reused.',
                )
            return redirect('admin_users')
        if action == 'auto_assign_mentors':
            with transaction.atomic():
                assignments = auto_assign_unassigned_mentors(institution_id)
                record_audit(
                    'student.mentors_auto_assigned',
                    request.user.username,
                    {
                        'assigned_count': len(assignments),
                        'assignments': [
                            {'student_id': student_id, 'mentor_id': mentor_id}
                            for student_id, mentor_id in assignments
                        ],
                    },
                    institution_id=institution_id,
                )
            messages.success(
                request,
                f'Automatically assigned mentors to {len(assignments)} student(s).',
            )
            return redirect('admin_users')
        if action == 'assign_mentor':
            mentor_assignment_form = StudentMentorAssignmentForm(
                request.POST, institution_id=institution_id
            )
            form = InstitutionUserForm(institution_id=institution_id)
            if mentor_assignment_form.is_valid():
                student = mentor_assignment_form.cleaned_data['student']
                mentor = mentor_assignment_form.cleaned_data['mentor']
                previous_mentor_id = student.mentor_id
                with transaction.atomic():
                    student.mentor = mentor
                    student.save(update_fields=['mentor'])
                    MentorAssignment.objects.filter(
                        student=student,
                        active=True,
                    ).exclude(mentor=mentor).update(active=False)
                    if mentor is not None:
                        MentorAssignment.objects.update_or_create(
                            student=student,
                            mentor=mentor,
                            defaults={
                                'active': True,
                                'institution_id': student.institution_id,
                            },
                        )
                    reassign_open_mentor_chat_requests(student, mentor)
                    record_audit(
                        'student.primary_mentor_assigned',
                        request.user.username,
                        {
                            'student_id': student.pk,
                            'before_mentor_id': previous_mentor_id,
                            'after_mentor_id': mentor.pk if mentor else None,
                        },
                        institution_id=institution_id,
                    )
                    if mentor and mentor.pk != previous_mentor_id and mentor.user_id:
                        Notification.objects.create(
                            user=mentor.user,
                            kind='assignment',
                            title='New mentee assigned',
                            message=f'{student.name} has been assigned to you as a mentee.',
                        )
                messages.success(
                    request,
                    f'Primary mentor updated for {student.name}.',
                )
                return redirect('admin_users')
        else:
            form = InstitutionUserForm(request.POST, institution_id=institution_id)
            if form.is_valid():
                with transaction.atomic():
                    user = User.objects.create_user(
                        username=form.cleaned_data['username'],
                        email=form.cleaned_data['email'],
                        first_name=form.cleaned_data['first_name'],
                        last_name=form.cleaned_data['last_name'],
                        password=form.cleaned_data['password'],
                        is_active=form.cleaned_data['is_active'],
                    )
                    profile = UserProfile.objects.create(
                        user=user,
                        role=form.cleaned_data['role'],
                        department=form.cleaned_data['department'],
                        institution_id=institution_id,
                    )
                    student = form.cleaned_data['student']
                    if (
                        profile.role == 'student'
                        and form.cleaned_data.get('student_profile_action') == 'create'
                    ):
                        student = Student.objects.create(
                            student_id=form.cleaned_data['student_id'],
                            name=form.cleaned_data['student_name'],
                            email=user.email,
                            institution_id=institution_id,
                            programme=form.cleaned_data['programme'],
                            department=profile.department,
                            year=form.cleaned_data['year'],
                            mentor=form.cleaned_data['primary_mentor'],
                            user=user,
                        )
                        if student.mentor_id:
                            MentorAssignment.objects.create(
                                student=student,
                                mentor=student.mentor,
                                institution_id=institution_id,
                            )
                            Notification.objects.create(
                                user=student.mentor.user,
                                kind='assignment',
                                title='New mentee assigned',
                                message=f'{student.name} has been assigned to you as a mentee.',
                            )
                    elif student:
                        student.user = user
                        student.save(update_fields=['user'])
                    if profile.role == 'mentor':
                        FacultyMentor.objects.create(
                            user=user,
                            name=user.get_full_name() or user.username,
                            email=user.email,
                            institution_id=institution_id,
                            department=profile.department,
                        )
                    record_audit(
                        'user.account_created',
                        request.user.username,
                        {
                            'target_user_id': user.pk,
                            'role': profile.role,
                            'active': user.is_active,
                            'student_profile_id': student.pk if student else None,
                            'auto_assigned_student_ids': [],
                            'primary_mentor_id': student.mentor_id if student else None,
                        },
                        institution_id=institution_id,
                    )
                messages.success(request, f'Account {user.username} created.')
                return redirect('admin_users')
    else:
        form = InstitutionUserForm(institution_id=institution_id)
    profiles = UserProfile.objects.filter(
        institution_id=institution_id
    ).select_related('user').order_by('user__username')
    role_counts = {
        row['role']: row['count']
        for row in profiles.order_by().values('role').annotate(count=Count('pk'))
    }
    role_summary = [
        {'key': role, 'label': label, 'count': role_counts.get(role, 0)}
        for role, label in UserProfile.ROLE_CHOICES
    ]
    students = Student.objects.filter(
        institution_id=institution_id
    ).select_related('mentor').order_by('name')
    student_page = Paginator(students, 15).get_page(request.GET.get('student_page'))
    for student in student_page:
        student.account_link_form = StudentAccountLinkForm(
            institution_id=institution_id,
            student=student,
        )
    return render(request, 'riskapp/admin_users.html', {
        'form': form,
        'mentor_assignment_form': mentor_assignment_form,
        'profiles': profiles,
        'role_summary': role_summary,
        'account_count': profiles.count(),
        'active_account_count': profiles.filter(user__is_active=True).count(),
        'students': students,
        'student_page': student_page,
    })


@role_required()
def admin_user_edit(request, user_id):
    if get_user_role(request) != 'admin':
        return HttpResponseForbidden('Only system administrators can manage accounts.')
    institution_id = request.user.profile.institution_id
    user = get_object_or_404(
        User.objects.filter(profile__institution_id=institution_id),
        pk=user_id,
    )
    profile = user.profile
    if request.method == 'POST':
        form = InstitutionUserForm(
            request.POST, institution_id=institution_id, instance=user
        )
        if user.pk == request.user.pk and not request.POST.get('is_active'):
            form.add_error('is_active', 'You cannot deactivate your own account.')
        if form.is_valid():
            before_state = {
                'role': profile.role,
                'department': profile.department,
                'active': user.is_active,
            }
            with transaction.atomic():
                user.email = form.cleaned_data['email']
                user.first_name = form.cleaned_data['first_name']
                user.last_name = form.cleaned_data['last_name']
                user.is_active = form.cleaned_data['is_active']
                if form.cleaned_data['password']:
                    user.set_password(form.cleaned_data['password'])
                user.save()
                profile.role = form.cleaned_data['role']
                profile.department = form.cleaned_data['department']
                profile.save(update_fields=['role', 'department'])
                previous_student = Student.objects.filter(user=user).first()
                selected_student = form.cleaned_data['student']
                if previous_student and previous_student != selected_student:
                    previous_student.user = None
                    previous_student.save(update_fields=['user'])
                if selected_student:
                    selected_student.user = user
                    selected_student.save(update_fields=['user'])
                if profile.role == 'mentor':
                    FacultyMentor.objects.update_or_create(
                        user=user,
                        defaults={
                            'name': user.get_full_name() or user.username,
                            'email': user.email,
                            'institution_id': institution_id,
                            'department': profile.department,
                        },
                    )
                record_audit(
                    'user.account_updated',
                    request.user.username,
                    {
                        'target_user_id': user.pk,
                        'before': before_state,
                        'after': {
                            'role': profile.role,
                            'department': profile.department,
                            'active': user.is_active,
                            'auto_assigned_student_ids': [],
                        },
                    },
                    institution_id=institution_id,
                )
            messages.success(request, f'Account {user.username} updated.')
            return redirect('admin_users')
    else:
        form = InstitutionUserForm(institution_id=institution_id, instance=user)
    current_student = Student.objects.filter(
        user=user,
        institution_id=institution_id,
    ).first()
    return render(request, 'riskapp/admin_user_edit.html', {
        'form': form,
        'account': user,
        'current_student': current_student,
    })


@role_required()
def admin_notification_templates(request):
    if get_user_role(request) != 'admin':
        return HttpResponseForbidden('Only system administrators can manage notification templates.')
    institution_id = request.user.profile.institution_id
    if request.method == 'POST':
        form = NotificationTemplateForm(request.POST)
        form.instance.institution_id = institution_id
        if form.is_valid():
            template = form.save()
            record_audit(
                'notification.template_created',
                request.user.username,
                {
                    'template_id': template.pk,
                    'key': template.key,
                    'after': {'subject': template.subject, 'enabled': template.enabled},
                },
                institution_id=institution_id,
            )
            messages.success(request, f'Notification template "{template.key}" saved.')
            return redirect('admin_notification_templates')
    else:
        form = NotificationTemplateForm()
    templates = NotificationTemplate.objects.filter(
        institution_id=institution_id
    ).order_by('key')
    return render(request, 'riskapp/admin_notification_templates.html', {
        'form': form,
        'templates': templates,
    })


@role_required()
def admin_notification_template_edit(request, template_id):
    if get_user_role(request) != 'admin':
        return HttpResponseForbidden('Only system administrators can manage notification templates.')
    institution_id = request.user.profile.institution_id
    template = get_object_or_404(
        NotificationTemplate, pk=template_id, institution_id=institution_id
    )
    if request.method == 'POST':
        form = NotificationTemplateForm(request.POST, instance=template)
        if form.is_valid():
            before_state = {'subject': template.subject, 'enabled': template.enabled}
            form.save()
            record_audit(
                'notification.template_updated',
                request.user.username,
                {
                    'template_id': template.pk,
                    'key': template.key,
                    'before': before_state,
                    'after': {
                        'subject': form.cleaned_data['subject'],
                        'enabled': form.cleaned_data['enabled'],
                    },
                },
                institution_id=institution_id,
            )
            messages.success(request, f'Notification template "{template.key}" updated.')
            return redirect('admin_notification_templates')
    else:
        form = NotificationTemplateForm(instance=template)
    return render(request, 'riskapp/admin_notification_template_edit.html', {
        'form': form,
        'template': template,
    })


@role_required()
@require_GET
def api_model_versions(request):
    if get_user_role(request) != 'admin':
        return HttpResponseForbidden('Only administrators can view model versions.')
    versions = RiskModelVersion.objects.filter(
        institution_id=request.user.profile.institution_id
    ).order_by('-effective_from')
    paginated, metadata, error = _paginate(request, versions)
    if error:
        return error
    return JsonResponse({
        'versions': [{
            'name': version.version_name,
            'effective_from': version.effective_from.isoformat(),
            'active': version.is_active,
            'weights': {
                'attendance': version.attendance_weight,
                'assessment': version.assessment_weight,
                'assignment': version.assignment_weight,
                'lms_activity': version.lms_weight,
            },
            'thresholds': {
                'watch': version.low_threshold,
                'elevated': version.medium_threshold,
                'high': version.high_threshold,
            },
            'sudden_drop_k': version.sudden_drop_k,
        } for version in paginated],
        'pagination': metadata,
    })
