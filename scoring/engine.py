"""Pure Python scoring engine. This module has no Django imports."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class Factor:
    name: str
    weight: float
    contribution: float
    source_refs: list[str] | None = None


def band_for_score(
    score: float,
    *,
    low_threshold: float = 35.0,
    medium_threshold: float = 55.0,
    high_threshold: float = 75.0,
) -> str:
    """Map an aggregate score to Low, Watch, Elevated, or High."""
    thresholds = (score, low_threshold, medium_threshold, high_threshold)
    if not all(math.isfinite(value) for value in thresholds):
        raise ValueError('Risk score and thresholds must be finite numbers.')
    if not 0 <= low_threshold < medium_threshold < high_threshold <= 100:
        raise ValueError('Risk thresholds must satisfy 0 <= low < watch < elevated < high <= 100.')
    if score < low_threshold:
        return 'low'
    if score < medium_threshold:
        return 'watch'
    if score < high_threshold:
        return 'elevated'
    return 'high'


def compute_risk_score(factors: Iterable[Factor]) -> tuple[float, list[dict]]:
    """Compute score and ranked factors from transparent weighted contributions."""
    factor_list = list(factors)
    if any(
        not math.isfinite(factor.weight)
        or not math.isfinite(factor.contribution)
        or factor.weight < 0
        or factor.contribution < 0
        for factor in factor_list
    ):
        raise ValueError('Factor weights and contributions must be finite and non-negative.')
    score = sum(max(0.0, factor.contribution) for factor in factor_list)
    ranked = [
        {
            'name': factor.name,
            'weight': factor.weight,
            'contribution': factor.contribution,
            'source_refs': factor.source_refs or [],
        }
        for factor in factor_list
    ]
    ranked.sort(key=lambda item: item['contribution'], reverse=True)
    return round(score, 2), ranked
