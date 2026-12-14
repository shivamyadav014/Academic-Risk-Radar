from datetime import date
from urllib.parse import urlsplit

import requests
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import IntegrityError, transaction
from django.utils.dateparse import parse_date

from ingestion.models import DataImportLog, LmsActivity, QuarantinedRecord
from ingestion.services import persist_quarantined_rows
from profiles.models import (
    Course,
    Institution,
    Student,
)

from ..services import record_audit


class MoodleIntegrationError(RuntimeError):
    pass


class MoodleClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        timeout: int = 15,
        allow_insecure_localhost: bool = False,
    ):
        parsed = urlsplit(base_url)
        local_hosts = {'localhost', '127.0.0.1', '::1'}
        if parsed.scheme != 'https' and not (
            allow_insecure_localhost and parsed.scheme == 'http' and parsed.hostname in local_hosts
        ):
            raise ImproperlyConfigured('Moodle Web Services must use HTTPS outside local development.')
        if not parsed.netloc:
            raise ImproperlyConfigured('MOODLE_BASE_URL must be an absolute URL.')
        if not token:
            raise ImproperlyConfigured('MOODLE_TOKEN is required for Moodle Web Services.')
        self.endpoint = f'{base_url.rstrip("/")}/webservice/rest/server.php'
        self.token = token
        self.timeout = timeout

    def call(self, function: str, **parameters):
        payload = {
            'wstoken': self.token,
            'wsfunction': function,
            'moodlewsrestformat': 'json',
            **parameters,
        }
        try:
            response = requests.post(self.endpoint, data=payload, timeout=self.timeout)
            response.raise_for_status()
            result = response.json()
        except requests.RequestException as exc:
            raise MoodleIntegrationError('Moodle Web Services request failed.') from exc
        except ValueError as exc:
            raise MoodleIntegrationError('Moodle returned a non-JSON response.') from exc
        if isinstance(result, dict) and result.get('exception'):
            error_code = result.get('errorcode', 'unknown')
            raise MoodleIntegrationError(f'Moodle rejected the Web Services call ({error_code}).')
        return result


def configured_moodle_client() -> MoodleClient:
    if not settings.MOODLE_BASE_URL or not settings.MOODLE_TOKEN:
        raise ImproperlyConfigured('Configure MOODLE_BASE_URL and MOODLE_TOKEN before syncing Moodle.')
    return MoodleClient(
        settings.MOODLE_BASE_URL,
        settings.MOODLE_TOKEN,
        timeout=settings.MOODLE_TIMEOUT_SECONDS,
        allow_insecure_localhost=settings.DEBUG,
    )


def _validated_activity(institution: Institution, row: dict) -> tuple[Student, Course, date, int, int]:
    if not isinstance(row, dict):
        raise ValueError('Each Moodle activity row must be a JSON object.')
    student_id = str(row.get('student_id', '')).strip()
    course_code = str(row.get('course_code', '')).strip()
    if not student_id or not course_code:
        raise ValueError('student_id and course_code are required.')
    activity_date = parse_date(str(row.get('activity_date', '')))
    if activity_date is None:
        raise ValueError('activity_date must use YYYY-MM-DD.')

    counts = []
    for field in ('login_count', 'resource_views'):
        value = row.get(field)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f'{field} must be a non-negative integer.')
        counts.append(value)

    student = Student.objects.get(institution=institution, student_id=student_id)
    course = Course.objects.get(institution=institution, code=course_code)
    return student, course, activity_date, counts[0], counts[1]


def import_moodle_activity(institution: Institution, rows: list[dict]) -> DataImportLog:
    log = DataImportLog.objects.create(
        source_type='lms',
        status='success',
        total_records=len(rows),
        institution=institution,
        filename='moodle-web-services',
    )
    processed = 0
    quarantined = 0
    quarantine_rows = []
    affected_user_ids = set()
    for row_number, row in enumerate(rows, start=1):
        try:
            with transaction.atomic():
                student, course, activity_date, login_count, resource_views = _validated_activity(
                    institution, row
                )
                LmsActivity.objects.update_or_create(
                    student=student,
                    course=course,
                    activity_date=activity_date,
                    defaults={
                        'login_count': login_count,
                        'resource_views': resource_views,
                        'institution': institution,
                    },
                )
                processed += 1
                affected_user_ids.add(student.user_id)
        except (
            Student.DoesNotExist,
            Course.DoesNotExist,
            ValueError,
            ValidationError,
            IntegrityError,
        ) as exc:
            error_message = (
                'A database constraint rejected this activity row; review its values and correct it.'
                if isinstance(exc, IntegrityError) else str(exc)
            )
            quarantine_rows.append(QuarantinedRecord(
                source_type='lms',
                raw_payload=row if isinstance(row, dict) else {'value': str(row)},
                error_message=error_message,
                import_log=log,
                row_number=row_number,
                institution=institution,
            ))
            quarantined += 1

    persist_quarantined_rows(quarantine_rows)
    log.processed_records = processed
    log.quarantined_records = quarantined
    log.status = 'partial' if quarantined else 'success'
    log.save(update_fields=['processed_records', 'quarantined_records', 'status'])
    if affected_user_ids:
        from riskapp.lms_activity import invalidate_summary_for_user

        for user_id in affected_user_ids:
            invalidate_summary_for_user(user_id)
    record_audit(
        'moodle.activity_sync_completed',
        actor='moodle-sync',
        institution_id=institution.pk,
        details={
            'import_id': log.pk,
            'processed': processed,
            'quarantined': quarantined,
        },
    )
    return log


def sync_moodle_activity(institution: Institution) -> DataImportLog:
    client = configured_moodle_client()
    rows = client.call(settings.MOODLE_ACTIVITY_FUNCTION, institution_id=institution.pk)
    if not isinstance(rows, list):
        raise MoodleIntegrationError(
            'The configured Moodle activity function must return a JSON array of normalized activity rows.'
        )
    return import_moodle_activity(institution, rows)
