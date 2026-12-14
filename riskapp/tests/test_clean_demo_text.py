import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command

from interventions.models import Intervention
from profiles.models import FacultyMentor


def test_clean_demo_text_dry_run_excludes_emails_without_changing_data(
    db,
    student_a,
    capsys,
):
    mentor = FacultyMentor.objects.create(
        name="Demo Mentor",
        email="mentor.demo@example.com",
    )
    user = get_user_model().objects.create_user(
        username="demo-email-user",
        email="mentor.demo@example.com",
    )
    intervention = Intervention.objects.create(
        student=student_a,
        mentor=mentor,
        summary="hi",
    )

    call_command("clean_demo_text", "--dry-run")

    output = capsys.readouterr().out
    assert f"interventions.Intervention.summary id={intervention.pk}" in output
    assert "profiles.FacultyMentor.email" not in output
    assert "auth.User.email" not in output
    assert "mentor.demo@example.com" not in output
    intervention.refresh_from_db()
    mentor.refresh_from_db()
    user.refresh_from_db()
    assert intervention.summary == "hi"
    assert mentor.email == "mentor.demo@example.com"
    assert user.email == "mentor.demo@example.com"


def test_clean_demo_text_includes_emails_only_when_requested(
    db,
    capsys,
):
    mentor = FacultyMentor.objects.create(
        name="Demo Mentor",
        email="mentor.demo@example.com",
    )
    user = get_user_model().objects.create_user(
        username="demo-email-user",
        email="mentor.demo@example.com",
    )

    call_command("clean_demo_text", "--dry-run", "--include-emails")

    output = capsys.readouterr().out
    assert f"profiles.FacultyMentor.email id={mentor.pk}" in output
    assert f"auth.User.email id={user.pk}" in output


def test_clean_demo_text_refuses_apply_without_backup_acknowledgement(
    db,
    student_a,
):
    mentor = FacultyMentor.objects.create(
        name="Demo Mentor",
        email="mentor.demo@example.com",
    )
    intervention = Intervention.objects.create(
        student=student_a,
        mentor=mentor,
        summary="hi",
    )

    with pytest.raises(CommandError, match="--apply requires --i-have-a-backup"):
        call_command("clean_demo_text", "--apply", "--include-emails")

    intervention.refresh_from_db()
    mentor.refresh_from_db()
    assert intervention.summary == "hi"
    assert mentor.email == "mentor.demo@example.com"
