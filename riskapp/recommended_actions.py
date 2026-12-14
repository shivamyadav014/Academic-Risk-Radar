"""Student-facing action centre data and status transition rules."""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from typing import Any

from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify

from scoring.models import RiskSnapshot

from .models import ActionNote, StudentActionProgress
from .risk_engine import recommended_actions

SUMMARY_CACHE_SECONDS = 60
DATA_STALE_AFTER_DAYS = 7
DUE_WINDOW_DAYS = 6
STATUS_LABELS = {
    StudentActionProgress.STATUS_TODO: 'To do',
    StudentActionProgress.STATUS_IN_PROGRESS: 'In progress',
    StudentActionProgress.STATUS_DONE: 'Completed',
    StudentActionProgress.STATUS_SKIPPED: 'Skipped',
}
ALLOWED_STATUS_TRANSITIONS = {
    StudentActionProgress.STATUS_TODO: {
        StudentActionProgress.STATUS_IN_PROGRESS,
        StudentActionProgress.STATUS_SKIPPED,
    },
    StudentActionProgress.STATUS_IN_PROGRESS: {
        StudentActionProgress.STATUS_DONE,
        StudentActionProgress.STATUS_SKIPPED,
    },
    StudentActionProgress.STATUS_DONE: {StudentActionProgress.STATUS_TODO},
    StudentActionProgress.STATUS_SKIPPED: {StudentActionProgress.STATUS_TODO},
}
FACTOR_DETAILS = {
    'assessment': {
        'label': 'Assessment',
        'icon': 'book',
        'url_name': 'student_assessments',
        'steps': [
            'Choose one recent result to review.',
            'Write down one topic you want to understand better.',
            'Ask your instructor or mentor about a practice resource.',
        ],
    },
    'attendance': {
        'label': 'Attendance',
        'icon': 'chart',
        'url_name': 'student_attendance',
        'steps': [
            'Open My attendance and check the recent entries.',
            'Choose one upcoming class you can plan to attend.',
            'If something is getting in the way, talk with your mentor about support.',
        ],
    },
    'assignment': {
        'label': 'Assignment',
        'icon': 'check',
        'url_name': 'student_assignments',
        'steps': [
            'List your overdue items in the Assignment tracker.',
            'Pick the one closest to its due date.',
            'Message your instructor about an extension if needed.',
        ],
    },
    'lms_activity': {
        'label': 'LMS activity',
        'icon': 'layers',
        'url_name': 'student_lms',
        'steps': [
            'Open LMS activity and check the latest recorded course activity.',
            'Visit one course resource you need for this week.',
            'Ask your instructor if recent activity is missing or access is difficult.',
        ],
    },
}


def _finite_number(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def status_transition_error(current_status: str, next_status: str) -> str | None:
    if next_status not in STATUS_LABELS:
        return 'Choose a valid action status.'
    if next_status not in ALLOWED_STATUS_TRANSITIONS.get(current_status, set()):
        return f'{STATUS_LABELS.get(current_status, "This")} cannot be changed to {STATUS_LABELS[next_status]}.'
    return None


def transition_action_status(
    action: StudentActionProgress,
    next_status: str,
    *,
    now: datetime | None = None,
) -> None:
    error = status_transition_error(action.status, next_status)
    if error:
        raise ValueError(error)

    now = now or timezone.now()
    if next_status == StudentActionProgress.STATUS_TODO and action.due_date is None:
        action.due_date = timezone.localdate(now) + timedelta(days=7)
    action.status = next_status
    action.completed_at = now if next_status == StudentActionProgress.STATUS_DONE else None
    action.save(update_fields=('status', 'completed_at', 'due_date', 'updated_at'))


def invalidate_action_summary(user_id: int) -> None:
    cache.delete(f'recommended-actions-summary:{user_id}')


def _summary(
    user_id: int,
    actions: list[StudentActionProgress],
    today: date,
) -> dict[str, Any]:
    cache_key = f'recommended-actions-summary:{user_id}'
    cached = cache.get(cache_key)
    if cached is not None and cached['date'] == today.isoformat():
        return cached

    counts = {status: 0 for status in STATUS_LABELS}
    due_this_week = 0
    last_day = today + timedelta(days=DUE_WINDOW_DAYS)
    for action in actions:
        counts[action.status] = counts.get(action.status, 0) + 1
        if (
            action.status in {
                StudentActionProgress.STATUS_TODO,
                StudentActionProgress.STATUS_IN_PROGRESS,
            }
            and action.due_date is not None
            and today <= action.due_date <= last_day
        ):
            due_this_week += 1

    total = len(actions)
    completed = counts[StudentActionProgress.STATUS_DONE]
    percent = round(completed * 100 / total) if total else 0
    in_progress = counts[StudentActionProgress.STATUS_IN_PROGRESS]
    if total == 0:
        message = "No steps right now. We'll add suggestions when your indicators change."
    elif completed:
        message = f'{completed} of {total} steps done. Nice progress.'
    elif in_progress:
        message = "You're getting started. Keep going at your own pace."
    else:
        message = 'No steps started yet. Pick one small step to begin.'

    summary = {
        'date': today.isoformat(),
        'counts': counts,
        'todo_count': counts[StudentActionProgress.STATUS_TODO],
        'in_progress_count': in_progress,
        'completed_count': completed,
        'due_this_week_count': due_this_week,
        'total_count': total,
        'progress_percent': percent,
        'progress_offset': 100 - percent,
        'progress_label': f'{completed} of {total} actions completed',
        'message': message,
    }
    cache.set(cache_key, summary, timeout=SUMMARY_CACHE_SECONDS)
    return summary


def _create_or_get_action_rows(
    student,
    generated: list[dict[str, str]],
    today: date,
) -> list[StudentActionProgress]:
    keys = [item['key'] for item in generated]
    if not keys:
        return []

    existing = {
        action.action_key: action
        for action in StudentActionProgress.objects.filter(
            student=student,
            action_key__in=keys,
        )
    }
    missing = [
        StudentActionProgress(
            student=student,
            action_key=item['key'],
            status=StudentActionProgress.STATUS_TODO,
            due_date=today + timedelta(days=7),
            completed_at=None,
        )
        for item in generated
        if item['key'] not in existing
    ]
    if missing:
        with transaction.atomic():
            StudentActionProgress.objects.bulk_create(missing, ignore_conflicts=True)
        invalidate_action_summary(student.user_id)
        existing = {
            action.action_key: action
            for action in StudentActionProgress.objects.filter(
                student=student,
                action_key__in=keys,
            )
        }
    return [existing[item['key']] for item in generated]


def _item_data(
    action: StudentActionProgress,
    definition: dict[str, Any],
    source: dict[str, Any],
    note: ActionNote | None,
) -> dict[str, Any]:
    due_date = action.due_date
    completed_at = timezone.localtime(action.completed_at) if action.completed_at else None
    return {
        'id': action.pk,
        'key': action.action_key,
        'factor': source['factor'],
        'factor_name': source['factor_name'],
        'factor_class': action.action_key.replace('_', '-'),
        'factor_icon': definition['icon'],
        'advice': source['advice'],
        'points': source['points'],
        'points_label': f'{source["points"]:.1f}',
        'status': action.status,
        'status_label': STATUS_LABELS[action.status],
        'due_date': due_date,
        'due_date_iso': due_date.isoformat() if due_date else '',
        'due_date_label': f'{due_date.strftime("%b")} {due_date.day}' if due_date else '',
        'completed_at_label': (
            f'{completed_at.strftime("%b")} {completed_at.day}, {completed_at.year}'
            if completed_at else ''
        ),
        'created_at': action.created_at,
        'priority_tag': 'Largest influence' if source['largest'] else 'Helpful next',
        'priority': source['points'],
        'url_name': definition['url_name'],
        'steps': definition['steps'],
        'note': note.text if note else '',
        'updated_at': action.updated_at,
        'can_start': action.status == StudentActionProgress.STATUS_TODO,
        'can_complete': action.status == StudentActionProgress.STATUS_IN_PROGRESS,
        'can_skip': action.status in {
            StudentActionProgress.STATUS_TODO,
            StudentActionProgress.STATUS_IN_PROGRESS,
        },
        'can_undo': action.status in {
            StudentActionProgress.STATUS_DONE,
            StudentActionProgress.STATUS_SKIPPED,
        },
    }


def recommended_actions_page_data(
    student,
    *,
    now: datetime | None = None,
    create_missing: bool = True,
) -> dict[str, Any]:
    """Build the student's action centre from their current stored snapshot."""
    now = now or timezone.now()
    today = timezone.localdate(now)
    snapshot = RiskSnapshot.objects.filter(student_id=student.pk).order_by(
        '-computed_at', '-pk'
    ).first()
    if snapshot is None:
        return {
            'has_snapshot': False,
            'status': None,
            'snapshot_id': None,
            'snapshot_date_label': '',
            'data_notice': False,
            'actions': [],
            'visible_actions': [],
            'start_here': None,
            'week_plan': [],
            'summary': _summary(student.user_id, [], today),
        }

    if snapshot.status == RiskSnapshot.STATUS_INSUFFICIENT_DATA:
        return {
            'has_snapshot': True,
            'status': snapshot.status,
            'insufficient_data': True,
            'snapshot_id': snapshot.pk,
            'snapshot_date_label': (
                f'{timezone.localtime(snapshot.computed_at).strftime("%b")} '
                f'{timezone.localtime(snapshot.computed_at).day}, '
                f'{timezone.localtime(snapshot.computed_at).year}'
            ),
            'data_notice': True,
            'actions': [],
            'visible_actions': [],
            'start_here': None,
            'week_plan': [],
            'summary': _summary(student.user_id, [], today),
        }

    raw_ranked = snapshot.contributing_factors.get('ranked', [])
    if not isinstance(raw_ranked, list):
        raw_ranked = []
    ranked = sorted(
        (factor for factor in raw_ranked if isinstance(factor, dict)),
        key=lambda factor: (
            -_finite_number(factor.get('weighted_contribution')),
            str(factor.get('name', '')),
        ),
    )
    factor_points = {
        str(factor.get('name')): _finite_number(factor.get('weighted_contribution'))
        for factor in ranked
        if factor.get('name')
    }
    generated = [
        {
            **item,
            'key': slugify(item['factor']),
            'factor_name': item['factor'],
            'factor': FACTOR_DETAILS.get(
                item['factor'],
                {'label': item['factor'].replace('_', ' ').title()},
            )['label'],
            'points': factor_points.get(item['factor'], 0.0),
        }
        for item in recommended_actions(ranked)
    ]
    generated.sort(key=lambda item: (-item['points'], item['key']))
    if create_missing:
        action_rows = _create_or_get_action_rows(student, generated, today)
    else:
        existing_actions = {
            action.action_key: action
            for action in StudentActionProgress.objects.filter(
                student=student,
                action_key__in=[item['key'] for item in generated],
            )
        }
        action_rows = []
        for item in generated:
            action_rows.append(
                existing_actions.get(item['key'])
                or StudentActionProgress(
                    student=student,
                    action_key=item['key'],
                    status=StudentActionProgress.STATUS_TODO,
                    due_date=today + timedelta(days=7),
                    completed_at=None,
                    created_at=now,
                    updated_at=now,
                )
            )
    existing_action_ids = [action.pk for action in action_rows if action.pk]
    notes = (
        {
            note.action_id: note
            for note in ActionNote.objects.filter(
                user_id=student.user_id,
                action_id__in=existing_action_ids,
            )
        }
        if existing_action_ids
        else {}
    )
    largest_factor_key = generated[0]['key'] if generated else None
    items = []
    for source, action in zip(generated, action_rows):
        details = FACTOR_DETAILS.get(source['factor_name'], {
            'label': source['factor'],
            'icon': 'check',
            'url_name': 'student_recommendations',
            'steps': ['Choose one small next step.', 'Ask your support team if you would like help.'],
        })
        items.append(_item_data(
            action,
            details,
            {
                **source,
                'largest': source['key'] == largest_factor_key,
                'advice': source['action'],
            },
            notes.get(action.pk),
        ))

    open_items = [
        item for item in items
        if item['status'] in {
            StudentActionProgress.STATUS_TODO,
            StudentActionProgress.STATUS_IN_PROGRESS,
        }
    ]
    open_items.sort(key=lambda item: (
        -item['priority'],
        item['due_date'] or date.max,
        item['id'],
    ))
    start_here = open_items[0] if open_items else None
    item_by_date: dict[date, list[dict[str, Any]]] = {}
    for item in items:
        if item['due_date'] and today <= item['due_date'] <= today + timedelta(days=6):
            item_by_date.setdefault(item['due_date'], []).append(item)
    week_plan = []
    for offset in range(7):
        day = today + timedelta(days=offset)
        week_plan.append({
            'date': day,
            'date_iso': day.isoformat(),
            'weekday': 'Today' if offset == 0 else day.strftime('%a'),
            'day_number': day.day,
            'actions': item_by_date.get(day, []),
        })

    snapshot_local = timezone.localtime(snapshot.computed_at)
    summary = _summary(student.user_id, action_rows, today)
    return {
        'has_snapshot': True,
        'status': snapshot.status,
        'insufficient_data': False,
        'snapshot_id': snapshot.pk,
        'snapshot_date_label': (
            f'{snapshot_local.strftime("%b")} {snapshot_local.day}, {snapshot_local.year}'
        ),
        'snapshot_date_iso': snapshot_local.date().isoformat(),
        'data_notice': now - snapshot.computed_at > timedelta(days=DATA_STALE_AFTER_DAYS),
        'actions': items,
        'visible_actions': items,
        'start_here': start_here,
        'week_plan': week_plan,
        'summary': summary,
    }


def filter_and_sort_actions(
    items: list[dict[str, Any]],
    *,
    status: str = 'all',
    factor: str = 'all',
    sort: str = 'priority',
) -> list[dict[str, Any]]:
    allowed_statuses = {'all', *STATUS_LABELS}
    allowed_factors = {'all', *FACTOR_DETAILS}
    if status not in allowed_statuses:
        status = 'all'
    if factor not in allowed_factors:
        factor = 'all'
    if sort not in {'priority', 'due_date', 'status'}:
        sort = 'priority'
    result = [
        item for item in items
        if (status == 'all' or item['status'] == status)
        and (factor == 'all' or item['factor_name'] == factor)
    ]
    status_order = {
        StudentActionProgress.STATUS_TODO: 0,
        StudentActionProgress.STATUS_IN_PROGRESS: 1,
        StudentActionProgress.STATUS_DONE: 2,
        StudentActionProgress.STATUS_SKIPPED: 3,
    }
    if sort == 'due_date':
        result.sort(key=lambda item: (item['due_date'] or date.max, -item['priority'], item['id']))
    elif sort == 'status':
        result.sort(key=lambda item: (status_order[item['status']], -item['priority'], item['id']))
    else:
        result.sort(key=lambda item: (-item['priority'], item['due_date'] or date.max, item['id']))
    return result
