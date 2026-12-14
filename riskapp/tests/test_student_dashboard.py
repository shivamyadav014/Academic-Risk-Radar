import re
from datetime import date, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.core.cache import cache
from django.urls import reverse

from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    LmsActivity,
)
from interventions.models import Intervention
from profiles.models import Course, FacultyMentor
from riskapp.models import StudentActionProgress
from riskapp.student_dashboard import student_dashboard_data
from scoring.models import RiskModelVersion, RiskSnapshot

TODAY = date(2026, 12, 11)
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata"))


@pytest.fixture(autouse=True)
def clear_dashboard_caches():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def dashboard_course(db):
    return Course.objects.create(code="DASH101", name="Dashboard Course")


@pytest.fixture
def dashboard_mentor(db):
    return FacultyMentor.objects.create(
        name="Dr. Dashboard Mentor",
        email="dashboard-mentor@example.test",
        department="CSE",
    )


def _snapshot(student, *, factors):
    model = RiskModelVersion.objects.create(version_name=f"dashboard-test-{student.pk}")
    return RiskSnapshot.objects.create(
        student=student,
        model_version=model,
        score=55,
        band=RiskSnapshot.RISK_WATCH,
        score_date=TODAY,
        computed_at=NOW,
        contributing_factors={"ranked": factors},
    )


@pytest.mark.django_db
def test_dashboard_assignment_rate_matches_tracker_for_current_term(
    client,
    student_a,
    dashboard_course,
):
    AssignmentSubmission.objects.create(
        student=student_a,
        course=dashboard_course,
        assignment_name="Submitted this term",
        submitted=True,
        submitted_on=TODAY - timedelta(days=2),
        due_date=TODAY - timedelta(days=2),
    )
    AssignmentSubmission.objects.create(
        student=student_a,
        course=dashboard_course,
        assignment_name="Not submitted this term",
        submitted=False,
        due_date=TODAY - timedelta(days=1),
    )
    AssignmentSubmission.objects.create(
        student=student_a,
        course=dashboard_course,
        assignment_name="Submitted before term",
        submitted=True,
        submitted_on=TODAY - timedelta(days=200),
        due_date=TODAY - timedelta(days=200),
    )
    client.force_login(student_a.user)

    with (
        patch("riskapp.views.timezone.now", return_value=NOW),
        patch("riskapp.views_assignment_tracker.timezone.localdate", return_value=TODAY),
    ):
        dashboard_response = client.get(reverse("dashboard"))
        tracker_response = client.get(reverse("student_assignments"))
        legacy_semester_response = client.get(
            reverse("dashboard"),
            {"semester": "__all__"},
        )

    assert dashboard_response.status_code == tracker_response.status_code == 200
    assert legacy_semester_response.status_code == 200
    assert dashboard_response.context["assignment_completion_rate"] == (
        tracker_response.context["summary"]["submission_rate"]
    )
    assert dashboard_response.context["assignment_completion_rate"] == 50
    assert legacy_semester_response.context["assignment_completion_rate"] == 50
    assert b"Current term" in dashboard_response.content
    assert b'id="student-period"' not in dashboard_response.content
    assert b'class="student-avatar"' not in dashboard_response.content
    assert b"All-time totals" not in legacy_semester_response.content


@pytest.mark.django_db
def test_current_insufficient_evaluation_replaces_old_high_on_dashboard_and_api(
    client,
    student_a,
):
    model = RiskModelVersion.objects.create(
        version_name=f"insufficient-current-{student_a.pk}",
        institution=student_a.institution,
    )
    historical = RiskSnapshot.objects.create(
        student=student_a,
        model_version=model,
        status=RiskSnapshot.STATUS_SCORED,
        score=90,
        band=RiskSnapshot.RISK_HIGH,
        score_date=TODAY - timedelta(days=1),
        computed_at=NOW - timedelta(days=1),
        contributing_factors={
            "ranked": [],
            "source_window": {"start": "2026-11-11", "end": "2026-12-10"},
        },
    )
    current = RiskSnapshot.objects.create(
        student=student_a,
        model_version=model,
        status=RiskSnapshot.STATUS_INSUFFICIENT_DATA,
        score=None,
        band=None,
        score_date=TODAY,
        computed_at=NOW,
        contributing_factors={
            "ranked": [],
            "coverage_summary": {"sufficient": False},
        },
    )
    client.force_login(student_a.user)

    dashboard = client.get(reverse("dashboard"))
    api = client.get(reverse("api_student_risk", args=(student_a.pk,)))

    assert dashboard.status_code == 200
    assert dashboard.context["student_snapshot"].pk == current.pk
    assert dashboard.context["student_snapshot"].status == RiskSnapshot.STATUS_INSUFFICIENT_DATA
    assert dashboard.context["student_historical_snapshot"].pk == historical.pk
    assert b"Historical scored result" in dashboard.content
    assert b"2026-11-11 to 2026-12-10" in dashboard.content
    assert api.status_code == 200
    assert api.json()["status"] == RiskSnapshot.STATUS_INSUFFICIENT_DATA
    assert api.json()["score"] is None
    assert api.json()["band"] is None


@pytest.mark.django_db
def test_dashboard_discloses_sparse_risk_score_evidence(
    client,
    student_a,
    dashboard_course,
):
    AttendanceRecord.objects.create(
        student=student_a,
        course=dashboard_course,
        attended=2,
        total=20,
        percentage=10,
        recorded_on=TODAY - timedelta(days=30),
    )
    _snapshot(
        student_a,
        factors=[
            {
                "name": "attendance",
                "weighted_contribution": 31.5,
                "observed_value": 10,
                "source_record_count": 1,
            },
        ],
    )
    client.force_login(student_a.user)

    with (
        patch("riskapp.views.timezone.now", return_value=NOW),
        patch("riskapp.views.timezone.localdate", return_value=TODAY),
    ):
        response = client.get(reverse("dashboard"))

    assert response.status_code == 200
    assert response.context["student_risk_quality"]["notice"] is True
    assert b"Your risk indicator uses limited or out-of-date evidence." in response.content
    assert b"Nov 11, 2026" in response.content
    assert b"1 source record" in response.content


@pytest.mark.django_db
def test_dashboard_lms_totals_match_lms_activity_page(
    client,
    student_a,
    dashboard_course,
):
    LmsActivity.objects.create(
        student=student_a,
        course=dashboard_course,
        login_count=2,
        resource_views=4,
        activity_date=TODAY - timedelta(days=1),
    )
    LmsActivity.objects.create(
        student=student_a,
        course=dashboard_course,
        login_count=1,
        resource_views=3,
        activity_date=TODAY - timedelta(days=15),
    )
    LmsActivity.objects.create(
        student=student_a,
        course=dashboard_course,
        login_count=50,
        resource_views=100,
        activity_date=TODAY - timedelta(days=200),
    )
    client.force_login(student_a.user)

    with (
        patch("riskapp.views.timezone.now", return_value=NOW),
        patch("riskapp.views_lms_activity.timezone.localdate", return_value=TODAY),
    ):
        dashboard_response = client.get(reverse("dashboard"))
        lms_response = client.get(reverse("student_lms"))

    assert dashboard_response.status_code == lms_response.status_code == 200
    dashboard_summary = dashboard_response.context["lms_summary"]
    page_summary = lms_response.context["summary"]
    assert (dashboard_summary["logins"], dashboard_summary["views"]) == (
        page_summary["logins"],
        page_summary["views"],
    ) == (3, 7)
    assert b"Active days (term)" in dashboard_response.content
    assert b"Active days in the last 28 days" in lms_response.content


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("name", "row_count", "login_counts", "view_counts", "expected_logins", "expected_views"),
    [
        (
            "Demo Student 077",
            12,
            [5] * 12,
            [19] * 10 + [18] * 2,
            60,
            226,
        ),
        (
            "Aisha Khan",
            16,
            [3] * 15 + [2],
            [10] * 6 + [9] * 10,
            47,
            150,
        ),
    ],
)
def test_known_student_dashboard_and_lms_kpis_match_term_totals_and_chart(
    client,
    student_a,
    dashboard_course,
    name,
    row_count,
    login_counts,
    view_counts,
    expected_logins,
    expected_views,
):
    student_a.name = name
    student_a.save(update_fields=("name",))
    for offset, (login_count, resource_views) in enumerate(zip(login_counts, view_counts, strict=True)):
        LmsActivity.objects.create(
            student=student_a,
            course=dashboard_course,
            login_count=login_count,
            resource_views=resource_views,
            activity_date=TODAY - timedelta(days=offset * 5),
        )
    AttendanceRecord.objects.create(
        student=student_a,
        course=dashboard_course,
        attended=8,
        total=10,
        percentage=80,
        recorded_on=TODAY,
    )
    AssessmentRecord.objects.create(
        student=student_a,
        course=dashboard_course,
        score=80,
        max_score=100,
        assessment_name="Term assessment",
        recorded_on=TODAY,
    )
    AssignmentSubmission.objects.create(
        student=student_a,
        course=dashboard_course,
        assignment_name="Term assignment",
        submitted=True,
        due_date=TODAY,
        submitted_on=TODAY,
    )
    client.force_login(student_a.user)

    with (
        patch("riskapp.views.timezone.now", return_value=NOW),
        patch("riskapp.views.timezone.localdate", return_value=TODAY),
        patch("riskapp.views_lms_activity.timezone.localdate", return_value=TODAY),
    ):
        dashboard_response = client.get(reverse("dashboard"))
        lms_response = client.get(reverse("student_lms"))

    assert dashboard_response.status_code == lms_response.status_code == 200
    dashboard_summary = dashboard_response.context["lms_summary"]
    page_summary = lms_response.context["summary"]
    assert dashboard_summary["logins"] == page_summary["logins"] == expected_logins
    assert dashboard_summary["views"] == page_summary["views"] == expected_views
    assert LmsActivity.objects.filter(student=student_a).count() == row_count
    assert dashboard_response.context["average_attendance"] == 80
    assert dashboard_response.context["average_assessment"] == 80
    assert dashboard_response.context["assignment_completion_rate"] == 100

    monthly_views = dashboard_response.context["student_charts"]["lms"]["datasets"][1]["data"]
    weekly_views = [week["views"] for week in page_summary["weekly"]]
    assert sum(value for value in monthly_views if value is not None) == expected_views
    assert sum(weekly_views) == expected_views

    dashboard_html = dashboard_response.content.decode()
    lms_html = lms_response.content.decode()
    assert f"{expected_logins} logins, {expected_views} resource views recorded" in dashboard_html
    assert re.search(
        rf'<span class="student-metric__top">Total logins · this term</span>\s*'
        rf'<strong>{expected_logins}</strong>',
        lms_html,
    )
    assert re.search(
        rf'<span class="student-metric__top">Resource views · this term</span>\s*'
        rf'<strong>{expected_views}</strong>',
        lms_html,
    )
    assert "80%" in dashboard_html
    assert "100%" in dashboard_html


@pytest.mark.django_db
def test_dashboard_pluralizes_source_record_count(client, student_a):
    _snapshot(
        student_a,
        factors=[
            {
                "name": "attendance",
                "weighted_contribution": 12,
                "observed_value": 80,
                "source_record_count": 1,
            },
            {
                "name": "assignment",
                "weighted_contribution": 8,
                "observed_value": 60,
                "source_record_count": 2,
            },
        ],
    )
    client.force_login(student_a.user)

    with patch("riskapp.views.timezone.now", return_value=NOW):
        response = client.get(reverse("dashboard"))

    assert response.status_code == 200
    html = response.content.decode()
    assert "1 source record</p>" in html
    assert "2 source records</p>" in html


@pytest.mark.django_db
def test_dashboard_completed_action_shows_completion_date_not_due_date(
    client,
    student_a,
):
    _snapshot(
        student_a,
        factors=[{"name": "assignment", "weighted_contribution": 12}],
    )
    StudentActionProgress.objects.create(
        student=student_a,
        action_key="assignment",
        status=StudentActionProgress.STATUS_DONE,
        due_date=TODAY + timedelta(days=5),
        completed_at=NOW - timedelta(days=2),
    )
    client.force_login(student_a.user)

    with patch("riskapp.views.timezone.now", return_value=NOW):
        response = client.get(reverse("dashboard"))

    assert response.status_code == 200
    assert b"Completed on Dec 9, 2026" in response.content
    assert b"Try to finish by" not in response.content


@pytest.mark.django_db
def test_dashboard_and_progress_pages_display_snapshot_score_to_one_decimal(
    client,
    student_a,
):
    RiskSnapshot.objects.create(
        student=student_a,
        model_version=RiskModelVersion.objects.create(
            version_name=f"dashboard-score-test-{student_a.pk}",
        ),
        score=82.1,
        band=RiskSnapshot.RISK_HIGH,
        score_date=TODAY,
        computed_at=NOW,
        contributing_factors={"ranked": []},
    )
    client.force_login(student_a.user)

    with (
        patch("riskapp.views.timezone.now", return_value=NOW),
        patch("riskapp.views.timezone.localdate", return_value=TODAY),
    ):
        dashboard_response = client.get(reverse("dashboard"))
        progress_response = client.get(reverse("student_progress"))
        risk_response = client.get(reverse("student_risk_analysis"))

    assert dashboard_response.status_code == progress_response.status_code == risk_response.status_code == 200
    assert b"<strong>82.1</strong>" in dashboard_response.content
    assert b">82.1</text>" in progress_response.content
    assert b">82.1</text>" in risk_response.content


@pytest.mark.django_db
def test_dashboard_risk_score_chart_uses_latest_snapshot_for_each_day(client, student_a):
    original = _snapshot(student_a, factors=[])
    RiskSnapshot.objects.create(
        student=student_a,
        model_version=original.model_version,
        score=30.68,
        band=RiskSnapshot.RISK_LOW,
        score_date=TODAY,
        computed_at=NOW + timedelta(minutes=1),
        contributing_factors={"ranked": []},
    )
    client.force_login(student_a.user)

    with (
        patch("riskapp.views.timezone.now", return_value=NOW),
        patch("riskapp.views.timezone.localdate", return_value=TODAY),
    ):
        response = client.get(reverse("dashboard"))

    assert response.status_code == 200
    charts = response.context["student_charts"]
    assert charts["risk_scores"]["labels"] == ["Dec 11"]
    assert charts["risk_scores"]["datasets"][0]["data"] == [30.68]
    assert charts["risk_score_rows"] == [["Dec 11", 30.68]]
    assert b"Risk score history" in response.content


@pytest.mark.django_db
def test_dashboard_risk_history_does_not_replace_latest_insufficient_evaluation(
    client,
    student_a,
):
    scored = _snapshot(student_a, factors=[])
    RiskSnapshot.objects.create(
        student=student_a,
        model_version=scored.model_version,
        status=RiskSnapshot.STATUS_INSUFFICIENT_DATA,
        score=None,
        band=None,
        score_date=TODAY,
        computed_at=NOW,
        contributing_factors={
            "ranked": [],
            "coverage_summary": {"sufficient": False},
        },
    )
    client.force_login(student_a.user)

    with (
        patch("riskapp.views.timezone.now", return_value=NOW),
        patch("riskapp.views.timezone.localdate", return_value=TODAY),
    ):
        response = client.get(reverse("dashboard"))

    assert response.status_code == 200
    assert response.context["student_snapshot"].status == RiskSnapshot.STATUS_INSUFFICIENT_DATA
    assert response.context["student_charts"]["risk_scores"]["labels"] == []


@pytest.mark.django_db
def test_recent_activity_has_one_view_all_link_in_its_header(client, student_a, dashboard_course):
    AttendanceRecord.objects.create(
        student=student_a,
        course=dashboard_course,
        attended=1,
        total=2,
        percentage=50,
        recorded_on=TODAY,
    )
    client.force_login(student_a.user)

    with patch("riskapp.views.timezone.now", return_value=NOW):
        response = client.get(reverse("dashboard"))

    assert response.status_code == 200
    assert response.content.decode().count("View all") == 2


@pytest.mark.django_db
def test_dashboard_action_statuses_match_recommended_actions_page(client, student_a):
    factors = [
        {"name": name, "weighted_contribution": 10 - index}
        for index, name in enumerate(("assignment", "attendance", "assessment", "lms_activity"))
    ]
    _snapshot(student_a, factors=factors)
    statuses = {
        "assignment": StudentActionProgress.STATUS_TODO,
        "attendance": StudentActionProgress.STATUS_IN_PROGRESS,
        "assessment": StudentActionProgress.STATUS_SKIPPED,
    }
    for action_key, status in statuses.items():
        StudentActionProgress.objects.create(
            student=student_a,
            action_key=action_key,
            status=status,
            due_date=TODAY + timedelta(days=3),
        )
    client.force_login(student_a.user)

    with patch("riskapp.views.timezone.now", return_value=NOW):
        dashboard_response = client.get(reverse("dashboard"))
        actions_response = client.get(reverse("student_recommendations"))

    assert dashboard_response.status_code == actions_response.status_code == 200
    dashboard_statuses = {
        item["key"]: (item["status"], item["status_label"])
        for item in dashboard_response.context["support_actions"]
    }
    page_statuses = {
        item["key"]: (item["status"], item["status_label"])
        for item in actions_response.context["actions"]
    }
    assert dashboard_statuses == page_statuses
    assert set(dashboard_statuses.values()) == {
        ("todo", "To do"),
        ("in_progress", "In progress"),
        ("skipped", "Skipped"),
    }
    assert b"Try to finish by Dec 14, 2026" in dashboard_response.content


@pytest.mark.django_db
def test_dashboard_next_session_matches_mentoring_upcoming_sessions(
    client,
    student_a,
    dashboard_mentor,
):
    Intervention.objects.create(
        student=student_a,
        mentor=dashboard_mentor,
        action_type="academic_counselling",
        summary="Private mentor summary",
        status=Intervention.STATUS_PLANNED,
        intervention_date=TODAY + timedelta(days=2),
        follow_up_due_at=None,
    )
    client.force_login(student_a.user)

    with (
        patch("riskapp.views.timezone.now", return_value=NOW),
        patch("riskapp.student_mentoring.timezone.now", return_value=NOW),
    ):
        dashboard_response = client.get(reverse("dashboard"))
        mentoring_response = client.get(reverse("student_mentoring"))

    assert dashboard_response.status_code == mentoring_response.status_code == 200
    assert dashboard_response.context["student_dashboard_next_session"]["date"] == (
        mentoring_response.context["upcoming_sessions"][0]["date"]
    ) == TODAY + timedelta(days=2)
    assert "Next session in 2 days" in mentoring_response.content.decode()
    assert "Private mentor summary" not in dashboard_response.content.decode()


@pytest.mark.django_db
def test_dashboard_activity_is_sorted_limited_and_excludes_empty_lms_rows(
    student_a,
    dashboard_course,
):
    for offset in range(10):
        LmsActivity.objects.create(
            student=student_a,
            course=dashboard_course,
            login_count=1 if offset == 0 else 0,
            resource_views=2 if offset == 0 else 0,
            activity_date=TODAY - timedelta(days=offset),
        )
    feed = student_dashboard_data(student_a, TODAY, NOW)["activity_feed"]

    assert len(feed) == 1
    assert feed[0]["date"] == TODAY
    assert feed[0]["detail"] == "1 login · 2 resource views"


@pytest.mark.django_db
def test_dashboard_feed_caps_at_eight_and_keeps_strict_date_order(
    student_a,
    dashboard_course,
):
    for offset in range(10):
        AttendanceRecord.objects.create(
            student=student_a,
            course=dashboard_course,
            attended=1,
            total=2,
            percentage=50,
            recorded_on=TODAY - timedelta(days=offset),
        )
    feed = student_dashboard_data(student_a, TODAY, NOW)["activity_feed"]

    assert len(feed) == 8
    assert [item["date"] for item in feed] == sorted(
        (item["date"] for item in feed),
        reverse=True,
    )


@pytest.mark.django_db
def test_dashboard_is_student_scoped(client, student_a, student_b, dashboard_course):
    AssignmentSubmission.objects.create(
        student=student_b,
        course=dashboard_course,
        assignment_name="Student B private assignment",
        due_date=TODAY,
    )
    LmsActivity.objects.create(
        student=student_b,
        course=dashboard_course,
        login_count=91,
        resource_views=93,
        activity_date=TODAY,
    )
    client.force_login(student_a.user)

    with patch("riskapp.views.timezone.now", return_value=NOW):
        response = client.get(reverse("dashboard"))

    assert response.status_code == 200
    assert "Student B private assignment" not in response.content.decode()
    assert response.context["lms_summary"]["logins"] == 0
    assert response.context["lms_summary"]["views"] == 0


@pytest.mark.django_db
def test_dashboard_shows_data_freshness_notice_for_records_older_than_seven_days(
    client,
    student_a,
    dashboard_course,
):
    AttendanceRecord.objects.create(
        student=student_a,
        course=dashboard_course,
        attended=1,
        total=2,
        percentage=50,
        recorded_on=TODAY - timedelta(days=8),
    )
    LmsActivity.objects.create(
        student=student_a,
        course=dashboard_course,
        login_count=1,
        resource_views=1,
        activity_date=TODAY - timedelta(days=9),
    )
    client.force_login(student_a.user)

    with patch("riskapp.views.timezone.now", return_value=NOW):
        response = client.get(reverse("dashboard"))

    assert response.status_code == 200
    assert b"Some of your recorded information may be out of date" in response.content
    assert b"Latest attendance record: Dec 3, 2026" in response.content
    assert b"Latest LMS activity record: Dec 2, 2026" in response.content
