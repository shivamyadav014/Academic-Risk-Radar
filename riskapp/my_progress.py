"""Student-scoped progress history and support timeline presentation data."""
from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.db.models import Max
from django.utils import timezone
from django.utils.html import strip_tags

from interventions.labels import type_label
from interventions.models import Intervention
from interventions.session_dates import intervention_session_date
from scoring.models import RiskSnapshot

from .risk_analysis import HIGH_MAX, HIGH_MIN, MODERATE_MIN

CACHE_SECONDS = 60
HISTORY_LIMIT = 12
STALE_AFTER_DAYS = 7
CHECKIN_WINDOW_DAYS = 30

TYPE_FILTERS = {
    'all': 'All',
    'mentoring': 'Mentoring',
    'attendance': 'Attendance support',
    'other': 'Other',
}
BAND_MESSAGES = {
    'low': "You're on track.",
    'watch': 'A little catch-up can help.',
    'elevated': 'A mentor can help you plan next steps.',
    'high': 'A mentor can help you plan next steps.',
}
BAND_ORDER = {'low': 0, 'watch': 1, 'moderate': 1, 'elevated': 2, 'high': 3}


def sanitize_note(value: Any) -> str:
    text = strip_tags(str(value or ''))
    return re.sub(r'[\x00-\x1f\x7f]+', ' ', text).strip()


def type_category(action_type: str) -> str:
    if action_type == 'mentoring':
        return 'mentoring'
    if action_type == 'attendance_support':
        return 'attendance'
    return 'other'


def _band_label(value: str) -> str:
    return dict(RiskSnapshot.RISK_BANDS).get(value, value.replace('_', ' ').title())


def _score_label(value: Any) -> str:
    return str(Decimal(str(value)).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP))


def mentor_first_name(name: str) -> str:
    titles = {'dr', 'doctor', 'prof', 'professor', 'mr', 'mrs', 'ms', 'miss'}
    parts = str(name or '').strip().split()
    while parts and parts[0].rstrip('.').casefold() in titles:
        parts.pop(0)
    return parts[0] if parts else ''


def _snapshot_record(snapshot: RiskSnapshot) -> dict[str, Any]:
    local_time = timezone.localtime(snapshot.computed_at)
    factors = (
        snapshot.contributing_factors
        if isinstance(snapshot.contributing_factors, dict) else {}
    )
    source_window = factors.get('source_window', {})
    if not isinstance(source_window, dict):
        source_window = {}
    return {
        'id': snapshot.pk,
        'status': snapshot.status,
        'score': (
            float(snapshot.score)
            if snapshot.status == RiskSnapshot.STATUS_SCORED else None
        ),
        'score_label': (
            _score_label(snapshot.score)
            if snapshot.status == RiskSnapshot.STATUS_SCORED else 'Insufficient Data'
        ),
        'band': (
            snapshot.band
            if snapshot.status == RiskSnapshot.STATUS_SCORED else 'insufficient_data'
        ),
        'band_label': (
            'Insufficient Data'
            if snapshot.status == RiskSnapshot.STATUS_INSUFFICIENT_DATA
            else _band_label(snapshot.band)
        ),
        'computed_at': local_time,
        'recorded_date': local_time.date(),
        'model_version': snapshot.model_version.version_name,
        'contributing_factors': factors,
        'window_start': source_window.get('start'),
        'window_end': source_window.get('end'),
    }


def _change_text(change: float | None) -> str:
    if change is None:
        return 'Not enough history yet'
    points = abs(change)
    if math.isclose(change, 0.0, abs_tol=0.0001):
        return 'No change'
    direction = 'higher' if change > 0 else 'lower'
    arrow = '↑' if change > 0 else '↓'
    return f'{arrow} Indicator is {direction} by {points:.1f} points'


def snapshot_history_rows(snapshots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep every stored snapshot visible and compare it with the prior snapshot."""
    rows = []
    previous_score = None
    for snapshot in snapshots:
        snapshot_score = snapshot.get('score')
        row = {
            **snapshot,
            'change': (
                None
                if snapshot_score is None or previous_score is None
                else snapshot_score - previous_score
            ),
        }
        row['change_text'] = _change_text(row['change'])
        rows.append(row)
        previous_score = snapshot_score if snapshot_score is not None else previous_score
    return rows


def _history_chart(snapshots: list[dict[str, Any]], checkins: list[dict[str, Any]]) -> dict[str, Any]:
    selected = snapshots[-HISTORY_LIMIT:]
    width, height = 900, 260
    left, right, top, bottom = 64, 876, 24, 208

    def score_y(score):
        return round(bottom - (score / HIGH_MAX) * (bottom - top), 1)

    scored_selected = [row for row in selected if row.get('score') is not None]
    count = len(scored_selected)
    points = []
    checkin_dates = {row['date'] for row in checkins}
    for index, row in enumerate(scored_selected):
        x = round(left + (right - left) * index / max(count - 1, 1), 1)
        point = {
            'x': x,
            'y': score_y(row['score']),
            'date': row['recorded_date'],
            'date_label': row['recorded_date'].strftime('%b') + f" {row['recorded_date'].day}",
            'score': row['score'],
            'score_label': row['score_label'],
            'band_label': row['band_label'],
            'support_marker': row['recorded_date'] in checkin_dates,
        }
        points.append(point)

    zones = [
        {
            'label': 'Low',
            'y': score_y(MODERATE_MIN),
            'height': round(bottom - score_y(MODERATE_MIN), 1),
            'class_name': 'low',
        },
        {
            'label': 'Moderate',
            'y': score_y(HIGH_MIN),
            'height': round(score_y(MODERATE_MIN) - score_y(HIGH_MIN), 1),
            'class_name': 'moderate',
        },
        {
            'label': 'High',
            'y': top,
            'height': round(score_y(HIGH_MIN) - top, 1),
            'class_name': 'high',
        },
    ]
    axis_ticks = [
        {'score': value, 'y': score_y(value)}
        for value in (0, MODERATE_MIN, HIGH_MIN, HIGH_MAX)
    ]
    return {
        'available': count >= 3,
        'count': count,
        'width': width,
        'height': height,
        'left': left,
        'right': right,
        'top': top,
        'bottom': bottom,
        'zones': zones,
        'axis_ticks': axis_ticks,
        'points': points,
        'path': ' '.join(f"{point['x']},{point['y']}" for point in points),
        'alternative': (
            'Your own indicator history: ' + '; '.join(
                f"{point['date_label']}: {point['score_label']}, {point['band_label']}"
                for point in points
            )
        ) if points else 'No indicator history is recorded yet.',
    }


def _support_timeline(interventions) -> list[dict[str, Any]]:
    rows = []
    for item in interventions:
        session_date = intervention_session_date(item)
        note_parts = [
            sanitize_note(item.summary),
            sanitize_note(item.outcome),
        ]
        note = ' · '.join(part for part in note_parts if part)
        mentor_name = mentor_first_name(item.mentor.name) if item.mentor_id else ''
        rows.append({
            'id': item.pk,
            'type': item.action_type,
            'type_label': type_label(item.action_type),
            'category': type_category(item.action_type),
            'date': session_date,
            'date_label': session_date.strftime('%b') + f' {session_date.day}, {session_date.year}',
            'month_key': session_date.strftime('%Y-%m'),
            'month_label': session_date.strftime('%B %Y'),
            'note': note,
            'status': item.get_status_display() if item.status else '',
            'mentor_first_name': mentor_name,
            'full_details': {
                'summary': sanitize_note(item.summary),
                'identified_issue': sanitize_note(item.identified_issue),
                'action_agreed': sanitize_note(item.action_agreed),
                'outcome': sanitize_note(item.outcome),
            },
        })
    return rows


def _insights(snapshots: list[dict[str, Any]], checkin_count: int) -> list[dict[str, str]]:
    insights = []
    if len(snapshots) >= 3:
        earlier, latest = snapshots[-3], snapshots[-1]
        if latest['score'] > earlier['score']:
            insights.append({
                'kind': 'trend',
                'text': 'Your indicator has risen over the last 3 updates. A mentor can help you plan next steps.',
            })
        elif (
            latest['score'] < earlier['score']
            or BAND_ORDER.get(latest['band'], 0) < BAND_ORDER.get(earlier['band'], 0)
        ):
            insights.append({
                'kind': 'positive',
                'text': 'Your indicator is lower than it was three updates ago. Keep taking one step at a time.',
            })
        elif all(BAND_ORDER.get(row['band'], 3) <= 1 for row in snapshots[-3:]):
            insights.append({
                'kind': 'positive',
                'text': (
                    'Your indicator has stayed in a lower support band across recent updates. '
                    'Keep taking one step at a time.'
                ),
            })
    if checkin_count:
        insights.append({
            'kind': 'support',
            'text': f'You had {checkin_count} check-in{"s" if checkin_count != 1 else ""} in the last 30 days.',
        })
    else:
        insights.append({
            'kind': 'support',
            'text': 'No check-ins in the last 30 days. You can request one whenever you like.',
        })
    return insights


def my_progress_page_data(
    student,
    *,
    today: date | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return cached, user-scoped progress data without recalculating stored scores."""
    today = today or timezone.localdate()
    now = now or timezone.now()
    snapshot_queryset = RiskSnapshot.objects.filter(student_id=student.pk)
    intervention_queryset = Intervention.objects.filter(student_id=student.pk)
    newest_snapshot_id = snapshot_queryset.aggregate(value=Max('pk'))['value'] or 0
    newest_intervention_id = intervention_queryset.aggregate(value=Max('pk'))['value'] or 0
    cache_key = (
        f'my-progress:{student.user_id}:{newest_snapshot_id}:'
        f'{newest_intervention_id}:{today.isoformat()}'
    )
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    snapshots = [
        _snapshot_record(item)
        for item in snapshot_queryset.select_related('model_version').only(
            'pk', 'status', 'score', 'band', 'contributing_factors', 'computed_at',
            'model_version__version_name',
        ).order_by('computed_at', 'pk')
    ]
    checkin_models = list(
        intervention_queryset.select_related('mentor').only(
            'pk', 'action_type', 'summary', 'identified_issue', 'action_agreed',
            'outcome', 'status', 'created_at', 'intervention_date', 'mentor__name',
        ).order_by('-intervention_date', '-created_at', '-pk')
    )
    checkins = _support_timeline(checkin_models)
    checkin_cutoff = today - timedelta(days=CHECKIN_WINDOW_DAYS)
    recent_checkins = [row for row in checkins if checkin_cutoff <= row['date'] <= today]
    latest = snapshots[-1] if snapshots else None
    previous = snapshots[-2] if len(snapshots) > 1 else None
    change = (
        latest['score'] - previous['score']
        if latest and previous
        and latest.get('score') is not None
        and previous.get('score') is not None
        else None
    )
    thirty_day_rows = [
        row for row in snapshots if row['recorded_date'] >= checkin_cutoff
    ]
    scored_thirty_day_rows = [
        row for row in thirty_day_rows if row.get('score') is not None
    ]
    thirty_day_change = (
        scored_thirty_day_rows[-1]['score'] - scored_thirty_day_rows[0]['score']
        if len(scored_thirty_day_rows) > 1 else None
    )
    last_checkin = checkins[0] if checkins else None
    history_rows = snapshot_history_rows(snapshots)
    factor_count = len(snapshots)
    summary = {
        'has_snapshot': latest is not None,
        'status': latest['status'] if latest else '',
        'score': latest['score'] if latest else None,
        'gauge_offset': (
            round(276.46 * (1 - latest['score'] / HIGH_MAX), 2)
            if latest and latest.get('score') is not None
            else 276.46
        ),
        'band': latest['band'] if latest else '',
        'band_label': latest['band_label'] if latest else '',
        'band_message': BAND_MESSAGES.get(
            latest['band'] if latest else '',
            'Your indicator can help guide a supportive conversation.',
        ),
        'updated_label': (
            f"{latest['recorded_date'].strftime('%b')} "
            f"{latest['recorded_date'].day}, {latest['recorded_date'].year}"
        ) if latest else '',
        'updated_iso': latest['recorded_date'].isoformat() if latest else '',
        'change': change,
        'change_text': _change_text(change),
        'thirty_day_change': thirty_day_change,
        'thirty_day_change_text': _change_text(thirty_day_change),
        'checkin_count_30d': len(recent_checkins),
        'days_since_checkin': (
            (today - last_checkin['date']).days if last_checkin else None
        ),
        'stale': bool(
            latest and (today - latest['recorded_date']).days > STALE_AFTER_DAYS
        ),
        'trend_chart': _history_chart(snapshots, checkins),
        'insights': _insights(
            [row for row in snapshots if row.get('score') is not None],
            len(recent_checkins),
        ),
        'snapshot_count': factor_count,
        'latest_snapshot_id': latest['id'] if latest else None,
    }
    data = {
        'summary': summary,
        'history_rows': list(reversed(history_rows)),
        'checkins': checkins,
        'term_start': settings.CURRENT_TERM_START,
    }
    cache.set(cache_key, data, timeout=CACHE_SECONDS)
    return data


def filter_history_rows(
    rows: list[dict[str, Any]],
    *,
    range_key: str,
    today: date,
    term_start: date,
) -> list[dict[str, Any]]:
    if range_key == '30d':
        cutoff = today - timedelta(days=30)
        return [row for row in rows if row['recorded_date'] >= cutoff]
    if range_key == '90d':
        cutoff = today - timedelta(days=90)
        return [row for row in rows if row['recorded_date'] >= cutoff]
    if range_key == 'term':
        return [row for row in rows if row['recorded_date'] >= term_start]
    return rows


def sort_history_rows(rows: list[dict[str, Any]], sort_key: str) -> list[dict[str, Any]]:
    reverse = sort_key not in {'date_asc', 'score_asc', 'band_asc', 'model', 'change_asc'}
    if sort_key in {'score', 'score_asc'}:
        return sorted(
            rows,
            key=lambda row: (
                row['score'] is not None,
                row['score'] if row['score'] is not None else 0,
                row['computed_at'],
            ),
            reverse=reverse,
        )
    if sort_key in {'band', 'band_asc'}:
        return sorted(
            rows,
            key=lambda row: (BAND_ORDER.get(row['band'], 0), row['computed_at']),
            reverse=reverse,
        )
    if sort_key in {'model', 'model_desc'}:
        return sorted(
            rows,
            key=lambda row: (row['model_version'].casefold(), row['computed_at']),
            reverse=reverse,
        )
    if sort_key in {'change', 'change_asc'}:
        return sorted(
            rows,
            key=lambda row: (row['change'] is not None, row['change'] or 0, row['computed_at']),
            reverse=reverse,
        )
    return sorted(rows, key=lambda row: (row['computed_at'], row['id']), reverse=reverse)
