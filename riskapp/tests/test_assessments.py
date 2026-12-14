from datetime import date

import pytest
from django.urls import reverse

from ingestion.models import AttendanceRecord
from profiles.models import Course
from riskapp.attendance_logic import band as attendance_band
from riskapp.services import assessment_logic as logic
from riskapp.services.bands import (
    BLUE_MIN,
    GREEN_MIN,
    ORANGE_MIN,
    PERCENT_MAX,
    PERCENT_MIN,
    band,
)
from riskapp.views_student_assessments import assessment_rows_for

TERM_START = date(2026, 7, 1)


@pytest.mark.parametrize(
    ('percentage', 'expected'),
    [
        (100, 'ok'),
        (76.0, 'ok'),
        (75.9, 'mid'),
        (66.0, 'mid'),
        (65.9, 'warn'),
        (56.0, 'warn'),
        (55.9, 'low'),
        (0, 'low'),
    ],
)
def test_band_boundaries(percentage, expected):
    assert band(percentage) == expected


def test_band_uses_exact_unrounded_percentage():
    assert logic.percent(75.95, 100) == 75.95
    assert band(logic.percent(75.95, 100)) == 'mid'


@pytest.mark.parametrize('percentage', [75.9, 76.0, 55.9])
def test_attendance_and_assessments_share_band_source(percentage):
    assert attendance_band(percentage) == band(percentage)


def test_percent_and_zero_maximum():
    assert logic.percent(34, 100) == 34.0
    assert logic.percent(5, 0) == 0.0


def test_split_term_keeps_older_rows_out_of_current():
    rows = [
        {
            'course_code': 'CSE101',
            'course_name': 'Computer Science',
            'title': 'Earlier quiz',
            'score': 64,
            'max_score': 100,
            'published_on': date(2024, 10, 2),
        },
        {
            'course_code': 'CSE101',
            'course_name': 'Computer Science',
            'title': 'Current quiz',
            'score': 80,
            'max_score': 100,
            'published_on': date(2026, 8, 20),
        },
    ]

    current, older = logic.split_term(rows, TERM_START)

    assert [row['title'] for row in current] == ['Current quiz']
    assert [row['title'] for row in older] == ['Earlier quiz']


def test_kpis_use_only_current_results_and_compare_last_four():
    scores = [80, 80, 80, 80, 40, 40, 40, 40]
    rows = [
        {
            'course_code': 'CSE101',
            'title': f'Assessment {index + 1}',
            'published_on': date(2026, 8, index + 1),
            'score': score,
            'max_score': 100,
        }
        for index, score in enumerate(scores)
    ]

    metrics = logic.kpis(rows)

    assert metrics['change'] == -40
    assert metrics['below'] == 4
    assert metrics['avg'] == 60


def test_deltas_are_formatted_in_the_service_layer():
    cases = (
        (None, ('—', 'muted')),
        (0, ('→ 0', 'neutral')),
        (10, ('▲ 10', 'positive')),
        (-20, ('▼ 20', 'negative')),
    )
    for delta, expected in cases:
        assert logic.delta_presentation(delta) == expected


def test_deltas_compare_the_same_course():
    rows = [
        {
            'course_code': 'CSE101',
            'course_name': 'Computer Science',
            'title': title,
            'score': score,
            'max_score': 100,
            'published_on': published_on,
        }
        for title, score, published_on in (
            ('First', 50, date(2026, 8, 1)),
            ('Same', 50, date(2026, 8, 8)),
            ('Higher', 60, date(2026, 8, 15)),
            ('Lower', 40, date(2026, 8, 22)),
        )
    ]

    changes = {row['title']: row['delta_text'] for row in logic.add_deltas(rows, TERM_START)}

    assert changes == {
        'Lower': '▼ 20',
        'Higher': '▲ 10',
        'Same': '→ 0',
        'First': '—',
    }


def test_chart_payload_uses_actual_dates_and_server_bands():
    rows = [
        {
            'course_code': 'CSE101',
            'course_name': 'Computer Science',
            'title': title,
            'score': score,
            'max_score': max_score,
            'published_on': published_on,
        }
        for title, score, max_score, published_on in (
            ('First', 80, 100, date(2026, 8, 1)),
            ('Second', 12, 20, date(2026, 8, 8)),
        )
    ]

    chart = logic.chart_payload(rows)
    dataset = chart['datasets'][0]

    assert chart['range'] == 'Aug 1 - Aug 8, 2026'
    assert chart['labels'] == ['2026-08-01', '2026-08-08']
    assert dataset['data'] == [80.0, 60.0]
    assert dataset['bands'] == ['ok', 'warn']
    assert dataset['titles'] == ['First', 'Second']
    assert dataset['scores'] == [80, 12]
    assert dataset['max_scores'] == [100, 20]
    assert chart['y_ticks'] == [PERCENT_MIN, ORANGE_MIN, BLUE_MIN, GREEN_MIN, PERCENT_MAX]
    assert chart['target'] == 75


@pytest.mark.django_db
def test_assessment_rows_map_real_model_fields_and_join_course(student_a, make_assessment):
    record = make_assessment(
        student_a,
        'CSE101',
        75.9,
        assessment_name='Unit test',
        recorded_on=date(2026, 8, 20),
        course_name='Computer Science',
    )

    rows = assessment_rows_for(student_a)

    assert rows == [{
        'course_code': 'CSE101',
        'course_name': 'Computer Science',
        'title': 'Unit test',
        'score': 75.9,
        'max_score': 100.0,
        'published_on': record.recorded_on,
    }]


@pytest.mark.django_db
def test_student_sees_only_own_assessments(client, student_a, student_b, make_assessment):
    make_assessment(student_a, 'CSE101', 5)
    make_assessment(student_b, 'CSE999', 90)
    client.force_login(student_a.user)

    response = client.get(reverse('student_assessments'))

    assert response.status_code == 200
    assert b'CSE101' in response.content
    assert b'CSE999' not in response.content


@pytest.mark.django_db
def test_student_dashboard_uses_shared_bands_for_academic_statuses(
    client,
    student_a,
    make_assessment,
):
    course = Course.objects.create(code='CSE100', name='Foundations')
    AttendanceRecord.objects.create(
        student=student_a,
        course=course,
        attended=75,
        total=100,
        percentage=75,
        recorded_on=date(2026, 8, 20),
    )
    make_assessment(
        student_a,
        'CSE100',
        75.9,
        assessment_name='Unit test',
        recorded_on=date(2026, 8, 20),
    )
    client.force_login(student_a.user)

    response = client.get(reverse('dashboard'))

    assert response.status_code == 200
    assert response.context['average_attendance_band'] == 'mid'
    assert response.context['average_attendance_label'] == 'Building consistency'
    assert response.context['average_assessment_band'] == 'mid'
    assert response.context['average_assessment_label'] == 'Building consistency'


@pytest.mark.django_db
def test_anonymous_redirected_and_non_student_denied(client, non_student_user):
    assert client.get(reverse('student_assessments')).status_code == 302
    client.force_login(non_student_user)
    assert client.get(reverse('student_assessments')).status_code == 403


@pytest.mark.django_db
def test_older_results_stay_in_history_but_not_current_chart_or_kpis(
    client,
    student_a,
    make_assessment,
):
    make_assessment(
        student_a,
        'CSE101',
        64,
        assessment_name='Quiz-1',
        recorded_on=date(2024, 10, 2),
    )
    make_assessment(
        student_a,
        'CSE101',
        82,
        assessment_name='Current quiz',
        recorded_on=date(2026, 8, 20),
    )
    client.force_login(student_a.user)

    response = client.get(reverse('student_assessments'))

    assert response.status_code == 200
    assert response.context['k']['count'] == 1
    assert response.context['chart']['labels'] == ['2026-08-20']
    assert b'earlier term' in response.content
    assert b'Quiz-1' in response.content


@pytest.mark.django_db
def test_repeated_low_results_are_flagged_supportively(
    client,
    student_a,
    make_assessment,
):
    for title, score, published_on in (
        ('Demo quiz W01', 82, date(2026, 8, 20)),
        ('Demo quiz W05', 78, date(2026, 9, 17)),
        ('Demo quiz W09', 68, date(2026, 10, 15)),
        ('Alert demo quiz 1', 5, date(2026, 10, 21)),
        ('Alert demo quiz 2', 5, date(2026, 10, 28)),
        ('Alert demo quiz 3', 5, date(2026, 11, 4)),
        ('Alert demo quiz 4', 5, date(2026, 11, 11)),
    ):
        make_assessment(
            student_a,
            'CSE101',
            score,
            assessment_name=title,
            recorded_on=published_on,
        )
    client.force_login(student_a.user)

    response = client.get(reverse('student_assessments'))

    assert response.status_code == 200
    assert b'Pattern to check with your mentor' in response.content
    assert b'CSE101 results moved from about 68% to 5%' in response.content
