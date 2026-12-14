import re
from datetime import date, datetime, timedelta

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from ingestion.models import AttendanceRecord
from profiles.models import Course, FacultyMentor
from riskapp.models import DataReviewRequest, Message, Notification
from riskapp.risk_analysis import band, baseline_changes, risk_analysis_page_data
from scoring.models import RiskModelVersion, RiskSnapshot


@pytest.fixture(autouse=True)
def clear_risk_analysis_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def make_snapshot(db):
    model_version = RiskModelVersion.objects.create(version_name='risk-analysis-test')
    sequence = 0

    def create(student, *, score=50, factors=None, computed_at=None):
        nonlocal sequence
        sequence += 1
        snapshot_time = computed_at or timezone.now() - timedelta(days=sequence)
        return RiskSnapshot.objects.create(
            student=student,
            model_version=model_version,
            band='watch',
            score=score,
            contributing_factors=factors or {},
            computed_at=snapshot_time,
            score_date=timezone.localtime(snapshot_time).date(),
        )

    return create


@pytest.mark.parametrize(
    ('score', 'expected'),
    [
        (0, 'low'),
        (34, 'low'),
        (34.9, 'low'),
        (35, 'moderate'),
        (64.9, 'moderate'),
        (65, 'high'),
        (100, 'high'),
    ],
)
def test_display_bands_use_named_thresholds(score, expected):
    assert band(score) == expected


@pytest.mark.parametrize('score', [-0.1, 100.1])
def test_display_bands_reject_invalid_scores(score):
    with pytest.raises(ValueError):
        band(score)


def test_baseline_changes_explain_direction_and_missing_values():
    changes = baseline_changes({
        'assignment': {'recent': 0.0, 'baseline': 0.38, 'drop_percentage': 100},
        'assessment': {'recent': 0.9, 'baseline': 0.5},
        'attendance': {'recent': 0.8},
    })
    by_factor = {item['factor']: item for item in changes}

    assert by_factor['assignment']['direction'] == 'decline'
    assert by_factor['assignment']['risk_direction'] == 'increase'
    assert by_factor['assignment']['change_pct'] == 100.0
    assert by_factor['assessment']['direction'] == 'improvement'
    assert by_factor['assessment']['risk_direction'] == 'decrease'
    assert by_factor['attendance']['direction'] == 'unknown'
    assert by_factor['attendance']['missing_fields'] == ['baseline']
    assert "'baseline' field is missing" in by_factor['attendance']['summary']


@pytest.mark.django_db
def test_contribution_totals_are_reported_separately_from_official_score(student_a, make_snapshot):
    make_snapshot(
        student_a,
        score=82.05,
        factors={
            'ranked': [
                {'name': 'assessment', 'weighted_contribution': 28.2, 'observed_value': 71, 'source_record_count': 3},
                {'name': 'attendance', 'weighted_contribution': 25.4, 'observed_value': 80, 'source_record_count': 4},
                {'name': 'assignment', 'weighted_contribution': 20, 'observed_value': 50, 'source_record_count': 2},
                {'name': 'lms_activity', 'weighted_contribution': 8.5, 'observed_value': 60, 'source_record_count': 8},
            ],
        },
    )

    result = risk_analysis_page_data(student_a)

    assert result['score'] == 82.05
    assert result['display_score'] == '82.1'
    assert result['contribution_total'] == 82.1
    assert '82.1' in result['contribution_note']
    assert '82.05' in result['contribution_note']
    assert [factor['label'] for factor in result['factors']] == [
        'Assessment', 'Attendance', 'Assignment', 'LMS activity',
    ]
    assert result['factors'][0]['largest'] is True


@pytest.mark.django_db
def test_latest_insufficient_evaluation_is_not_replaced_by_historical_score(
    client,
    student_a,
    make_snapshot,
):
    previous = make_snapshot(
        student_a,
        score=91,
        factors={
            'ranked': [],
            'source_window': {'start': '2026-11-11', 'end': '2026-12-10'},
        },
        computed_at=timezone.now() - timedelta(days=1),
    )
    current = RiskSnapshot.objects.create(
        student=student_a,
        model_version=previous.model_version,
        status=RiskSnapshot.STATUS_INSUFFICIENT_DATA,
        score=None,
        band=None,
        score_date=timezone.localdate(),
        computed_at=timezone.now(),
        contributing_factors={
            'ranked': [],
            'coverage_summary': {
                'available_factor_count': 1,
                'enabled_factor_count': 4,
                'configured_weight_coverage': 0.35,
                'minimum_factor_count': 3,
                'minimum_weight_coverage': 0.60,
                'by_factor': {},
            },
        },
    )

    result = risk_analysis_page_data(student_a)

    assert result['status'] == RiskSnapshot.STATUS_INSUFFICIENT_DATA
    assert result['score'] is None
    assert result['band'] == 'insufficient_data'
    assert result['coverage_summary']['available_factor_count'] == 1
    assert result['history_chart']['count'] == 1
    assert result['historical_snapshot']['score'] == 91
    assert result['historical_snapshot']['score_date'] == previous.score_date
    assert result['historical_snapshot']['window_start'] == '2026-11-11'
    assert result['historical_snapshot']['window_end'] == '2026-12-10'
    assert current.pk != previous.pk
    client.force_login(student_a.user)
    response = client.get(reverse('student_risk_analysis'))
    assert response.status_code == 200
    assert b'Most recent historical result' in response.content
    assert b'2026-11-11 to 2026-12-10' in response.content


@pytest.mark.django_db
@pytest.mark.parametrize('snapshot_count', [0, 2, 12])
def test_history_chart_only_draws_after_three_snapshots(student_a, make_snapshot, snapshot_count):
    start = timezone.make_aware(datetime(2026, 8, 1))
    for day in range(snapshot_count):
        make_snapshot(
            student_a,
            score=40 + day,
            computed_at=start + timedelta(days=day * 7),
        )

    result = risk_analysis_page_data(student_a)

    assert result['history_chart']['count'] == snapshot_count
    assert result['history_chart']['available'] is (snapshot_count >= 3)
    if snapshot_count == 12:
        assert len(result['history_chart']['points']) == 12
        assert result['history_chart']['points'][0]['score'] == 40
        assert result['history_chart']['points'][-1]['score'] == 51


@pytest.mark.django_db
def test_data_quality_notice_uses_the_supplied_current_time(student_a, make_snapshot):
    today = timezone.make_aware(datetime(2026, 12, 6, 12))
    make_snapshot(
        student_a,
        factors={'ranked': [
            {'name': 'attendance', 'weighted_contribution': 10, 'observed_value': 75, 'source_record_count': 2},
        ]},
        computed_at=today - timedelta(days=8),
    )

    result = risk_analysis_page_data(student_a, now=today)

    assert result['data_quality_notice'] is True


@pytest.mark.django_db
def test_single_source_record_warns_and_shows_its_date(student_a, make_snapshot):
    course = Course.objects.create(code='RISK-EVIDENCE-1', name='Risk Evidence')
    AttendanceRecord.objects.create(
        student=student_a,
        course=course,
        attended=2,
        total=20,
        percentage=10,
        recorded_on=date(2026, 11, 11),
    )
    computed_at = timezone.make_aware(datetime(2026, 12, 11, 12))
    make_snapshot(
        student_a,
        score=94.75,
        computed_at=computed_at,
        factors={
            'ranked': [
                {
                    'name': 'attendance',
                    'weighted_contribution': 31.5,
                    'observed_value': 10,
                    'source_record_count': 1,
                },
            ],
        },
    )

    result = risk_analysis_page_data(student_a, now=computed_at)

    assert result['data_quality_notice'] is True
    assert result['data_quality_factors'] == [{
        'label': 'Attendance',
        'source_record_count': 1,
        'latest_source_label': 'Nov 11, 2026',
    }]
    assert result['data_quality_computed_at_label'] == 'Dec 11, 2026'


@pytest.mark.django_db
def test_stale_source_warns_even_when_sample_has_multiple_records(student_a, make_snapshot):
    course = Course.objects.create(code='RISK-EVIDENCE-2', name='Risk Evidence')
    for recorded_on in (date(2026, 11, 10), date(2026, 11, 11)):
        AttendanceRecord.objects.create(
            student=student_a,
            course=course,
            attended=2,
            total=20,
            percentage=10,
            recorded_on=recorded_on,
        )
    computed_at = timezone.make_aware(datetime(2026, 12, 11, 12))
    make_snapshot(
        student_a,
        computed_at=computed_at,
        factors={
            'ranked': [
                {
                    'name': 'attendance',
                    'weighted_contribution': 31.5,
                    'observed_value': 10,
                    'source_record_count': 2,
                },
            ],
        },
    )

    result = risk_analysis_page_data(student_a, now=computed_at)

    assert result['data_quality_notice'] is True
    assert result['data_quality_factors'][0]['source_record_count'] == 2
    assert result['data_quality_factors'][0]['latest_source_label'] == 'Nov 11, 2026'


@pytest.mark.django_db
def test_fresh_multiple_source_records_do_not_show_quality_warning(student_a, make_snapshot):
    course = Course.objects.create(code='RISK-EVIDENCE-FRESH', name='Risk Evidence')
    for recorded_on in (date(2026, 12, 10), date(2026, 12, 11)):
        AttendanceRecord.objects.create(
            student=student_a,
            course=course,
            attended=18,
            total=20,
            percentage=90,
            recorded_on=recorded_on,
        )
    computed_at = timezone.make_aware(datetime(2026, 12, 11, 12))
    make_snapshot(
        student_a,
        computed_at=computed_at,
        factors={
            'ranked': [
                {
                    'name': 'attendance',
                    'weighted_contribution': 3.5,
                    'observed_value': 90,
                    'source_record_count': 2,
                },
            ],
        },
    )

    result = risk_analysis_page_data(student_a, now=computed_at)

    assert result['data_quality_notice'] is False
    assert result['data_quality_factors'] == []


@pytest.mark.django_db
def test_risk_analysis_page_displays_sparse_evidence_warning(
    client,
    student_a,
    make_snapshot,
):
    course = Course.objects.create(code='RISK-EVIDENCE-PAGE', name='Risk Evidence')
    AttendanceRecord.objects.create(
        student=student_a,
        course=course,
        attended=2,
        total=20,
        percentage=10,
        recorded_on=date(2026, 11, 11),
    )
    make_snapshot(
        student_a,
        score=94.75,
        computed_at=timezone.make_aware(datetime(2026, 12, 11, 12)),
        factors={
            'ranked': [
                {
                    'name': 'attendance',
                    'weighted_contribution': 31.5,
                    'observed_value': 10,
                    'source_record_count': 1,
                },
            ],
        },
    )
    client.force_login(student_a.user)

    response = client.get(reverse('student_risk_analysis'))

    assert response.status_code == 200
    assert b'Limited or out-of-date evidence' in response.content
    assert b'1 source record' in response.content
    assert b'Nov 11, 2026' in response.content


@pytest.mark.django_db
def test_student_risk_page_only_renders_the_signed_in_students_score(
    client,
    student_a,
    student_b,
    make_snapshot,
):
    make_snapshot(student_a, score=12)
    make_snapshot(student_b, score=93)
    client.force_login(student_a.user)

    response = client.get(reverse('student_risk_analysis'))

    assert response.status_code == 200
    assert b'12' in response.content
    content_without_csrf_tokens = re.sub(
        rb'(name="csrfmiddlewaretoken" value=")[^"]+(")',
        rb'\1\2',
        response.content,
    )
    assert b'Indicator score 93.0 out of 100' not in content_without_csrf_tokens
    assert response.context['risk_analysis']['score'] == 12


@pytest.mark.django_db
def test_risk_analysis_cache_key_contains_student_and_latest_snapshot_ids(
    student_a,
    make_snapshot,
    monkeypatch,
):
    snapshot = make_snapshot(student_a, score=12)
    observed_keys = []
    original_get = cache.get

    def capture_get(key, *args, **kwargs):
        observed_keys.append(key)
        return original_get(key, *args, **kwargs)

    monkeypatch.setattr(cache, "get", capture_get)

    risk_analysis_page_data(student_a)

    assert observed_keys == [
        f"risk-analysis:{student_a.pk}:{student_a.user_id}:{snapshot.pk}"
    ]


@pytest.mark.django_db
def test_student_risk_page_renders_history_svg_after_three_snapshots(
    client,
    student_a,
    make_snapshot,
):
    start = timezone.make_aware(datetime(2026, 8, 1))
    for day in range(3):
        make_snapshot(
            student_a,
            score=42 + day,
            computed_at=start + timedelta(days=day * 7),
        )
    client.force_login(student_a.user)

    response = client.get(reverse('student_risk_analysis'))

    assert response.status_code == 200
    assert b'risk-history-chart' in response.content
    assert b'Your risk indicator over time' in response.content


@pytest.mark.django_db
def test_data_review_request_is_private_and_rejects_duplicate_pending_requests(
    client,
    student_a,
    student_b,
):
    client.force_login(student_a.user)
    endpoint = reverse('student_data_review_request')
    payload = {'factor': 'attendance', 'message': 'My recent attendance is missing.'}

    first = client.post(
        endpoint,
        payload,
        HTTP_ACCEPT='application/json',
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
    )
    duplicate = client.post(
        endpoint,
        payload,
        HTTP_ACCEPT='application/json',
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
    )

    assert first.status_code == 201
    assert duplicate.status_code == 409
    assert DataReviewRequest.objects.filter(user=student_a.user).count() == 1
    assert not DataReviewRequest.objects.filter(user=student_b.user).exists()


@pytest.mark.django_db
def test_data_review_request_rejects_blank_notes(client, student_a):
    client.force_login(student_a.user)

    response = client.post(
        reverse('student_data_review_request'),
        {'factor': 'assignment', 'message': '   '},
        HTTP_ACCEPT='application/json',
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
    )

    assert response.status_code == 400
    assert not DataReviewRequest.objects.filter(user=student_a.user).exists()


@pytest.mark.django_db
def test_data_review_request_routes_to_the_assigned_mentor(client, student_a):
    mentor_user = get_user_model().objects.create_user(
        username='risk-review-mentor',
        password='test-password',
    )
    mentor = FacultyMentor.objects.create(
        user=mentor_user,
        name='Review Mentor',
        email='review-mentor@example.test',
    )
    student_a.mentor = mentor
    student_a.save(update_fields=['mentor'])
    client.force_login(student_a.user)

    response = client.post(
        reverse('student_data_review_request'),
        {'factor': 'assignment', 'message': 'A submitted assignment is missing.'},
        HTTP_ACCEPT='application/json',
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
    )

    assert response.status_code == 201
    message = Message.objects.get(recipient=mentor_user, category='help_requests')
    assert message.related_object == student_a
    notification = Notification.objects.get(user=mentor_user, inbox_message=message)
    assert notification.kind == 'staff_update'
