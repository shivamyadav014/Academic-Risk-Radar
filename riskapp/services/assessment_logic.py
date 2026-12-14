"""Pure helpers for student assessment summaries, trends, and insights."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from statistics import median
from typing import Any

from .bands import (
    BLUE_MIN,
    GREEN_MIN,
    LABEL,
    ORANGE_MIN,
    PERCENT_MAX,
    PERCENT_MIN,
    RANGES,
    TARGET,
    ZONES,
    Band,
    band,
)

DROP_POINTS = 30.0
MIN_RECORDS = 5


def percent(score: float, max_score: float) -> float:
    """Return the exact score percentage, or zero when the maximum is invalid."""
    return score / max_score * 100 if max_score > 0 else 0.0


def split_term(
    rows: list[dict[str, Any]],
    term_start: date,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Separate current-term rows from older rows, preserving their table history."""
    current = [row for row in rows if row['published_on'] >= term_start]
    older = [row for row in rows if row['published_on'] < term_start]
    return current, older


def delta_presentation(delta: float | None) -> tuple[str, str]:
    """Format a change value and its neutral, positive, or negative style."""
    if delta is None:
        return '—', 'muted'
    if delta == 0:
        return '→ 0', 'neutral'
    if delta > 0:
        return f'▲ {format(delta, "g")}', 'positive'
    return f'▼ {format(abs(delta), "g")}', 'negative'


def add_deltas(rows: list[dict[str, Any]], term_start: date) -> list[dict[str, Any]]:
    """Add exact percentages, bands, term state, and service-formatted changes."""
    previous_by_course: dict[str, float] = {}
    output = []
    ordered = sorted(rows, key=lambda row: (row['published_on'], row['course_code'], row['title']))
    for row in ordered:
        value = percent(row['score'], row['max_score'])
        previous = previous_by_course.get(row['course_code'])
        delta = round(value - previous, 1) if previous is not None else None
        change_text, change_style = delta_presentation(delta)
        current = row['published_on'] >= term_start
        output.append({
            **row,
            'pct': value,
            'band': band(value),
            'label': LABEL[band(value)],
            'delta': delta,
            'delta_text': change_text,
            'delta_style': change_style,
            'current': current,
        })
        previous_by_course[row['course_code']] = value
    return list(reversed(output))


def kpis(current: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize current-term results without including older-term rows."""
    percentages = [
        percent(row['score'], row['max_score'])
        for row in sorted(current, key=lambda row: (row['published_on'], row['course_code'], row['title']))
    ]
    if not percentages:
        return {'avg': 0, 'best': 0, 'change': None, 'below': 0, 'count': 0}

    last_four, previous_four = percentages[-4:], percentages[-8:-4]
    change = round(sum(last_four) / len(last_four) - sum(previous_four) / len(previous_four)) if previous_four else None
    return {
        'avg': round(sum(percentages) / len(percentages)),
        'best': round(max(percentages)),
        'change': change,
        'below': sum(value < ORANGE_MIN for value in percentages),
        'count': len(percentages),
    }


def per_course(current: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return current-term score averages and bands grouped by course."""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in current:
        grouped[row['course_code']].append(row)

    courses = []
    for code, items in sorted(grouped.items()):
        average = sum(percent(item['score'], item['max_score']) for item in items) / len(items)
        score_band = band(average)
        courses.append({
            'code': code,
            'name': items[0]['course_name'],
            'count': len(items),
            'avg': round(average),
            'band': score_band,
            'label': LABEL[score_band],
        })
    return courses


def sudden_drop(current: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Compare recent results with each course's own earlier median."""
    largest_drop = None
    for code in {row['course_code'] for row in current}:
        course_rows = sorted(
            (row for row in current if row['course_code'] == code),
            key=lambda row: row['published_on'],
        )
        if len(course_rows) < MIN_RECORDS:
            continue

        percentages = [percent(row['score'], row['max_score']) for row in course_rows]
        baseline = median(percentages[:-2])
        recent = sum(percentages[-2:]) / 2
        drop = baseline - recent
        if drop >= DROP_POINTS and (largest_drop is None or drop > largest_drop['drop']):
            largest_drop = {
                'code': code,
                'baseline': round(baseline),
                'recent': round(recent),
                'drop': round(drop),
            }
    return largest_drop


def format_date_range(first: date | None, last: date | None) -> str:
    """Format a date range without platform-specific strftime directives."""
    if first is None or last is None:
        return ''
    if first == last:
        return f'{first:%b} {first.day}, {first.year}'
    if first.year == last.year:
        return f'{first:%b} {first.day} - {last:%b} {last.day}, {last.year}'
    return f'{first:%b} {first.day}, {first.year} - {last:%b} {last.day}, {last.year}'


def chart_payload(current: list[dict[str, Any]]) -> dict[str, Any]:
    """Build chart labels, course lines, point bands, zones, and target metadata."""
    labels = sorted({row['published_on'] for row in current})
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in current:
        grouped[row['course_code']].append(row)

    datasets = []
    for code, rows in sorted(grouped.items()):
        by_date = {
            row['published_on']: row
            for row in rows
        }
        points = [by_date.get(day) for day in labels]
        datasets.append({
            'code': code,
            'data': [
                round(percent(row['score'], row['max_score']), 1) if row else None
                for row in points
            ],
            'bands': [
                band(percent(row['score'], row['max_score'])) if row else None
                for row in points
            ],
            'titles': [row['title'] if row else None for row in points],
            'scores': [row['score'] if row else None for row in points],
            'max_scores': [row['max_score'] if row else None for row in points],
        })

    return {
        'labels': [day.isoformat() for day in labels],
        'datasets': datasets,
        'range': format_date_range(labels[0], labels[-1]) if labels else '',
        'y_ticks': [PERCENT_MIN, ORANGE_MIN, BLUE_MIN, GREEN_MIN, PERCENT_MAX],
        'zones': [
            {'from': minimum, 'to': maximum, 'band': name}
            for minimum, maximum, name in ZONES
        ],
        'target': TARGET,
    }


def insights(
    courses: list[dict[str, Any]],
    drop: dict[str, Any] | None,
    metrics: dict[str, Any],
) -> list[dict[str, str]]:
    """Create supportive insights from per-course and recent-trend evidence."""
    output = []
    if drop:
        output.append({
            'title': 'Pattern to check with your mentor',
            'text': (
                f"{drop['code']} results moved from about {drop['baseline']}% to "
                f"{drop['recent']}% recently. It may help to explore what changed "
                'with your mentor.'
            ),
        })
    if metrics.get('change') is not None and metrics['change'] <= -10:
        output.append({
            'title': 'Recent trend',
            'text': (
                f"Your last four results average {abs(metrics['change'])} points "
                'lower than the four before.'
            ),
        })
    if courses:
        lowest = min(courses, key=lambda course: course['avg'])
        output.append({
            'title': 'Focus area',
            'text': f"{lowest['code']} has the lowest average ({lowest['avg']}%).",
        })
    return output


def band_ranges() -> list[tuple[Band, str, str]]:
    """Return labels and supportive copy for the shared bands."""
    return [(name, value_range, LABEL[name]) for name, value_range in RANGES]
