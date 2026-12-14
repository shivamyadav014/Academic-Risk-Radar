"""Student-only mentoring page and request actions."""

from __future__ import annotations

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from governance.permissions import role_required
from interventions.models import MentorChatRequest
from interventions.services import (
    cancel_mentor_chat_request,
    create_mentor_chat_request,
    remind_mentor_chat_request,
    update_mentor_chat_note,
)

from .access import visible_students
from .services import record_audit
from .student_mentoring import mentoring_page_data


def _student_for_request(request: HttpRequest):
    return get_object_or_404(
        visible_students(request.user).select_related("mentor", "institution"),
        user=request.user,
    )


def _request_for_student(request_id: int, student):
    return get_object_or_404(
        MentorChatRequest.objects.filter(
            student_id=student.pk,
            status__in=MentorChatRequest.OPEN_STATUSES,
        ),
        pk=request_id,
    )


def _wants_json(request: HttpRequest) -> bool:
    return "application/json" in request.headers.get("Accept", "")


def _success_response(request: HttpRequest, message: str) -> HttpResponse:
    if _wants_json(request):
        return JsonResponse({"ok": True, "message": message})
    messages.success(request, message)
    return redirect("student_mentoring")


def _error_response(
    request: HttpRequest,
    message: str,
    *,
    status: int = 400,
) -> HttpResponse:
    if _wants_json(request):
        return JsonResponse({"ok": False, "message": message}, status=status)
    messages.error(request, message)
    return redirect("student_mentoring")


def _validation_message(error: ValidationError) -> str:
    return "; ".join(str(message) for message in error.messages)


@role_required("student")
@require_GET
def student_mentoring(request: HttpRequest) -> HttpResponse:
    student = _student_for_request(request)
    context = {
        "student": student,
        "section": "mentoring",
        "section_page": {
            "title": "Mentoring sessions",
            "description": "Connect with your mentor and keep track of your support sessions.",
        },
        **mentoring_page_data(student),
    }
    return render(request, "riskapp/student/mentoring.html", context)


@role_required("student")
@require_POST
def create_student_mentoring_request(request: HttpRequest) -> HttpResponse:
    student = _student_for_request(request)
    try:
        chat_request, created = create_mentor_chat_request(
            student,
            message=request.POST.get("message", ""),
            reason=request.POST.get("reason", ""),
            preferred_time=request.POST.get("preferred_time", ""),
        )
    except ValidationError as error:
        return _error_response(request, _validation_message(error))
    if not created:
        requested = timezone.localtime(chat_request.created_at)
        requested_on = f"{requested:%b} {requested.day}, {requested:%Y}"
        return _error_response(
            request,
            f"You already have an open request from {requested_on}.",
            status=409,
        )
    record_audit(
        "mentor_chat.requested",
        actor=request.user.username,
        institution_id=student.institution_id,
        details={"request_id": chat_request.pk, "reason": chat_request.reason},
    )
    return _success_response(request, "Your session request was sent to your mentor.")


@role_required("student")
@require_POST
def update_student_mentoring_note(request: HttpRequest, request_id: int) -> HttpResponse:
    student = _student_for_request(request)
    chat_request = _request_for_student(request_id, student)
    try:
        update_mentor_chat_note(chat_request, request.POST.get("message", ""))
    except ValidationError as error:
        return _error_response(request, _validation_message(error))
    record_audit(
        "mentor_chat.note_updated",
        actor=request.user.username,
        institution_id=student.institution_id,
        details={"request_id": chat_request.pk},
    )
    return _success_response(request, "Your note has been updated.")


@role_required("student")
@require_POST
def remind_student_mentoring_request(request: HttpRequest, request_id: int) -> HttpResponse:
    student = _student_for_request(request)
    chat_request = _request_for_student(request_id, student)
    try:
        remind_mentor_chat_request(chat_request)
    except ValidationError as error:
        return _error_response(request, _validation_message(error), status=429)
    record_audit(
        "mentor_chat.reminded",
        actor=request.user.username,
        institution_id=student.institution_id,
        details={"request_id": chat_request.pk},
    )
    return _success_response(request, "A reminder was sent to your mentor.")


@role_required("student")
@require_POST
def cancel_student_mentoring_request(request: HttpRequest, request_id: int) -> HttpResponse:
    student = _student_for_request(request)
    chat_request = _request_for_student(request_id, student)
    try:
        cancel_mentor_chat_request(chat_request)
    except ValidationError as error:
        return _error_response(request, _validation_message(error))
    record_audit(
        "mentor_chat.cancelled",
        actor=request.user.username,
        institution_id=student.institution_id,
        details={"request_id": chat_request.pk},
    )
    return _success_response(request, "Your request was cancelled.")
