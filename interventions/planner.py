from __future__ import annotations

from datetime import date, datetime
from typing import Any, Sequence

from django.db.models import Q
from django.utils import timezone

from .labels import type_label
from .models import Intervention
from .session_dates import intervention_session_date


def _event_data(intervention: Intervention, *, kind: str, due_at=None) -> dict[str, Any]:
    if kind == "session":
        event_date = intervention_session_date(intervention)
        local_due_at = None
    else:
        local_due_at = timezone.localtime(due_at)
        event_date = local_due_at.date()

    return {
        "id": intervention.pk,
        "kind": kind,
        "type_label": type_label(intervention.action_type),
        "date": event_date,
        "date_iso": event_date.isoformat(),
        "date_label": f"{event_date.strftime('%B')} {event_date.day}, {event_date.year}",
        "due_at": local_due_at,
        "mentor_name": intervention.mentor.name if intervention.mentor_id else "",
    }


def upcoming_planner_interventions(
    student,
    *,
    today: date,
    now: datetime,
) -> dict[str, list[dict[str, Any]]]:
    interventions = (
        Intervention.objects.filter(student_id=student.pk)
        .filter(
            Q(
                status=Intervention.STATUS_PLANNED,
                intervention_date__gte=today,
            )
            | Q(
                status__in=(Intervention.STATUS_PLANNED, Intervention.STATUS_FOLLOW_UP),
                follow_up_due_at__gte=now,
                followed_up_at__isnull=True,
            )
        )
        .select_related("mentor")
        .only(
            "pk",
            "student_id",
            "mentor_id",
            "mentor__name",
            "action_type",
            "status",
            "intervention_date",
            "follow_up_due_at",
            "followed_up_at",
            "created_at",
        )
    )
    return planner_events_for_interventions(list(interventions), today=today, now=now)


def planner_events_for_interventions(
    interventions: Sequence[Intervention],
    *,
    today: date,
    now: datetime,
) -> dict[str, list[dict[str, Any]]]:
    """Derive upcoming session and follow-up events from preloaded interventions."""
    planned_sessions = sorted(
        (
            item for item in interventions
            if item.status == Intervention.STATUS_PLANNED and item.intervention_date >= today
        ),
        key=lambda item: (item.intervention_date, item.created_at, item.pk),
    )[:50]
    follow_ups = sorted(
        (
            item for item in interventions
            if (
                item.status in (Intervention.STATUS_PLANNED, Intervention.STATUS_FOLLOW_UP)
                and item.follow_up_due_at is not None
                and item.follow_up_due_at >= now
                and item.followed_up_at is None
            )
        ),
        key=lambda item: (item.follow_up_due_at, item.created_at, item.pk),
    )[:50]

    return {
        "sessions": [_event_data(item, kind="session") for item in planned_sessions],
        "follow_ups": [_event_data(item, kind="follow_up", due_at=item.follow_up_due_at) for item in follow_ups],
    }
