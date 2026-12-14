import pytest
from django.urls import reverse

from profiles.models import FacultyMentor


@pytest.mark.parametrize(
    ("name", "email", "expected_initials"),
    [
        ("Dr.", "faculty@example.test", "F"),
        ("Meera", "faculty@example.test", "M"),
    ],
)
def test_student_profile_uses_shared_mentor_initials(
    client,
    student_a,
    name,
    email,
    expected_initials,
):
    mentor = FacultyMentor.objects.create(
        name=name,
        email=email,
        department="Computer Science",
    )
    student_a.mentor = mentor
    student_a.save(update_fields=["mentor"])
    client.force_login(student_a.user)

    response = client.get(reverse("student_profile"))

    assert response.status_code == 200
    assert response.context["mentor_avatar_initials"] == expected_initials
    assert f">{response.context['mentor_avatar_initials']}</span>".encode() in response.content
    assert f'href="mailto:{email}"'.encode() in response.content
    assert b"Computer Science" in response.content


def test_student_profile_hides_empty_mentor_fields_and_email_link(
    client,
    student_a,
):
    mentor = FacultyMentor.objects.create(name="Prof.", email="", department="")
    student_a.mentor = mentor
    student_a.save(update_fields=["mentor"])
    client.force_login(student_a.user)

    response = client.get(reverse("student_profile"))

    assert response.status_code == 200
    assert response.context["mentor_avatar_initials"] == "?"
    assert b'href="mailto:"' not in response.content
    assert b"Faculty mentor" in response.content
    assert b"View mentoring details" in response.content


def test_student_profile_deduplicates_programme_and_department(
    client,
    student_a,
):
    student_a.programme = "B.Tech CSE"
    student_a.department = "CSE"
    student_a.save(update_fields=["programme", "department"])
    client.force_login(student_a.user)

    response = client.get(reverse("student_profile"))

    assert response.status_code == 200
    assert response.context["profile_programme"] == "B.Tech"
    assert response.context["profile_department"] == "CSE"
    assert b"B.Tech CSE" not in response.content
    assert b"<dt>Programme</dt><dd>B.Tech</dd>" in response.content
    assert b"<dt>Department</dt><dd>CSE</dd>" in response.content
    assert b"Support indicators" not in response.content
    assert b"My risk analysis" in response.content


def test_student_profile_shows_identical_programme_and_department_once(
    client,
    student_a,
):
    student_a.programme = "CSE"
    student_a.department = "CSE"
    student_a.save(update_fields=["programme", "department"])
    client.force_login(student_a.user)

    response = client.get(reverse("student_profile"))

    assert response.status_code == 200
    assert response.context["profile_programme"] == "CSE"
    assert response.context["profile_department"] == ""
    assert b"<dt>Department</dt>" not in response.content


def test_student_cannot_see_another_students_profile_data(
    client,
    student_a,
    student_b,
):
    student_a.name = "Visible Student A"
    student_a.save(update_fields=["name"])
    student_b.name = "Private Student B"
    student_b.programme = "Private Programme"
    student_b.department = "Private Department"
    student_b.save(update_fields=["name", "programme", "department"])
    client.force_login(student_a.user)

    response = client.get(reverse("student_profile"))

    assert response.status_code == 200
    assert b"Visible Student A" in response.content
    assert b"Private Student B" not in response.content
    assert b"Private Programme" not in response.content
    assert b"Private Department" not in response.content
