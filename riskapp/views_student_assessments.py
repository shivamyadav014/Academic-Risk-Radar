"""Student-only assessment page using the existing academic records."""
from datetime import datetime
from typing import Any

from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.views.generic import TemplateView

from ingestion.models import AssessmentRecord
from profiles.models import Student

from .access import user_role
from .services import assessment_logic
from .services.bands import ORANGE_MIN, TARGET


def assessment_rows_for(student: Student) -> list[dict[str, Any]]:
    """Return this student's joined assessment rows in the template's stable shape."""
    records = (
        AssessmentRecord.objects.filter(student=student)
        .select_related('course')
        .order_by('-recorded_on', '-pk')
    )
    rows = []
    for record in records:
        published_on = record.recorded_on
        if isinstance(published_on, datetime):
            published_on = published_on.date()
        rows.append({
            'course_code': record.course.code,
            'course_name': record.course.name,
            'title': record.assessment_name,
            'score': float(record.score),
            'max_score': float(record.max_score),
            'published_on': published_on,
        })
    return rows


class StudentAssessmentsView(LoginRequiredMixin, UserPassesTestMixin, TemplateView):
    """Render assessment data only for an authenticated student profile."""

    template_name = 'student/assessments.html'

    def test_func(self) -> bool:
        """Require both the student role and its linked student record."""
        user = self.request.user
        return user_role(user) == 'student' and hasattr(user, 'student_profile')

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        rows = assessment_rows_for(self.request.user.student_profile)
        term_start = settings.CURRENT_TERM_START
        current = assessment_logic.split_term(rows, term_start)[0]
        metrics = assessment_logic.kpis(current)
        courses = assessment_logic.per_course(current)
        context.update({
            'k': metrics,
            'courses': courses,
            'history': assessment_logic.add_deltas(rows, term_start),
            'chart': assessment_logic.chart_payload(current),
            'insights': assessment_logic.insights(
                courses,
                assessment_logic.sudden_drop(current),
                metrics,
            ),
            'ranges': assessment_logic.band_ranges(),
            'target': TARGET,
            'orange_min': ORANGE_MIN,
            'course_codes': [course['code'] for course in courses],
        })
        return context
