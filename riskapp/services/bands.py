"""Shared, framework-independent academic score bands."""
from __future__ import annotations

from typing import Final, Literal

GREEN_MIN: Final = 76
BLUE_MIN: Final = 66
ORANGE_MIN: Final = 56
TARGET: Final = 75
PERCENT_MIN: Final = 0
PERCENT_MAX: Final = 100

Band = Literal['ok', 'mid', 'warn', 'low']

LABEL: dict[Band, str] = {
    'ok': 'On track',
    'mid': 'Building consistency',
    'warn': 'Needs a little attention',
    'low': 'A mentor can help',
}
RANGES: tuple[tuple[Band, str], ...] = (
    ('ok', f'{GREEN_MIN}-{PERCENT_MAX}%'),
    ('mid', f'{BLUE_MIN}-{GREEN_MIN - 1}%'),
    ('warn', f'{ORANGE_MIN}-{BLUE_MIN - 1}%'),
    ('low', f'{PERCENT_MIN}-{ORANGE_MIN - 1}%'),
)
ZONES: tuple[tuple[int, int, Band], ...] = (
    (PERCENT_MIN, ORANGE_MIN, 'low'),
    (ORANGE_MIN, BLUE_MIN, 'warn'),
    (BLUE_MIN, GREEN_MIN, 'mid'),
    (GREEN_MIN, PERCENT_MAX, 'ok'),
)


def band(pct: float) -> Band:
    """Return a score band using exact, unrounded percentage boundaries."""
    if pct >= GREEN_MIN:
        return 'ok'
    if pct >= BLUE_MIN:
        return 'mid'
    if pct >= ORANGE_MIN:
        return 'warn'
    return 'low'
