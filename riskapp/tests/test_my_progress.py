from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from interventions.labels import type_label
from interventions.models import Intervention
from profiles.models import FacultyMentor
from riskapp.my_progress import (
    mentor_first_name,
    my_progress_page_data,
    sanitize_note,
    snapshot_history_rows,
)
from scoring.models import RiskModelVersion, RiskSnapshot


@pytest.fixture(autouse=True)
def clear_my_progress_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def snapshot_factory(db):
    model = RiskModelVersion.objects.create(version_name='my-progress-test-model')

    def create(student, *, score=50, band='watch', day=None, factors=None):
        day = day or timezone.localdate()
        recorded_at = timezone.make_aware(datetime.combine(day, time(12)))
        return RiskSnapshot.objects.create(
            student=student,
            model_version=model,
            score=score,
            band=band,
            score_date=day,
            computed_at=recorded_at,
            contributing_factors=factors or {},
        )

    return create


@pytest.fixture
def intervention_factory(db):
    mentor = FacultyMentor.objects.create(name='Morgan Mentor', email='mentor@example.test')

    def create(student, *, day=None, action_type='mentoring', summary='Check-in', **kwargs):
        day = day or timezone.localdate()
        return Intervention.objects.create(
            student=student,
            mentor=mentor,
            action_type=action_type,
            summary=summary,
            intervention_date=kwargs.pop('intervention_date', day),
            created_at=timezone.make_aware(datetime.combine(day, time(12))),
            **kwargs,
        )

    return create


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('count', 'expected_change'),
    [(0, None), (1, None), (2, 2), (5, 2)],
)
def test_change_since_previous_update(student_a, snapshot_factory, count, expected_change):
    today = date(2026, 12, 9)
    for index in range(count):
        snapshot_factory(
            student_a,
            score=40 + index * 2,
            day=today - timedelta(days=count - index),
        )

    result = my_progress_page_data(student_a, today=today)

    assert result['summary']['change'] == expected_change
    if expected_change is None:
        assert result['summary']['change_text'] == 'Not enough history yet'
    else:
        assert result['summary']['change_text'] == '↑ Indicator is higher by 2.0 points'


@pytest.mark.django_db
def test_equal_score_snapshots_remain_separate_history_rows(student_a, snapshot_factory):
    today = date(2026, 12, 9)
    snapshots = [
        snapshot_factory(student_a, score=40, day=today - timedelta(days=2)),
        snapshot_factory(student_a, score=40, day=today - timedelta(days=1)),
        snapshot_factory(student_a, score=46, day=today),
    ]

    rows = snapshot_history_rows([
        {
            'id': item.pk,
            'score': item.score,
            'band': item.band,
            'band_label': item.get_band_display(),
            'computed_at': item.computed_at,
            'recorded_date': item.score_date,
            'model_version': item.model_version.version_name,
            'contributing_factors': item.contributing_factors,
        }
        for item in snapshots
    ])

    assert len(rows) == 3
    assert [row['id'] for row in rows] == [item.pk for item in snapshots]
    assert rows[0]['change_text'] == 'Not enough history yet'
    assert rows[1]['recorded_date'] == snapshots[1].score_date
    assert rows[1]['change_text'] == 'No change'
    assert rows[2]['change'] == 6


@pytest.mark.django_db
def test_history_heading_and_table_show_each_snapshot(
    client,
    student_a,
    snapshot_factory,
):
    today = timezone.localdate()
    snapshot_factory(student_a, score=40, day=today - timedelta(days=2))
    snapshot_factory(student_a, score=40, day=today - timedelta(days=1))
    snapshot_factory(student_a, score=46, day=today)
    client.force_login(student_a.user)

    response = client.get(reverse('student_progress'))

    assert response.status_code == 200
    assert response.context['history_page'].paginator.count == 3
    assert response.context['history_record_count'] == 3
    assert b'3 updates' in response.content
    assert response.content.count(b'class="my-progress-history-row"') == 3
    assert b'No change (2 updates)' not in response.content


@pytest.mark.django_db
def test_history_table_shows_original_scoring_window(client, student_a, snapshot_factory):
    snapshot_factory(
        student_a,
        score=90,
        band='high',
        day=date(2026, 12, 10),
        factors={
            'ranked': [],
            'source_window': {'start': '2026-11-11', 'end': '2026-12-10'},
        },
    )
    client.force_login(student_a.user)

    response = client.get(reverse('student_progress'))

    assert response.status_code == 200
    assert b'Scoring window' in response.content
    assert b'2026-11-11 to 2026-12-10' in response.content


@pytest.mark.django_db
def test_stored_band_is_displayed_without_recomputing(student_a, snapshot_factory, client):
    snapshot = snapshot_factory(student_a, score=65.9, band='elevated')
    client.force_login(student_a.user)

    response = client.get(reverse('student_progress'))

    assert response.status_code == 200
    assert response.context['progress_data']['summary']['band'] == snapshot.band
    assert b'Elevated' in response.content


@pytest.mark.django_db
def test_chart_text_alternative_uses_same_half_up_score_rounding(student_a, snapshot_factory):
    today = date(2026, 12, 9)
    snapshot_factory(student_a, score=Decimal('82.05'), band='high', day=today)

    result = my_progress_page_data(student_a, today=today)

    assert result['summary']['trend_chart']['points'][0]['score_label'] == '82.1'
    assert 'Dec 9: 82.1, High' in result['summary']['trend_chart']['alternative']


@pytest.mark.parametrize(
    ('name', 'expected'),
    [
        ('Dr. Morgan Mentor', 'Morgan'),
        ('Prof. A. Mentor', 'A.'),
        ('Morgan Mentor', 'Morgan'),
        ('', ''),
    ],
)
def test_mentor_first_name_skips_honorifics(name, expected):
    assert mentor_first_name(name) == expected


@pytest.mark.django_db
def test_checkin_count_and_days_since_use_frozen_server_date(
    student_a,
    intervention_factory,
):
    today = date(2026, 12, 9)
    intervention_factory(student_a, day=today - timedelta(days=4))
    intervention_factory(student_a, day=today - timedelta(days=31))

    result = my_progress_page_data(student_a, today=today)

    assert result['summary']['checkin_count_30d'] == 1
    assert result['summary']['days_since_checkin'] == 4


@pytest.mark.parametrize(
    ('action_type', 'expected'),
    [
        ('mentoring', 'Mentoring session'),
        ('attendance_support', 'Attendance support'),
        ('Student_Conference', 'Student conference'),
    ],
)
def test_support_type_labels(action_type, expected):
    assert type_label(action_type) == expected


def test_note_is_sanitized_to_plain_text():
    assert sanitize_note('<img src=x onerror=alert(1)>Check-in\r\nnote') == 'Check-in note'


@pytest.mark.django_db
def test_history_range_sort_and_pagination_preserve_filters(
    client,
    student_a,
    snapshot_factory,
):
    today = timezone.localdate()
    for index in range(12):
        snapshot_factory(
            student_a,
            score=40 + index,
            band='watch',
            day=today - timedelta(days=index),
        )
    snapshot_factory(
        student_a,
        score=20,
        band='low',
        day=today - timedelta(days=120),
    )
    client.force_login(student_a.user)

    response = client.get(
        reverse('student_progress'),
        {'range': '90d', 'sort': 'score', 'page': '2', 'type': 'all'},
    )

    assert response.status_code == 200
    assert response.context['history_page'].paginator.count == 12
    assert response.context['history_page'].number == 2
    assert len(response.context['history_page'].object_list) == 2
    assert response.context['history_page'].object_list[0]['score'] == 41
    assert b'aria-sort="descending"' in response.content


@pytest.mark.django_db
def test_stale_data_notice_uses_server_date(client, student_a, snapshot_factory):
    today = timezone.localdate()
    snapshot_factory(
        student_a,
        day=today - timedelta(days=8),
        score=50,
    )
    client.force_login(student_a.user)

    response = client.get(reverse('student_progress'))

    assert response.status_code == 200
    assert response.context['progress_data']['summary']['stale'] is True
    assert b'Your latest update is from' in response.content


@pytest.mark.django_db
def test_page_sanitizes_intervention_note(client, student_a, intervention_factory):
    intervention_factory(
        student_a,
        summary='<script>alert(1)</script>Meeting note',
        action_type='attendance_support',
    )
    client.force_login(student_a.user)

    response = client.get(reverse('student_progress'))

    assert b'<script>' not in response.content
    assert b'Meeting note' in response.content
    assert b'Attendance support' in response.content


@pytest.mark.django_db
def test_snapshot_dialog_returns_only_stored_factor_values(
    client,
    student_a,
    snapshot_factory,
):
    snapshot = snapshot_factory(
        student_a,
        score=67.2,
        band='elevated',
        factors={
            'ranked': [
                {
                    'name': 'attendance',
                    'weighted_contribution': 18.4,
                    'observed_value': 72,
                    'source_record_count': 6,
                },
            ],
        },
    )
    client.force_login(student_a.user)

    response = client.get(
        reverse('student_progress_snapshot_detail', args=(snapshot.pk,))
    )

    assert response.status_code == 200
    assert response.json()['score'] == snapshot.score
    assert response.json()['band'] == snapshot.band
    assert response.json()['factors'][0]['points'] == 18.4
    assert response.json()['factors'][0]['source_records'] == 6


@pytest.mark.django_db
def test_progress_page_does_not_render_another_students_records(
    client,
    student_a,
    student_b,
    snapshot_factory,
    intervention_factory,
):
    snapshot_factory(student_b, score=96, band='high')
    intervention_factory(student_b, summary='Private check-in note')
    client.force_login(student_a.user)

    response = client.get(reverse('student_progress'))

    assert response.status_code == 200
    assert b'96.0' not in response.content
    assert b'Private check-in note' not in response.content


@pytest.mark.django_db
def test_other_students_records_are_not_available_through_detail_endpoints(
    client,
    student_a,
    student_b,
    snapshot_factory,
    intervention_factory,
):
    snapshot = snapshot_factory(student_b)
    intervention = intervention_factory(student_b)
    client.force_login(student_a.user)

    snapshot_response = client.get(
        reverse('student_progress_snapshot_detail', args=(snapshot.pk,))
    )
    intervention_response = client.get(
        reverse('student_progress_intervention_detail', args=(intervention.pk,))
    )

    assert snapshot_response.status_code == 404
    assert intervention_response.status_code == 404
