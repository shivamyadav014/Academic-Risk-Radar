"""Dashboard summary helpers and view-side aggregations."""

from __future__ import annotations


def dashboard_overview(total_students: int, at_risk: int) -> dict:
    """Return a compact overview payload for the dashboard shell."""
    return {'total_students': total_students, 'at_risk': at_risk}
