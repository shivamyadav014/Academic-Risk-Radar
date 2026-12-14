from datetime import date, timedelta
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.urls import reverse

from ingestion.models import AssignmentSubmission
from profiles.models import Course, FacultyMentor
from riskapp.assignment_tracker import calculate_summary, support_level, support_score
from riskapp.models import ExtensionRequest, Message, Notification, StudentAssignmentNote
from riskapp.services.bands import band

TODAY = date(2026, 11, 12)
TERM_START = date(2026, 7, 1)


@pytest.fixture(autouse=True)
def clear_assignment_tracker_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def make_assignment(db):
    sequence = 0

    def create(
        student,
        *,
        course_code='CSE101',
        title=None,
        due_date=None,
        submitted=False,
        submitted_on=None,
    ):
        nonlocal sequence
        sequence += 1
        course, _created = Course.objects.get_or_create(
            code=course_code,
            defaults={'name': course_code},
        )
        return AssignmentSubmission.objects.create(
            student=student,
            course=course,
            assignment_name=title or f'Assignment {sequence}',
            due_date=due_date,
            submitted=submitted,
            submitted_on=submitted_on,
        )

    return create


@pytest.mark.parametrize(
    ('score', 'expected'),
    [
        (0, 'low'),
        (34, 'low'),
        (35, 'moderate'),
        (64, 'moderate'),
        (65, 'high'),
        (100, 'high'),
    ],
)
def test_support_gauge_levels_at_boundaries(score, expected):
    assert support_level(score) == expected


def test_support_score_uses_overdue_count_and_submission_rate():
    assert support_score(2, 50.0) == 33
    assert support_score(0, None) == 0


@pytest.mark.django_db
def test_summary_calculates_term_rate_early_days_and_overdue_streak(student_a, make_assignment):
    records = [
        make_assignment(
            student_a,
            title='Early work',
            due_date=TODAY - timedelta(days=11),
            submitted=True,
            submitted_on=TODAY - timedelta(days=13),
        ),
        make_assignment(
            student_a,
            title='On-time work',
            due_date=TODAY - timedelta(days=9),
            submitted=True,
            submitted_on=TODAY - timedelta(days=9),
        ),
        make_assignment(student_a, title='Overdue one', due_date=TODAY - timedelta(days=1)),
        make_assignment(student_a, title='Overdue two', due_date=TODAY - timedelta(days=2)),
        make_assignment(
            student_a,
            title='Earlier term work',
            due_date=date(2024, 10, 2),
            submitted=True,
            submitted_on=date(2024, 9, 30),
        ),
    ]

    summary = calculate_summary(records, TODAY, TERM_START)

    assert summary['submission_rate'] == 50.0
    assert summary['submitted_count'] == 2
    assert summary['total_count'] == 4
    assert summary['overdue_count'] == 2
    assert summary['average_early_days'] == 2
    assert summary['overdue_streak'] == 2
    assert summary['support_score'] == 33
    assert summary['support_level'] == 'low'
    assert summary['course_rates'][0]['band'] == band(50)


@pytest.mark.django_db
def test_tracker_scopes_assignments_and_marks_older_term(client, student_a, student_b, make_assignment):
    make_assignment(student_a, title='My current work', due_date=TODAY + timedelta(days=2))
    make_assignment(student_a, title='Earlier term work', due_date=date(2024, 10, 2))
    make_assignment(student_b, title='Other student private work', due_date=TODAY + timedelta(days=1))
    client.force_login(student_a.user)

    with patch('riskapp.views_assignment_tracker.timezone.localdate', return_value=TODAY):
        response = client.get(reverse('student_assignments'))

    assert response.status_code == 200
    assert b'My current work' in response.content
    assert b'Earlier term' in response.content
    assert b'Other student private work' not in response.content
    assert response.context['summary']['total_count'] == 1


@pytest.mark.django_db
def test_anonymous_redirected_and_non_student_denied(client, non_student_user):
    assert client.get(reverse('student_assignments')).status_code == 302
    client.force_login(non_student_user)
    assert client.get(reverse('student_assignments')).status_code == 403


@pytest.mark.django_db
def test_student_cannot_read_or_write_another_students_note(
    client,
    student_a,
    student_b,
    make_assignment,
):
    assignment = make_assignment(student_b, title='Private assignment', due_date=TODAY)
    client.force_login(student_a.user)

    assert client.get(reverse('assignment_detail', args=(assignment.pk,))).status_code == 404
    assert client.post(reverse('assignment_note', args=(assignment.pk,)), {'text': 'Private note'}).status_code == 404
    assert not StudentAssignmentNote.objects.exists()


@pytest.mark.django_db
def test_student_can_save_and_read_own_assignment_note(client, student_a, make_assignment):
    assignment = make_assignment(student_a, title='My assignment', due_date=TODAY)
    client.force_login(student_a.user)

    saved = client.post(reverse('assignment_note', args=(assignment.pk,)), {'text': 'Ask about the rubric'})
    details = client.get(reverse('assignment_detail', args=(assignment.pk,)))

    assert saved.status_code == 200
    assert details.json()['note'] == 'Ask about the rubric'
    assert StudentAssignmentNote.objects.get(user=student_a.user, assignment=assignment).text == 'Ask about the rubric'


@pytest.mark.django_db
def test_filters_sorting_and_pagination_preserve_student_scope(
    client,
    student_a,
    student_b,
    make_assignment,
):
    for index in range(10):
        make_assignment(
            student_a,
            course_code='CSE101' if index < 9 else 'CSE202',
            title=f'Task {index:02}',
            due_date=TODAY + timedelta(days=index),
            submitted=index % 2 == 0,
            submitted_on=TODAY + timedelta(days=index - 1) if index % 2 == 0 else None,
        )
    make_assignment(student_b, title='Another account', due_date=TODAY)
    client.force_login(student_a.user)

    with patch('riskapp.views_assignment_tracker.timezone.localdate', return_value=TODAY):
        filtered = client.get(reverse('student_assignments'), {
            'status': 'upcoming',
            'course': 'CSE101',
            'q': 'Task',
            'sort': '-due',
        })
        second_page = client.get(reverse('student_assignments'), {'sort': 'assignment', 'page': 2})

    assert filtered.status_code == 200
    assert filtered.context['page_obj'].paginator.count == 4
    assert all(not row['record'].submitted for row in filtered.context['rows'])
    assert second_page.status_code == 200
    assert second_page.context['page_obj'].number == 2
    assert second_page.context['page_obj'].paginator.count == 10
    assert len(second_page.context['rows']) == 2
    assert 'page=1' in second_page.context['page_urls']['previous']
    assert b'aria-sort="descending"' in filtered.content


@pytest.mark.django_db
def test_extension_request_is_pending_and_visible_to_assigned_mentor(
    client,
    student_a,
    non_student_user,
    make_assignment,
):
    mentor = FacultyMentor.objects.create(
        user=non_student_user,
        name='Assigned mentor',
        email='mentor@example.test',
    )
    student_a.mentor = mentor
    student_a.save(update_fields=['mentor'])
    assignment = make_assignment(student_a, title='Unsubmitted work', due_date=TODAY)
    client.force_login(student_a.user)

    response = client.post(reverse('assignment_extension_request', args=(assignment.pk,)))

    request = ExtensionRequest.objects.get(student=student_a, assignment=assignment)
    message = Message.objects.get(recipient=non_student_user, category='support_flags')
    notification = Notification.objects.get(user=non_student_user, inbox_message=message)
    assert response.status_code == 201
    assert request.status == ExtensionRequest.STATUS_PENDING
    assert notification.kind == 'staff_update'
    assert 'Unsubmitted work' in message.body
