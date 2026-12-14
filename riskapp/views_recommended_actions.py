"""Student-only recommended actions page and action update endpoints."""
from __future__ import annotations

from django import forms
from django.contrib import messages
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from governance.permissions import role_required

from .access import visible_students
from .models import ActionFeedback, ActionNote, StudentActionProgress
from .recommended_actions import (
    STATUS_LABELS,
    filter_and_sort_actions,
    invalidate_action_summary,
    recommended_actions_page_data,
    transition_action_status,
)


class ActionNoteForm(forms.Form):
    text = forms.CharField(max_length=500, strip=True, required=False)


class ActionFeedbackForm(forms.Form):
    reason = forms.ChoiceField(choices=ActionFeedback.REASON_CHOICES)
    message = forms.CharField(max_length=500, strip=True, required=False)

    def clean(self):
        cleaned_data = super().clean()
        if (
            cleaned_data.get('reason') == ActionFeedback.REASON_OTHER
            and not cleaned_data.get('message')
        ):
            self.add_error('message', 'Add a short note for “Something else”.')
        return cleaned_data


def _wants_json(request: HttpRequest) -> bool:
    return (
        'application/json' in request.headers.get('Accept', '')
        or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    )


def _student_for_request(request: HttpRequest):
    return get_object_or_404(
        visible_students(request.user).select_related('mentor', 'institution'),
        user=request.user,
    )


def _owned_action(request: HttpRequest, action_id: int) -> StudentActionProgress:
    student_scope = visible_students(request.user).filter(user=request.user)
    return get_object_or_404(
        StudentActionProgress.objects.select_related('student').filter(
            student__in=student_scope,
            student__user=request.user,
        ),
        pk=action_id,
    )


def _page_redirect(request: HttpRequest) -> HttpResponse:
    values = {}
    allowed = {
        'status': {'all', *STATUS_LABELS},
        'factor': {'all', 'assessment', 'attendance', 'assignment', 'lms_activity'},
        'sort': {'priority', 'due_date', 'status'},
    }
    for key, options in allowed.items():
        value = request.POST.get(f'return_{key}', 'all' if key != 'sort' else 'priority')
        if value in options and value not in {'all', 'priority'}:
            values[key] = value
    url = reverse('student_recommendations')
    if values:
        from urllib.parse import urlencode

        url = f'{url}?{urlencode(values)}'
    return redirect(url)


def _respond(
    request: HttpRequest,
    message: str,
    *,
    status: int = 200,
    success: bool = True,
    payload: dict | None = None,
) -> HttpResponse:
    if _wants_json(request):
        body = {'message': message}
        if payload:
            body.update(payload)
        if not success:
            body['error'] = message
        return JsonResponse(body, status=status)
    if not success:
        return HttpResponse(message, status=status)
    messages.success(request, message)
    return _page_redirect(request)


def _filter_url(request: HttpRequest, **updates: str) -> str:
    params = request.GET.copy()
    for name, value in updates.items():
        if value in {'all', '', 'priority'}:
            params.pop(name, None)
        else:
            params[name] = value
    encoded = params.urlencode()
    return f'{reverse("student_recommendations")}?{encoded}' if encoded else reverse(
        'student_recommendations'
    )


@role_required('student')
@require_GET
def student_recommended_actions(request: HttpRequest) -> HttpResponse:
    student = _student_for_request(request)
    data = recommended_actions_page_data(student)
    current_status = request.GET.get('status', 'all')
    current_factor = request.GET.get('factor', 'all')
    current_sort = request.GET.get('sort', 'priority')
    status_options = [
        ('all', 'All'),
        ('todo', 'To do'),
        ('in_progress', 'In progress'),
        ('done', 'Completed'),
        ('skipped', 'Skipped'),
    ]
    factor_options = [
        ('assessment', 'Assessment'),
        ('attendance', 'Attendance'),
        ('assignment', 'Assignment'),
        ('lms_activity', 'LMS activity'),
    ]
    if current_status not in dict(status_options):
        current_status = 'all'
    if current_factor not in dict([('all', 'All'), *factor_options]):
        current_factor = 'all'
    if current_sort not in {'priority', 'due_date', 'status'}:
        current_sort = 'priority'
    actions = filter_and_sort_actions(
        data['actions'],
        status=current_status,
        factor=current_factor,
        sort=current_sort,
    )
    for action in actions:
        action['status_url'] = reverse(
            'student_recommended_action_status',
            args=(action['id'],),
        )
        action['note_url'] = reverse(
            'student_recommended_action_note',
            args=(action['id'],),
        )
        action['feedback_url'] = reverse(
            'student_recommended_action_feedback',
            args=(action['id'],),
        )
    start_here = data['start_here']
    if start_here:
        start_here['status_url'] = reverse(
            'student_recommended_action_status',
            args=(start_here['id'],),
        )
    feedback_action = data['actions'][0] if data['actions'] else None
    feedback_action_url = (
        reverse('student_recommended_action_feedback', args=(feedback_action['id'],))
        if feedback_action else ''
    )
    context = {
        'student': student,
        'section': 'recommendations',
        'section_page': {
            'title': 'Recommended actions',
            'description': 'Practical ideas based on your recorded academic indicators.',
        },
        'actions_data': data,
        'actions': actions,
        'start_here': start_here,
        'feedback_action': feedback_action,
        'feedback_action_url': feedback_action_url,
        'current_status': current_status,
        'current_factor': current_factor,
        'current_sort': current_sort,
        'status_chips': [
            {
                'value': value,
                'label': label,
                'active': current_status == value,
                'url': _filter_url(request, status=value),
            }
            for value, label in status_options
        ],
        'factor_chips': [
            {
                'value': 'all',
                'label': 'All factors',
                'active': current_factor == 'all',
                'url': _filter_url(request, factor='all'),
            },
            *[
                {
                    'value': value,
                    'label': label,
                    'active': current_factor == value,
                    'url': _filter_url(request, factor=value),
                }
                for value, label in factor_options
            ],
        ],
        'sort_url': reverse('student_recommendations'),
        'feedback_reason_choices': ActionFeedback.REASON_CHOICES,
        'return_query': {
            'status': current_status,
            'factor': current_factor,
            'sort': current_sort,
        },
        'recommendations_config': {
            'toastMessage': request.session.pop('recommended_actions_toast', ''),
            'statusLabels': STATUS_LABELS,
            'statusFilter': current_status,
            'factorFilter': current_factor,
            'sortFilter': current_sort,
        },
    }
    return render(request, 'riskapp/student/recommendations.html', context)


@role_required('student')
@require_POST
def update_recommended_action_status(request: HttpRequest, action_id: int) -> HttpResponse:
    action = _owned_action(request, action_id)
    target_status = request.POST.get('status', '')
    try:
        transition_action_status(action, target_status)
    except ValueError as error:
        return _respond(request, str(error), status=400, success=False)

    invalidate_action_summary(request.user.pk)
    student = action.student
    updated_data = recommended_actions_page_data(student)
    updated_start = updated_data['start_here']
    completed_at_label = ''
    if action.completed_at:
        local_completed = timezone.localtime(action.completed_at)
        completed_at_label = (
            f'{local_completed.strftime("%b")} {local_completed.day}, {local_completed.year}'
        )
    action_payload = {
        'id': action.pk,
        'status': action.status,
        'status_label': STATUS_LABELS[action.status],
        'completed_at_label': completed_at_label,
        'status_url': reverse('student_recommended_action_status', args=(action.pk,)),
    }
    start_payload = None
    if updated_start:
        start_payload = {
            'id': updated_start['id'],
            'factor': updated_start['factor'],
            'advice': updated_start['advice'],
            'points_label': updated_start['points_label'],
            'status': updated_start['status'],
            'due_date_label': updated_start['due_date_label'],
            'status_url': reverse(
                'student_recommended_action_status',
                args=(updated_start['id'],),
            ),
        }
    return _respond(
        request,
        f'Marked as {STATUS_LABELS[action.status].lower()}.',
        status=200,
        payload={
            'action': action_payload,
            'summary': updated_data['summary'],
            'start_here': start_payload,
        },
    )


@role_required('student')
@require_POST
def save_recommended_action_note(request: HttpRequest, action_id: int) -> HttpResponse:
    action = _owned_action(request, action_id)
    form = ActionNoteForm(request.POST)
    if not form.is_valid():
        error = next(iter(form.errors.values()))[0]
        return _respond(request, error, status=400, success=False)

    text = form.cleaned_data['text']
    if text:
        ActionNote.objects.update_or_create(
            user=request.user,
            action=action,
            defaults={'text': text},
        )
        message = 'Note saved.'
    else:
        ActionNote.objects.filter(user=request.user, action=action).delete()
        message = 'Note cleared.'
    return _respond(request, message)


@role_required('student')
@require_POST
def submit_recommended_action_feedback(request: HttpRequest, action_id: int) -> HttpResponse:
    action = _owned_action(request, action_id)
    form = ActionFeedbackForm(request.POST)
    if not form.is_valid():
        error = next(iter(form.errors.values()))[0]
        return _respond(request, error, status=400, success=False)

    ActionFeedback.objects.create(
        user=request.user,
        action=action,
        reason=form.cleaned_data['reason'],
        message=form.cleaned_data['message'],
    )
    return _respond(request, 'Thank you. Your feedback will help us improve suggestions.')
