from datetime import date, timedelta

import pytest
from django.contrib.auth import get_user_model

from governance.permissions import ensure_groups
from ingestion.models import AssessmentRecord
from profiles.models import Course, Student, UserProfile


def _create_user_with_role(username, role):
    user = get_user_model().objects.create_user(
        username=username,
        password='test-password',
    )
    UserProfile.objects.create(user=user, role=role)
    user.groups.add(ensure_groups()[role])
    return user


@pytest.fixture
def student_a(db):
    user = _create_user_with_role('assessment-student-a', 'student')
    return Student.objects.create(
        student_id='ASSESSMENT-A',
        name='Assessment Student A',
        email='assessment-a@example.test',
        user=user,
    )


@pytest.fixture
def student_b(db):
    user = _create_user_with_role('assessment-student-b', 'student')
    return Student.objects.create(
        student_id='ASSESSMENT-B',
        name='Assessment Student B',
        email='assessment-b@example.test',
        user=user,
    )


@pytest.fixture
def non_student_user(db):
    return _create_user_with_role('assessment-mentor', 'mentor')


@pytest.fixture
def make_assessment(db):
    sequence = 0

    def create(
        student,
        course_code,
        score,
        *,
        max_score=100,
        assessment_name=None,
        recorded_on=None,
        course_name=None,
    ):
        nonlocal sequence
        sequence += 1
        course, _created = Course.objects.get_or_create(
            code=course_code,
            defaults={'name': course_name or course_code},
        )
        return AssessmentRecord.objects.create(
            student=student,
            course=course,
            assessment_name=assessment_name or f'Assessment {sequence}',
            score=score,
            max_score=max_score,
            recorded_on=recorded_on or date(2026, 8, 1) + timedelta(days=sequence - 1),
        )

    return create
