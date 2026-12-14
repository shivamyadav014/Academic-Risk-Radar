"""Student-facing risk analysis presentation data, based on stored snapshots."""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from django.core.cache import cache
from django.db.models import Max, Q
from django.utils import timezone

from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    LmsActivity,
)
from profiles.models import Student
from scoring.models import RiskSnapshot

LOW_MAX = 34
MODERATE_MIN = 35
MODERATE_MAX = 64
HIGH_MIN = 65
HIGH_MAX = 100
HISTORY_LIMIT = 12
STALE_AFTER_DAYS = 7
MIN_SOURCE_RECORDS_FOR_WARNING = 2
CACHE_SECONDS = 60

HERO_MESSAGES = {
    'low': "You're on track.",
    'moderate': 'A little catch-up will help.',
    'high': 'A mentor can help you get back on track.',
}
FACTORS = {
    'attendance': {
        'label': 'Attendance',
        'url_name': 'student_attendance',
        'class_name': 'attendance',
        'suggestions': (
            'If getting to class has been difficult, ask your instructor or mentor about support options.',
            'Check whether any attendance entries need correction with your course team.',
        ),
    },
    'assessment': {
        'label': 'Assessment',
        'url_name': 'student_assessments',
        'class_name': 'assessment',
        'suggestions': (
            'Review one recent result with your instructor and choose a topic to practise next.',
            'Ask about office hours or revision resources for an upcoming assessment.',
        ),
    },
    'assignment': {
        'label': 'Assignment',
        'url_name': 'student_assignments',
        'class_name': 'assignment',
        'suggestions': (
            'Check your assignment records and contact your instructor if a submission is missing.',
            'Break the next assignment into smaller steps and ask your mentor about a catch-up plan.',
        ),
    },
    'lms_activity': {
        'label': 'LMS activity',
        'url_name': 'student_lms',
        'class_name': 'lms-activity',
        'suggestions': (
            'Check that you can access your course materials and ask for help if access is difficult.',
            'If recent LMS activity is missing, ask your instructor to check the data sync.',
        ),
    },
}

BASELINE_WIDTH = 1040
BASELINE_AXIS_X = 470
BASELINE_HALF_WIDTH = 250
BASELINE_ROW_HEIGHT = 54
HISTORY_WIDTH = 900
HISTORY_HEIGHT = 250
HISTORY_LEFT = 64
HISTORY_RIGHT = 876
HISTORY_TOP = 22
HISTORY_BOTTOM = 204


def band(score: float) -> str:
    """Return a supportive display band without changing the stored score."""
    if not math.isfinite(score) or score < 0 or score > HIGH_MAX:
        raise ValueError('Risk score must be between 0 and 100.')
    if score < MODERATE_MIN:
        return 'low'
    if score < HIGH_MIN:
        return 'moderate'
    return 'high'


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _one_decimal(value: float) -> float:
    return round(value, 1)


def _baseline_change(factor_name: str, trend: Any) -> dict[str, Any]:
    meta = FACTORS.get(factor_name, {'label': factor_name.replace('_', ' ').title()})
    label = meta['label']
    if not isinstance(trend, dict):
        trend = {}
    recent = _number(trend.get('recent'))
    baseline = _number(trend.get('baseline'))
    missing_fields = [
        field for field, value in (('recent', recent), ('baseline', baseline))
        if value is None
    ]
    if missing_fields:
        missing = ', '.join(f"'{field}'" for field in missing_fields)
        return {
            'factor': factor_name,
            'label': label,
            'direction': 'unknown',
            'risk_direction': 'unknown',
            'change_pct': None,
            'bar_direction': 'none',
            'missing_fields': missing_fields,
            'arrow': '?',
            'direction_label': 'Direction unavailable',
            'summary': f'{label} direction cannot be determined because the stored {missing} field is missing.',
        }

    assert recent is not None and baseline is not None
    if recent == baseline:
        return {
            'factor': factor_name,
            'label': label,
            'direction': 'unchanged',
            'risk_direction': 'unchanged',
            'change_pct': 0.0,
            'bar_direction': 'zero',
            'missing_fields': [],
            'arrow': '→',
            'direction_label': 'No change',
            'summary': f'{label} is unchanged from your recent baseline (0.0%).',
        }
    if baseline == 0:
        direction = 'improvement' if recent > baseline else 'decline'
        risk_direction = 'decrease' if recent > baseline else 'increase'
        return {
            'factor': factor_name,
            'label': label,
            'direction': direction,
            'risk_direction': risk_direction,
            'change_pct': None,
            'bar_direction': 'left' if risk_direction == 'decrease' else 'right',
            'missing_fields': [],
            'arrow': '↓' if risk_direction == 'decrease' else '↑',
            'direction_label': f'{direction.title()} · risk {risk_direction}',
            'summary': (
                f'{label} moved from a 0.0% baseline; a percentage change cannot be calculated '
                f'from zero. This is a {direction} in recorded performance and a '
                f'risk {risk_direction}.'
            ),
        }

    change_pct = _one_decimal(abs(recent - baseline) * 100 / baseline)
    if recent < baseline:
        direction = 'decline'
        risk_direction = 'increase'
        comparison = 'below'
        bar_direction = 'right'
    else:
        direction = 'improvement'
        risk_direction = 'decrease'
        comparison = 'above'
        bar_direction = 'left'
    return {
        'factor': factor_name,
        'label': label,
        'direction': direction,
        'risk_direction': risk_direction,
        'change_pct': change_pct,
        'bar_direction': bar_direction,
        'missing_fields': [],
        'arrow': '↑' if risk_direction == 'increase' else '↓',
        'direction_label': f'{direction.title()} · risk {risk_direction}',
        'summary': (
            f'{label} is {change_pct:.1f}% {comparison} your recent baseline. '
            f'This is a {direction} in recorded performance and a '
            f'{risk_direction} in risk.'
        ),
    }


def baseline_changes(trends: Any) -> list[dict[str, Any]]:
    if not isinstance(trends, dict):
        return []
    changes = [
        _baseline_change(name, trend)
        for name, trend in trends.items()
        if name in FACTORS
    ]
    changes.sort(
        key=lambda item: (
            item['change_pct'] is None,
            -(item['change_pct'] or 0),
            item['label'],
        )
    )
    return changes


def _source_dates(student_id: int, as_of: date) -> dict[str, date | None]:
    attendance_date = AttendanceRecord.objects.filter(
        student_id=student_id,
        recorded_on__lte=as_of,
    ).aggregate(value=Max('recorded_on'))['value']
    assessment_date = AssessmentRecord.objects.filter(
        student_id=student_id,
        recorded_on__lte=as_of,
    ).aggregate(value=Max('recorded_on'))['value']
    assignment_dates = AssignmentSubmission.objects.filter(
        student_id=student_id,
    ).aggregate(
        due=Max('due_date', filter=Q(due_date__lte=as_of)),
        submitted=Max('submitted_on', filter=Q(submitted_on__lte=as_of)),
    )
    assignment_date = max(
        (value for value in (assignment_dates['due'], assignment_dates['submitted']) if value),
        default=None,
    )
    lms_date = LmsActivity.objects.filter(
        student_id=student_id,
        activity_date__lte=as_of,
    ).aggregate(value=Max('activity_date'))['value']
    return {
        'attendance': attendance_date,
        'assessment': assessment_date,
        'assignment': assignment_date,
        'lms_activity': lms_date,
    }


def _factor_sentence(name: str, observed: float, count: int) -> str:
    if count == 0:
        return f'No recent {FACTORS[name]["label"].lower()} source records were included in this score yet.'
    if name == 'assignment' and observed == 0:
        return 'None of the assignments in the scoring window are recorded as submitted.'
    if name == 'lms_activity':
        return f'Recorded LMS activity is {observed:.1f}% of the reference level used for this indicator.'
    if name == 'attendance':
        return f'Your recorded attendance result in the scoring window is {observed:.1f}%.'
    if name == 'assessment':
        return f'Your recorded assessment average in the scoring window is {observed:.1f}%.'
    return f'Your recorded submission rate in the scoring window is {observed:.1f}%.'


def _factor_rows(
    raw_factors: Any,
    latest_dates: dict[str, date | None],
) -> tuple[list[dict[str, Any]], float]:
    ranked = raw_factors.get('ranked', []) if isinstance(raw_factors, dict) else []
    if not isinstance(ranked, list):
        ranked = []
    rows = []
    for factor in ranked:
        if not isinstance(factor, dict):
            continue
        name = factor.get('name')
        if not isinstance(name, str) or not name:
            continue
        meta = FACTORS.get(name, {
            'label': name.replace('_', ' ').title(),
            'url_name': '',
            'class_name': 'other',
        })
        points = _number(factor.get('weighted_contribution'))
        observed = _number(factor.get('observed_value'))
        if points is None or points < 0:
            continue
        observed = observed if observed is not None else 0.0
        count_value = _number(factor.get('source_record_count'))
        count = max(0, int(count_value)) if count_value is not None else 0
        latest_date = latest_dates.get(name)
        rows.append({
            'name': name,
            'label': meta['label'],
            'url_name': meta.get('url_name', ''),
            'class_name': meta.get('class_name', 'other'),
            'points': points,
            'points_label': f'{points:.1f}',
            'observed': observed,
            'observed_label': f'{observed:.1f}',
            'source_record_count': count,
            'configured_weight_label': (
                f'{float(factor["configured_weight"]) * 100:.1f}%'
                if _number(factor.get('configured_weight')) is not None else 'Not recorded'
            ),
            'effective_weight_label': (
                f'{float(factor["effective_weight"]) * 100:.1f}%'
                if _number(factor.get('effective_weight')) is not None else 'Not recorded'
            ),
            'sentence': _factor_sentence(name, observed, count) if name in FACTORS else (
                f'{meta["label"]} contributed {points:.1f} points to your current indicator.'
            ),
            'latest_source_date': latest_date.isoformat() if latest_date else None,
            'latest_source_label': (
                f'{latest_date.strftime("%b")} {latest_date.day}' if latest_date else 'Not recorded'
            ),
            'share': 0.0,
            'progress': 0.0,
            'largest': False,
        })
    rows.sort(key=lambda item: (-item['points'], item['label']))
    total = sum((Decimal(str(item['points'])) for item in rows), Decimal('0'))
    for index, row in enumerate(rows):
        row['share'] = round(float(Decimal(str(row['points'])) * 100 / total), 2) if total else 0.0
        row['progress'] = row['share']
        row['largest'] = index == 0
    return rows, float(total.quantize(Decimal('0.1'), rounding=ROUND_HALF_UP))


def _factor_suggestions(factors: list[dict[str, Any]]) -> list[dict[str, str]]:
    selected = [factor for factor in factors if factor['name'] in FACTORS][:2]
    suggestions = []
    for factor in selected:
        suggestions.append({
            'factor': factor['label'],
            'text': FACTORS[factor['name']]['suggestions'][0],
        })
    if selected and len(suggestions) < 3:
        name = selected[0]['name']
        suggestions.append({
            'factor': selected[0]['label'],
            'text': FACTORS[name]['suggestions'][1],
        })
    return suggestions[:3]


def _history_chart(snapshots: list[dict[str, Any]]) -> dict[str, Any]:
    snapshots = [item for item in snapshots if item.get('score') is not None]
    points = []
    if len(snapshots) < 3:
        return {
            'points': [],
            'path': '',
            'width': HISTORY_WIDTH,
            'height': HISTORY_HEIGHT,
            'count': len(snapshots),
            'available': False,
            'summary': 'Your trend will appear after a few more weekly updates.',
        }

    chronological = list(reversed(snapshots))
    timestamps = [item['computed_at'].timestamp() for item in chronological]
    duration = max(timestamps[-1] - timestamps[0], 0)
    plot_width = HISTORY_RIGHT - HISTORY_LEFT
    plot_height = HISTORY_BOTTOM - HISTORY_TOP
    for index, item in enumerate(chronological):
        score = float(item['score'])
        x = (
            HISTORY_LEFT + (timestamps[index] - timestamps[0]) / duration * plot_width
            if duration else HISTORY_LEFT + index / (len(chronological) - 1) * plot_width
        )
        y = HISTORY_BOTTOM - score / HIGH_MAX * plot_height
        local_time = timezone.localtime(item['computed_at'])
        band_key = band(score)
        points.append({
            'x': round(x, 1),
            'y': round(y, 1),
            'score': score,
            'score_label': f'{score:.1f}',
            'band': band_key,
            'band_label': band_key.title(),
            'date_iso': local_time.isoformat(),
            'date_label': f'{local_time.strftime("%b")} {local_time.day}, {local_time.year}',
            'aria_label': (
                f'{local_time.strftime("%b")} {local_time.day}, {local_time.year}: '
                f'{score:.1f} out of 100, {band_key.title()}'
            ),
            'show_label': index % 2 == 0 or index == len(chronological) - 1,
        })
    path = ' '.join(
        f'{"M" if index == 0 else "L"}{point["x"]},{point["y"]}'
        for index, point in enumerate(points)
    )
    score_range = (
        f'from {points[0]["score_label"]} to {points[-1]["score_label"]} '
        f'across {len(points)} stored snapshots'
    )
    return {
        'points': points,
        'path': path,
        'width': HISTORY_WIDTH,
        'height': HISTORY_HEIGHT,
        'left': HISTORY_LEFT,
        'right': HISTORY_RIGHT,
        'top': HISTORY_TOP,
        'bottom': HISTORY_BOTTOM,
        'plot_width': plot_width,
        'date_label_y': HISTORY_BOTTOM + 20,
        'axis_label_x': HISTORY_LEFT - 10,
        'bottom_grid_y': HISTORY_BOTTOM,
        'zone_right_label_x': HISTORY_RIGHT - 5,
        'count': len(points),
        'available': True,
        'summary': f'Your risk indicator moved {score_range}. No other students are compared.',
        'low_zone_y': round(HISTORY_BOTTOM - (LOW_MAX + 1) / HIGH_MAX * plot_height, 1),
        'moderate_zone_y': round(HISTORY_BOTTOM - MODERATE_MIN / HIGH_MAX * plot_height, 1),
        'high_zone_y': round(HISTORY_BOTTOM - HIGH_MIN / HIGH_MAX * plot_height, 1),
        'plot_height': plot_height,
        'ticks': [
            {'value': 0, 'y': HISTORY_BOTTOM},
            {
                'value': MODERATE_MIN,
                'y': round(HISTORY_BOTTOM - MODERATE_MIN / HIGH_MAX * plot_height, 1),
            },
            {
                'value': HIGH_MIN,
                'y': round(HISTORY_BOTTOM - HIGH_MIN / HIGH_MAX * plot_height, 1),
            },
            {'value': HIGH_MAX, 'y': HISTORY_TOP},
        ],
        'high_zone_height': round(
            (HISTORY_BOTTOM - (HIGH_MIN / HIGH_MAX * plot_height)) - HISTORY_TOP, 1
        ),
        'moderate_zone_height': round(
            (HISTORY_BOTTOM - (MODERATE_MIN / HIGH_MAX * plot_height))
            - (HISTORY_BOTTOM - (HIGH_MIN / HIGH_MAX * plot_height)),
            1,
        ),
        'low_zone_height': round(
            HISTORY_BOTTOM - (HISTORY_BOTTOM - (MODERATE_MIN / HIGH_MAX * plot_height)),
            1,
        ),
    }


def _display_date(value: date | None) -> str:
    if value is None:
        return 'Not recorded'
    return f'{value.strftime("%b")} {value.day}, {value.year}'


def _data_quality_summary(
    computed_at: datetime | None,
    factors: list[dict[str, Any]],
    now: datetime,
) -> dict[str, Any]:
    if computed_at is None:
        return {
            'notice': False,
            'factors': [],
            'computed_at_label': '',
        }

    today = timezone.localdate(now)
    quality_factors = []
    for factor in factors:
        source_date_value = factor.get('latest_source_date')
        source_date = date.fromisoformat(source_date_value) if source_date_value else None
        source_age = (today - source_date).days if source_date else None
        source_count = factor['source_record_count']
        limited = source_count < MIN_SOURCE_RECORDS_FOR_WARNING
        stale = source_age is None or source_age > STALE_AFTER_DAYS
        if limited or stale:
            quality_factors.append({
                'label': factor['label'],
                'source_record_count': source_count,
                'latest_source_label': _display_date(source_date),
            })

    snapshot_stale = now - computed_at > timedelta(days=STALE_AFTER_DAYS)
    if snapshot_stale and not quality_factors:
        quality_factors = [
            {
                'label': factor['label'],
                'source_record_count': factor['source_record_count'],
                'latest_source_label': _display_date(
                    date.fromisoformat(factor['latest_source_date'])
                    if factor.get('latest_source_date') else None
                ),
            }
            for factor in factors
        ]

    computed_local = timezone.localtime(computed_at)
    return {
        'notice': snapshot_stale or bool(quality_factors),
        'factors': quality_factors,
        'computed_at_label': _display_date(computed_local.date()),
    }


def risk_snapshot_quality_data(
    student: Student,
    snapshot: RiskSnapshot,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Summarize sparse or stale source evidence without changing the stored score."""
    now = now or timezone.now()
    as_of = (
        timezone.localtime(snapshot.computed_at).date()
        if snapshot.computed_at else timezone.localdate(now)
    )
    raw = snapshot.contributing_factors if isinstance(snapshot.contributing_factors, dict) else {}
    latest_dates = _source_dates(student.pk, as_of)
    factors, _contribution_total = _factor_rows(raw, latest_dates)
    return _data_quality_summary(snapshot.computed_at, factors, now)


def risk_analysis_page_data(
    student: Student,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build cached, student-scoped display data without recalculating the score."""
    now = now or timezone.now()
    snapshots = RiskSnapshot.objects.filter(student_id=student.pk)
    newest_id = snapshots.aggregate(value=Max('pk'))['value']
    cache_key = f'risk-analysis:{student.pk}:{student.user_id}:{newest_id or 0}'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    latest = snapshots.order_by('-computed_at', '-pk').first()
    history = list(
        snapshots.order_by('-computed_at', '-pk')
        .values('score', 'computed_at')[:HISTORY_LIMIT]
    )
    if latest is None:
        data = {
            'has_snapshot': False,
            'factors': [],
            'suggestions': [],
            'baseline_chart': _baseline_chart_payload([]),
            'history_chart': _history_chart(history),
            'data_quality_notice': False,
            'data_quality_factors': [],
            'data_quality_computed_at_label': '',
        }
        cache.set(cache_key, data, timeout=CACHE_SECONDS)
        return data

    raw = latest.contributing_factors if isinstance(latest.contributing_factors, dict) else {}
    if latest.status == RiskSnapshot.STATUS_INSUFFICIENT_DATA:
        coverage_summary = raw.get('coverage_summary', {})
        historical = snapshots.filter(
            status=RiskSnapshot.STATUS_SCORED,
        ).exclude(pk=latest.pk).order_by('-computed_at', '-pk').first()
        historical_summary = None
        if historical is not None:
            historical_factors = (
                historical.contributing_factors
                if isinstance(historical.contributing_factors, dict) else {}
            )
            source_window = historical_factors.get('source_window', {})
            if not isinstance(source_window, dict):
                source_window = {}
            historical_summary = {
                'score': historical.score,
                'band_label': historical.get_band_display(),
                'score_date': historical.score_date,
                'window_start': source_window.get('start'),
                'window_end': source_window.get('end'),
            }
        data = {
            'has_snapshot': True,
            'status': RiskSnapshot.STATUS_INSUFFICIENT_DATA,
            'historical_snapshot': historical_summary,
            'score': None,
            'display_score': 'Insufficient Data',
            'gauge_offset': 276.46,
            'band': 'insufficient_data',
            'band_label': 'Insufficient Data',
            'band_message': (
                'The current evaluation is insufficient. No historical risk score '
                'is being used as the current result.'
            ),
            'computed_at_iso': timezone.localtime(latest.computed_at).isoformat(),
            'computed_at_label': (
                f'{timezone.localtime(latest.computed_at).strftime("%b")} '
                f'{timezone.localtime(latest.computed_at).day}, '
                f'{timezone.localtime(latest.computed_at).year}'
            ),
            'factors': [],
            'contribution_total': 0,
            'contribution_total_label': 'Insufficient Data',
            'contribution_note': 'Factor coverage is insufficient for a current risk score.',
            'baseline_chart': _baseline_chart_payload([]),
            'history_chart': _history_chart(history),
            'suggestions': [],
            'data_quality_notice': True,
            'data_quality_factors': [
                {
                    'label': name.replace('_', ' ').title(),
                    'source_record_count': details.get('recent_records', 0),
                    'latest_source_label': 'Not enough valid observations',
                }
                for name, details in coverage_summary.get('by_factor', {}).items()
            ],
            'coverage_summary': {
                'available_factor_count': coverage_summary.get('available_factor_count', 0),
                'enabled_factor_count': coverage_summary.get('enabled_factor_count', 0),
                'configured_weight_coverage_label': (
                    f'{coverage_summary.get("configured_weight_coverage", 0) * 100:.0f}%'
                ),
                'minimum_factor_count': coverage_summary.get('minimum_factor_count', 0),
                'minimum_weight_coverage_label': (
                    f'{coverage_summary.get("minimum_weight_coverage", 0) * 100:.0f}%'
                ),
            },
            'data_quality_computed_at_label': (
                f'{timezone.localtime(latest.computed_at).strftime("%b")} '
                f'{timezone.localtime(latest.computed_at).day}, '
                f'{timezone.localtime(latest.computed_at).year}'
            ),
            'pending_factor_choices': [
                {'value': key, 'label': value['label']}
                for key, value in FACTORS.items()
            ],
        }
        cache.set(cache_key, data, timeout=CACHE_SECONDS)
        return data

    latest_dates = _source_dates(student.pk, timezone.localtime(latest.computed_at).date())
    factors, contribution_total = _factor_rows(raw, latest_dates)
    score = float(latest.score)
    display_score = str(
        Decimal(str(score)).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)
    )
    display_band = band(score)
    changes = baseline_changes(raw.get('trends', {}))
    baseline_chart = _baseline_chart_payload(changes)
    computed_local = timezone.localtime(latest.computed_at)
    history_chart = _history_chart(history)
    quality_summary = _data_quality_summary(latest.computed_at, factors, now)
    data = {
        'has_snapshot': True,
        'status': RiskSnapshot.STATUS_SCORED,
        'score': score,
        'display_score': display_score,
        'band': display_band,
        'band_label': display_band.title(),
        'band_message': HERO_MESSAGES[display_band],
        'computed_at_iso': computed_local.isoformat(),
        'computed_at_label': (
            f'{computed_local.strftime("%b")} {computed_local.day}, {computed_local.year}'
        ),
        'factors': factors,
        'coverage_summary': {
            'available_factor_count': raw.get('coverage_summary', {}).get('available_factor_count', 0),
            'enabled_factor_count': raw.get('coverage_summary', {}).get('enabled_factor_count', 0),
            'configured_weight_coverage_label': (
                f'{raw.get("coverage_summary", {}).get("configured_weight_coverage", 0) * 100:.0f}%'
            ),
            'minimum_factor_count': raw.get('coverage_summary', {}).get('minimum_factor_count', 0),
            'minimum_weight_coverage_label': (
                f'{raw.get("coverage_summary", {}).get("minimum_weight_coverage", 0) * 100:.0f}%'
            ),
        },
        'contribution_total': contribution_total,
        'contribution_total_label': f'{contribution_total:.1f}',
        'contribution_note': (
            f'Factor points total {contribution_total:.1f}; the official stored score is '
            f'{score:.2f}, displayed as {display_score}.'
        ),
        'baseline_chart': baseline_chart,
        'history_chart': history_chart,
        'suggestions': _factor_suggestions(factors),
        'data_quality_notice': quality_summary['notice'],
        'data_quality_factors': quality_summary['factors'],
        'data_quality_computed_at_label': quality_summary['computed_at_label'],
        'pending_factor_choices': [
            {'value': key, 'label': value['label']}
            for key, value in FACTORS.items()
        ],
    }
    cache.set(cache_key, data, timeout=CACHE_SECONDS)
    return data


def _baseline_chart_payload(changes: list[dict[str, Any]]) -> dict[str, Any]:
    items = changes.get('items', []) if isinstance(changes, dict) else changes
    if not isinstance(items, list):
        items = []
    max_change = max(
        (item['change_pct'] for item in items if item['change_pct'] is not None),
        default=0.0,
    )
    scale = max(max_change, 1.0)
    rendered = []
    for index, item in enumerate(items):
        width = (
            round(BASELINE_HALF_WIDTH * item['change_pct'] / scale, 1)
            if item['change_pct'] is not None else 0
        )
        rendered.append({
            **item,
            'y': 35 + index * BASELINE_ROW_HEIGHT,
            'bar_width': width,
            'bar_x': BASELINE_AXIS_X - width if item['bar_direction'] == 'left' else BASELINE_AXIS_X,
            'change_label': (
                f'{item["change_pct"]:.1f}%'
                if item['change_pct'] is not None else 'Percentage unavailable'
            ),
        })
    summaries = ' '.join(item['summary'] for item in rendered)
    return {
        'items': rendered,
        'axis_x': BASELINE_AXIS_X,
        'width': BASELINE_WIDTH,
        'height': max(90, 62 + len(rendered) * BASELINE_ROW_HEIGHT),
        'axis_bottom_y': max(90, 62 + len(rendered) * BASELINE_ROW_HEIGHT) - 12,
        'left_label': 'Risk decrease',
        'right_label': 'Risk increase',
        'summary': summaries or 'No meaningful changes from your available personal baseline were recorded.',
    }
