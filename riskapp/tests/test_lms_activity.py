from datetime import date, timedelta
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.urls import reverse

from ingestion.models import LmsActivity
from profiles.models import Course
from riskapp.lms_activity import (
    calculate_summary,
    engagement_level,
    invalidate_summary_for_user,
    summary_for_student,
)

TODAY = date(2026, 12, 8)
TERM_START = date(2026, 7, 1)


@pytest.fixture(autouse=True)
def clear_lms_activity_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def make_lms_activity(db):
    def create(
        student,
        *,
        course_code="CSE101",
        course_name=None,
        activity_date=TODAY,
        logins=0,
        views=0,
    ):
        course, _created = Course.objects.get_or_create(
            code=course_code,
            defaults={"name": course_name or course_code},
        )
        return LmsActivity.objects.create(
            student=student,
            course=course,
            activity_date=activity_date,
            login_count=logins,
            resource_views=views,
        )

    return create


@pytest.mark.parametrize(
    ("score", "expected"),
    [
        (0, "quiet"),
        (34, "quiet"),
        (35, "steady"),
        (64, "steady"),
        (65, "strong"),
        (100, "strong"),
    ],
)
def test_engagement_level_boundaries(score, expected):
    assert engagement_level(score) == expected


def test_engagement_score_averages_recency_and_frequency():
    rows = [
        {
            "course__code": "CSE101",
            "course__name": "Data Structures",
            "activity_date": TODAY - timedelta(days=days_ago),
            "login_count": 1,
            "resource_views": 0,
        }
        for days_ago in range(21, 28)
    ]

    summary = calculate_summary(rows, TODAY, TERM_START)

    assert summary["recency_score"] == 0
    assert summary["frequency_score"] == 58
    assert summary["engagement_score"] == 29


def test_recent_engagement_explains_why_older_term_activity_does_not_raise_score():
    rows = [
        {
            "course__code": "CSE101",
            "course__name": "Data Structures",
            "activity_date": TODAY - timedelta(days=35),
            "login_count": 1,
            "resource_views": 1,
        }
    ]

    summary = calculate_summary(rows, TODAY, TERM_START)

    assert summary["engagement_score"] == 0
    assert "last 28 days" in summary["engagement_explanation"]
    assert "zero after 21 days" in summary["engagement_explanation"]


@pytest.mark.django_db
def test_activity_calendar_starts_in_january_and_includes_prior_term_rows(
    student_a,
    make_lms_activity,
):
    prior_term_day = TERM_START - timedelta(days=1)
    make_lms_activity(student_a, activity_date=prior_term_day, logins=2, views=1)
    make_lms_activity(student_a, activity_date=TODAY, logins=4, views=1)

    summary = summary_for_student(student_a, TODAY, TERM_START)
    weeks = summary["calendar_weeks"]
    days = [day for week in weeks for day in week["days"] if not day["empty"]]
    prior_term_activity = next(day for day in days if day["date"] == prior_term_day)
    year_start = date(TODAY.year, 1, 1)
    first_week = year_start - timedelta(days=year_start.weekday())
    current_week = TODAY - timedelta(days=TODAY.weekday())

    assert len(weeks) == ((current_week - first_week).days // 7) + 1
    assert len(days) == (TODAY - year_start).days + 1
    assert days[0]["date"] == year_start
    assert prior_term_activity["logins"] == 2
    assert prior_term_activity["views"] == 1
    assert prior_term_activity["intensity"] == 2
    assert summary["logins"] == 4
    assert summary["views"] == 1


@pytest.mark.django_db
def test_summary_counts_active_days_once_and_ignores_zero_rows(student_a, make_lms_activity):
    make_lms_activity(student_a, activity_date=TODAY, course_code="CSE101", logins=1)
    make_lms_activity(student_a, activity_date=TODAY, course_code="MTH101", views=2)
    make_lms_activity(
        student_a,
        activity_date=TODAY - timedelta(days=1),
        course_code="CSE101",
        logins=0,
        views=0,
    )
    make_lms_activity(
        student_a,
        activity_date=TODAY - timedelta(days=29),
        course_code="CSE101",
        logins=3,
    )

    summary = summary_for_student(student_a, TODAY, TERM_START)

    assert summary["active_days_28"] == 1
    assert summary["logins"] == 4
    assert summary["views"] == 2
    assert summary["days_since_last_activity"] == 0


@pytest.mark.django_db
def test_summary_cache_is_invalidated_after_lms_records_change(student_a, make_lms_activity):
    record = make_lms_activity(student_a, logins=1)
    assert summary_for_student(student_a, TODAY, TERM_START)["logins"] == 1

    record.login_count = 8
    record.save(update_fields=["login_count"])
    invalidate_summary_for_user(
        student_a.user_id,
        today=TODAY,
        term_start=TERM_START,
    )

    assert summary_for_student(student_a, TODAY, TERM_START)["logins"] == 8


@pytest.mark.django_db
def test_calendar_reflects_new_activity_after_an_empty_summary(student_a, make_lms_activity):
    empty = summary_for_student(student_a, TODAY, TERM_START)
    assert empty["logins"] == 0

    make_lms_activity(student_a, activity_date=TODAY, logins=4, views=3)
    summary = summary_for_student(student_a, TODAY, TERM_START)
    day = next(
        day for week in summary["calendar_weeks"] for day in week["days"]
        if not day["empty"] and day["date"] == TODAY
    )
    assert (day["logins"], day["views"]) == (4, 3)


@pytest.mark.django_db
def test_earlier_term_rows_are_excluded_from_summary_but_remain_in_table(
    client,
    student_a,
    make_lms_activity,
):
    make_lms_activity(
        student_a,
        activity_date=date(2024, 10, 6),
        logins=50,
        views=90,
    )

    summary = summary_for_student(student_a, TODAY, TERM_START)

    assert summary["logins"] == 0
    assert summary["views"] == 0
    assert summary["active_days_28"] == 0
    assert summary["latest_record_date"] is None
    client.force_login(student_a.user)
    with patch("riskapp.views_lms_activity.timezone.localdate", return_value=TODAY):
        response = client.get(reverse("student_lms"))
    assert response.status_code == 200
    assert b"Earlier term" in response.content
    assert response.context["page_obj"].paginator.count == 1


@pytest.mark.django_db
def test_days_since_last_activity_uses_frozen_server_date(client, student_a, make_lms_activity):
    make_lms_activity(student_a, activity_date=TODAY - timedelta(days=5), views=1)
    make_lms_activity(student_a, activity_date=TODAY - timedelta(days=2), logins=0, views=0)
    client.force_login(student_a.user)

    with patch("riskapp.views_lms_activity.timezone.localdate", return_value=TODAY):
        response = client.get(reverse("student_lms"))

    assert response.status_code == 200
    assert response.context["summary"]["days_since_last_activity"] == 5
    assert b"This recent-activity measure combines" in response.content


@pytest.mark.django_db
def test_student_only_sees_own_lms_records(client, student_a, student_b, make_lms_activity):
    make_lms_activity(student_a, course_code="CSE101", course_name="Data Structures", logins=2)
    make_lms_activity(student_b, course_code="PRIVATE202", views=99)
    client.force_login(student_a.user)

    with patch("riskapp.views_lms_activity.timezone.localdate", return_value=TODAY):
        response = client.get(reverse("student_lms"))

    assert response.status_code == 200
    assert b"CSE101" in response.content
    assert b"Data Structures" in response.content
    assert b"{{ row.record.course.name" not in response.content
    assert b"PRIVATE202" not in response.content
    assert response.context["summary"]["views"] == 0


@pytest.mark.django_db
def test_filters_sorting_and_pagination_preserve_student_scope(
    client,
    student_a,
    student_b,
    make_lms_activity,
):
    for index in range(12):
        make_lms_activity(
            student_a,
            course_code="CSE101",
            activity_date=TODAY - timedelta(days=index),
            logins=index,
            views=index % 2,
        )
    make_lms_activity(student_b, course_code="CSE101", logins=999)
    client.force_login(student_a.user)

    with patch("riskapp.views_lms_activity.timezone.localdate", return_value=TODAY):
        response = client.get(
            reverse("student_lms"),
            {
                "course": "CSE101",
                "range": "all",
                "q": "CSE",
                "sort": "-logins",
                "page": 2,
            },
        )

    assert response.status_code == 200
    assert response.context["page_obj"].paginator.count == 12
    assert response.context["page_obj"].number == 2
    assert [row["record"].login_count for row in response.context["table_rows"]] == [1, 0]
    assert b'aria-sort="descending"' in response.content
    assert b"999" not in response.content


@pytest.mark.django_db
def test_date_filter_and_student_role_access(client, student_a, non_student_user, make_lms_activity):
    make_lms_activity(student_a, activity_date=TODAY, logins=1)
    make_lms_activity(student_a, activity_date=TODAY - timedelta(days=2), views=2)

    assert client.get(reverse("student_lms")).status_code == 302
    client.force_login(non_student_user)
    assert client.get(reverse("student_lms")).status_code == 403
    client.force_login(student_a.user)

    with patch("riskapp.views_lms_activity.timezone.localdate", return_value=TODAY):
        response = client.get(reverse("student_lms"), {"date": TODAY.isoformat()})

    assert response.status_code == 200
    assert response.context["page_obj"].paginator.count == 1
