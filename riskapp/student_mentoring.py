"""Student-scoped mentoring page data and cache invalidation."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.core.cache import cache
from django.utils import timezone

from interventions.labels import type_label
from interventions.models import Intervention, MentorChatRequest
from interventions.planner import planner_events_for_interventions
from interventions.services import REMINDER_AFTER_DAYS, REMINDER_INTERVAL
from interventions.session_dates import intervention_session_date

from .my_progress import sanitize_note

CACHE_SECONDS = 60
_TITLE_WORDS = frozenset({"dr", "prof", "professor", "mr", "mrs", "ms", "miss"})


def _cache_key(user_id: int) -> str:
    return f"student-mentoring-page-v2:{user_id}"


def invalidate_student_mentoring_cache(user_id: int) -> None:
    cache.delete(_cache_key(user_id))


def mentor_initials(name: str, email: str = "") -> str:
    words = str(name or "").split()
    while words and words[0].rstrip(".").casefold() in _TITLE_WORDS:
        words.pop(0)
    if not words:
        return str(email or "").strip()[:1].upper() or "?"
    initials = words[0][0].upper()
    if len(words) > 1:
        initials += words[-1][0].upper()
    return initials


def _request_data(chat_request: MentorChatRequest, now) -> dict[str, Any]:
    local_now = timezone.localtime(now)
    created_local = timezone.localtime(chat_request.created_at)
    waiting_days = max((local_now.date() - created_local.date()).days, 0)
    last_contact = chat_request.last_reminded_at or chat_request.created_at
    reminder_available_at = last_contact + REMINDER_INTERVAL
    mentor = chat_request.mentor
    reminder_after_at = chat_request.created_at + timedelta(days=REMINDER_AFTER_DAYS)
    return {
        "id": chat_request.pk,
        "status": chat_request.status,
        "status_label": dict(MentorChatRequest.STATUS_CHOICES).get(
            chat_request.status,
            chat_request.status.replace("_", " ").title(),
        ),
        "message": sanitize_note(chat_request.message),
        "reason": chat_request.reason,
        "reason_label": chat_request.get_reason_display() if chat_request.reason else "",
        "preferred_time": chat_request.preferred_time,
        "preferred_time_label": (chat_request.get_preferred_time_display() if chat_request.preferred_time else ""),
        "created_at": chat_request.created_at,
        "created_local": created_local,
        "waiting_days": waiting_days,
        "show_waiting_notice": now >= reminder_after_at,
        "can_remind": (now >= reminder_after_at and now >= reminder_available_at),
        "reminder_available_at": timezone.localtime(reminder_available_at),
        "mentor_name": mentor.name,
    }


def _mentor_data(mentor) -> dict[str, Any] | None:
    if mentor is None:
        return None
    return {
        "name": mentor.name,
        "initials": mentor_initials(mentor.name, mentor.email),
        "role": "Faculty mentor",
        "department": mentor.department,
        "email": mentor.email,
        "office_hours": None,
    }


def _session_rows(
    student_id: int,
    now,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    interventions = (
        Intervention.objects.filter(student_id=student_id)
        .select_related("mentor")
        .only(
            "pk",
            "mentor__name",
            "action_type",
            "intervention_date",
            "summary",
            "status",
            "created_at",
            "follow_up_due_at",
            "followed_up_at",
        )
        .order_by("-intervention_date", "-created_at", "-pk")
    )
    intervention_rows = list(interventions)
    planner_data = planner_events_for_interventions(
        intervention_rows,
        today=timezone.localdate(now),
        now=now,
    )
    upcoming_ids = {
        item["id"]
        for item in (*planner_data["sessions"], *planner_data["follow_ups"])
    }
    upcoming = []
    past = []
    for intervention in intervention_rows:
        followed_up_at = intervention.followed_up_at
        due_at = intervention.follow_up_due_at
        session_date = intervention_session_date(intervention)
        follow_up_display_date = (
            timezone.localtime(followed_up_at).date()
            if followed_up_at
            else timezone.localtime(due_at).date()
            if due_at
            else None
        )
        row = {
            "id": intervention.pk,
            "type_label": type_label(intervention.action_type),
            "date": session_date,
            "date_iso": session_date.isoformat() if session_date else "",
            "follow_up_date": due_at,
            "follow_up_date_iso": (timezone.localtime(due_at).date().isoformat() if due_at else ""),
            "follow_up_pending": bool(due_at and followed_up_at is None),
            "follow_up_display_date": follow_up_display_date,
            "follow_up_display_date_iso": (follow_up_display_date.isoformat() if follow_up_display_date else ""),
            "follow_up_display_label": ("Follow-up done on" if followed_up_at else "Follow-up by"),
            "summary": sanitize_note(intervention.summary),
            "mentor_name": intervention.mentor.name if intervention.mentor_id else "",
            "status_label": dict(Intervention.STATUS_CHOICES).get(
                intervention.status,
                intervention.status.replace("_", " ").title(),
            ),
        }
        (upcoming if intervention.pk in upcoming_ids else past).append(row)

    return upcoming, past, planner_data


def mentoring_page_data(student, *, now=None) -> dict[str, Any]:
    now = now or timezone.now()
    cache_key = _cache_key(student.user_id)
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    chat_request = (
        MentorChatRequest.objects.filter(
            student_id=student.pk,
            status__in=MentorChatRequest.OPEN_STATUSES,
        )
        .select_related("mentor")
        .order_by("-created_at", "-pk")
        .first()
    )
    local_today = timezone.localdate(now)
    upcoming, past, planner_data = _session_rows(student.pk, now)
    next_events = [
        {"id": item["id"], "date": item["date"], "kind": "session"}
        for item in planner_data["sessions"]
    ] + [
        {"id": item["id"], "date": item["date"], "kind": "follow_up"}
        for item in planner_data["follow_ups"]
    ]
    next_event = min(
        next_events,
        key=lambda item: (item["date"], item["kind"]),
        default=None,
    )
    next_session = next(
        (row for row in upcoming if next_event and row["id"] == next_event["id"]),
        None,
    )
    if next_session is not None and next_event is not None:
        next_session = {
            **next_session,
            "next_event_date": next_event["date"],
            "next_event_kind": next_event["kind"],
        }
    next_session_days = (
        max((next_event["date"] - local_today).days, 0) if next_event else None
    )
    data = {
        "mentor": _mentor_data(student.mentor),
        "open_request": _request_data(chat_request, now) if chat_request else None,
        "upcoming_sessions": upcoming,
        "past_sessions": past,
        "next_session": next_session,
        "next_session_days": next_session_days,
        "reason_choices": MentorChatRequest.REASON_CHOICES,
        "preferred_time_choices": MentorChatRequest.PREFERRED_TIME_CHOICES,
    }
    cache.set(cache_key, data, timeout=CACHE_SECONDS)
    return data
