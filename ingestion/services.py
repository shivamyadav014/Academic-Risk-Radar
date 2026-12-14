from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date
from io import BytesIO, StringIO
from typing import TYPE_CHECKING, Protocol

import pandas as pd
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, OuterRef, Subquery, Sum
from django.utils import timezone

from profiles.services import (
    institution_import_admin_id,
    resolve_import_entities,
)

if TYPE_CHECKING:
    from profiles.models import Course, Student

from .models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    DataImportLog,
    LmsActivity,
    QuarantinedRecord,
)

MAX_IMPORT_SIZE = 10 * 1024 * 1024
IMPORT_BATCH_SIZE = 500


class ImportAdapter(Protocol):
    source_type: str
    required_columns: frozenset[str]
    model: type
    unique_fields: tuple[str, ...]
    update_fields: tuple[str, ...]

    def build(self, row: dict[str, str], student: Student, course: Course, institution_id: int):
        ...


def _text(row: dict[str, str], column: str) -> str:
    value = row.get(column, '').strip()
    if not value:
        raise ValueError(f'{column} is required.')
    return value


def _date(value: str, column: str, optional: bool = False) -> date | None:
    value = value.strip()
    if not value and optional:
        return None
    if not value:
        raise ValueError(f'{column} is required.')
    slash_date = re.fullmatch(r'(\d{1,2})/(\d{1,2})/(\d{4})', value)
    if slash_date:
        first, second, year = (int(part) for part in slash_date.groups())
        if first <= 12:
            month, day = first, second
        elif second <= 12:
            day, month = first, second
        else:
            raise ValueError(
                f'{column} must be a valid calendar date in MM/DD/YYYY, '
                'unambiguous DD/MM/YYYY, DD-MM-YYYY, or YYYY-MM-DD format.'
            )
        try:
            return date(year, month, day)
        except ValueError as exc:
            raise ValueError(
                f'{column} must be a valid calendar date in MM/DD/YYYY, '
                'unambiguous DD/MM/YYYY, DD-MM-YYYY, or YYYY-MM-DD format.'
            ) from exc
    if re.fullmatch(r'\d{2}-\d{2}-\d{4}', value):
        day, month, year = (int(part) for part in value.split('-'))
        try:
            return date(year, month, day)
        except ValueError as exc:
            raise ValueError(f'{column} must be a valid calendar date in DD-MM-YYYY format.') from exc
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}(?: 00:00:00)?', value):
        raise ValueError(
            f'{column} must use MM/DD/YYYY, unambiguous DD/MM/YYYY, '
            'DD-MM-YYYY, or YYYY-MM-DD format.'
        )
    try:
        return date.fromisoformat(value[:10])
    except ValueError as exc:
        raise ValueError(
            f'{column} must be a valid calendar date in MM/DD/YYYY, '
            'unambiguous DD/MM/YYYY, DD-MM-YYYY, or YYYY-MM-DD format.'
        ) from exc


def _integer(row: dict[str, str], column: str, minimum: int = 0) -> int:
    if not row.get(column, '').strip():
        raise ValueError(f'{column} is required.')
    try:
        value = int(row[column])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f'{column} must be an integer.') from exc
    if value < minimum:
        raise ValueError(f'{column} must be at least {minimum}.')
    return value


def _number(row: dict[str, str], column: str) -> float:
    if not row.get(column, '').strip():
        raise ValueError(f'{column} is required.')
    try:
        value = float(row[column])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f'{column} must be numeric.') from exc
    if not math.isfinite(value):
        raise ValueError(f'{column} must be a finite number.')
    return value


def _boolean(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {'1', 'true', 'yes', 'y'}:
        return True
    if normalized in {'0', 'false', 'no', 'n'}:
        return False
    raise ValueError('submitted is required and must be true/false, yes/no, or 1/0.')


class AttendanceAdapter:
    source_type = 'attendance'
    required_columns = frozenset({'student_id', 'course_code', 'attended', 'total', 'recorded_on'})
    model = AttendanceRecord
    unique_fields = ('student', 'course', 'recorded_on')
    update_fields = ('attended', 'total', 'percentage', 'institution')

    def build(self, row, student, course, institution_id):
        attended = _integer(row, 'attended')
        total = _integer(row, 'total', minimum=1)
        if attended > total:
            raise ValueError('attended cannot exceed total.')
        return AttendanceRecord(
            student=student, course=course, attended=attended, total=total,
            percentage=attended * 100.0 / total,
            recorded_on=_date(row['recorded_on'], 'recorded_on'), institution_id=institution_id,
        )


class AssessmentAdapter:
    source_type = 'assessment'
    required_columns = frozenset({
        'student_id', 'course_code', 'score', 'max_score', 'assessment_name', 'recorded_on',
    })
    model = AssessmentRecord
    unique_fields = ('student', 'course', 'assessment_name', 'recorded_on')
    update_fields = ('score', 'max_score', 'institution')

    def build(self, row, student, course, institution_id):
        score = _number(row, 'score')
        maximum = _number(row, 'max_score')
        if maximum <= 0 or score < 0 or score > maximum:
            raise ValueError('score must be between 0 and a positive max_score.')
        return AssessmentRecord(
            student=student, course=course, score=score, max_score=maximum,
            assessment_name=_text(row, 'assessment_name'),
            recorded_on=_date(row['recorded_on'], 'recorded_on'), institution_id=institution_id,
        )


class AssignmentAdapter:
    source_type = 'assignment'
    required_columns = frozenset({
        'student_id', 'course_code', 'assignment_name', 'submitted', 'due_date', 'submitted_on',
    })
    model = AssignmentSubmission
    unique_fields = ('student', 'course', 'assignment_name')
    update_fields = ('submitted', 'due_date', 'submitted_on', 'institution')

    def build(self, row, student, course, institution_id):
        return AssignmentSubmission(
            student=student, course=course, assignment_name=_text(row, 'assignment_name'),
            submitted=_boolean(row['submitted']),
            due_date=_date(row['due_date'], 'due_date', optional=True),
            submitted_on=_date(row['submitted_on'], 'submitted_on', optional=True),
            institution_id=institution_id,
        )


class LmsAdapter:
    source_type = 'lms'
    required_columns = frozenset({
        'student_id', 'course_code', 'login_count', 'resource_views', 'activity_date',
    })
    model = LmsActivity
    unique_fields = ('student', 'course', 'activity_date')
    update_fields = ('login_count', 'resource_views', 'institution')

    def build(self, row, student, course, institution_id):
        return LmsActivity(
            student=student, course=course, login_count=_integer(row, 'login_count'),
            resource_views=_integer(row, 'resource_views'),
            activity_date=_date(row['activity_date'], 'activity_date'), institution_id=institution_id,
        )


SOURCE_ADAPTERS: dict[str, ImportAdapter] = {
    adapter.source_type: adapter()
    for adapter in (AttendanceAdapter, AssessmentAdapter, AssignmentAdapter, LmsAdapter)
}


@dataclass
class PreparedRecord:
    record: object
    source_rows: list[tuple[dict[str, str], int]] = field(default_factory=list)


def _record_failed_batch(uploaded_file, source_type, actor, user, institution_id, reason, total=0):
    log = DataImportLog.objects.create(
        source_type=source_type, status='failed', total_records=total,
        notes=reason, uploaded_by=user, institution_id=institution_id,
        filename=uploaded_file.name[:255],
    )
    from riskapp.services import record_audit

    record_audit(
        'import.failed', actor=actor,
        details={'import_id': log.pk, 'source': source_type, 'reason': reason},
        institution_id=institution_id,
    )
    return log


def _read_frame(uploaded_file):
    suffix = uploaded_file.name.rpartition('.')[2].lower()
    content = uploaded_file.read()
    if suffix == 'csv':
        frame = pd.read_csv(BytesIO(content), dtype=str, keep_default_na=False)
    elif suffix in {'xlsx', 'xlsm'}:
        frame = pd.read_excel(BytesIO(content), dtype=str, keep_default_na=False, engine='openpyxl')
    else:
        raise ValueError('Choose a UTF-8 CSV or Excel .xlsx/.xlsm file.')
    frame.columns = [str(column).strip().lower() for column in frame.columns]
    if len(set(frame.columns)) != len(frame.columns):
        raise ValueError('File contains duplicate column names after normalization.')
    return frame.fillna('').astype(str)


def _normalized_row(values) -> dict[str, str]:
    return {str(key).strip().lower(): str(value).strip() for key, value in values.items()}


def _identity(adapter: ImportAdapter, record) -> tuple:
    return tuple(
        getattr(record, field + '_id') if field in {'student', 'course'} else getattr(record, field)
        for field in adapter.unique_fields
    )


def _quarantine(adapter, row, row_number, message, log, institution_id):
    fingerprint = _quarantine_fingerprint(adapter.source_type, row, message, institution_id)
    return QuarantinedRecord(
        source_type=adapter.source_type, raw_payload=row, error_message=message,
        fingerprint=fingerprint, import_log=log, row_number=row_number,
        institution_id=institution_id,
    )


def _quarantine_fingerprint(source_type, raw_payload, error_message, institution_id):
    identity = json.dumps(
        {
            'institution_id': institution_id,
            'source_type': source_type,
            'raw_payload': raw_payload,
            'error_message': error_message,
        },
        sort_keys=True,
        separators=(',', ':'),
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(identity.encode('utf-8')).hexdigest()


def persist_quarantined_rows(rows: list[QuarantinedRecord]) -> int:
    """Keep one pending quarantine per identical tenant/source row and error."""
    if not rows:
        return 0

    unique_rows = {}
    for row in rows:
        if row.fingerprint is None:
            row.fingerprint = _quarantine_fingerprint(
                row.source_type, row.raw_payload, row.error_message, row.institution_id,
            )
        unique_rows.setdefault(row.fingerprint, row)

    sample = rows[0]
    pending_fingerprints = set(QuarantinedRecord.objects.filter(
        institution_id=sample.institution_id,
        source_type=sample.source_type,
        status=QuarantinedRecord.STATUS_PENDING,
        fingerprint__in=unique_rows,
    ).values_list('fingerprint', flat=True))
    candidates = [
        row for fingerprint, row in unique_rows.items()
        if fingerprint not in pending_fingerprints
    ]
    QuarantinedRecord.objects.bulk_create(
        candidates,
        batch_size=IMPORT_BATCH_SIZE,
        ignore_conflicts=True,
    )
    return len(rows)


def _bulk_save_isolated(adapter, prepared, log, institution_id):
    """Use bulk upserts, splitting only failed chunks so bad rows are quarantined."""
    saved_count = 0
    quarantined = []

    def save_chunk(chunk):
        nonlocal saved_count
        if not chunk:
            return
        try:
            with transaction.atomic():
                adapter.model.objects.bulk_create(
                    [item.record for item in chunk],
                    batch_size=IMPORT_BATCH_SIZE,
                    update_conflicts=True,
                    unique_fields=adapter.unique_fields,
                    update_fields=adapter.update_fields,
                )
                for item in chunk:
                    saved_count += len(item.source_rows)
        except IntegrityError:
            if len(chunk) == 1:
                item = chunk[0]
                quarantined.extend(
                    _quarantine(
                        adapter,
                        row,
                        row_number,
                        'A database constraint rejected this row; review its values and correct it.',
                        log,
                        institution_id,
                    )
                    for row, row_number in item.source_rows
                )
                return
            midpoint = len(chunk) // 2
            save_chunk(chunk[:midpoint])
            save_chunk(chunk[midpoint:])

    for offset in range(0, len(prepared), IMPORT_BATCH_SIZE):
        save_chunk(prepared[offset:offset + IMPORT_BATCH_SIZE])
    return saved_count, quarantined


def import_source_file(uploaded_file, source_type: str, actor: str, user=None) -> DataImportLog:
    adapter = SOURCE_ADAPTERS.get(source_type)
    if adapter is None:
        raise ValueError('Unsupported import source.')
    institution_id = institution_import_admin_id(user)
    if institution_id is None:
        raise ValueError('An institution administrator account is required to import data.')
    if uploaded_file.size > MAX_IMPORT_SIZE:
        reason = 'Import files must be 10 MB or smaller.'
        _record_failed_batch(uploaded_file, source_type, actor, user, institution_id, reason)
        raise ValueError(reason)
    try:
        frame = _read_frame(uploaded_file)
    except (
        UnicodeDecodeError, pd.errors.ParserError, pd.errors.EmptyDataError, ValueError,
        ImportError, zipfile.BadZipFile,
    ) as exc:
        if uploaded_file.name.lower().endswith('.csv') and isinstance(
            exc, (UnicodeDecodeError, pd.errors.ParserError, pd.errors.EmptyDataError)
        ):
            reason = 'Could not parse CSV file. Ensure it is a non-empty UTF-8 CSV with consistent row columns.'
        else:
            reason = str(exc) or 'Could not parse import file.'
        _record_failed_batch(uploaded_file, source_type, actor, user, institution_id, reason)
        raise ValueError(reason) from exc

    missing = adapter.required_columns - set(frame.columns)
    if missing:
        file_type = 'CSV' if uploaded_file.name.lower().endswith('.csv') else 'Excel'
        reason = f'Missing {file_type} columns: {", ".join(sorted(missing))}'
        _record_failed_batch(
            uploaded_file, source_type, actor, user, institution_id, reason, len(frame.index),
        )
        raise ValueError(reason)

    log = DataImportLog.objects.create(
        source_type=source_type, status='failed', total_records=len(frame.index),
        uploaded_by=user, institution_id=institution_id, filename=uploaded_file.name[:255],
    )
    students, courses = resolve_import_entities(
        institution_id,
        set(frame['student_id'].str.strip()),
        set(frame['course_code'].str.strip()),
    )
    prepared_by_identity = {}
    quarantined_rows = []
    for row_number, values in enumerate(frame.to_dict(orient='records'), start=2):
        row = _normalized_row(values)
        try:
            student_id = _text(row, 'student_id')
            course_code = _text(row, 'course_code')
            student = students.get(student_id)
            if student is None:
                raise ValueError('Unknown student_id in your institution.')
            course = courses.get(course_code)
            if course is None:
                raise ValueError('Unknown course_code in your institution.')
            record = adapter.build(row, student, course, institution_id)
            identity = _identity(adapter, record)
            prepared = prepared_by_identity.get(identity)
            if prepared is None:
                prepared_by_identity[identity] = PreparedRecord(record, [(row, row_number)])
            else:
                prepared.record = record
                prepared.source_rows.append((row, row_number))
        except (ValueError, ValidationError, KeyError) as exc:
            quarantined_rows.append(_quarantine(adapter, row, row_number, str(exc), log, institution_id))

    processed_count, database_quarantines = _bulk_save_isolated(
        adapter, list(prepared_by_identity.values()), log, institution_id,
    )
    quarantined_rows.extend(database_quarantines)
    persist_quarantined_rows(quarantined_rows)
    log.processed_records = processed_count
    log.quarantined_records = len(quarantined_rows)
    log.status = 'partial' if quarantined_rows else 'success'
    log.save(update_fields=['processed_records', 'quarantined_records', 'status'])

    if source_type == 'lms' and processed_count:
        from riskapp.lms_activity import invalidate_summary_for_user

        for user_id in {
            prepared.record.student.user_id
            for prepared in prepared_by_identity.values()
        }:
            invalidate_summary_for_user(user_id)

    from riskapp.services import notify_low_attendance_students, record_audit

    if source_type == 'attendance' and processed_count:
        affected_student_ids = {
            prepared.record.student_id
            for prepared in prepared_by_identity.values()
        }
        notify_low_attendance_students(affected_student_ids)

    record_audit(
        'import.completed', actor=actor,
        details={
            'import_id': log.pk, 'source': source_type,
            'processed': log.processed_records, 'quarantined': log.quarantined_records,
        },
        institution_id=institution_id,
    )
    return log


def import_csv(uploaded_file, source_type: str, actor: str, user=None) -> DataImportLog:
    """Import a CSV or Excel source file using its source-specific adapter."""
    return import_source_file(uploaded_file, source_type, actor, user)


def connector_health(institution_id: int) -> list[dict]:
    latest_status = DataImportLog.objects.filter(
        institution_id=institution_id, source_type=OuterRef('source_type'),
    ).order_by('-uploaded_at', '-pk').values('status')[:1]
    aggregates = {
        item['source_type']: item
        for item in DataImportLog.objects.filter(institution_id=institution_id)
        .values('source_type')
        .annotate(
            batches=Count('pk'), processed=Sum('processed_records'),
            quarantined=Sum('quarantined_records'), last_upload=Max('uploaded_at'),
            last_status=Subquery(latest_status),
        )
    }
    return [
        {
            'source_type': source_type,
            'batches': aggregates.get(source_type, {}).get('batches', 0),
            'processed': aggregates.get(source_type, {}).get('processed') or 0,
            'quarantined': aggregates.get(source_type, {}).get('quarantined') or 0,
            'last_upload': aggregates.get(source_type, {}).get('last_upload'),
            'status': aggregates.get(source_type, {}).get('last_status') or 'not_connected',
        }
        for source_type in SOURCE_ADAPTERS
    ]


def reprocess_quarantined_record(record_id: int, institution_id: int, user, payload: dict) -> DataImportLog:
    if institution_import_admin_id(user) != institution_id:
        raise PermissionError('An institution administrator account is required to reprocess quarantined data.')
    record = QuarantinedRecord.objects.get(
        pk=record_id, institution_id=institution_id, status=QuarantinedRecord.STATUS_PENDING,
    )
    adapter = SOURCE_ADAPTERS[record.source_type]
    output = StringIO()
    writer = csv.DictWriter(output, fieldnames=sorted(adapter.required_columns))
    writer.writeheader()
    writer.writerow({column: payload.get(column, '') for column in adapter.required_columns})
    upload = SimpleUploadedFile(
        f'quarantine-{record.pk}.csv', output.getvalue().encode('utf-8'), content_type='text/csv',
    )
    log = import_source_file(upload, record.source_type, user.username, user)
    record.raw_payload = payload
    if log.processed_records == 1 and log.quarantined_records == 0:
        record.status = QuarantinedRecord.STATUS_RESOLVED
        record.resolved_at = timezone.now()
        record.reprocessed_log = log
        record.save(update_fields=['raw_payload', 'status', 'resolved_at', 'reprocessed_log'])
        from riskapp.services import record_audit

        record_audit(
            'quarantine.reprocessed', actor=user.username,
            details={'quarantine_id': record.pk, 'import_id': log.pk},
            institution_id=institution_id,
        )
    else:
        record.save(update_fields=['raw_payload'])
    return log
