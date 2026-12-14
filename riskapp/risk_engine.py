"""Pure-Python scoring rules kept independent of Django for reproducible tests."""

from __future__ import annotations

import math

from scoring.engine import Factor, band_for_score, compute_risk_score


def score_risk(
    *,
    attendance_percentage: float,
    assessment_percentage: float,
    assignment_rate: float,
    lms_activity_rate: float,
    weights: dict[str, float],
    medium_threshold: float,
    high_threshold: float,
    low_threshold: float = 35.0,
) -> dict[str, object]:
    """Adapt observed source indicators to the pure scoring engine."""
    inputs = [
        attendance_percentage, assessment_percentage, assignment_rate, lms_activity_rate,
        low_threshold, medium_threshold, high_threshold, *weights.values(),
    ]
    if not all(math.isfinite(value) for value in inputs):
        raise ValueError('Risk metrics, thresholds, and weights must be finite numbers.')
    if any(weight < 0 for weight in weights.values()):
        raise ValueError('Risk weights cannot be negative.')
    if not 0 <= low_threshold < medium_threshold < high_threshold <= 100:
        raise ValueError('Risk thresholds must satisfy 0 <= low < watch < elevated < high <= 100.')
    indicators = {
        'attendance': max(0.0, min(100.0, 100.0 - attendance_percentage)),
        'assessment': max(0.0, min(100.0, 100.0 - assessment_percentage)),
        'assignment': max(0.0, min(100.0, 100.0 * (1.0 - assignment_rate))),
        'lms_activity': max(0.0, min(100.0, 100.0 * (1.0 - lms_activity_rate))),
    }
    total_weight = sum(max(weight, 0.0) for weight in weights.values())
    if total_weight <= 0:
        raise ValueError('At least one risk factor must have a positive weight.')

    factors = []
    for name, points in indicators.items():
        weight = max(weights.get(name, 0.0), 0.0)
        if weight == 0:
            continue
        factors.append((name, points, weight / total_weight, weight))
    score, ranked = compute_risk_score([
        Factor(
            name=name,
            weight=round(effective_weight, 4),
            contribution=round(points * weight / total_weight, 2),
        )
        for name, points, effective_weight, weight in factors
    ])
    configured_weights = {name: weight for name, _points, _effective, weight in factors}
    factor_details = [
        {
            'name': factor['name'],
            'risk_points': round(indicators[factor['name']], 2),
            'weight': configured_weights[factor['name']],
            'configured_weight': configured_weights[factor['name']],
            'effective_weight': factor['weight'],
            'weighted_contribution': factor['contribution'],
        }
        for factor in ranked
    ]
    return {
        'score': score,
        'band': band_for_score(
            score,
            low_threshold=low_threshold,
            medium_threshold=medium_threshold,
            high_threshold=high_threshold,
        ),
        'factors': factor_details,
    }


def detect_deterioration(
    recent: float | None,
    baseline: float | None,
    minimum_drop: float = 10.0,
) -> dict[str, object] | None:
    """Describe a meaningful fall in a positive academic indicator."""
    if recent is None or baseline is None or baseline <= 0:
        return None
    drop = baseline - recent
    percentage_drop = drop * 100.0 / baseline
    if percentage_drop < minimum_drop:
        return None
    return {
        'recent': round(recent, 2),
        'baseline': round(baseline, 2),
        'drop_percentage': round(percentage_drop, 2),
    }


def recommended_actions(ranked_factors: list[dict[str, object]]) -> list[dict[str, str]]:
    actions = {
        'attendance': 'If getting to class is difficult, discuss barriers and support options with your mentor.',
        'assessment': 'Ask your instructor or mentor about office hours, revision resources, and a study plan.',
        'assignment': 'Break upcoming work into smaller steps and talk with your mentor about support or extensions.',
        'lms_activity': 'Check your course LMS for current materials and ask your instructor if you need access help.',
    }
    return [
        {'factor': str(factor['name']), 'action': actions[str(factor['name'])]}
        for factor in ranked_factors[:3]
        if str(factor['name']) in actions
    ]
