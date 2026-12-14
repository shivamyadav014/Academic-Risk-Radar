"""Server-side calculations for the student assignment tracker."""
from __future__ import annotations

from datetime import date, timedelta
from statistics import mean
from typing import Any, Sequence

from django.conf import settings
from django.core.cache import cache

from ingestion.models import AssignmentSubmission
from profiles.models import Student
from riskapp.services.bands import band

RISK_LOW_MAX = 34
RISK_MODERATE_MAX = 64
SUMMARY_CACHE_SECONDS = 60
TIMELINE_WIDTH = 960
TIMELINE_LEFT = 180
TIMELINE_RIGHT = 940
TIMELINE_ROW_HEIGHT = 48

RISK_MESSAGES = {
    'low': "You're on track.",
    'moderate': 'A little catch-up will help.',
    'high': 'A mentor can help you get back on track.',
}
STATUS_LABELS = {
    'submitted': 'Submitted',
    'overdue': 'Overdue',
    'upcoming': 'To do',
}


def support_level(score: int) -> str:
    """Return a supportive gauge label for a score from 0 to 100."""
    if not 0 <= score <= 100:
        raise ValueError('Support score must be between 0 and 100.')
    if score <= RISK_LOW_MAX:
        return 'low'
    if score <= RISK_MODERATE_MAX:
        return 'moderate'
    return 'high'


def support_score(overdue_count: int, submission_rate: float | None) -> int:
    """Calculate the support indicator without treating missing work as a low rate."""
    effective_rate = 100.0 if submission_rate is None else submission_rate
    raw_score = overdue_count * 9 + (100 - effective_rate) * 0.3
    return min(100, round(raw_score))


def assignment_status(assignment: AssignmentSubmission, today: date) -> str:
    """Classify a submission for student-facing filters and status labels."""
    if assignment.submitted:
        return 'submitted'
    if assignment.due_date and assignment.due_date < today:
        return 'overdue'
    return 'upcoming'


def assignment_timing(assignment: AssignmentSubmission, today: date) -> str:
    """Describe submission timing or the remaining time until a deadline."""
    if assignment.submitted and assignment.due_date and assignment.submitted_on:
        difference = (assignment.due_date - assignment.submitted_on).days
        if difference > 0:
            return f'{difference} day{"s" if difference != 1 else ""} early'
        if difference == 0:
            return 'On the due date'
        late_days = abs(difference)
        return f'{late_days}d past due'
    if assignment.due_date and assignment.due_date < today:
        return f'{(today - assignment.due_date).days}d past due'
    if assignment.due_date == today:
        return 'Due today'
    if assignment.due_date:
        return f'Due in {(assignment.due_date - today).days}d'
    return '—'


def _term_date(assignment: AssignmentSubmission) -> date | None:
    return assignment.due_date or assignment.submitted_on


def _is_current_term(assignment: AssignmentSubmission, term_start: date | None) -> bool:
    term_date = _term_date(assignment)
    return term_date is not None and (term_start is None or term_date >= term_start)


def assignment_row(assignment: AssignmentSubmission, today: date, term_start: date) -> dict[str, Any]:
    """Prepare a table row while keeping status and term logic out of templates."""
    term_date = _term_date(assignment)
    return {
        'record': assignment,
        'status': assignment_status(assignment, today),
        'status_label': STATUS_LABELS[assignment_status(assignment, today)],
        'timing': assignment_timing(assignment, today),
        'earlier_term': term_date is not None and term_date < term_start,
        'term_unrecorded': term_date is None,
    }


def _format_date(value: date) -> str:
    return f'{value.strftime("%b")} {value.day}'


def _timeline_payload(
    assignments: Sequence[AssignmentSubmission],
    today: date,
) -> dict[str, Any]:
    """Build accessible SVG coordinates using actual due dates."""
    dated_assignments = [assignment for assignment in assignments if assignment.due_date]
    course_codes = sorted({assignment.course.code for assignment in dated_assignments})
    if not dated_assignments:
        return {'rows': [], 'today_x': None, 'height': 0, 'width': TIMELINE_WIDTH}

    dates = [assignment.due_date for assignment in dated_assignments if assignment.due_date]
    first_date = min([today, *dates])
    last_date = max([today, *dates])
    duration = max((last_date - first_date).days, 1)
    if first_date == last_date:
        last_date = first_date + timedelta(days=1)

    def x_for(value: date) -> int:
        offset = (value - first_date).days
        return round(TIMELINE_LEFT + offset / duration * (TIMELINE_RIGHT - TIMELINE_LEFT))

    rows = []
    for row_index, course_code in enumerate(course_codes):
        y = 28 + row_index * TIMELINE_ROW_HEIGHT
        events = []
        course_assignments = sorted(
            (assignment for assignment in dated_assignments if assignment.course.code == course_code),
            key=lambda assignment: (assignment.due_date, assignment.pk),
        )
        for assignment in course_assignments:
            status = assignment_status(assignment, today)
            events.append({
                'assignment_id': assignment.pk,
                'x': x_for(assignment.due_date),
                'y': y,
                'status': status,
                'label': (
                    f'{course_code} · {assignment.assignment_name} · '
                    f'{assignment.due_date.strftime("%b")} {assignment.due_date.day} · {status.title()}'
                ),
            })
        rows.append({
            'course_code': course_code,
            'y': y,
            'events': events,
        })

    tick_count = min(5, duration + 1)
    offsets = sorted({
        round(duration * index / (tick_count - 1))
        for index in range(tick_count)
    })
    ticks = [
        {
            'x': x_for(first_date + timedelta(days=offset)),
            'label': _format_date(first_date + timedelta(days=offset)),
        }
        for offset in offsets
    ]
    height = 48 + len(rows) * TIMELINE_ROW_HEIGHT
    return {
        'rows': rows,
        'today_x': x_for(today),
        'height': height,
        'axis_y': height - 16,
        'ticks': ticks,
        'width': TIMELINE_WIDTH,
    }


def _next_deadlines(assignments: Sequence[AssignmentSubmission], today: date) -> list[dict[str, Any]]:
    unsubmitted = [assignment for assignment in assignments if not assignment.submitted]

    def priority(assignment: AssignmentSubmission) -> tuple[int, int, int]:
        if assignment.due_date is None:
            return (2, 0, assignment.pk)
        if assignment.due_date < today:
            return (0, -assignment.due_date.toordinal(), assignment.pk)
        return (1, assignment.due_date.toordinal(), assignment.pk)

    upcoming = []
    for assignment in sorted(unsubmitted, key=priority)[:4]:
        upcoming.append({
            'assignment_id': assignment.pk,
            'title': assignment.assignment_name,
            'course_code': assignment.course.code,
            'deadline': assignment_timing(assignment, today)
            if assignment.due_date
            else 'Due date not recorded',
            'status': assignment_status(assignment, today),
        })
    return upcoming


def calculate_summary(
    assignments: Sequence[AssignmentSubmission],
    today: date,
    term_start: date | None,
) -> dict[str, Any]:
    """Calculate current-term KPIs, insights, course rates, and timeline data."""
    current = [assignment for assignment in assignments if _is_current_term(assignment, term_start)]
    submitted = [assignment for assignment in current if assignment.submitted]
    rate = (len(submitted) / len(current) * 100) if current else None
    overdue = [
        assignment for assignment in current
        if not assignment.submitted and assignment.due_date and assignment.due_date < today
    ]
    upcoming = sorted(
        (
            assignment for assignment in current
            if not assignment.submitted and assignment.due_date and assignment.due_date >= today
        ),
        key=lambda assignment: (assignment.due_date, assignment.pk),
    )
    week_upcoming = [
        assignment for assignment in upcoming
        if assignment.due_date <= today + timedelta(days=6)
    ]
    overdue_items = sorted(
        overdue,
        key=lambda assignment: (assignment.due_date, assignment.pk),
    )[:3]
    early_days = [
        (assignment.due_date - assignment.submitted_on).days
        for assignment in submitted
        if assignment.due_date and assignment.submitted_on and assignment.submitted_on < assignment.due_date
    ]
    prior_early_count = sum(
        1
        for assignment in assignments
        if term_start is not None
        if not _is_current_term(assignment, term_start)
        and _term_date(assignment) is not None
        and _term_date(assignment) < term_start
        and assignment.submitted
        and assignment.due_date
        and assignment.submitted_on
        and assignment.submitted_on < assignment.due_date
    )
    score = support_score(len(overdue), rate)
    level = support_level(score)

    ordered_due = sorted(
        (assignment for assignment in current if assignment.due_date and assignment.due_date <= today),
        key=lambda assignment: (assignment.due_date, assignment.pk),
        reverse=True,
    )
    overdue_streak = 0
    for assignment in ordered_due:
        if assignment_status(assignment, today) != 'overdue':
            break
        overdue_streak += 1

    grouped: dict[str, list[AssignmentSubmission]] = {}
    for assignment in current:
        grouped.setdefault(assignment.course.code, []).append(assignment)
    course_rates = []
    for course_code, records in sorted(grouped.items()):
        course_rate = sum(record.submitted for record in records) / len(records) * 100
        course_rates.append({
            'course_code': course_code,
            'course_name': records[0].course.name,
            'rate': round(course_rate, 1),
            'band': band(course_rate),
            'submitted': sum(record.submitted for record in records),
            'total': len(records),
        })

    focus_course = min(course_rates, key=lambda item: (item['rate'], item['course_code'])) if course_rates else None
    last_submission = max(
        (assignment.submitted_on for assignment in submitted if assignment.submitted_on),
        default=None,
    )
    if overdue_streak:
        since = _format_date(last_submission) if last_submission else 'the start of this term'
        pattern = (
            f'No submissions have been recorded since {since}. '
            f'{overdue_streak} assignment{"s are" if overdue_streak != 1 else " is"} overdue in a row. '
            'This may be a data sync issue; check with your instructor or mentor.'
        )
    else:
        pattern = 'There is no overdue streak right now. Keep using your next deadline as a guide.'

    return {
        'submission_rate': round(rate, 1) if rate is not None else None,
        'submitted_count': len(submitted),
        'total_count': len(current),
        'overdue_count': len(overdue),
        'overdue_items': [
            {
                'id': assignment.pk,
                'assignment_name': assignment.assignment_name,
                'course_code': assignment.course.code,
                'course_name': assignment.course.name,
                'due_date': assignment.due_date,
            }
            for assignment in overdue_items
        ],
        'upcoming_count': len(upcoming),
        'upcoming_assignments': [
            {
                'id': assignment.pk,
                'assignment_name': assignment.assignment_name,
                'course_code': assignment.course.code,
                'course_name': assignment.course.name,
                'due_date': assignment.due_date,
            }
            for assignment in upcoming[:50]
        ],
        'week_assignments': [
            {
                'id': assignment.pk,
                'assignment_name': assignment.assignment_name,
                'course_code': assignment.course.code,
                'course_name': assignment.course.name,
                'due_date': assignment.due_date,
            }
            for assignment in week_upcoming
        ],
        'average_early_days': round(mean(early_days), 1) if early_days else None,
        'early_submission_count': len(early_days),
        'prior_early_count': prior_early_count,
        'overdue_streak': overdue_streak,
        'support_score': score,
        'support_level': level,
        'support_message': RISK_MESSAGES[level],
        'gauge_offset': 100 - score,
        'pattern_insight': pattern,
        'last_submission': last_submission,
        'focus_course': focus_course,
        'course_rates': course_rates,
        'timeline': _timeline_payload(current, today),
        'next_deadlines': _next_deadlines(current, today),
    }


def assignment_summary(
    student: Student,
    today: date,
    *,
    all_time: bool = False,
    course_ids: Sequence[int] | None = None,
) -> dict[str, Any]:
    """Return a per-student summary cached for one minute."""
    term_start = None if all_time else settings.CURRENT_TERM_START
    term_key = 'all' if term_start is None else term_start.isoformat()
    course_scope = 'all' if course_ids is None else ','.join(
        str(course_id) for course_id in sorted(course_ids)
    )
    cache_key = (
        f'assignment-tracker-summary-v3:{student.user_id}:{today.isoformat()}:'
        f'{term_key}:{course_scope}'
    )
    summary = cache.get(cache_key)
    if summary is not None:
        return summary

    records_query = student.assignments.select_related('course').order_by('due_date', 'pk')
    if course_ids is not None:
        records_query = records_query.filter(course_id__in=course_ids)
    records = list(records_query)
    summary = calculate_summary(records, today, term_start)
    cache.set(cache_key, summary, timeout=SUMMARY_CACHE_SECONDS)
    return summary
