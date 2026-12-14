"""Student-scoped LMS activity summaries and chart data."""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, timedelta
from typing import Any, Sequence

from django.conf import settings
from django.core.cache import cache
from django.db.models import Max
from django.utils import timezone

from ingestion.models import DataImportLog, LmsActivity
from profiles.models import Student

SUMMARY_CACHE_SECONDS = 60
RECENCY_FULL_DAYS = 3
RECENCY_ZERO_DAYS = 21
FREQUENCY_WINDOW_DAYS = 28
FREQUENCY_TARGET_DAYS = 12
STRONG_MIN = 65
STEADY_MIN = 35
ACTIVE_STATUS_DAYS = 7
INACTIVE_COURSE_DAYS = 14
HEATMAP_LEVEL_2_MIN = 3
HEATMAP_LEVEL_3_MIN = 6
CHART_WIDTH = 960
CHART_HEIGHT = 280
CHART_LEFT = 54
CHART_RIGHT = 940
CHART_TOP = 24
CHART_BOTTOM = 228

ENGAGEMENT_LABELS = {
    "strong": "Strong",
    "steady": "Steady",
    "quiet": "Quiet",
}
ENGAGEMENT_MESSAGES = {
    "strong": "You have been checking in regularly. Keep building on what works.",
    "steady": "A few consistent check-ins can support your learning.",
    "quiet": "A small next step is enough. Reach out if you would like support.",
}
ENGAGEMENT_EXPLANATION = (
    "This recent-activity measure combines how recently you logged in or viewed resources "
    "with your active days in the last 28 days. Recency reaches zero after 21 days, and "
    "12 active days meets the frequency target."
)
ACTIVITY_STATUS_LABELS = {
    "active": "Active",
    "low": "Low",
    "none": "No activity",
}


def engagement_level(score: int) -> str:
    """Return a supportive engagement indicator, not a grade or ranking."""
    if not 0 <= score <= 100:
        raise ValueError("Engagement score must be between 0 and 100.")
    if score >= STRONG_MIN:
        return "strong"
    if score >= STEADY_MIN:
        return "steady"
    return "quiet"


def _recency_score(last_active: date | None, today: date) -> int:
    if last_active is None:
        return 0
    days_since = max((today - last_active).days, 0)
    if days_since <= RECENCY_FULL_DAYS:
        return 100
    if days_since >= RECENCY_ZERO_DAYS:
        return 0
    return round(100 * (RECENCY_ZERO_DAYS - days_since) / (RECENCY_ZERO_DAYS - RECENCY_FULL_DAYS))


def _engagement_score(last_active: date | None, active_days: int, today: date) -> tuple[int, int, int]:
    recency = _recency_score(last_active, today)
    frequency = min(100, round(active_days / FREQUENCY_TARGET_DAYS * 100))
    return round((recency + frequency) / 2), recency, frequency


def activity_status(login_count: int, resource_views: int, activity_date: date, today: date) -> str:
    """Classify a daily row as active, low-recency, or no recorded activity."""
    if login_count == 0 and resource_views == 0:
        return "none"
    days_since = (today - activity_date).days
    if 0 <= days_since <= ACTIVE_STATUS_DAYS:
        return "active"
    return "low"


def _date_label(value: date) -> str:
    return f"{value.strftime('%b')} {value.day}"


def _empty_week(start: date) -> dict[str, Any]:
    return {"start": start, "logins": 0, "views": 0}


def _summary_cache_key(user_id: int, today: date, term_start: date) -> str:
    return f"lms-activity-summary-v4:{user_id}:{today.isoformat()}:{term_start.isoformat()}"


def invalidate_summary_for_user(
    user_id: int,
    *,
    today: date | None = None,
    term_start: date | None = None,
) -> None:
    """Invalidate the current-term LMS summary after source activity changes."""
    cache.delete(
        _summary_cache_key(
            user_id,
            today or timezone.localdate(),
            term_start or settings.CURRENT_TERM_START,
        )
    )


def _calendar_data(
    active_by_day: dict[date, Sequence[int]],
    today: date,
    first_day: date,
) -> list[dict[str, Any]]:
    current_week = today - timedelta(days=today.weekday())
    first_week = first_day - timedelta(days=first_day.weekday())
    week_count = ((current_week - first_week).days // 7) + 1
    weeks = []
    for week_index in range(week_count):
        week_start = first_week + timedelta(weeks=week_index)
        days = []
        for weekday in range(7):
            current = week_start + timedelta(days=weekday)
            if current < first_day or current > today:
                days.append({"empty": True, "weekday": weekday})
                continue
            logins, views = active_by_day.get(current, (0, 0))
            actions = logins + views
            if actions == 0:
                intensity = 0
            elif actions < HEATMAP_LEVEL_2_MIN:
                intensity = 1
            elif actions < HEATMAP_LEVEL_3_MIN:
                intensity = 2
            else:
                intensity = 3
            login_word = "login" if logins == 1 else "logins"
            view_word = "view" if views == 1 else "views"
            days.append(
                {
                    "date": current,
                    "iso": current.isoformat(),
                    "day": current.day,
                    "weekday": weekday,
                    "empty": False,
                    "intensity": intensity,
                    "logins": logins,
                    "views": views,
                    "title": f"{_date_label(current)}: {logins} {login_word}, {views} {view_word}",
                    "month_label": current.strftime("%b") if current.day <= 7 else "",
                }
            )
        label_day = next((day["date"] for day in days if not day["empty"]), week_start)
        weeks.append({"start": week_start, "label": label_day.strftime("%b"), "days": days})
    return weeks


def _prior_active_insight(weekly: Sequence[dict[str, Any]], today: date) -> str | None:
    current_week = today - timedelta(days=today.weekday())
    completed_prior_weeks = [week for week in weekly if week["start"] < current_week]
    best_run: list[dict[str, Any]] = []
    run: list[dict[str, Any]] = []
    for week in completed_prior_weeks:
        if week["logins"] + week["views"] > 0:
            run.append(week)
            if len(run) > len(best_run):
                best_run = run.copy()
        else:
            run = []
    if len(best_run) < 3:
        return None
    first = _date_label(best_run[0]["start"])
    last = _date_label(best_run[-1]["start"] + timedelta(days=6))
    return f"You were active every week from {first} to {last}."


def calculate_summary(
    rows: Sequence[dict[str, Any]],
    today: date,
    term_start: date | None,
) -> dict[str, Any]:
    """Calculate scoped KPIs, course insights, weekly totals, and calendar cells."""
    current_rows = [
        row for row in rows
        if row["activity_date"] <= today
        and (term_start is None or row["activity_date"] >= term_start)
    ]
    period_start = term_start or min(
        (row["activity_date"] for row in current_rows),
        default=today,
    )
    grouped: dict[str, dict[str, Any]] = {}
    last_active: date | None = None
    active_dates: set[date] = set()
    latest_record_date = max((row["activity_date"] for row in current_rows), default=None)
    recent_start = today - timedelta(days=FREQUENCY_WINDOW_DAYS - 1)

    week_count = max(0, math.ceil(((today - period_start).days + 1) / 7))
    weekly = [_empty_week(period_start + timedelta(days=7 * index)) for index in range(week_count)]
    course_weekly: dict[str, list[dict[str, Any]]] = {}
    calendar_start = today.replace(month=1, day=1)
    active_by_day: dict[date, list[int]] = defaultdict(lambda: [0, 0])

    for row in rows:
        day = row["activity_date"]
        logins = row["login_count"]
        views = row["resource_views"]
        if calendar_start <= day <= today and (logins > 0 or views > 0):
            active_by_day[day][0] += logins
            active_by_day[day][1] += views

    for row in current_rows:
        code = row["course__code"]
        course = grouped.setdefault(
            code,
            {
                "course_code": code,
                "course_name": row["course__name"],
                "logins": 0,
                "views": 0,
                "active_dates": set(),
                "recent_active_dates": set(),
                "last_active": None,
            },
        )
        logins = row["login_count"]
        views = row["resource_views"]
        day = row["activity_date"]
        course["logins"] += logins
        course["views"] += views
        if logins > 0 or views > 0:
            active_dates.add(day)
            course["active_dates"].add(day)
            last_active = max(last_active, day) if last_active else day
            course["last_active"] = max(course["last_active"], day) if course["last_active"] else day
            if day >= recent_start:
                course["recent_active_dates"].add(day)

        week_index = (day - period_start).days // 7
        weekly[week_index]["logins"] += logins
        weekly[week_index]["views"] += views
        course_weekly.setdefault(code, [_empty_week(week["start"]) for week in weekly])
        course_weekly[code][week_index]["logins"] += logins
        course_weekly[code][week_index]["views"] += views

    for week in weekly:
        week["total"] = week["logins"] + week["views"]
    for course_weeks in course_weekly.values():
        for week in course_weeks:
            week["total"] = week["logins"] + week["views"]

    active_days_last_28 = len({day for day in active_dates if recent_start <= day <= today})
    score, recency_score, frequency_score = _engagement_score(
        last_active,
        active_days_last_28,
        today,
    )
    level = engagement_level(score)
    days_since = (today - last_active).days if last_active else None
    course_engagement = []
    for course in grouped.values():
        recent_days = len(course["recent_active_dates"])
        course_score, _course_recency, _course_frequency = _engagement_score(
            course["last_active"],
            recent_days,
            today,
        )
        inactive_days = (today - course["last_active"]).days if course["last_active"] is not None else None
        course_engagement.append(
            {
                "course_code": course["course_code"],
                "course_name": course["course_name"],
                "logins": course["logins"],
                "views": course["views"],
                "active_days": len(course["active_dates"]),
                "recent_active_days": recent_days,
                "last_active": course["last_active"],
                "engagement_score": course_score,
                "engagement_level": engagement_level(course_score),
                "inactive_14_days": inactive_days is None or inactive_days >= INACTIVE_COURSE_DAYS,
            }
        )
    course_engagement.sort(key=lambda item: (item["engagement_score"], item["course_code"]))
    focus = course_engagement[0] if course_engagement else None
    if last_active:
        pattern = (
            f"No activity recorded since {_date_label(last_active)}. "
            "This may be a data sync issue, so check with your instructor or mentor."
        )
    else:
        pattern = (
            "No activity has been recorded this term. This may be a data sync issue, "
            "so check with your instructor or mentor."
        )
    focus_insight = (
        f"{focus['course_code']} has the fewest recent check-ins. If useful, this could be a gentle place to start."
        if focus
        else "Course activity will appear here when it is available."
    )

    return {
        "engagement_score": score,
        "engagement_level": level,
        "engagement_label": ENGAGEMENT_LABELS[level],
        "engagement_message": ENGAGEMENT_MESSAGES[level],
        "engagement_explanation": ENGAGEMENT_EXPLANATION,
        "gauge_offset": 100 - score,
        "recency_score": recency_score,
        "frequency_score": frequency_score,
        "active_days_28": active_days_last_28,
        "logins": sum(row["login_count"] for row in current_rows),
        "views": sum(row["resource_views"] for row in current_rows),
        "days_since_last_activity": days_since,
        "last_active": last_active,
        "latest_record_date": latest_record_date,
        "weekly": weekly,
        "course_weekly": course_weekly,
        "calendar_weeks": _calendar_data(active_by_day, today, calendar_start),
        "courses": course_engagement,
        "focus_insight": focus_insight,
        "pattern_insight": pattern,
        "prior_active_insight": _prior_active_insight(weekly, today),
        "active_days_term": len(active_dates),
    }


def summary_for_student(
    student: Student,
    today: date,
    term_start: date | None,
    course_ids: Sequence[int] | None = None,
) -> dict[str, Any]:
    """Return a student-only LMS summary, optionally scoped to all-time or courses."""
    activity = LmsActivity.objects.filter(
        student_id=student.pk,
        activity_date__lte=today,
    )
    if term_start is not None:
        calendar_start = today.replace(month=1, day=1)
        activity = activity.filter(activity_date__gte=min(term_start, calendar_start))
    if course_ids is not None:
        activity = activity.filter(course_id__in=course_ids)
    rows = list(activity.values(
            "course__code",
            "course__name",
            "activity_date",
            "login_count",
            "resource_views",
        ))
    summary = calculate_summary(rows, today, term_start)
    summary["last_updated"] = None
    if student.institution_id:
        summary["last_updated"] = DataImportLog.objects.filter(
            source_type="lms",
            institution_id=student.institution_id,
            status__in=("success", "partial"),
        ).aggregate(value=Max("uploaded_at"))["value"]
    summary["sync_stale"] = bool(
        summary["latest_record_date"] and (today - summary["latest_record_date"]).days > ACTIVE_STATUS_DAYS
    )
    return summary


def weekly_chart_payload(
    summary: dict[str, Any],
    selected_course: str = "",
) -> dict[str, Any]:
    """Build accessible inline-SVG coordinates for the selected course or all courses."""
    if selected_course:
        weeks = summary["course_weekly"].get(
            selected_course,
            [_empty_week(week["start"]) for week in summary["weekly"]],
        )
    else:
        weeks = summary["weekly"]
    if not weeks:
        return {"weeks": [], "ticks": [], "average_y": None, "summary": ""}

    values = [{**week, "total": week.get("total", week["logins"] + week["views"])} for week in weeks]
    average = sum(week["total"] for week in values) / len(values)
    maximum = max(1, math.ceil(max([average, *(week["total"] for week in values)])))
    plot_height = CHART_BOTTOM - CHART_TOP
    plot_width = CHART_RIGHT - CHART_LEFT
    step = plot_width / len(values)
    bar_width = max(4, min(22, step * 0.56))

    for index, week in enumerate(values):
        total_height = week["total"] / maximum * plot_height
        login_height = week["logins"] / maximum * plot_height
        views_height = week["views"] / maximum * plot_height
        week.update(
            {
                "x": CHART_LEFT + step * index + (step - bar_width) / 2,
                "bar_width": bar_width,
                "login_y": CHART_BOTTOM - login_height,
                "login_height": login_height,
                "views_y": CHART_BOTTOM - total_height,
                "views_height": views_height,
                "label": _date_label(week["start"]),
                "show_label": index == 0 or index % 4 == 0 or index == len(values) - 1,
                "title": (f"{_date_label(week['start'])}: {week['logins']} logins, {week['views']} resource views"),
            }
        )

    raw_ticks = sorted({0, max(1, round(maximum / 2)), maximum})
    ticks = [
        {
            "value": value,
            "y": CHART_BOTTOM - value / maximum * plot_height,
        }
        for value in raw_ticks
    ]
    average_y = CHART_BOTTOM - average / maximum * plot_height
    logins = sum(week["logins"] for week in values)
    views = sum(week["views"] for week in values)
    weekly_average = average
    text_summary = (
        f"{len(values)} weeks: {logins} logins and {views} resource views. "
        f"Your average is {weekly_average:.1f} actions per week."
    )
    return {
        "weeks": values,
        "ticks": ticks,
        "average_y": average_y,
        "average": round(weekly_average, 1),
        "summary": text_summary,
        "width": CHART_WIDTH,
        "height": CHART_HEIGHT,
        "left": CHART_LEFT,
        "right": CHART_RIGHT,
        "top": CHART_TOP,
        "bottom": CHART_BOTTOM,
    }
