from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from alerts.models import Alert
from ingestion.models import (
    AssessmentRecord,
    AssignmentSubmission,
    AttendanceRecord,
    DataImportLog,
    LmsActivity,
    QuarantinedRecord,
)
from interventions.models import Intervention
from profiles.models import Student, UserProfile
from scoring.models import RiskSnapshot

from .access import user_role
from .models import (
    Notification,
    PrivacyRequest,
)
from .services import record_audit


@transaction.atomic
def fulfill_student_erasure(request_id: int, reviewer) -> dict[str, int]:
    privacy_request = PrivacyRequest.objects.select_for_update(of=('self',)).select_related(
        'requester', 'institution'
    ).get(pk=request_id)
    if privacy_request.status not in {
        PrivacyRequest.STATUS_REQUESTED,
        PrivacyRequest.STATUS_IN_REVIEW,
    }:
        raise ValidationError('This privacy request has already been resolved.')
    if user_role(reviewer) != 'admin':
        raise ValidationError('Only an institution administrator can fulfill erasure requests.')
    reviewer_institution_id = UserProfile.objects.filter(
        user=reviewer
    ).values_list('institution_id', flat=True).first()
    if reviewer_institution_id != privacy_request.institution_id:
        raise ValidationError('The privacy request is outside your institution.')

    requester = privacy_request.requester
    if requester is None or user_role(requester) != 'student':
        raise ValidationError('The student account is no longer available for erasure.')
    student = Student.objects.filter(
        user=requester,
        institution_id=privacy_request.institution_id,
    ).first()
    if student is None or privacy_request.subject_reference != f'user:{requester.pk}':
        raise ValidationError('The student profile could not be verified for this request.')

    quarantined = QuarantinedRecord.objects.filter(
        import_log__institution_id=student.institution_id,
        raw_payload__student_id=student.student_id,
    )
    removed_by_log = list(
        quarantined.values('import_log_id').annotate(row_count=Count('pk'))
    )
    deleted_counts = {
        'student': 1,
        'attendance_records': AttendanceRecord.objects.filter(student=student).count(),
        'assessment_records': AssessmentRecord.objects.filter(student=student).count(),
        'assignment_submissions': AssignmentSubmission.objects.filter(student=student).count(),
        'lms_activities': LmsActivity.objects.filter(student=student).count(),
        'risk_snapshots': RiskSnapshot.objects.filter(student=student).count(),
        'alerts': Alert.objects.filter(student=student).count(),
        'interventions': Intervention.objects.filter(student=student).count(),
        'quarantined_rows': quarantined.count(),
        'notifications': Notification.objects.filter(
            Q(user=requester) | Q(alert__student=student) | Q(intervention__student=student)
        ).distinct().count(),
    }

    quarantined.delete()
    for row in removed_by_log:
        if row['import_log_id'] is None:
            continue
        import_log = DataImportLog.objects.get(pk=row['import_log_id'])
        import_log.quarantined_records = max(0, import_log.quarantined_records - row['row_count'])
        import_log.save(update_fields=['quarantined_records'])

    RiskSnapshot.objects.erase_for_student(student.pk)
    privacy_request.requester = None
    privacy_request.status = PrivacyRequest.STATUS_FULFILLED
    privacy_request.reviewed_by = reviewer
    privacy_request.resolved_at = timezone.now()
    privacy_request.save(update_fields=[
        'requester', 'status', 'reviewed_by', 'resolved_at',
    ])
    student.delete()
    requester.delete()

    record_audit(
        'privacy.student_erasure_fulfilled',
        actor=reviewer.username,
        institution_id=privacy_request.institution_id,
        details={
            'privacy_request_id': privacy_request.pk,
            'subject_reference': privacy_request.subject_reference,
            'deleted_counts': deleted_counts,
            'audit_history_retained': True,
        },
    )
    return deleted_counts
