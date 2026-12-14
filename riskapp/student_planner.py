from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from django.utils import timezone

from interventions.planner import upcoming_planner_interventions
from profiles.models import Student

from .assignment_tracker import assignment_summary
from .models import StudentActionProgress
from .recommended_actions import recommended_actions_page_data

OPEN_ACTION_STATUSES = {
    StudentActionProgress.STATUS_TODO,
    StudentActionProgress.STATUS_IN_PROGRESS,
}


def _item(
    due_date: date,
    *,
    title: str,
    detail: str,
    url_name: str,
    kind: str,
) -> dict[str, Any]:
    return {
        "date": due_date,
        "date_iso": due_date.isoformat(),
        "title": title,
        "detail": detail,
        "url_name": url_name,
        "kind": kind,
    }


def student_planner_data(
    student: Student,
    *,
    today: date | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or timezone.now()
    today = today or timezone.localdate(now)
    last_week_day = today + timedelta(days=6)

    assignment_data = assignment_summary(student, today)
    intervention_data = upcoming_planner_interventions(student, today=today, now=now)
    action_data = recommended_actions_page_data(
        student,
        now=now,
        create_missing=False,
    )
    open_actions = [
        action for action in action_data["actions"] if action["status"] in OPEN_ACTION_STATUSES and action["due_date"]
    ]

    calendar_items = []
    week_by_date = {today + timedelta(days=offset): [] for offset in range(7)}

    def add_week_item(item: dict[str, Any]) -> None:
        if today <= item["date"] <= last_week_day:
            week_by_date[item["date"]].append(item)

    for assignment in assignment_data["week_assignments"]:
        item = _item(
            assignment["due_date"],
            title=assignment["assignment_name"],
            detail=f"{assignment['course_code']} · {assignment['course_name']}",
            url_name="student_assignments",
            kind="assignment",
        )
        add_week_item(item)
    for assignment in assignment_data["upcoming_assignments"]:
        calendar_items.append(
            {
                "id": assignment["id"],
                "kind": "assignment",
                "date": assignment["due_date"],
                "title": f"Assignment due: {assignment['assignment_name']}",
                "description": f"{assignment['course_code']} - {assignment['course_name']}",
            }
        )

    for session in intervention_data["sessions"]:
        session_detail = "Planned session"
        if session["mentor_name"]:
            session_detail += f" · {session['mentor_name']}"
        item = _item(
            session["date"],
            title=session["type_label"],
            detail=session_detail,
            url_name="student_mentoring",
            kind="session",
        )
        add_week_item(item)
        calendar_items.append(
            {
                "id": session["id"],
                "kind": "session",
                "date": session["date"],
                "title": session["type_label"],
                "description": item["detail"],
            }
        )

    for follow_up in intervention_data["follow_ups"]:
        follow_up_detail = f"Follow-up by {follow_up['date_label']}"
        if follow_up["mentor_name"]:
            follow_up_detail += f" · {follow_up['mentor_name']}"
        item = _item(
            follow_up["date"],
            title=follow_up["type_label"],
            detail=follow_up_detail,
            url_name="student_mentoring",
            kind="follow_up",
        )
        add_week_item(item)
        calendar_items.append(
            {
                "id": follow_up["id"],
                "kind": "follow_up",
                "date": follow_up["date"],
                "due_at": follow_up["due_at"],
                "title": follow_up["type_label"],
                "description": follow_up_detail,
            }
        )

    for action in open_actions:
        due_date = action["due_date"]
        detail = f"Try to finish by {due_date.strftime('%B')} {due_date.day}, {due_date.year}"
        item = _item(
            due_date,
            title=action["factor"],
            detail=detail,
            url_name="student_recommendations",
            kind="action",
        )
        add_week_item(item)
        if due_date >= today:
            calendar_items.append(
                {
                    "id": action["id"] or action["key"],
                    "kind": "action",
                    "date": due_date,
                    "title": action["factor"],
                    "description": detail,
                }
            )

    week = []
    for offset in range(7):
        day = today + timedelta(days=offset)
        items = sorted(
            week_by_date[day],
            key=lambda item: (item["kind"], item["title"]),
        )
        week.append(
            {
                "date": day,
                "date_iso": day.isoformat(),
                "day_label": (
                    f"Today, {day.strftime('%B')} {day.day}, {day.year}"
                    if offset == 0
                    else f"{day.strftime('%A')}, {day.strftime('%B')} {day.day}, {day.year}"
                ),
                "weekday": "Today" if offset == 0 else day.strftime("%a"),
                "day_number": day.day,
                "item_count": len(items),
                "items": items,
            }
        )

    calendar_items.sort(key=lambda item: (item["date"], item["kind"], item["title"]))
    return {
        "upcoming_assignments": assignment_data["upcoming_assignments"],
        "upcoming_assignment_count": assignment_data["upcoming_count"],
        "overdue_assignments": assignment_data["overdue_items"],
        "overdue_assignment_count": assignment_data["overdue_count"],
        "planned_sessions": intervention_data["sessions"],
        "follow_ups": intervention_data["follow_ups"],
        "upcoming_intervention_count": (len(intervention_data["sessions"]) + len(intervention_data["follow_ups"])),
        "recommendation_actions": open_actions,
        "week": week,
        "calendar_items": calendar_items,
    }
