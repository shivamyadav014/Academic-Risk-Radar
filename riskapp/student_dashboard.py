"""Student dashboard data composed from the shared student-facing services."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Sequence

from django.conf import settings
from django.db.models import Q
from django.db.models.functions import Coalesce

from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    LmsActivity,
)
from interventions.planner import upcoming_planner_interventions

from .assignment_tracker import assignment_status, assignment_summary
from .lms_activity import summary_for_student
from .models import StudentActionProgress
from .recommended_actions import recommended_actions_page_data
from .student_mentoring import mentor_initials


def _activity_item(
    *,
    pk: int,
    activity_date: date,
    kind: str,
    title: str,
    detail: str,
    icon: str,
    url_name: str,
) -> dict[str, Any]:
    return {
        "pk": pk,
        "date": activity_date,
        "date_iso": activity_date.isoformat(),
        "kind": kind,
        "title": title,
        "detail": detail,
        "icon": icon,
        "url_name": url_name,
    }


def _date_scoped(queryset, field: str, today: date, term_start: date | None):
    queryset = queryset.filter(**{f"{field}__lte": today})
    if term_start is not None:
        queryset = queryset.filter(**{f"{field}__gte": term_start})
    return queryset


def _recent_activity(
    student,
    today: date,
    *,
    term_start: date | None,
    course_ids: Sequence[int] | None,
) -> list[dict[str, Any]]:
    items = []
    attendance = _date_scoped(
        AttendanceRecord.objects.filter(student_id=student.pk),
        "recorded_on",
        today,
        term_start,
    )
    assessments = _date_scoped(
        AssessmentRecord.objects.filter(student_id=student.pk),
        "recorded_on",
        today,
        term_start,
    )
    assignments = _date_scoped(
        AssignmentSubmission.objects.filter(student_id=student.pk).annotate(
            activity_date=Coalesce("submitted_on", "due_date"),
        ).exclude(activity_date__isnull=True),
        "activity_date",
        today,
        term_start,
    )
    lms = _date_scoped(
        LmsActivity.objects.filter(student_id=student.pk).filter(
            Q(login_count__gt=0) | Q(resource_views__gt=0),
        ),
        "activity_date",
        today,
        term_start,
    )
    if course_ids is not None:
        attendance = attendance.filter(course_id__in=course_ids)
        assessments = assessments.filter(course_id__in=course_ids)
        assignments = assignments.filter(course_id__in=course_ids)
        lms = lms.filter(course_id__in=course_ids)

    for record in attendance.select_related("course").order_by("-recorded_on", "-pk")[:8]:
        items.append(_activity_item(
            pk=record.pk,
            activity_date=record.recorded_on,
            kind="attendance",
            title="Attendance recorded",
            detail=f"{record.course.code} · {record.attended} / {record.total} · {record.percentage:.0f}%",
            icon="chart",
            url_name="student_attendance",
        ))

    for record in assessments.select_related("course").order_by("-recorded_on", "-pk")[:8]:
        items.append(_activity_item(
            pk=record.pk,
            activity_date=record.recorded_on,
            kind="assessment",
            title="Assessment published",
            detail=f"{record.course.code} · {record.assessment_name}",
            icon="book",
            url_name="student_assessments",
        ))

    for record in assignments.select_related("course").order_by("-activity_date", "-pk")[:8]:
        status = assignment_status(record, today)
        if status == "submitted":
            title, icon = "Assignment submitted", "check"
        elif status == "overdue":
            title, icon = "Assignment overdue", "alert"
        else:
            title, icon = "Assignment due", "calendar"
        items.append(_activity_item(
            pk=record.pk,
            activity_date=record.activity_date,
            kind="assignment",
            title=title,
            detail=record.assignment_name,
            icon=icon,
            url_name="student_assignments",
        ))

    for record in lms.select_related("course").order_by("-activity_date", "-pk")[:8]:
        login_label = f"{record.login_count} login{'s' if record.login_count != 1 else ''}"
        view_label = f"{record.resource_views} resource view{'s' if record.resource_views != 1 else ''}"
        items.append(_activity_item(
            pk=record.pk,
            activity_date=record.activity_date,
            kind="lms",
            title="LMS activity updated",
            detail=f"{login_label} · {view_label}",
            icon="layers",
            url_name="student_lms",
        ))

    return sorted(items, key=lambda item: (item["date"], item["pk"]), reverse=True)[:8]


def student_dashboard_data(
    student,
    today: date,
    now: datetime,
    *,
    all_time: bool = False,
    course_ids: Sequence[int] | None = None,
) -> dict[str, Any]:
    """Build the dashboard's student-only KPIs, actions, sessions, and activity."""
    term_start = None if all_time else settings.CURRENT_TERM_START
    assignments = assignment_summary(
        student,
        today,
        all_time=all_time,
        course_ids=course_ids,
    )
    lms = summary_for_student(
        student,
        today,
        term_start,
        course_ids=course_ids,
    )
    action_data = recommended_actions_page_data(
        student,
        now=now,
        create_missing=False,
    )
    actions = []
    for action in action_data["actions"]:
        status_icons = {
            StudentActionProgress.STATUS_TODO: "calendar",
            StudentActionProgress.STATUS_IN_PROGRESS: "chart",
            StudentActionProgress.STATUS_DONE: "check",
            StudentActionProgress.STATUS_SKIPPED: "alert",
        }
        item = {
            **action,
            "stored_due_date": action["due_date"] if action["id"] is not None else None,
            "completed": action["status"] == StudentActionProgress.STATUS_DONE,
            "status_icon": status_icons[action["status"]],
        }
        actions.append(item)

    intervention_data = upcoming_planner_interventions(
        student,
        today=today,
        now=now,
    )
    next_session_items = [
        {
            "kind": "session",
            "date": item["date"],
            "label": "Next session",
        }
        for item in intervention_data["sessions"]
    ] + [
        {
            "kind": "follow_up",
            "date": item["date"],
            "label": "Follow-up by",
        }
        for item in intervention_data["follow_ups"]
    ]
    next_session = min(
        next_session_items,
        key=lambda item: (item["date"], item["kind"]),
        default=None,
    )

    latest_attendance = (
        AttendanceRecord.objects.filter(student_id=student.pk)
        .order_by("-recorded_on", "-pk")
        .values_list("recorded_on", flat=True)
        .first()
    )
    latest_lms = (
        LmsActivity.objects.filter(student_id=student.pk)
        .order_by("-activity_date", "-pk")
        .values_list("activity_date", flat=True)
        .first()
    )
    stale_sources = [
        {
            "label": label,
            "date": record_date,
        }
        for label, record_date in (
            ("attendance", latest_attendance),
            ("LMS activity", latest_lms),
        )
        if record_date is not None and (today - record_date).days > 7
    ]

    return {
        "assignment_summary": assignments,
        "lms_summary": lms,
        "support_actions": actions,
        "mentor_initials": (
            mentor_initials(student.mentor.name, student.mentor.email)
            if student.mentor_id else ""
        ),
        "next_session": next_session,
        "activity_feed": _recent_activity(
            student,
            today,
            term_start=term_start,
            course_ids=course_ids,
        ),
        "stale_sources": stale_sources,
    }
