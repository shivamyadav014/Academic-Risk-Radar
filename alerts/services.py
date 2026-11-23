"""Alert-related service functions for routing and acknowledgement."""

from __future__ import annotations


def alert_sla_due_seconds(created_at, ack_due_at) -> float:
    """Return the remaining acknowledgement SLA in seconds."""
    if ack_due_at is None:
        return 0.0
    return max(0.0, (ack_due_at - created_at).total_seconds())
