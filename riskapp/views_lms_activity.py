"""Student-only LMS activity dashboard."""

from __future__ import annotations

from datetime import date, timedelta

from django.conf import settings
from django.core.paginator import Paginator
from django.db.models import Case, IntegerField, Q, QuerySet, Value, When
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from governance.permissions import role_required
from ingestion.models import LmsActivity
from profiles.models import Student
from riskapp.lms_activity import (
    ACTIVE_STATUS_DAYS,
    ACTIVITY_STATUS_LABELS,
    activity_status,
    summary_for_student,
    weekly_chart_payload,
)

PAGE_SIZE = 10
SORT_FIELDS = {
    "course": "course__code",
    "logins": "login_count",
    "views": "resource_views",
    "date": "activity_date",
    "status": "status_order",
}
SORT_HEADERS = (
    ("course", "Course"),
    ("logins", "Logins"),
    ("views", "Resource views"),
    ("date", "Activity date"),
    ("status", "Status"),
)
RANGE_OPTIONS = (
    ("last7", "Last 7 days"),
    ("last28", "Last 28 days"),
    ("term", "This term"),
    ("all", "All"),
)


def _query_url(request: HttpRequest, *, keep_page: bool = False, **changes: str | None) -> str:
    params = request.GET.copy()
    if not keep_page:
        params.pop("page", None)
    for key, value in changes.items():
        if value is None or value == "":
            params.pop(key, None)
        else:
            params[key] = value
    query = params.urlencode()
    return f"{reverse('student_lms')}?{query}" if query else reverse("student_lms")


def _sort_headers(request: HttpRequest, active_sort: str) -> list[dict[str, str]]:
    headers = []
    for key, label in SORT_HEADERS:
        is_active = active_sort.lstrip("-") == key
        is_descending = active_sort.startswith("-") and is_active
        next_sort = key if is_descending else f"-{key}"
        headers.append(
            {
                "label": label,
                "href": _query_url(request, sort=next_sort),
                "aria_sort": "descending" if is_descending else "ascending" if is_active else "none",
                "arrow": "↓" if is_descending else "↑" if is_active else "",
            }
        )
    return headers


def _table_queryset(
    student: Student,
    request: HttpRequest,
    today: date,
    term_start: date,
) -> tuple[QuerySet[LmsActivity], str, str, str, date | None, str]:
    queryset = LmsActivity.objects.filter(student=student).select_related("course")
    search = request.GET.get("q", "").strip()[:100]
    course_filter = request.GET.get("course", "").strip()[:30]
    range_filter = request.GET.get("range", "all")
    if range_filter not in {value for value, _label in RANGE_OPTIONS}:
        range_filter = "all"
    date_filter = None
    requested_date = request.GET.get("date", "")
    if requested_date:
        try:
            date_filter = date.fromisoformat(requested_date)
        except ValueError:
            date_filter = None

    if date_filter:
        queryset = queryset.filter(activity_date=date_filter)
    elif range_filter == "last7":
        queryset = queryset.filter(activity_date__gte=today - timedelta(days=6))
    elif range_filter == "last28":
        queryset = queryset.filter(activity_date__gte=today - timedelta(days=27))
    elif range_filter == "term":
        queryset = queryset.filter(activity_date__gte=term_start)
    if course_filter:
        queryset = queryset.filter(course__code=course_filter)
    if search:
        queryset = queryset.filter(Q(course__code__icontains=search) | Q(course__name__icontains=search))

    sort_value = request.GET.get("sort", "-date")
    descending = sort_value.startswith("-")
    sort_key = sort_value[1:] if descending else sort_value
    if sort_key not in SORT_FIELDS:
        sort_key = "date"
        descending = True
    active_sort = f"-{sort_key}" if descending else sort_key
    if sort_key == "status":
        queryset = queryset.annotate(
            status_order=Case(
                When(login_count=0, resource_views=0, then=Value(2)),
                When(
                    activity_date__gte=today - timedelta(days=ACTIVE_STATUS_DAYS),
                    activity_date__lte=today,
                    then=Value(0),
                ),
                default=Value(1),
                output_field=IntegerField(),
            )
        )
    prefix = "-" if descending else ""
    return (
        queryset.order_by(f"{prefix}{SORT_FIELDS[sort_key]}", "pk"),
        search,
        course_filter,
        range_filter,
        date_filter,
        active_sort,
    )


@role_required("student")
@require_GET
def student_lms_activity(request: HttpRequest) -> HttpResponse:
    """Render the authenticated student's LMS activity dashboard."""
    student = get_object_or_404(
        Student.objects.select_related("institution", "mentor__user"),
        user=request.user,
    )
    today = timezone.localdate()
    term_start = settings.CURRENT_TERM_START
    summary = summary_for_student(student, today, term_start)
    queryset, search, course_filter, range_filter, date_filter, sort_value = _table_queryset(
        student,
        request,
        today,
        term_start,
    )
    page_obj = Paginator(queryset, PAGE_SIZE).get_page(request.GET.get("page"))

    table_rows = []
    for record in page_obj.object_list:
        status = activity_status(record.login_count, record.resource_views, record.activity_date, today)
        table_rows.append(
            {
                "record": record,
                "status": status,
                "status_label": ACTIVITY_STATUS_LABELS[status],
                "earlier_term": record.activity_date < term_start,
            }
        )

    available_courses = (
        LmsActivity.objects.filter(student=student)
        .order_by()
        .values_list("course__code", flat=True)
        .distinct()
        .order_by("course__code")
    )
    course_links = [
        {"label": "All courses", "value": "", "href": _query_url(request, course=None)},
        *[{"label": code, "value": code, "href": _query_url(request, course=code)} for code in available_courses],
    ]
    range_links = [
        {
            "label": label,
            "value": key,
            "href": _query_url(
                request,
                **{"range": None if key == "all" else key, "date": None},
            ),
        }
        for key, label in RANGE_OPTIONS
    ]
    page_urls = {
        "previous": _query_url(request, keep_page=True, page=str(page_obj.previous_page_number()))
        if page_obj.has_previous()
        else None,
        "next": _query_url(request, keep_page=True, page=str(page_obj.next_page_number()))
        if page_obj.has_next()
        else None,
    }
    calendar_weeks = []
    displayed_months = set()
    summary_calendar_weeks = summary["calendar_weeks"]
    for week in summary_calendar_weeks:
        first_visible_day = next((day for day in week["days"] if not day["empty"]), None)
        month = first_visible_day["date"].month if first_visible_day else None
        label = ""
        if month is not None and month not in displayed_months:
            label = first_visible_day["date"].strftime("%b")
            displayed_months.add(month)
        calendar_weeks.append(
            {
                **week,
                "label": label,
                "days": [
                    {
                        **day,
                        "href": _query_url(request, date=day["iso"], range=None)
                        if not day["empty"]
                        else "",
                        "selected": date_filter == day.get("date"),
                    }
                    for day in week["days"]
                ],
            }
        )
    chart = weekly_chart_payload(summary, course_filter)
    sync_stale = summary["sync_stale"]
    return render(
        request,
        "riskapp/student/lms_activity.html",
        {
            "student": student,
            "section": "lms",
            "section_page": {
                "title": "LMS activity",
                "description": "Your recent learning-platform activity.",
            },
            "today": today,
            "term_start": term_start,
            "summary": summary,
            "chart": chart,
            "calendar_weeks": calendar_weeks,
            "table_rows": table_rows,
            "page_obj": page_obj,
            "page_urls": page_urls,
            "search": search,
            "active_sort": sort_value,
            "selected_course": course_filter,
            "selected_range": range_filter,
            "selected_date": date_filter,
            "course_links": course_links,
            "range_links": range_links,
            "sort_headers": _sort_headers(request, sort_value),
            "sync_stale": sync_stale,
            "clear_date_url": _query_url(request, date=None) if date_filter else "",
            "data": {"searchShortcut": "/"},
        },
    )
