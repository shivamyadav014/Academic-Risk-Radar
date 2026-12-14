"""Student-only assignment tracker page and actions."""
from __future__ import annotations

from django.conf import settings
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import (
    Case,
    DurationField,
    ExpressionWrapper,
    F,
    IntegerField,
    Q,
    QuerySet,
    Value,
    When,
)
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from governance.permissions import role_required
from ingestion.models import AssignmentSubmission
from profiles.models import Student
from riskapp.access import user_role
from riskapp.assignment_tracker import (
    STATUS_LABELS as ASSIGNMENT_STATUS_LABELS,
)
from riskapp.assignment_tracker import (
    assignment_row,
    assignment_status,
    assignment_summary,
    assignment_timing,
)
from riskapp.inbox import _create_inbox_message
from riskapp.models import ExtensionRequest, StudentAssignmentNote
from riskapp.services import create_in_app_notification

PAGE_SIZE = 8
NOTE_MAX_LENGTH = 2000
STATUS_LABELS = {
    'submitted': 'Submitted',
    'overdue': 'Overdue',
    'upcoming': 'Upcoming',
}
FILTER_LABELS = STATUS_LABELS.copy()
SORT_FIELDS = {
    'assignment': 'assignment_name',
    'course': 'course__code',
    'status': 'status_order',
    'due': 'due_date',
    'submitted': 'submitted_on',
    'timing': 'timing_order',
}
SORT_HEADERS = (
    ('assignment', 'Assignment'),
    ('course', 'Course'),
    ('status', 'Status'),
    ('due', 'Due'),
    ('submitted', 'Submitted'),
    ('timing', 'Timing'),
)


def _student_for_request(request: HttpRequest) -> Student:
    return get_object_or_404(
        Student.objects.select_related('mentor__user'),
        user=request.user,
    )


def _query_url(request: HttpRequest, *, keep_page: bool = False, **changes: str | None) -> str:
    params = request.GET.copy()
    if not keep_page:
        params.pop('page', None)
    for key, value in changes.items():
        if value is None or value == '':
            params.pop(key, None)
        else:
            params[key] = value
    query = params.urlencode()
    return f'{reverse("student_assignments")}?{query}' if query else reverse('student_assignments')


def _assignment_queryset(
    student: Student,
    today,
    request: HttpRequest,
) -> tuple[QuerySet[AssignmentSubmission], str, str, str, str]:
    queryset = AssignmentSubmission.objects.filter(student=student).select_related('course')
    search = request.GET.get('q', '').strip()[:100]
    status_filter = request.GET.get('status', '')
    course_filter = request.GET.get('course', '')

    if search:
        queryset = queryset.filter(
            Q(assignment_name__icontains=search)
            | Q(course__code__icontains=search)
            | Q(course__name__icontains=search)
        )
    if status_filter == 'submitted':
        queryset = queryset.filter(submitted=True)
    elif status_filter == 'overdue':
        queryset = queryset.filter(submitted=False, due_date__lt=today)
    elif status_filter == 'upcoming':
        queryset = queryset.filter(submitted=False, due_date__gte=today)
    if course_filter:
        queryset = queryset.filter(course__code=course_filter)

    sort_value = request.GET.get('sort', 'due')
    descending = sort_value.startswith('-')
    sort_key = sort_value[1:] if descending else sort_value
    if sort_key not in SORT_FIELDS:
        sort_key = 'due'
        descending = False
    active_sort = f'-{sort_key}' if descending else sort_key

    if sort_key == 'status':
        queryset = queryset.annotate(
            status_order=Case(
                When(submitted=True, then=Value(0)),
                When(submitted=False, due_date__lt=today, then=Value(1)),
                default=Value(2),
                output_field=IntegerField(),
            )
        )
    elif sort_key == 'timing':
        queryset = queryset.annotate(
            timing_order=ExpressionWrapper(
                F('due_date') - F('submitted_on'),
                output_field=DurationField(),
            )
        )

    sort_field = SORT_FIELDS[sort_key]
    prefix = '-' if descending else ''
    return queryset.order_by(f'{prefix}{sort_field}', 'pk'), search, status_filter, course_filter, active_sort


def _sort_headers(request: HttpRequest, active_sort: str) -> list[dict[str, str]]:
    headers = []
    for key, label in SORT_HEADERS:
        is_active = active_sort.lstrip('-') == key
        is_descending = active_sort.startswith('-') and is_active
        next_sort = key if is_descending else f'-{key}'
        headers.append({
            'key': key,
            'label': label,
            'href': _query_url(request, sort=next_sort),
            'aria_sort': 'descending' if is_descending else 'ascending' if is_active else 'none',
            'arrow': '↓' if is_descending else '↑' if is_active else '',
        })
    return headers


@role_required('student')
@require_GET
def student_assignment_tracker(request: HttpRequest) -> HttpResponse:
    """Render the authenticated student's assignments and current-term summary."""
    student = _student_for_request(request)
    today = timezone.localdate()
    term_start = settings.CURRENT_TERM_START
    summary = assignment_summary(student, today)
    queryset, search, status_filter, course_filter, sort_value = _assignment_queryset(student, today, request)
    page_obj = Paginator(queryset, PAGE_SIZE).get_page(request.GET.get('page'))

    rows = []
    for assignment in page_obj.object_list:
        row = assignment_row(assignment, today, term_start)
        row.update({
            'detail_url': reverse('assignment_detail', args=(assignment.pk,)),
            'note_url': reverse('assignment_note', args=(assignment.pk,)),
            'extension_url': reverse('assignment_extension_request', args=(assignment.pk,)),
        })
        rows.append(row)

    available_courses = student.assignments.order_by().values_list('course__code', flat=True).distinct().order_by(
        'course__code'
    )
    course_links = [{'label': 'All courses', 'value': '', 'href': _query_url(request, course=None)}]
    course_links.extend(
        {'label': code, 'value': code, 'href': _query_url(request, course=code)}
        for code in available_courses
    )
    status_links = [
        {'label': 'All', 'value': '', 'href': _query_url(request, status=None)},
        *[
            {
                'label': label,
                'value': key,
                'href': _query_url(request, status=key),
            }
            for key, label in FILTER_LABELS.items()
        ],
    ]
    page_urls = {
        'previous': _query_url(request, keep_page=True, page=str(page_obj.previous_page_number()))
        if page_obj.has_previous() else None,
        'next': _query_url(request, keep_page=True, page=str(page_obj.next_page_number()))
        if page_obj.has_next() else None,
    }

    return render(request, 'riskapp/student/assignment_tracker.html', {
        'student': student,
        'section': 'assignments',
        'section_page': {
            'title': 'Assignment tracker',
            'description': 'Submitted work and upcoming due dates.',
        },
        'today': today,
        'term_start': term_start,
        'summary': summary,
        'rows': rows,
        'page_obj': page_obj,
        'page_urls': page_urls,
        'search': search,
        'selected_status': status_filter,
        'selected_course': course_filter,
        'active_sort': sort_value,
        'status_links': status_links,
        'course_links': course_links,
        'sort_headers': _sort_headers(request, sort_value),
        'data': {
            'endpointBase': f'{reverse("student_assignments").rstrip("/")}/',
            'noteMaxLength': NOTE_MAX_LENGTH,
            'searchShortcut': '/',
        },
    })


@role_required('student')
@require_GET
def assignment_detail(request: HttpRequest, assignment_id: int) -> JsonResponse:
    """Return one assignment and only the requesting student's private note."""
    student = _student_for_request(request)
    assignment = get_object_or_404(
        AssignmentSubmission.objects.select_related('course').filter(student=student),
        pk=assignment_id,
    )
    note = StudentAssignmentNote.objects.filter(user=request.user, assignment=assignment).first()
    today = timezone.localdate()
    return JsonResponse({
        'id': assignment.pk,
        'title': assignment.assignment_name,
        'course': assignment.course.code,
        'courseName': assignment.course.name,
        'status': assignment_status(assignment, today),
        'statusLabel': ASSIGNMENT_STATUS_LABELS[assignment_status(assignment, today)],
        'dueDate': assignment.due_date.isoformat() if assignment.due_date else None,
        'submittedOn': assignment.submitted_on.isoformat() if assignment.submitted_on else None,
        'timing': assignment_timing(assignment, today),
        'submitted': assignment.submitted,
        'note': note.text if note else '',
    })


@role_required('student')
@require_POST
def assignment_note(request: HttpRequest, assignment_id: int) -> JsonResponse:
    """Create or update a note owned by the authenticated student."""
    student = _student_for_request(request)
    assignment = get_object_or_404(
        AssignmentSubmission.objects.filter(student=student),
        pk=assignment_id,
    )
    text = request.POST.get('text', '').strip()
    if len(text) > NOTE_MAX_LENGTH:
        return JsonResponse(
            {'error': f'Notes must be {NOTE_MAX_LENGTH} characters or fewer.'},
            status=400,
        )
    note = StudentAssignmentNote.objects.update_or_create(
        user=request.user,
        assignment=assignment,
        defaults={'text': text},
    )[0]
    return JsonResponse({'saved': True, 'updatedAt': note.updated_at.isoformat()})


@role_required('student')
@require_POST
def assignment_extension_request(request: HttpRequest, assignment_id: int) -> JsonResponse:
    """Create a pending extension request and notify the assigned mentor."""
    student = _student_for_request(request)
    assignment = get_object_or_404(
        AssignmentSubmission.objects.select_related('course').filter(student=student),
        pk=assignment_id,
    )
    if assignment.submitted:
        return JsonResponse({'error': 'An extension can only be requested for unsubmitted work.'}, status=400)

    mentor_user = student.mentor.user if student.mentor_id else None
    mentor_can_receive = (
        mentor_user is not None
        and mentor_user.is_active
        and user_role(mentor_user) == 'mentor'
    )
    with transaction.atomic():
        extension_request = ExtensionRequest.objects.create(student=student, assignment=assignment)
        if mentor_user is not None and mentor_can_receive:
            body = (
                f'{student.name} requested more time for {assignment.assignment_name} '
                f'({assignment.course.code}).'
            )
            message = _create_inbox_message(
                mentor_user,
                request.user,
                'support_flags',
                'Assignment extension request',
                body,
                related=student,
                group_key=f'assignment-extension-{extension_request.pk}',
                institution_id=student.institution_id,
            )
            create_in_app_notification(
                mentor_user,
                'staff_update',
                'Assignment extension request',
                'An assigned student has requested more time for an assignment.',
                inbox_message=message,
            )

    message = (
        'Your request was sent to your mentor.'
        if mentor_can_receive
        else 'Your request was saved, but there is no active assigned mentor to notify yet.'
    )
    return JsonResponse(
        {'requested': True, 'message': message, 'status': extension_request.status},
        status=201,
    )
