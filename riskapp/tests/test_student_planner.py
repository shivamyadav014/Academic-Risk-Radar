from datetime import date, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from ingestion.models import AssignmentSubmission
from interventions.labels import type_label
from interventions.models import Intervention
from profiles.models import Course, FacultyMentor
from riskapp.assignment_tracker import assignment_summary
from riskapp.models import StudentActionProgress
from riskapp.student_planner import student_planner_data
from scoring.models import RiskModelVersion, RiskSnapshot

TODAY = date(2026, 12, 11)
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata"))


@pytest.fixture(autouse=True)
def clear_planner_caches():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def planner_mentor(db):
    return FacultyMentor.objects.create(
        name="Dr. Planner Mentor",
        email="planner-mentor@example.test",
        department="CSE",
    )


@pytest.fixture
def planner_course(db):
    return Course.objects.create(code="PLAN101", name="Planner Course")


def _intervention(student, mentor, *, action_type="mentoring", **values):
    return Intervention.objects.create(
        student=student,
        mentor=mentor,
        action_type=action_type,
        summary=values.pop("summary", "Private session detail"),
        **values,
    )


def _snapshot(student, *, factors, date_value=TODAY):
    model = RiskModelVersion.objects.create(
        version_name=f"planner-test-{student.pk}",
    )
    return RiskSnapshot.objects.create(
        student=student,
        model_version=model,
        score=50,
        band=RiskSnapshot.RISK_WATCH,
        score_date=date_value,
        computed_at=NOW,
        contributing_factors={"ranked": factors},
    )


@pytest.mark.django_db
def test_planner_overdue_count_matches_assignment_tracker(
    client,
    student_a,
    planner_course,
):
    for offset in range(1, 8):
        AssignmentSubmission.objects.create(
            student=student_a,
            course=planner_course,
            assignment_name=f"Overdue {offset}",
            due_date=TODAY - timedelta(days=offset),
        )
    cache.clear()

    planner = student_planner_data(student_a, today=TODAY, now=NOW)
    tracker = assignment_summary(student_a, TODAY)

    assert planner["overdue_assignment_count"] == tracker["overdue_count"] == 7
    assert [item["due_date"] for item in planner["overdue_assignments"]] == [
        TODAY - timedelta(days=offset) for offset in (7, 6, 5)
    ]
    client.force_login(student_a.user)
    with (
        patch("riskapp.views.timezone.localdate", return_value=TODAY),
        patch("riskapp.views_assignment_tracker.timezone.localdate", return_value=TODAY),
    ):
        planner_response = client.get(reverse("student_planner"))
        tracker_response = client.get(reverse("student_assignments"))

    assert (
        planner_response.context["planner_data"]["overdue_assignment_count"]
        == (tracker_response.context["summary"]["overdue_count"])
    )


@pytest.mark.django_db
def test_planned_session_on_its_date_does_not_need_a_follow_up_date(
    client,
    student_a,
    planner_mentor,
):
    _intervention(
        student_a,
        planner_mentor,
        action_type="academic_counselling",
        summary="Private note unique to this test",
        status=Intervention.STATUS_PLANNED,
        intervention_date=timezone.localdate(),
        follow_up_due_at=None,
    )
    client.force_login(student_a.user)

    response = client.get(reverse("student_planner"))

    assert response.status_code == 200
    assert b"Academic counselling" in response.content
    assert b"Private note unique to this test" not in response.content
    assert b"Your academic workspace" not in response.content
    assert b'aria-label="Items due over the next 7 days"' in response.content
    assert response.context["planner_data"]["planned_sessions"][0]["type_label"] == type_label("academic_counselling")


@pytest.mark.django_db
def test_follow_up_uses_type_label_and_its_follow_up_date(
    client,
    student_a,
    planner_mentor,
):
    due_at = timezone.now() + timedelta(days=2)
    _intervention(
        student_a,
        planner_mentor,
        action_type="academic_counselling",
        summary="Private follow-up note",
        status=Intervention.STATUS_FOLLOW_UP,
        intervention_date=timezone.localdate() - timedelta(days=5),
        follow_up_due_at=due_at,
    )
    client.force_login(student_a.user)

    response = client.get(reverse("student_planner"))

    assert response.status_code == 200
    assert b"Academic counselling" in response.content
    assert b"Follow-up by" in response.content
    assert b"Private follow-up note" not in response.content
    assert response.context["planner_data"]["follow_ups"][0]["type_label"] == type_label("academic_counselling")
    assert response.context["planner_data"]["follow_ups"][0]["date"] == timezone.localtime(due_at).date()


@pytest.mark.django_db
def test_completed_and_past_sessions_are_not_upcoming(
    student_a,
    planner_mentor,
):
    _intervention(
        student_a,
        planner_mentor,
        status=Intervention.STATUS_COMPLETED,
        intervention_date=TODAY + timedelta(days=1),
        follow_up_due_at=NOW + timedelta(days=2),
    )
    _intervention(
        student_a,
        planner_mentor,
        status=Intervention.STATUS_PLANNED,
        intervention_date=TODAY - timedelta(days=1),
    )
    _intervention(
        student_a,
        planner_mentor,
        status=Intervention.STATUS_FOLLOW_UP,
        intervention_date=TODAY - timedelta(days=2),
        follow_up_due_at=NOW - timedelta(seconds=1),
    )

    planner = student_planner_data(student_a, today=TODAY, now=NOW)

    assert planner["planned_sessions"] == []
    assert planner["follow_ups"] == []
    assert planner["upcoming_intervention_count"] == 0


@pytest.mark.django_db
def test_planner_recommendations_use_open_dated_actions_from_action_centre(
    client,
    student_a,
):
    _snapshot(
        student_a,
        factors=[
            {"name": "assignment", "weighted_contribution": 12},
            {"name": "attendance", "weighted_contribution": 8},
            {"name": "lms_activity", "weighted_contribution": 5},
        ],
    )
    StudentActionProgress.objects.create(
        student=student_a,
        action_key="assignment",
        status=StudentActionProgress.STATUS_TODO,
        due_date=TODAY + timedelta(days=2),
    )
    StudentActionProgress.objects.create(
        student=student_a,
        action_key="attendance",
        status=StudentActionProgress.STATUS_IN_PROGRESS,
        due_date=TODAY + timedelta(days=3),
    )
    StudentActionProgress.objects.create(
        student=student_a,
        action_key="lms_activity",
        status=StudentActionProgress.STATUS_DONE,
        due_date=TODAY + timedelta(days=1),
    )

    planner = student_planner_data(student_a, today=TODAY, now=NOW)

    assert [action["factor"] for action in planner["recommendation_actions"]] == [
        "Assignment",
        "Attendance",
    ]
    assert all(action["status"] in {"todo", "in_progress"} for action in planner["recommendation_actions"])
    assert all(action["due_date"] for action in planner["recommendation_actions"])
    assert StudentActionProgress.objects.count() == 3
    client.force_login(student_a.user)
    response = client.get(reverse("student_planner"))

    assert response.status_code == 200
    assert b"Try to finish by" in response.content
    assert reverse("student_recommendations").encode() in response.content


@pytest.mark.django_db
def test_planner_does_not_create_recommendation_rows_on_page_load(student_a):
    _snapshot(
        student_a,
        factors=[{"name": "assignment", "weighted_contribution": 12}],
    )

    planner = student_planner_data(student_a, today=TODAY, now=NOW)

    assert len(planner["recommendation_actions"]) == 1
    assert planner["recommendation_actions"][0]["status"] == "todo"
    assert planner["recommendation_actions"][0]["due_date"] == TODAY + timedelta(days=7)
    assert StudentActionProgress.objects.count() == 0


@pytest.mark.django_db
def test_planner_week_strip_counts_due_items_from_a_frozen_date(
    student_a,
    planner_course,
    planner_mentor,
):
    AssignmentSubmission.objects.create(
        student=student_a,
        course=planner_course,
        assignment_name="Due today",
        due_date=TODAY,
    )
    AssignmentSubmission.objects.create(
        student=student_a,
        course=planner_course,
        assignment_name="Due in two days",
        due_date=TODAY + timedelta(days=2),
    )
    _intervention(
        student_a,
        planner_mentor,
        status=Intervention.STATUS_PLANNED,
        intervention_date=TODAY + timedelta(days=3),
    )
    _intervention(
        student_a,
        planner_mentor,
        status=Intervention.STATUS_FOLLOW_UP,
        intervention_date=TODAY - timedelta(days=1),
        follow_up_due_at=NOW + timedelta(days=4),
    )
    _snapshot(
        student_a,
        factors=[{"name": "assignment", "weighted_contribution": 12}],
    )
    StudentActionProgress.objects.create(
        student=student_a,
        action_key="assignment",
        status=StudentActionProgress.STATUS_TODO,
        due_date=TODAY + timedelta(days=1),
    )

    planner = student_planner_data(student_a, today=TODAY, now=NOW)

    assert [day["date"] for day in planner["week"]] == [TODAY + timedelta(days=offset) for offset in range(7)]
    assert [day["item_count"] for day in planner["week"]] == [1, 1, 1, 1, 1, 0, 0]
    assert planner["week"][0]["weekday"] == "Today"


@pytest.mark.django_db
def test_calendar_export_has_local_timezone_escaped_text_and_only_requesting_students_items(
    client,
    student_a,
    student_b,
    planner_course,
    planner_mentor,
):
    AssignmentSubmission.objects.create(
        student=student_a,
        course=planner_course,
        assignment_name="Title, A; B\\C\nD",
        due_date=timezone.localdate() + timedelta(days=2),
    )
    AssignmentSubmission.objects.create(
        student=student_b,
        course=planner_course,
        assignment_name="Student B private assignment",
        due_date=timezone.localdate() + timedelta(days=2),
    )
    follow_up = _intervention(
        student_a,
        planner_mentor,
        action_type="academic_counselling",
        summary="Private mentor note not exported",
        status=Intervention.STATUS_FOLLOW_UP,
        intervention_date=timezone.localdate(),
        follow_up_due_at=timezone.now() + timedelta(days=2),
    )
    client.force_login(student_a.user)

    response = client.get(reverse("student_calendar_export"), {"student": student_b.pk})
    calendar = response.content.decode()

    assert response.status_code == 200
    assert "TZID:Asia/Kolkata" in calendar
    assert "DTSTART;TZID=Asia/Kolkata:" in calendar
    local_follow_up = timezone.localtime(follow_up.follow_up_due_at)
    assert f"DTSTART;TZID=Asia/Kolkata:{local_follow_up.strftime('%Y%m%dT%H%M%S')}" in calendar
    assert "SUMMARY:Assignment due: Title\\, A\\; B\\\\C\\nD" in calendar
    assert "SUMMARY:Academic counselling" in calendar
    assert "Student B private assignment" not in calendar
    assert "Private mentor note not exported" not in calendar
    assert all(len(line.encode("utf-8")) <= 75 for line in calendar.split("\r\n") if line)
