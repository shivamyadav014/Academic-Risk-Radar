from datetime import date, datetime, time

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    DataImportLog,
    LmsActivity,
)
from scoring.models import RiskSnapshot

from .services import record_audit


def _years_before(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year - years)
    except ValueError:
        return day.replace(year=day.year - years, day=28)


def purge_retained_academic_data(*, apply: bool = False, now: datetime | None = None) -> dict[str, int]:
    current_time = now or timezone.now()
    cutoff_date = _years_before(timezone.localtime(current_time).date(), settings.DATA_RETENTION_YEARS)
    cutoff_datetime = timezone.make_aware(
        datetime.combine(cutoff_date, time.min),
        timezone.get_current_timezone(),
    )
    eligible = {
        'attendance_records': AttendanceRecord.objects.filter(recorded_on__lt=cutoff_date),
        'assessment_records': AssessmentRecord.objects.filter(recorded_on__lt=cutoff_date),
        'assignment_submissions': AssignmentSubmission.objects.filter(due_date__lt=cutoff_date),
        'lms_activities': LmsActivity.objects.filter(activity_date__lt=cutoff_date),
        'risk_snapshots': RiskSnapshot.objects.filter(computed_at__lt=cutoff_datetime),
        'import_logs': DataImportLog.objects.filter(uploaded_at__lt=cutoff_datetime),
    }
    counts = {name: rows.count() for name, rows in eligible.items()}
    counts['cutoff_date'] = cutoff_date.isoformat()
    if not apply:
        counts['applied'] = 0
        return counts

    with transaction.atomic():
        for name, rows in eligible.items():
            if name == 'risk_snapshots':
                rows.purge_expired(cutoff_datetime)
            else:
                rows.delete()
        record_audit(
            'retention.academic_data_purged',
            details={
                'retention_years': settings.DATA_RETENTION_YEARS,
                'cutoff_date': cutoff_date.isoformat(),
                'eligible_counts': {name: count for name, count in counts.items() if name != 'cutoff_date'},
            },
        )
    counts['applied'] = 1
    return counts
