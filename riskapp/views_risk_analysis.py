"""Student-only risk analysis page and data review request endpoint."""
from __future__ import annotations

from django import forms
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from governance.permissions import role_required
from riskapp.access import visible_students
from riskapp.inbox import _create_inbox_message
from riskapp.models import DataReviewRequest
from riskapp.risk_analysis import risk_analysis_page_data
from riskapp.services import create_in_app_notification


class DataReviewRequestForm(forms.Form):
    factor = forms.ChoiceField(choices=DataReviewRequest.FACTOR_CHOICES)
    message = forms.CharField(max_length=500, strip=True)

    def clean_message(self) -> str:
        message = self.cleaned_data['message']
        if not message:
            raise forms.ValidationError('Enter a short note for the review request.')
        return message


def _wants_json(request: HttpRequest) -> bool:
    return (
        'application/json' in request.headers.get('Accept', '')
        or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    )


def _review_response(
    request: HttpRequest,
    message: str,
    *,
    status: int = 200,
    success: bool = True,
) -> HttpResponse:
    if _wants_json(request):
        return JsonResponse({'message': message, 'requested': success}, status=status)
    if success:
        messages.success(request, message)
    else:
        messages.error(request, message)
    return redirect('student_risk_analysis')


@role_required('student')
@require_GET
def student_risk_analysis(request: HttpRequest) -> HttpResponse:
    student = get_object_or_404(
        visible_students(request.user).select_related('mentor__user', 'institution'),
        user=request.user,
    )
    page_data = risk_analysis_page_data(student)
    pending_factors = set(
        DataReviewRequest.objects.filter(
            user=request.user,
            status=DataReviewRequest.STATUS_PENDING,
        ).values_list('factor', flat=True)
    )
    review_factor_choices = DataReviewRequest.FACTOR_CHOICES
    return render(request, 'riskapp/student/risk_analysis.html', {
        'student': student,
        'section': 'risk',
        'section_page': {
            'title': 'My risk analysis',
            'description': 'A transparent, supportive explanation of your current indicators.',
        },
        'risk_analysis': page_data,
        'pending_review_factors': pending_factors,
        'can_request_review': len(pending_factors) < len(review_factor_choices),
        'review_factor_choices': review_factor_choices,
        'review_endpoint': reverse('student_data_review_request'),
        'risk_analysis_config': {
            'reviewEndpoint': reverse('student_data_review_request'),
            'toastMessage': request.session.pop('risk_analysis_toast', ''),
        },
    })


@role_required('student')
@require_POST
def request_data_review(request: HttpRequest) -> HttpResponse:
    student = get_object_or_404(
        visible_students(request.user).select_related('mentor__user', 'institution'),
        user=request.user,
    )
    form = DataReviewRequestForm(request.POST)
    if not form.is_valid():
        error = next(iter(form.errors.values()))[0]
        return _review_response(request, error, status=400, success=False)

    factor = form.cleaned_data['factor']
    message_text = form.cleaned_data['message']
    try:
        with transaction.atomic():
            review_request = DataReviewRequest.objects.create(
                user=request.user,
                factor=factor,
                message=message_text,
            )
            mentor = student.mentor
            if mentor and mentor.user_id:
                inbox_message = _create_inbox_message(
                    mentor.user,
                    request.user,
                    'help_requests',
                    f'Data review requested: {review_request.get_factor_display()}',
                    (
                        f'{student.name} requested a review of {review_request.get_factor_display()} data.\\n\\n'
                        f'{review_request.message}'
                    ),
                    related=student,
                )
                create_in_app_notification(
                    mentor.user,
                    'staff_update',
                    'Student data review requested',
                    f'A student requested a review of {review_request.get_factor_display()} data.',
                    inbox_message=inbox_message,
                )
    except IntegrityError:
        if DataReviewRequest.objects.filter(
            user=request.user,
            factor=factor,
            status=DataReviewRequest.STATUS_PENDING,
        ).exists():
            return _review_response(
                request,
                'You already have a pending data review request for this area.',
                status=409,
                success=False,
            )
        raise

    request.session['risk_analysis_toast'] = 'Data review requested.'
    return _review_response(request, 'Data review requested.', status=201)
