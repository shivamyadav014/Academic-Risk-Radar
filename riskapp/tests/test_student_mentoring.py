from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from interventions.models import Intervention, MentorChatRequest
from interventions.services import (
    cancel_mentor_chat_request,
    create_mentor_chat_request,
    remind_mentor_chat_request,
)
from profiles.models import FacultyMentor, Institution
from riskapp.models import Message, Notification
from riskapp.my_progress import my_progress_page_data
from riskapp.student_mentoring import mentor_initials, mentoring_page_data

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata"))


@pytest.fixture(autouse=True)
def clear_mentoring_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def mentoring_context(db, student_a, student_b, non_student_user):
    institution = Institution.objects.create(name="Mentoring Test Institution")
    mentor = FacultyMentor.objects.create(
        user=non_student_user,
        name="Dr. Meera Iyer",
        email="mentor@example.test",
        department="CSE",
        institution=institution,
    )
    non_student_user.profile.institution = institution
    non_student_user.profile.save(update_fields=["institution"])
    for student in (student_a, student_b):
        student.institution = institution
        student.mentor = mentor
        student.save(update_fields=["institution", "mentor"])
        student.user.profile.institution = institution
        student.user.profile.save(update_fields=["institution"])
    return {
        "institution": institution,
        "mentor": mentor,
        "student_a": student_a,
        "student_b": student_b,
        "mentor_user": non_student_user,
    }


def _create_request(context, student=None, **values):
    student = student or context["student_a"]
    return MentorChatRequest.objects.create(
        student=student,
        mentor=context["mentor"],
        institution=context["institution"],
        **values,
    )


@pytest.mark.parametrize(
    ("name", "email", "expected"),
    [
        ("", "mentor@example.test", "M"),
        ("Dr.", "mentor@example.test", "M"),
        ("  Dr.   Meera   Iyer  ", "", "MI"),
        ("Arun", "", "A"),
        ("Élodie 梁", "", "É梁"),
    ],
)
def test_mentor_initials_handles_empty_titles_spacing_single_names_and_unicode(
    name,
    email,
    expected,
):
    assert mentor_initials(name, email) == expected


def test_mentor_initials_uses_question_mark_when_name_and_email_are_empty():
    assert mentor_initials("   ", "") == "?"


@pytest.mark.parametrize(
    ("status", "label"),
    [
        (MentorChatRequest.STATUS_REQUESTED, "Requested"),
        (MentorChatRequest.STATUS_ACCEPTED, "Accepted"),
    ],
)
def test_status_card_is_present_only_for_an_open_request(
    client,
    student_a,
    mentoring_context,
    status,
    label,
):
    client.force_login(student_a.user)
    response = client.get(reverse("student_mentoring"))
    assert response.status_code == 200
    assert response.context["open_request"] is None
    assert b"Request a session" in response.content
    assert b"Your mentoring request" not in response.content

    _create_request(
        mentoring_context,
        message="Please help me plan my assignments.",
        reason="assignments",
        preferred_time="afternoon",
        status=status,
        created_at=timezone.now() - timedelta(days=8),
    )
    cache.clear()
    response = client.get(reverse("student_mentoring"))
    assert response.status_code == 200
    request_data = response.context["open_request"]
    assert b"Your mentoring request" in response.content
    assert b"Request a session" not in response.content
    requested_on = request_data["created_local"]
    requested_date_iso = requested_on.date().isoformat()
    requested_date_text = f"{requested_on:%B} {requested_on.day}, {requested_on.year}"
    assert b"Requested on" in response.content
    assert f'datetime="{requested_date_iso}"'.encode() in response.content
    assert requested_date_text.encode() in response.content
    assert label.encode() in response.content
    assert request_data["status_label"] == label
    assert request_data["waiting_days"] == 8
    assert request_data["show_waiting_notice"] is True
    assert b"Your mentor has not replied yet." in response.content
    assert b"Please help me plan my assignments." in response.content
    assert b"Assignments" in response.content
    assert b"Afternoon" in response.content
    assert b"Dr. Meera Iyer" in response.content
    assert b"Send reminder" in response.content
    assert b"Cancel request" in response.content
    assert b'id="mentoring-cancel-dialog"' in response.content
    assert b"Confirm cancellation" in response.content


@pytest.mark.parametrize(
    ("days_open", "expected"),
    [(6, False), (7, True)],
)
def test_reminder_button_and_waiting_notice_start_after_seven_days(
    client,
    student_a,
    days_open,
    expected,
    mentoring_context,
):
    client.force_login(student_a.user)
    chat_request = _create_request(
        mentoring_context,
        created_at=NOW - timedelta(days=days_open),
    )
    cache.clear()
    data = mentoring_page_data(mentoring_context["student_a"], now=NOW)
    response = client.get(reverse("student_mentoring"))

    assert data["open_request"]["show_waiting_notice"] is expected
    assert data["open_request"]["waiting_days"] == days_open
    assert data["open_request"]["can_remind"] is expected
    assert (b"Send reminder" in response.content) is expected
    assert (b"Your mentor has not replied yet." in response.content) is expected
    assert chat_request.status == MentorChatRequest.STATUS_REQUESTED


def test_reminder_button_respects_the_48_hour_page_limit(
    client,
    student_a,
    mentoring_context,
):
    chat_request = _create_request(
        mentoring_context,
        created_at=NOW - timedelta(days=8),
        last_reminded_at=NOW - timedelta(hours=24),
    )
    client.force_login(student_a.user)

    with patch("riskapp.student_mentoring.timezone.now", return_value=NOW):
        response = client.get(reverse("student_mentoring"))

    assert response.status_code == 200
    assert response.context["open_request"]["can_remind"] is False
    assert b"Send reminder" in response.content
    assert b"disabled" in response.content
    assert b"Another reminder is available after" in response.content
    assert chat_request.status == MentorChatRequest.STATUS_REQUESTED


def test_reminder_cannot_be_sent_before_request_is_seven_days_old(mentoring_context):
    chat_request = _create_request(
        mentoring_context,
        created_at=NOW - timedelta(days=6),
    )

    with pytest.raises(ValidationError, match="7 days"):
        remind_mentor_chat_request(chat_request, now=NOW)


def test_reminder_rate_limit_is_enforced_server_side(mentoring_context):
    chat_request, created = create_mentor_chat_request(
        mentoring_context["student_a"],
        message="Could we talk?",
    )
    assert created is True
    chat_request.created_at = NOW - timedelta(days=8)
    chat_request.save(update_fields=["created_at"])

    remind_mentor_chat_request(chat_request, now=NOW)
    chat_request.refresh_from_db()
    assert chat_request.last_reminded_at == NOW
    with pytest.raises(ValidationError, match="48 hours"):
        remind_mentor_chat_request(chat_request, now=NOW + timedelta(hours=47))
    remind_mentor_chat_request(chat_request, now=NOW + timedelta(hours=48))
    chat_request.refresh_from_db()
    assert chat_request.last_reminded_at == NOW + timedelta(hours=48)
    assert (
        Notification.objects.filter(
            user=mentoring_context["mentor_user"],
            kind="mentor_chat_request",
            mentor_chat_request=chat_request,
        ).count()
        == 1
    )


def test_cancel_marks_request_cancelled_and_notifies_mentor(mentoring_context):
    chat_request = _create_request(mentoring_context, message="Please contact me.")

    cancel_mentor_chat_request(chat_request, now=NOW)

    chat_request.refresh_from_db()
    assert chat_request.status == MentorChatRequest.STATUS_CANCELLED
    assert chat_request.resolved_at == NOW
    notification = Notification.objects.get(
        user=mentoring_context["mentor_user"],
        kind="staff_update",
    )
    assert "cancelled" in notification.title.lower()
    assert notification.inbox_message.recipient == mentoring_context["mentor_user"]
    assert notification.inbox_message.category == "help_requests"


def test_mentor_can_close_request_and_student_can_request_again(
    client,
    student_a,
    mentoring_context,
):
    chat_request = _create_request(mentoring_context, message="Please contact me.")
    client.force_login(mentoring_context["mentor_user"])

    response = client.get(reverse("mentor_sessions"))
    assert response.status_code == 200
    assert b"Close request" in response.content

    response = client.post(
        reverse("mentor_close_session_request", args=[chat_request.pk]),
    )

    assert response.status_code == 302
    assert response.url == reverse("mentor_sessions")
    chat_request.refresh_from_db()
    assert chat_request.status == MentorChatRequest.STATUS_CLOSED
    assert chat_request.resolved_at is not None

    closure_message = Message.objects.get(
        recipient=student_a.user, subject='Your mentoring request was closed',
    )
    assert Notification.objects.filter(
        user=student_a.user, kind='mentor_message', inbox_message=closure_message,
    ).exists()

    client.force_login(student_a.user)
    inbox_response = client.get(reverse('inbox_detail', args=[closure_message.pk]))
    assert b'You can request another conversation' in inbox_response.content
    response = client.get(reverse("student_mentoring"))
    assert response.status_code == 200
    assert response.context["open_request"] is None
    assert b"Request a session" in response.content

    response = client.post(
        reverse("student_mentoring_request"),
        {"message": "I still need a session."},
    )
    assert response.status_code == 302
    assert MentorChatRequest.objects.filter(
        student=student_a,
        status=MentorChatRequest.STATUS_REQUESTED,
    ).exclude(pk=chat_request.pk).exists()


def test_student_cannot_close_a_mentor_session_request(
    client,
    student_a,
    mentoring_context,
):
    chat_request = _create_request(mentoring_context)
    client.force_login(student_a.user)

    response = client.post(
        reverse("mentor_close_session_request", args=[chat_request.pk]),
    )

    assert response.status_code == 403
    chat_request.refresh_from_db()
    assert chat_request.status == MentorChatRequest.STATUS_REQUESTED


def test_student_can_update_open_note_without_creating_a_second_request(
    client,
    student_a,
    mentoring_context,
):
    chat_request = _create_request(mentoring_context, message="Earlier note")
    client.force_login(student_a.user)

    response = client.get(reverse("student_mentoring"))
    assert b"You already have an open request from" in response.content

    response = client.post(
        reverse("student_mentoring_request"),
        {"reason": "", "preferred_time": "", "message": "A second request"},
        HTTP_ACCEPT="application/json",
    )
    assert response.status_code == 409
    assert "You already have an open request from" in response.json()["message"]
    chat_request.refresh_from_db()
    assert chat_request.message == "Earlier note"
    assert MentorChatRequest.objects.filter(student=student_a).count() == 1

    response = client.post(
        reverse("student_mentoring_note", args=[chat_request.pk]),
        {"message": "Updated note"},
        HTTP_ACCEPT="application/json",
    )
    assert response.status_code == 200
    assert response.json()["ok"] is True
    chat_request.refresh_from_db()
    assert chat_request.message == "Updated note"
    assert MentorChatRequest.objects.filter(student=student_a).count() == 1


@pytest.mark.parametrize(
    ("payload", "expected_error"),
    [
        ({"reason": "invalid", "preferred_time": "", "message": ""}, "valid reason"),
        ({"reason": "", "preferred_time": "midnight", "message": ""}, "valid preferred time"),
        ({"reason": "", "preferred_time": "", "message": "x" * 501}, "500 characters"),
    ],
)
def test_request_form_validates_reason_time_and_note_length(
    client,
    student_a,
    mentoring_context,
    payload,
    expected_error,
):
    client.force_login(student_a.user)
    response = client.post(
        reverse("student_mentoring_request"),
        payload,
        HTTP_ACCEPT="application/json",
    )
    assert response.status_code == 400
    assert expected_error in response.json()["message"]
    assert MentorChatRequest.objects.filter(student=student_a).count() == 0


def test_request_form_saves_reason_and_time_for_mentor_and_inbox(
    client,
    student_a,
    mentoring_context,
):
    client.force_login(student_a.user)
    response = client.post(
        reverse("student_mentoring_request"),
        {
            "reason": "assessments",
            "preferred_time": "evening",
            "message": "I would like to discuss my recent assessment.",
        },
        HTTP_ACCEPT="application/json",
    )
    assert response.status_code == 200
    chat_request = MentorChatRequest.objects.get(student=student_a)
    assert chat_request.reason == "assessments"
    assert chat_request.preferred_time == "evening"

    inbox_message = Message.objects.get(
        recipient=mentoring_context["mentor_user"],
        category="help_requests",
        related_object_id=str(chat_request.pk),
        parent_message__isnull=True,
    )
    assert "Reason: Assessments" in inbox_message.body
    assert "Preferred time: Evening" in inbox_message.body

    client.force_login(mentoring_context["mentor_user"])
    response = client.get(reverse("mentor_sessions"))
    assert response.status_code == 200
    assert b"Reason: Assessments" in response.content
    assert b"Preferred time: Evening" in response.content


def test_sessions_are_split_and_private_intervention_notes_are_not_rendered(
    client,
    student_a,
    mentoring_context,
):
    upcoming_due = NOW + timedelta(days=4)
    past_due = NOW - timedelta(days=3)
    Intervention.objects.create(
        student=student_a,
        mentor=mentoring_context["mentor"],
        summary="Review upcoming assignment.",
        action_type="mentoring",
        status=Intervention.STATUS_FOLLOW_UP,
        intervention_date=NOW.date(),
        follow_up_due_at=upcoming_due,
    )
    Intervention.objects.create(
        student=student_a,
        mentor=mentoring_context["mentor"],
        summary="Discussed attendance options.",
        identified_issue="PRIVATE_MENTOR_NOTE",
        outcome="PRIVATE_OUTCOME",
        action_type="attendance_support",
        status=Intervention.STATUS_COMPLETED,
        intervention_date=past_due.date(),
        follow_up_due_at=past_due,
    )

    data = mentoring_page_data(student_a, now=NOW)
    assert data["next_session_days"] == 4
    assert data["next_session"]["type_label"] == "Mentoring session"
    assert data["upcoming_sessions"][0]["summary"] == "Review upcoming assignment."
    assert data["past_sessions"][0]["type_label"] == "Attendance support"

    client.force_login(student_a.user)
    response = client.get(reverse("student_mentoring"))
    assert b"PRIVATE_MENTOR_NOTE" not in response.content
    assert b"PRIVATE_OUTCOME" not in response.content
    assert b"Discussed attendance options." in response.content
    assert b"Next session in 4 days" in response.content
    assert b"Follow-up by" in response.content
    assert b'data-session-mentor="Dr. Meera Iyer"' in response.content
    assert b'data-session-type="Attendance support"' in response.content
    assert b"data-session-follow-up=" in response.content


def test_past_sessions_label_follow_up_by_completion_state(
    client,
    student_a,
    mentoring_context,
):
    due_at = NOW - timedelta(days=4)
    completed_at = NOW - timedelta(days=1)
    Intervention.objects.create(
        student=student_a,
        mentor=mentoring_context["mentor"],
        summary="Follow-up still pending.",
        status=Intervention.STATUS_FOLLOW_UP,
        intervention_date=NOW.date() - timedelta(days=10),
        follow_up_due_at=due_at,
    )
    Intervention.objects.create(
        student=student_a,
        mentor=mentoring_context["mentor"],
        summary="Follow-up completed.",
        status=Intervention.STATUS_COMPLETED,
        intervention_date=NOW.date() - timedelta(days=11),
        follow_up_due_at=due_at,
        followed_up_at=completed_at,
    )
    client.force_login(student_a.user)

    response = client.get(reverse("student_mentoring"))

    assert response.status_code == 200
    assert response.content.count(b"Follow-up by") == 2
    assert response.content.count(b"Follow-up done on") == 2
    assert b'data-session-follow-up-label="Follow-up done on"' in response.content
    assert b"December 9, 2026" in response.content


def test_sessions_on_same_date_sort_by_created_at_descending(
    client,
    student_a,
    mentoring_context,
):
    session_date = NOW.date() - timedelta(days=2)
    first = Intervention.objects.create(
        student=student_a,
        mentor=mentoring_context["mentor"],
        summary="Created first.",
        status=Intervention.STATUS_COMPLETED,
        intervention_date=session_date,
        created_at=NOW - timedelta(hours=2),
    )
    second = Intervention.objects.create(
        student=student_a,
        mentor=mentoring_context["mentor"],
        summary="Created second.",
        status=Intervention.STATUS_COMPLETED,
        intervention_date=session_date,
        created_at=NOW - timedelta(hours=1),
    )
    third = Intervention.objects.create(
        student=student_a,
        mentor=mentoring_context["mentor"],
        summary="Created third.",
        status=Intervention.STATUS_COMPLETED,
        intervention_date=session_date,
        created_at=NOW - timedelta(hours=3),
    )
    client.force_login(student_a.user)

    first_response = client.get(reverse("student_mentoring"))
    second_response = client.get(reverse("student_mentoring"))

    expected_order = [
        second.pk,
        first.pk,
        third.pk,
    ]
    assert first_response.status_code == 200
    assert second_response.status_code == 200
    assert [row["id"] for row in first_response.context["past_sessions"]] == expected_order
    assert [row["id"] for row in second_response.context["past_sessions"]] == expected_order


def test_my_progress_and_mentoring_use_the_same_intervention_dates(
    client,
    student_a,
    mentoring_context,
):
    intervention = Intervention.objects.create(
        student=student_a,
        mentor=mentoring_context["mentor"],
        summary="Session date alignment check.",
        action_type="mentoring",
        status=Intervention.STATUS_FOLLOW_UP,
        intervention_date=NOW.date() - timedelta(days=30),
        created_at=NOW - timedelta(days=29),
        follow_up_due_at=NOW + timedelta(days=2),
    )

    mentoring_data = mentoring_page_data(student_a, now=NOW)
    progress_data = my_progress_page_data(
        student_a,
        today=NOW.date(),
        now=NOW,
    )
    mentoring_dates = {
        row["id"]: row["date"] for row in mentoring_data["upcoming_sessions"] + mentoring_data["past_sessions"]
    }
    progress_dates = {row["id"]: row["date"] for row in progress_data["checkins"]}

    assert mentoring_dates == progress_dates
    assert mentoring_dates[intervention.pk] == intervention.intervention_date
    assert mentoring_data["upcoming_sessions"][0]["follow_up_date"] == intervention.follow_up_due_at
    client.force_login(student_a.user)
    mentoring_response = client.get(reverse("student_mentoring"))
    progress_response = client.get(reverse("student_progress"))
    date_attribute = f'datetime="{intervention.intervention_date.isoformat()}"'.encode()
    assert date_attribute in mentoring_response.content
    assert date_attribute in progress_response.content


def test_student_cannot_read_cancel_or_remind_another_students_request(
    client,
    student_a,
    mentoring_context,
):
    other_request = _create_request(
        mentoring_context,
        student=mentoring_context["student_b"],
        message="Private note from another student",
    )
    client.force_login(student_a.user)

    page = client.get(reverse("student_mentoring"))
    assert page.status_code == 200
    assert b"Private note from another student" not in page.content
    cancel_response = client.post(
        reverse("student_mentoring_cancel", args=[other_request.pk]),
    )
    reminder_response = client.post(
        reverse("student_mentoring_reminder", args=[other_request.pk]),
    )
    assert cancel_response.status_code == 404
    assert reminder_response.status_code == 404
    other_request.refresh_from_db()
    assert other_request.status == MentorChatRequest.STATUS_REQUESTED


def test_page_data_does_not_issue_one_query_per_session(
    student_a,
    mentoring_context,
):
    for index in range(20):
        Intervention.objects.create(
            student=student_a,
            mentor=mentoring_context["mentor"],
            summary=f"Session summary {index}",
            action_type="mentoring",
            status=Intervention.STATUS_COMPLETED,
            intervention_date=NOW.date() - timedelta(days=index + 1),
        )
    student = type(student_a).objects.select_related("mentor").get(pk=student_a.pk)
    with CaptureQueriesContext(connection) as queries:
        mentoring_page_data(student, now=NOW)
    assert len(queries) == 2
