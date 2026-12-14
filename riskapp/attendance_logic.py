"""Pure helpers for student-facing attendance summaries and trends."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from math import ceil
from typing import Any, Iterable

from .services.bands import (
    LABEL as BAND_LABELS,
)
from .services.bands import (
    PERCENT_MAX,
    PERCENT_MIN,
    RANGES,
    TARGET,
    ZONES,
    Band,
    band,
)

MAX_RECOVERY_STREAK = 30
AttendanceBand = Band
TARGET_LABEL = f'{TARGET}% target'
BAND_RANGES: tuple[dict[str, int | str], ...] = tuple(
    {'band': name, 'min': minimum, 'max': maximum}
    for minimum, maximum, name in ZONES
)
BAND_LEGEND: tuple[dict[str, str], ...] = tuple(
    {'band': name, 'label': label}
    for name, label in RANGES
)


def _course_key(row: dict[str, Any]) -> Any:
    return row['course_id'] if 'course_id' in row else row['course_code']


def _course_code(row: dict[str, Any]) -> str:
    return row['course_code'] if 'course_code' in row else row['course__code']


def _course_name(row: dict[str, Any]) -> str:
    return row['course_name'] if 'course_name' in row else row['course__name']


def percentage(attended: int, total: int) -> float | None:
    """Return the exact attendance percentage, or None without delivered classes."""
    if total <= 0:
        return None
    return attended * 100 / total


def classes_to_target(attended: int, total: int) -> int:
    """Return the consecutive attended classes needed to reach the target."""
    target = TARGET / PERCENT_MAX
    if total <= 0 or attended / total >= target:
        return 0
    return max(0, ceil((target * total - attended) / (1 - target)))


def recovery_text(attended: int, total: int) -> str:
    """Return supportive recovery guidance without exposing an excessive streak."""
    pct = percentage(attended, total)
    if pct is None:
        return 'Your recovery estimate will appear once classes are recorded.'
    if pct >= TARGET:
        return "You're at or above the target."

    needed = classes_to_target(attended, total)
    if needed > MAX_RECOVERY_STREAK:
        return 'Your mentor can help map out next steps.'
    return f'Attend the next {needed} classes in a row to reach {TARGET}%.'


def delta_presentation(delta: float | None) -> tuple[str, str]:
    """Format a history change and its neutral, positive, or negative style."""
    if delta is None:
        return '—', 'muted'
    if delta == 0:
        return '→ 0', 'neutral'
    if delta > 0:
        return f'▲ {format(delta, "g")}', 'positive'
    return f'▼ {format(abs(delta), "g")}', 'negative'


def summarize(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate valid attendance records into per-course summaries."""
    by_course: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if row['total'] > 0:
            by_course[_course_key(row)].append(row)

    summaries = []
    for items in by_course.values():
        items.sort(key=lambda row: (row['recorded_on'], row.get('pk', 0)))
        attended = sum(row['attended'] for row in items)
        total = sum(row['total'] for row in items)
        value = percentage(attended, total)
        if value is None:
            continue
        attendance_band = band(value)
        summaries.append({
            'course_id': _course_key(items[0]),
            'course_code': _course_code(items[0]),
            'course_name': _course_name(items[0]),
            'attended': attended,
            'total': total,
            'percentage': round(value, 1),
            'band': attendance_band,
            'band_label': BAND_LABELS[attendance_band],
            'record_count': len(items),
            'latest_recorded': items[-1]['recorded_on'],
            'classes_to_target': classes_to_target(attended, total),
            'recovery_text': recovery_text(attended, total),
        })
    return sorted(summaries, key=lambda item: item['course_code'])


def add_deltas(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add exact band and presentation-ready change details to attendance rows."""
    latest_by_course: dict[Any, float] = {}
    history = []
    ordered = sorted(rows, key=lambda row: (row['recorded_on'], row.get('pk', 0)))
    for row in ordered:
        value = percentage(row['attended'], row['total'])
        course_key = _course_key(row)
        previous = latest_by_course.get(course_key)
        delta = round(value - previous, 1) if value is not None and previous is not None else None
        change_text, change_style = delta_presentation(delta)
        if value is not None:
            latest_by_course[course_key] = value
        history.append({
            'pk': row.get('pk'),
            'course_id': course_key,
            'course_code': _course_code(row),
            'course_name': _course_name(row),
            'attended': row['attended'],
            'total': row['total'],
            'recorded_on': row['recorded_on'],
            'percentage': round(value, 1) if value is not None else None,
            'band': band(value) if value is not None else None,
            'delta': delta,
            'change_text': change_text,
            'change_style': change_style,
        })
    return list(reversed(history))


def format_date_range(first: date | None, last: date | None) -> str:
    """Format the actual first and last dates represented by a trend."""
    if first is None or last is None:
        return ''
    if first == last:
        return f'{first:%b} {first.day}, {first.year}'
    if first.year == last.year:
        return f'{first:%b} {first.day} - {last:%b} {last.day}, {last.year}'
    return f'{first:%b} {first.day}, {first.year} - {last:%b} {last.day}, {last.year}'


def chart_payload(rows: Iterable[dict[str, Any]], since: date) -> dict[str, Any]:
    """Build chart data and point bands from attendance records in the date window."""
    recent_rows = [
        row for row in rows
        if row['recorded_on'] >= since and row['total'] > 0
    ]
    labels = sorted({row['recorded_on'] for row in recent_rows})
    courses: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for row in recent_rows:
        courses[_course_key(row)].append(row)

    datasets = []
    for items in sorted(courses.values(), key=lambda values: _course_code(values[0])):
        values_by_date: dict[date, float | None] = {}
        bands_by_date: dict[date, AttendanceBand | None] = {}
        for row in items:
            value = percentage(row['attended'], row['total'])
            values_by_date[row['recorded_on']] = value
            bands_by_date[row['recorded_on']] = band(value) if value is not None else None
        datasets.append({
            'label': _course_code(items[0]),
            'data': [
                round(value, 1) if value is not None else None
                for value in (values_by_date.get(label) for label in labels)
            ],
            'bands': [bands_by_date.get(label) for label in labels],
        })
    return {
        'labels': [label.isoformat() for label in labels],
        'datasets': datasets,
        'date_range': format_date_range(labels[0], labels[-1]) if labels else '',
        'target': TARGET,
        'target_label': TARGET_LABEL,
        'percent_min': PERCENT_MIN,
        'percent_max': PERCENT_MAX,
        'band_ranges': [dict(band_range) for band_range in BAND_RANGES],
        'band_legend': [dict(item) for item in BAND_LEGEND],
    }
