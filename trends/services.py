"""ORM-backed weekly signals, rolling baselines, and sudden-drop detection."""

from __future__ import annotations

import math
from datetime import date, timedelta

from django.db.models import (
    Avg,
    BooleanField,
    Case,
    Count,
    ExpressionWrapper,
    F,
    FloatField,
    Value,
    When,
    Window,
)
from django.db.models.expressions import RowRange
from django.db.models.functions import Greatest, Lag, Least, Sqrt, TruncWeek
from django.utils import timezone

from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    LmsActivity,
)

from .models import WeeklySignal

SIGNAL_BATCH_SIZE = 500
ROLLING_WINDOW = RowRange(start=-5, end=0)


def _source_queryset(
    model,
    date_field: str,
    institution_id: int,
    student_ids: set[int] | None,
    as_of: date,
):
    queryset = model.objects.filter(
        institution_id=institution_id,
        **{f'{date_field}__lte': as_of},
    ).annotate(week_start=TruncWeek(date_field)).order_by()
    if student_ids is not None:
        queryset = queryset.filter(student_id__in=student_ids)
    return queryset.values('student_id', 'week_start')


def refresh_weekly_signals(
    institution_id: int,
    *,
    student_ids: set[int] | None = None,
    as_of: date | None = None,
) -> int:
    """Aggregate all four source tables into batched weekly upserts."""
    as_of = as_of or timezone.localdate()
    definitions = (
        (
            WeeklySignal.SOURCE_ATTENDANCE,
            AttendanceRecord,
            'recorded_on',
            Avg('percentage'),
        ),
        (
            WeeklySignal.SOURCE_ASSESSMENT,
            AssessmentRecord,
            'recorded_on',
            Avg(ExpressionWrapper(
                F('score') * Value(100.0) / F('max_score'),
                output_field=FloatField(),
            )),
        ),
        (
            WeeklySignal.SOURCE_ASSIGNMENT,
            AssignmentSubmission,
            'due_date',
            Avg(Case(
                When(submitted=True, then=Value(100.0)),
                default=Value(0.0),
                output_field=FloatField(),
            )),
        ),
        (
            WeeklySignal.SOURCE_LMS_ACTIVITY,
            LmsActivity,
            'activity_date',
            Least(
                Value(100.0),
                Avg(ExpressionWrapper(
                    (F('login_count') + F('resource_views')) * Value(5.0),
                    output_field=FloatField(),
                )),
            ),
        ),
    )
    weekly_rows = []
    for source, model, date_field, value_expression in definitions:
        source_queryset = _source_queryset(
            model, date_field, institution_id, student_ids, as_of
        )
        if source == WeeklySignal.SOURCE_ATTENDANCE:
            source_queryset = source_queryset.filter(total__gt=0)
        elif source == WeeklySignal.SOURCE_ASSESSMENT:
            source_queryset = source_queryset.filter(max_score__gt=0)
        rows = source_queryset.annotate(
            value=value_expression,
            source_record_count=Count('pk'),
        )
        weekly_rows.extend(
            WeeklySignal(
                student_id=row['student_id'],
                institution_id=institution_id,
                source=source,
                week_start=row['week_start'],
                value=max(0.0, min(100.0, float(row['value'] or 0))),
                source_record_count=row['source_record_count'],
                computed_at=timezone.now(),
            )
            for row in rows
        )
    if not weekly_rows:
        return 0
    WeeklySignal.objects.bulk_create(
        weekly_rows,
        batch_size=SIGNAL_BATCH_SIZE,
        update_conflicts=True,
        unique_fields=['student', 'source', 'week_start'],
        update_fields=['institution', 'value', 'source_record_count', 'computed_at'],
    )
    return len(weekly_rows)


def calculate_rolling_baselines(
    institution_id: int,
    *,
    student_ids: set[int] | None = None,
    sudden_drop_k: float = 3.0,
    minimum_observations: int = 6,
    as_of: date | None = None,
) -> dict[int, dict[str, dict[str, float | bool | str | None]]]:
    """Apply six-row rolling statistics and lag using database windows."""
    if not math.isfinite(sudden_drop_k) or sudden_drop_k <= 0:
        raise ValueError('The sudden-drop standard deviation multiplier must be positive.')
    if minimum_observations < 1:
        raise ValueError('The minimum weekly observation count must be positive.')
    as_of = as_of or timezone.localdate()
    current_week = as_of - timedelta(days=as_of.weekday())
    signals = WeeklySignal.objects.filter(
        institution_id=institution_id,
        source_record_count__gt=0,
        week_start__lte=current_week,
    )
    if student_ids is not None:
        signals = signals.filter(student_id__in=student_ids)
    partition_by = [F('student_id'), F('source')]
    order_by = F('week_start').asc()
    lagged = signals.annotate(
        lagged_value=Window(Lag('value'), partition_by=partition_by, order_by=order_by),
    ).order_by('student_id', 'source', 'week_start')
    lag_updates = []
    for signal in lagged:
        signal.previous_value = signal.lagged_value
        lag_updates.append(signal)
    if lag_updates:
        WeeklySignal.objects.bulk_update(
            lag_updates,
            ['previous_value'],
            batch_size=SIGNAL_BATCH_SIZE,
        )

    rolling = signals.annotate(
        previous_observation_count=Window(
            Count('previous_value'),
            partition_by=partition_by,
            order_by=order_by,
            frame=ROLLING_WINDOW,
        ),
        rolling_baseline=Window(
            Avg('previous_value'),
            partition_by=partition_by,
            order_by=order_by,
            frame=ROLLING_WINDOW,
        ),
        rolling_square_mean=Window(
            Avg(ExpressionWrapper(
                F('previous_value') * F('previous_value'),
                output_field=FloatField(),
            )),
            partition_by=partition_by,
            order_by=order_by,
            frame=ROLLING_WINDOW,
        ),
    ).annotate(
        rolling_stddev=Sqrt(Greatest(
            F('rolling_square_mean') - F('rolling_baseline') * F('rolling_baseline'),
            Value(0.0),
        )),
    ).annotate(
        is_sudden_drop=Case(
            When(
                previous_observation_count__gte=minimum_observations,
                rolling_baseline__gt=0,
                value__lte=ExpressionWrapper(
                    F('rolling_baseline') - Greatest(
                        ExpressionWrapper(
                            Value(sudden_drop_k) * F('rolling_stddev'),
                            output_field=FloatField(),
                        ),
                        ExpressionWrapper(
                            F('rolling_baseline') * Value(0.10),
                            output_field=FloatField(),
                        ),
                        output_field=FloatField(),
                    ),
                    output_field=FloatField(),
                ),
                then=Value(True),
            ),
            default=Value(False),
            output_field=BooleanField(),
        ),
    ).order_by('student_id', 'source', 'week_start')

    updated = []
    latest: dict[int, dict[str, dict[str, float | bool | str | None]]] = {}
    recent_sudden_drops: dict[tuple[int, str], str] = {}
    recent_cutoff = current_week - timedelta(weeks=3)
    for signal in rolling:
        signal.baseline = signal.rolling_baseline
        signal.baseline_stddev = signal.rolling_stddev
        signal.sudden_drop = signal.is_sudden_drop
        updated.append(signal)
        key = (signal.student_id, signal.source)
        if signal.sudden_drop and signal.week_start >= recent_cutoff:
            recent_sudden_drops[key] = signal.week_start.isoformat()
        latest.setdefault(signal.student_id, {})[signal.source] = {
            'value': round(signal.value, 2),
            'baseline': round(signal.baseline, 2) if signal.baseline is not None else None,
            'stddev': round(signal.baseline_stddev, 2) if signal.baseline_stddev is not None else None,
            'previous': round(signal.previous_value, 2) if signal.previous_value is not None else None,
            'observation_count': signal.previous_observation_count,
            'week_start': signal.week_start.isoformat(),
        }
    for student_id, source_signals in latest.items():
        for source, feature in source_signals.items():
            drop_date = recent_sudden_drops.get((student_id, source))
            feature['sudden_drop'] = drop_date is not None
            feature['sudden_drop_week_start'] = drop_date
    if updated:
        WeeklySignal.objects.bulk_update(
            updated,
            ['baseline', 'baseline_stddev', 'previous_value', 'sudden_drop'],
            batch_size=SIGNAL_BATCH_SIZE,
        )
    return latest
