from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.db.models import Avg, Count, Max, Q, Sum
from django.utils import timezone

from alerts.models import Alert
from governance.permissions import InstitutionRoleQuerysetMixin
from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    DataImportLog,
    LmsActivity,
)
from interventions.models import Intervention
from profiles.models import Section, Student, UserProfile
from riskapp.access import user_role, visible_students
from scoring.models import RiskModelVersion, RiskSnapshot

_STUDENT_REFERENCE = re.compile(
    r'\b([A-Za-z]{1,6}[-_]\d{3,})\b'
    r'|\b(?:student|learner|mentee)\s+id\s*[:#]?\s*([A-Za-z0-9_-]{2,20})\b',
    re.IGNORECASE,
)
_COURSE_REFERENCE = re.compile(r'\b[A-Za-z]{2,8}[-_]?\d{2,4}\b')
_NAMED_STUDENT = re.compile(
    r'(?i:\b(?:student|learner|mentee)\s+named\s+)'
    r'([A-Za-z][A-Za-z\'-]*(?:\s+[A-Za-z][A-Za-z\'-]*){0,2})'
    r'|(?i:\b(?:student|learner|mentee)\s+)'
    r'([A-Z][A-Za-z\'-]*(?:\s+[A-Z][A-Za-z\'-]*){0,2})'
)
_DEPARTMENT_REFERENCE = re.compile(
    r'\bdepartment\s+(?:of\s+)?([A-Za-z][A-Za-z0-9&-]*)',
    re.IGNORECASE,
)
_GENERIC_DEPARTMENT_TERMS = {
    'alerts', 'counts', 'data', 'dashboard', 'health', 'metrics', 'overview',
    'performance', 'report', 'risk', 'signals', 'status', 'summary', 'support',
    'trends',
}
_INDIVIDUAL_DATA_REQUEST = re.compile(
    r'\b(?:individual|specific|named)\s+student\b|\bstudent\s+'
    r'(?:profile|records|details)\b',
    re.IGNORECASE,
)
_ALLOWED_FACTORS = {'attendance', 'assessment', 'assignment', 'lms_activity'}
_FACTOR_EXPLANATIONS = {
    'attendance': (
        'Lower recorded attendance means more missed scheduled learning sessions and can '
        "increase this factor's stored risk contribution."
    ),
    'assessment': (
        "Lower normalized assessment performance can increase this factor's stored risk "
        'contribution.'
    ),
    'assignment': (
        "A lower submission rate for assignments due can increase this factor's stored risk "
        'contribution.'
    ),
    'lms_activity': (
        "Lower LMS activity relative to the model's reference can increase this factor's stored "
        'risk contribution; it is an activity indicator, not a grade.'
    ),
}

SUPPORT_QUEUE_SUMMARY = 'support_queue_summary'
RANKED_RISK_FACTORS = 'ranked_risk_factors'
STUDENT_RISK_EXPLANATION = 'student_risk_explanation'
RISK_BAND_EXPLANATION = 'risk_band_explanation'
PENDING_ALERTS = 'pending_alerts'
INTERVENTION_GUIDANCE = 'intervention_guidance'
GENERAL_ACADEMIC_HELP = 'general_academic_help'

_INTENT_PATTERNS = (
    (PENDING_ALERTS, re.compile(
        r'\b(?:pending|open|overdue|unacknowledged)\s+alerts?\b'
        r'|\balerts?\s+(?:pending|awaiting|unacknowledged|overdue)\b',
        re.IGNORECASE,
    )),
    (INTERVENTION_GUIDANCE, re.compile(
        r'\bintervention(?:s)?\b|\bfollow[\s-]?up guidance\b|\bhow should i support\b',
        re.IGNORECASE,
    )),
    (RANKED_RISK_FACTORS, re.compile(
        r'\branked?\s+(?:risk\s+)?factors?\b|\brisk factors?\b'
        r'|\bcontributing factors?\b|\bfactor contributions?\b'
        r'|\b(?:latest|current)\s+(?:academic\s+)?support signals?\b'
        r'|\bwhat should i (?:improve|focus on)(?: first)?\b',
        re.IGNORECASE,
    )),
    (RISK_BAND_EXPLANATION, re.compile(
        r'\b(?:risk|support)\s+bands?\b|\bband meaning\b|\bmeaning of (?:the )?band\b',
        re.IGNORECASE,
    )),
    (STUDENT_RISK_EXPLANATION, re.compile(
        r'\b(?:student|my|their)\s+risk\b|\brisk score\b|\brisk explanation\b'
        r'|\bacademic records?\b|\bacademic performance\b'
        r'|\b(?:my|own|current)\s+(?:academic\s+)?records\b'
        r'|\b(?:tell me about|show|summarize)\s+(?:student|learner|mentee)\b',
        re.IGNORECASE,
    )),
    (SUPPORT_QUEUE_SUMMARY, re.compile(
        r'\bsupport queue\b|\bassigned (?:student|mentee|support)\b'
        r'|\bmy mentees\b|\bqueue summary\b'
        r'|\b(?:summarize|overview|summary)\s+(?:my\s+)?(?:department|institution)\b'
        r'|\b(?:summarize|overview|summary)\s+course\b',
        re.IGNORECASE,
    )),
)


@dataclass(frozen=True)
class AcademicContext:
    role: str
    scope: str
    facts: dict[str, Any]
    intent: str = GENERAL_ACADEMIC_HELP
    refusal: str = ''
    identifiers_to_redact: tuple[str, ...] = ()


def _scoped(model, user):
    return InstitutionRoleQuerysetMixin.scope_queryset(model.objects.all(), user)


def _iso(value):
    return value.isoformat() if value is not None else None


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


def _student_reference(question: str) -> str:
    match = _STUDENT_REFERENCE.search(question)
    if match is None:
        return ''
    return match.group(1) or match.group(2) or ''


def _named_student_name(match: re.Match[str]) -> str:
    return (match.group(1) or match.group(2) or '').strip()


def detect_intent(question: str) -> str:
    for intent, pattern in _INTENT_PATTERNS:
        if pattern.search(question):
            return intent
    return GENERAL_ACADEMIC_HELP


def _risk_facts(user, student: Student) -> dict[str, Any] | None:
    snapshot = _scoped(RiskSnapshot, user).filter(
        student_id=student.pk
    ).select_related('model_version').order_by('-computed_at', '-pk').first()
    if snapshot is None:
        return None

    stored_factors = snapshot.contributing_factors
    ranked = stored_factors.get('ranked', []) if isinstance(stored_factors, dict) else []
    factors = []
    if isinstance(ranked, list):
        for factor in ranked[:4]:
            if not isinstance(factor, dict):
                continue
            name = factor.get('name')
            if not isinstance(name, str) or name not in _ALLOWED_FACTORS:
                continue
            facts = {'name': name}
            for key in (
                'observed_value', 'weighted_contribution', 'risk_points',
                'source_record_count', 'weight',
            ):
                value = factor.get(key)
                if _number(value) is not None:
                    facts[key] = value
            observed_unit = factor.get('observed_unit')
            if observed_unit in {'percent', 'reference percent'}:
                facts['observed_unit'] = observed_unit
            factors.append(facts)
    if snapshot.status == RiskSnapshot.STATUS_INSUFFICIENT_DATA:
        return {
            'status': RiskSnapshot.STATUS_INSUFFICIENT_DATA,
            'band': 'insufficient_data',
            'band_label': 'Insufficient Data',
            'score': None,
            'score_date': _iso(snapshot.score_date),
            'model_version': snapshot.model_version.version_name,
            'ranked_factors': [],
            'factor_data_available': False,
        }
    band = snapshot.band
    if band not in {value for value, _label in RiskSnapshot.RISK_BANDS}:
        band = 'unknown'
    return {
        'band': band,
        'score': snapshot.score,
        'score_date': _iso(snapshot.score_date),
        'model_version': snapshot.model_version.version_name,
        'band_thresholds': {
            'low': snapshot.model_version.low_threshold,
            'watch': snapshot.model_version.medium_threshold,
            'elevated': snapshot.model_version.high_threshold,
        },
        'ranked_factors': factors,
        'factor_data_available': bool(factors),
    }


def _student_facts(
    user,
    student: Student,
    *,
    course_ids: tuple[int, ...] | None = None,
    include_support_history: bool = False,
) -> dict[str, Any]:
    attendance = _scoped(AttendanceRecord, user).filter(student_id=student.pk)
    assessments = _scoped(AssessmentRecord, user).filter(student_id=student.pk)
    assignments = _scoped(AssignmentSubmission, user).filter(student_id=student.pk)
    lms = _scoped(LmsActivity, user).filter(student_id=student.pk)
    if course_ids is not None:
        attendance = attendance.filter(course_id__in=course_ids)
        assessments = assessments.filter(course_id__in=course_ids)
        assignments = assignments.filter(course_id__in=course_ids)
        lms = lms.filter(course_id__in=course_ids)

    attendance_summary = attendance.aggregate(
        records=Count('pk'),
        average_percentage=Avg('percentage'),
        latest_recorded_on=Max('recorded_on'),
    )
    assessment_rows = list(
        assessments.select_related('course').order_by('-recorded_on', '-pk').values(
            'score', 'max_score', 'recorded_on'
        )[:5]
    )
    assignment_summary = assignments.aggregate(
        records=Count('pk'),
        submitted=Count('pk', filter=Q(submitted=True)),
        latest_due_date=Max('due_date'),
    )
    assignment_summary['latest_due_date'] = _iso(assignment_summary['latest_due_date'])
    lms_summary = lms.aggregate(
        records=Count('pk'),
        logins=Sum('login_count'),
        resource_views=Sum('resource_views'),
        latest_activity_date=Max('activity_date'),
    )
    facts = {
        'attendance': {
            'records': attendance_summary['records'],
            'average_percentage': attendance_summary['average_percentage'],
            'latest_recorded_on': _iso(attendance_summary['latest_recorded_on']),
        },
        'recent_assessments': [
            {
                **row,
                'recorded_on': _iso(row['recorded_on']),
            }
            for row in assessment_rows
        ],
        'assignments': assignment_summary,
        'lms_activity': {
            **lms_summary,
            'latest_activity_date': _iso(lms_summary['latest_activity_date']),
        },
        'latest_risk_snapshot': _risk_facts(user, student),
    }

    if include_support_history:
        alerts = _scoped(Alert, user).filter(student_id=student.pk)
        facts['alerts'] = list(
            alerts.order_by('-created_at').values(
                'status', 'created_at', 'breach_at', 'acknowledged_at', 'escalated_at', 'resolved_at',
                'risk_snapshot__band',
            )[:5]
        )
        for alert in facts['alerts']:
            for key in ('created_at', 'breach_at', 'acknowledged_at', 'escalated_at', 'resolved_at'):
                alert[key] = _iso(alert[key])
            if alert['status'] not in {
                Alert.STATUS_PENDING, Alert.STATUS_ACKNOWLEDGED,
                Alert.STATUS_ESCALATED, Alert.STATUS_RESOLVED,
            }:
                alert['status'] = 'unknown'
            if alert['risk_snapshot__band'] not in {
                value for value, _label in RiskSnapshot.RISK_BANDS
            }:
                alert['risk_snapshot__band'] = 'unknown'
        interventions = _scoped(Intervention, user).filter(student_id=student.pk)
        facts['interventions'] = list(
            interventions.order_by('-created_at').values(
                'action_type', 'status', 'intervention_date', 'follow_up_due_at', 'followed_up_at'
            )[:5]
        )
        for intervention in facts['interventions']:
            intervention['intervention_date'] = _iso(intervention['intervention_date'])
            intervention['follow_up_due_at'] = _iso(intervention['follow_up_due_at'])
            intervention['followed_up_at'] = _iso(intervention['followed_up_at'])
            if intervention['status'] not in {
                value for value, _label in Intervention.STATUS_CHOICES
            }:
                intervention['status'] = 'unknown'
            if intervention['action_type'] not in {
                value for value, _label in Intervention.ACTION_TYPE_CHOICES
            }:
                intervention['action_type'] = 'other'
    return facts


def _cohort_facts(user, students, *, course_ids: tuple[int, ...] | None = None) -> dict[str, Any]:
    snapshots = _scoped(RiskSnapshot, user).filter(student__in=students).latest_per_student()
    scored = snapshots.filter(status=RiskSnapshot.STATUS_SCORED)
    band_counts = {
        row['band']: row['count']
        for row in scored.values('band').annotate(count=Count('pk')).order_by()
    }
    alerts = _scoped(Alert, user).filter(student__in=students)
    alert_status_counts = {
        row['status']: row['count']
        for row in alerts.values('status').annotate(count=Count('pk')).order_by()
    }
    facts = {
        'authorized_student_count': students.count(),
        'latest_risk_band_counts': band_counts,
        'insufficient_data_student_count': snapshots.filter(
            status=RiskSnapshot.STATUS_INSUFFICIENT_DATA,
        ).count(),
        'alert_status_counts': alert_status_counts,
    }
    if course_ids is not None:
        attendance = _scoped(AttendanceRecord, user).filter(
            student__in=students, course_id__in=course_ids,
        )
        assessments = _scoped(AssessmentRecord, user).filter(
            student__in=students, course_id__in=course_ids,
        )
        facts['authorized_section_sources'] = {
            'attendance_records': attendance.count(),
            'average_attendance_percentage': attendance.aggregate(value=Avg('percentage'))['value'],
            'assessment_records': assessments.count(),
        }
    return facts


def _latest_snapshots(user, students):
    return _scoped(RiskSnapshot, user).filter(
        student__in=students
    ).latest_per_student().select_related('model_version').order_by('-computed_at', '-pk')


def _risk_cohort_facts(user, students) -> dict[str, Any]:
    bands = {}
    models = {}
    snapshot_count = 0
    insufficient_data_count = 0
    for row in _latest_snapshots(user, students).values(
        'status',
        'band',
        'model_version__version_name',
        'model_version__low_threshold',
        'model_version__medium_threshold',
        'model_version__high_threshold',
    ).iterator(chunk_size=500):
        snapshot_count += 1
        if row['status'] == RiskSnapshot.STATUS_INSUFFICIENT_DATA:
            insufficient_data_count += 1
            continue
        band = row['band']
        if band not in {value for value, _label in RiskSnapshot.RISK_BANDS}:
            band = 'unknown'
        bands[band] = bands.get(band, 0) + 1
        version = row['model_version__version_name']
        models[version] = {
            'low': row['model_version__low_threshold'],
            'watch': row['model_version__medium_threshold'],
            'elevated': row['model_version__high_threshold'],
        }
    return {
        'authorized_student_count': students.count(),
        'snapshot_count': snapshot_count,
        'insufficient_data_count': insufficient_data_count,
        'risk_band_counts': bands,
        'band_thresholds_by_model': models,
    }


def _ranked_factor_cohort_facts(user, students) -> dict[str, Any]:
    aggregates = {
        name: {
            'rank_occurrences': {},
            'weighted_contribution_total': 0.0,
            'weighted_contribution_count': 0,
            'observed_value_total': 0.0,
            'observed_value_count': 0,
        }
        for name in _ALLOWED_FACTORS
    }
    snapshot_count = 0
    factor_snapshot_count = 0
    insufficient_data_count = 0
    for snapshot in _latest_snapshots(user, students).values(
        'status', 'contributing_factors'
    ).iterator(chunk_size=500):
        snapshot_count += 1
        if snapshot['status'] == RiskSnapshot.STATUS_INSUFFICIENT_DATA:
            insufficient_data_count += 1
        factors = snapshot['contributing_factors']
        ranked = factors.get('ranked') if isinstance(factors, dict) else None
        if not isinstance(ranked, list):
            continue
        available_in_snapshot = False
        seen = set()
        for position, factor in enumerate(ranked[:4], start=1):
            if not isinstance(factor, dict):
                continue
            name = factor.get('name')
            if not isinstance(name, str) or name not in _ALLOWED_FACTORS or name in seen:
                continue
            seen.add(name)
            available_in_snapshot = True
            summary = aggregates[name]
            rank_key = str(position)
            summary['rank_occurrences'][rank_key] = (
                summary['rank_occurrences'].get(rank_key, 0) + 1
            )
            contribution = _number(factor.get('weighted_contribution'))
            if contribution is not None:
                summary['weighted_contribution_total'] += contribution
                summary['weighted_contribution_count'] += 1
            observed = _number(factor.get('observed_value'))
            if observed is not None:
                summary['observed_value_total'] += observed
                summary['observed_value_count'] += 1
        if available_in_snapshot:
            factor_snapshot_count += 1

    factor_summaries = {}
    for name, summary in aggregates.items():
        if not summary['rank_occurrences']:
            continue
        factor_summaries[name] = {
            'rank_occurrences': summary['rank_occurrences'],
            'snapshot_occurrences': sum(summary['rank_occurrences'].values()),
            'average_weighted_contribution': (
                round(
                    summary['weighted_contribution_total']
                    / summary['weighted_contribution_count'],
                    2,
                )
                if summary['weighted_contribution_count'] else None
            ),
            'average_observed_value': (
                round(
                    summary['observed_value_total'] / summary['observed_value_count'],
                    2,
                )
                if summary['observed_value_count'] else None
            ),
        }
    return {
        'authorized_student_count': students.count(),
        'snapshot_count': snapshot_count,
        'factor_snapshot_count': factor_snapshot_count,
        'insufficient_data_count': insufficient_data_count,
        'factor_data_available': bool(factor_summaries),
        'factor_summaries': factor_summaries,
        'factor_explanations': {
            name: _FACTOR_EXPLANATIONS[name] for name in factor_summaries
        },
    }


def _individual_risk_facts(user, student: Student) -> dict[str, Any]:
    risk = _risk_facts(user, student)
    if risk is None:
        return {
            'risk_snapshot_available': False,
            'factor_data_available': False,
            'ranked_factors': [],
            'factor_explanations': {},
        }
    names = {factor['name'] for factor in risk['ranked_factors']}
    return {
        'risk_snapshot_available': True,
        **risk,
        'factor_explanations': {
            name: _FACTOR_EXPLANATIONS[name] for name in names
        },
    }


def _pending_alert_facts(user, students, *, aggregate_only: bool) -> dict[str, Any]:
    alerts = _scoped(Alert, user).filter(
        student__in=students,
        status=Alert.STATUS_PENDING,
    )
    now = timezone.now()
    facts = {
        'pending_alert_count': alerts.count(),
        'overdue_pending_alert_count': alerts.filter(breach_at__lt=now).count(),
    }
    if aggregate_only:
        return facts
    facts['pending_alerts'] = [
        {
            'created_at': _iso(row['created_at']),
            'acknowledgement_due_at': _iso(row['breach_at']),
            'risk_band': (
                row['risk_snapshot__band']
                if row['risk_snapshot__band'] in {
                    value for value, _label in RiskSnapshot.RISK_BANDS
                }
                else 'unknown'
            ),
        }
        for row in alerts.order_by('breach_at', '-created_at').values(
            'created_at', 'breach_at', 'risk_snapshot__band'
        )[:10]
    ]
    return facts


def _intervention_facts(user, students, *, student: Student | None = None, aggregate_only: bool) -> dict[str, Any]:
    interventions = _scoped(Intervention, user).filter(student__in=students)
    if student is not None:
        interventions = interventions.filter(student_id=student.pk)
    if not aggregate_only and student is not None:
        records = list(
            interventions.order_by('-created_at').values(
                'action_type', 'status', 'intervention_date',
                'follow_up_due_at', 'followed_up_at',
            )[:10]
        )
        for record in records:
            record['intervention_date'] = _iso(record['intervention_date'])
            record['follow_up_due_at'] = _iso(record['follow_up_due_at'])
            record['followed_up_at'] = _iso(record['followed_up_at'])
            if record['status'] not in {value for value, _label in Intervention.STATUS_CHOICES}:
                record['status'] = 'unknown'
            if record['action_type'] not in {
                value for value, _label in Intervention.ACTION_TYPE_CHOICES
            }:
                record['action_type'] = 'other'
        return {'intervention_count': interventions.count(), 'interventions': records}
    return {
        'intervention_count': interventions.count(),
        'status_counts': {
            row['status']: row['count']
            for row in interventions.values('status').annotate(count=Count('pk')).order_by()
        },
        'action_type_counts': {
            row['action_type']: row['count']
            for row in interventions.values('action_type').annotate(count=Count('pk')).order_by()
        },
    }


def _find_target_student(question: str, students):
    reference = _student_reference(question)
    if reference:
        return students.filter(student_id__iexact=reference).first(), reference
    named_student = _NAMED_STUDENT.search(question)
    if named_student:
        name = re.sub(r"'s$", '', _named_student_name(named_student), flags=re.IGNORECASE)
        return students.filter(name__iexact=name).first(), name
    return None, ''


def _intent_context(
    user,
    role: str,
    intent: str,
    students,
    *,
    student: Student | None = None,
    course_ids: tuple[int, ...] | None = None,
) -> AcademicContext:
    aggregate_only = role in {'hod', 'dean'}
    identifiers = (
        (student.student_id, student.name)
        if student is not None and role in {'student', 'mentor', 'instructor'}
        else ()
    )
    scope = {
        'student': 'your own records',
        'mentor': 'your assigned mentees',
        'instructor': 'your assigned teaching sections',
        'hod': 'your authorized department',
        'dean': 'your authorized institution',
    }[role]
    if student is not None and role == 'mentor':
        scope = 'an assigned mentee'
    elif student is not None and role == 'instructor':
        scope = 'a student in your assigned section'

    if intent == GENERAL_ACADEMIC_HELP:
        return AcademicContext(
            role=role,
            scope=scope,
            facts={},
            intent=intent,
            identifiers_to_redact=identifiers,
        )
    if intent == SUPPORT_QUEUE_SUMMARY:
        facts = _cohort_facts(user, students, course_ids=course_ids)
    elif intent == RANKED_RISK_FACTORS:
        facts = (
            _individual_risk_facts(user, student)
            if student is not None and role in {'student', 'mentor', 'instructor'}
            else _ranked_factor_cohort_facts(user, students)
        )
    elif intent == STUDENT_RISK_EXPLANATION:
        facts = (
            _student_facts(
                user,
                student,
                course_ids=course_ids,
                include_support_history=role == 'mentor',
            )
            if student is not None and role in {'student', 'mentor', 'instructor'}
            else _risk_cohort_facts(user, students)
        )
    elif intent == RISK_BAND_EXPLANATION:
        facts = (
            _individual_risk_facts(user, student)
            if student is not None and role in {'student', 'mentor', 'instructor'}
            else _risk_cohort_facts(user, students)
        )
    elif intent == PENDING_ALERTS:
        facts = _pending_alert_facts(user, students, aggregate_only=aggregate_only)
    elif intent == INTERVENTION_GUIDANCE:
        facts = _intervention_facts(
            user,
            students,
            student=student,
            aggregate_only=aggregate_only,
        )
    else:
        raise ValueError(f'Unsupported academic assistant intent: {intent}')
    return AcademicContext(
        role=role,
        scope=scope,
        facts=facts,
        intent=intent,
        identifiers_to_redact=identifiers,
    )


def _refused(role: str, message: str, intent: str) -> AcademicContext:
    return AcademicContext(
        role=role,
        scope='authorized records only',
        facts={},
        intent=intent,
        refusal=message,
    )


def build_academic_context(user, question: str) -> AcademicContext:
    intent = detect_intent(question)
    role = user_role(user)
    if role not in {'student', 'mentor', 'instructor', 'hod', 'dean', 'admin'}:
        return _refused(
            role,
            'Your account does not have access to the academic assistant.',
            intent,
        )

    profile = UserProfile.objects.filter(user_id=user.pk).only(
        'institution_id', 'department'
    ).first()
    if profile is None:
        return _refused(
            role,
            'Your account does not have an active academic profile.',
            intent,
        )

    if role == 'admin':
        if intent != GENERAL_ACADEMIC_HELP:
            return _refused(
                role,
                'System administrators do not have academic-record access through this assistant.',
                intent,
            )
        imports = _scoped(DataImportLog, user)
        import_counts = {
            row['status']: row['count']
            for row in imports.values('status').annotate(count=Count('pk')).order_by()
        }
        active_models = _scoped(RiskModelVersion, user).filter(is_active=True).count()
        if (
            _student_reference(question)
            or _NAMED_STUDENT.search(question)
            or _INDIVIDUAL_DATA_REQUEST.search(question)
        ):
            return _refused(
                role,
                'System administrators cannot use this assistant to retrieve individual academic records.',
                intent,
            )
        return AcademicContext(
            role=role,
            scope='authorized system operations',
            facts={
                'import_batch_status_counts': import_counts,
                'active_risk_model_count': active_models,
                'external_ai_configured': bool(settings.AI_OPENAI_ENABLED),
            },
            intent=intent,
        )

    students = visible_students(user).select_related('institution')
    target = None
    own_student = None
    if role == 'student':
        own_student = students.filter(user_id=user.pk).first()
        reference = _student_reference(question)
        named_student = _NAMED_STUDENT.search(question)
        if reference and (
            own_student is None or reference.casefold() != own_student.student_id.casefold()
        ):
            return _refused(role, 'I can only access your own academic records.', intent)
        if named_student and own_student is not None:
            requested_name = re.sub(
                r"'s$", '', _named_student_name(named_student), flags=re.IGNORECASE
            )
            if requested_name.casefold() != own_student.name.casefold():
                return _refused(role, 'I can only access your own academic records.', intent)
        if own_student is None:
            return AcademicContext(
                role=role,
                scope='your own records',
                facts={'records_available': False},
                intent=intent,
            )
        target = own_student

    requested_courses = set()
    normalized_codes = {}
    if role == 'instructor':
        sections = InstitutionRoleQuerysetMixin.scope_queryset(
            Section.objects.select_related('course'), user
        )
        course_rows = list(sections.values_list('course_id', 'course__code'))
        requested_courses = {
            match.group(0).replace('-', '').replace('_', '').casefold()
            for match in _COURSE_REFERENCE.finditer(question)
        }
        normalized_codes = {
            code.replace('-', '').replace('_', '').casefold(): course_id
            for course_id, code in course_rows
        }
        if requested_courses - set(normalized_codes):
            return _refused(
                role,
                'I can only use information from sections assigned to you.',
                intent,
            )

    department_reference = _DEPARTMENT_REFERENCE.search(question)
    if role == 'hod':
        if re.search(r'\b(?:other|another)\s+department\b', question, re.IGNORECASE):
            return _refused(
                role,
                'I can only provide information for your authorized department.',
                intent,
            )
        if department_reference:
            requested_department = department_reference.group(1).casefold()
            own_department_words = {
                part.casefold() for part in re.findall(r'[A-Za-z0-9]+', profile.department)
            }
            if (
                requested_department not in _GENERIC_DEPARTMENT_TERMS
                and requested_department not in own_department_words
            ):
                return _refused(
                    role,
                    'I can only provide information for your authorized department.',
                    intent,
                )

    if role in {'hod', 'dean'} and (
        _student_reference(question) or _NAMED_STUDENT.search(question)
        or _INDIVIDUAL_DATA_REQUEST.search(question)
    ):
        return _refused(
            role,
            'I can provide aggregate information only, not individual student records.',
            intent,
        )

    if role in {'mentor', 'instructor'}:
        target, target_reference = _find_target_student(question, students)
        if target_reference and target is None:
            return _refused(
                role,
                'I can only access students within your authorized scope.',
                intent,
            )
    else:
        target_reference = ''

    selected_course_ids = None
    if role == 'instructor':
        selected_course_ids = tuple(
            normalized_codes[code] for code in requested_courses if code in normalized_codes
        ) if requested_courses else tuple(normalized_codes.values())

    return _intent_context(
        user,
        role,
        intent,
        students,
        student=target,
        course_ids=selected_course_ids,
    )
