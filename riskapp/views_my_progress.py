"""Student-only progress history and read-only detail endpoints."""
from __future__ import annotations

from collections import OrderedDict

from django.core.paginator import Paginator
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from governance.permissions import role_required
from interventions.labels import type_label
from interventions.models import Intervention
from interventions.session_dates import intervention_session_date
from scoring.models import RiskSnapshot

from .access import visible_students
from .my_progress import (
    TYPE_FILTERS,
    filter_history_rows,
    mentor_first_name,
    my_progress_page_data,
    sanitize_note,
    sort_history_rows,
)

HISTORY_PAGE_SIZE = 10
HISTORY_RANGES = [
    ('30d', 'Last 30 days'),
    ('90d', 'Last 90 days'),
    ('term', 'This term'),
    ('all', 'All'),
]
HISTORY_SORTS = {
    'date': ('recorded_at', 'descending'),
    'date_asc': ('recorded_at', 'ascending'),
    'score': ('score', 'descending'),
    'score_asc': ('score', 'ascending'),
    'band': ('band', 'descending'),
    'band_asc': ('band', 'ascending'),
    'model': ('model', 'ascending'),
    'model_desc': ('model', 'descending'),
    'change': ('change', 'descending'),
    'change_asc': ('change', 'ascending'),
}


def _student_for_request(request: HttpRequest):
    return get_object_or_404(
        visible_students(request.user).select_related('mentor', 'institution'),
        user=request.user,
    )


def _query_url(request: HttpRequest, **updates: str) -> str:
    params = request.GET.copy()
    for key, value in updates.items():
        if value in {'', 'all', 'date'}:
            params.pop(key, None)
        else:
            params[key] = value
    encoded = params.urlencode()
    base = reverse('student_progress')
    return f'{base}?{encoded}' if encoded else base


def _group_timeline(rows: list[dict]) -> list[dict]:
    groups = OrderedDict()
    for row in rows:
        group = groups.setdefault(
            row['month_key'],
            {'key': row['month_key'], 'label': row['month_label'], 'items': []},
        )
        group['items'].append(row)
    return list(groups.values())


def _factor_details(snapshot: RiskSnapshot) -> list[dict]:
    stored = snapshot.contributing_factors
    if not isinstance(stored, dict):
        return []
    ranked = stored.get('ranked', [])
    if not isinstance(ranked, list):
        return []
    details = []
    for factor in ranked:
        if not isinstance(factor, dict):
            continue
        details.append({
            'name': str(factor.get('label') or factor.get('name') or 'Factor'),
            'points': factor.get(
                'weighted_contribution',
                factor.get('risk_points', factor.get('contribution')),
            ),
            'observed': factor.get('observed_value'),
            'source_records': factor.get('source_record_count'),
        })
    return details


@role_required('student')
@require_GET
def student_my_progress(request: HttpRequest) -> HttpResponse:
    student = _student_for_request(request)
    today = timezone.localdate()
    data = my_progress_page_data(student, today=today)

    range_key = request.GET.get('range', 'all')
    if range_key not in dict(HISTORY_RANGES):
        range_key = 'all'
    sort_key = request.GET.get('sort', 'date')
    if sort_key not in HISTORY_SORTS:
        sort_key = 'date'
    filtered_history = filter_history_rows(
        data['history_rows'],
        range_key=range_key,
        today=today,
        term_start=data['term_start'],
    )
    page_obj = Paginator(
        sort_history_rows(filtered_history, sort_key),
        HISTORY_PAGE_SIZE,
    ).get_page(request.GET.get('page'))

    type_key = request.GET.get('type', 'all')
    if type_key not in TYPE_FILTERS:
        type_key = 'all'
    timeline_rows = [
        row for row in data['checkins']
        if type_key == 'all' or row['category'] == type_key
    ]
    context = {
        'student': student,
        'section': 'progress',
        'section_page': {
            'title': 'My progress',
            'description': 'Your academic history and support check-ins over time.',
        },
        'progress_data': data,
        'history_page': page_obj,
        'history_record_count': len(filtered_history),
        'history_range': range_key,
        'history_ranges': [
            (key, label, _query_url(request, **{'range': key, 'page': ''}))
            for key, label in HISTORY_RANGES
        ],
        'history_sort': sort_key,
        'history_sorts': HISTORY_SORTS,
        'timeline_type': type_key,
        'timeline_filters': [
            (key, label, _query_url(request, **{'type': key, 'page': ''}))
            for key, label in TYPE_FILTERS.items()
        ],
        'timeline_months': _group_timeline(timeline_rows),
        'page_previous_url': (
            _query_url(request, page=str(page_obj.previous_page_number()))
            if page_obj.has_previous() else None
        ),
        'page_next_url': (
            _query_url(request, page=str(page_obj.next_page_number()))
            if page_obj.has_next() else None
        ),
        'sort_urls': {
            'date': _query_url(request, sort='date' if sort_key == 'date_asc' else 'date_asc', page=''),
            'score': _query_url(request, sort='score_asc' if sort_key == 'score' else 'score', page=''),
            'band': _query_url(request, sort='band_asc' if sort_key == 'band' else 'band', page=''),
            'model': _query_url(request, sort='model_desc' if sort_key == 'model' else 'model', page=''),
            'change': _query_url(request, sort='change_asc' if sort_key == 'change' else 'change', page=''),
        },
        'detail_urls': {
            'snapshot_base': reverse('student_progress_snapshot_detail', args=(0,)).rsplit('0', 1)[0],
            'intervention_base': reverse('student_progress_intervention_detail', args=(0,)).rsplit('0', 1)[0],
        },
    }
    return render(request, 'riskapp/student/progress.html', context)


@role_required('student')
@require_GET
def student_progress_snapshot_detail(
    request: HttpRequest,
    snapshot_id: int,
) -> JsonResponse:
    student = _student_for_request(request)
    snapshot = get_object_or_404(
        RiskSnapshot.objects.filter(student_id=student.pk).select_related('model_version'),
        pk=snapshot_id,
    )
    local_time = timezone.localtime(snapshot.computed_at)
    return JsonResponse({
        'date': local_time.strftime('%b') + f' {local_time.day}, {local_time.year}',
        'status': snapshot.status,
        'score': snapshot.score,
        'band': snapshot.band,
        'band_label': (
            'Insufficient Data'
            if snapshot.status == RiskSnapshot.STATUS_INSUFFICIENT_DATA
            else snapshot.get_band_display()
        ),
        'model_version': snapshot.model_version.version_name,
        'factors': _factor_details(snapshot),
    })


@role_required('student')
@require_GET
def student_progress_intervention_detail(
    request: HttpRequest,
    intervention_id: int,
) -> JsonResponse:
    student = _student_for_request(request)
    intervention = get_object_or_404(
        Intervention.objects.filter(student_id=student.pk).select_related('mentor'),
        pk=intervention_id,
    )
    session_date = intervention_session_date(intervention)
    return JsonResponse({
        'type': type_label(intervention.action_type),
        'date': session_date.strftime('%b') + f' {session_date.day}, {session_date.year}',
        'status': intervention.get_status_display() if intervention.status else '',
        'mentor': (
            mentor_first_name(intervention.mentor.name)
            if intervention.mentor_id else ''
        ),
        'details': {
            'summary': sanitize_note(intervention.summary),
            'identified_issue': sanitize_note(intervention.identified_issue),
            'action_agreed': sanitize_note(intervention.action_agreed),
            'outcome': sanitize_note(intervention.outcome),
        },
    })
