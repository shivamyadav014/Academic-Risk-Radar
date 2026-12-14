from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


class DataImportLog(models.Model):
    SOURCE_CHOICES = [
        ('attendance', 'Attendance'),
        ('assessment', 'Assessment'),
        ('assignment', 'Assignment'),
        ('lms', 'LMS Activity'),
    ]
    STATUS_CHOICES = [
        ('success', 'Success'),
        ('partial', 'Partial'),
        ('failed', 'Failed'),
    ]

    source_type = models.CharField(max_length=20, choices=SOURCE_CHOICES)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='success')
    total_records = models.IntegerField(default=0)
    processed_records = models.IntegerField(default=0)
    quarantined_records = models.IntegerField(default=0)
    notes = models.TextField(blank=True)
    uploaded_at = models.DateTimeField(default=timezone.now)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    institution = models.ForeignKey(
        'profiles.Institution',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='import_logs',
    )
    filename = models.CharField(max_length=255, blank=True)

    class Meta:
        db_table = 'riskapp_dataimportlog'

    def __str__(self) -> str:
        return f'{self.source_type} - {self.status}'


class AttendanceRecord(models.Model):
    student = models.ForeignKey('profiles.Student', on_delete=models.CASCADE, related_name='attendance_records')
    course = models.ForeignKey('profiles.Course', on_delete=models.CASCADE, related_name='attendance_records')
    attended = models.IntegerField(default=0)
    total = models.IntegerField(default=0)
    percentage = models.FloatField(default=0.0)
    recorded_on = models.DateField(default=timezone.now)
    institution = models.ForeignKey(
        'profiles.Institution',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='attendance_records',
    )

    class Meta:
        db_table = 'riskapp_attendancerecord'
        indexes = [models.Index(fields=['student', 'recorded_on'])]
        constraints = [
            models.UniqueConstraint(fields=['student', 'course', 'recorded_on'], name='unique_attendance_per_day'),
            models.CheckConstraint(
                condition=(
                    models.Q(attended__gte=0)
                    & models.Q(total__gte=models.F('attended'))
                    & models.Q(percentage__gte=0, percentage__lte=100)
                ),
                name='valid_attendance_values',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.student.name} - {self.course.code} - {self.percentage}%'


class AssessmentRecord(models.Model):
    student = models.ForeignKey('profiles.Student', on_delete=models.CASCADE, related_name='assessment_records')
    course = models.ForeignKey('profiles.Course', on_delete=models.CASCADE, related_name='assessment_records')
    score = models.FloatField(default=0.0)
    max_score = models.FloatField(default=100.0)
    assessment_name = models.CharField(max_length=100)
    recorded_on = models.DateField(default=timezone.now)
    institution = models.ForeignKey(
        'profiles.Institution',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='assessment_records',
    )

    class Meta:
        db_table = 'riskapp_assessmentrecord'
        constraints = [
            models.UniqueConstraint(
                fields=['student', 'course', 'assessment_name', 'recorded_on'],
                name='unique_assessment_record',
            ),
            models.CheckConstraint(
                condition=models.Q(score__gte=0) & models.Q(max_score__gt=0),
                name='valid_assessment_scores',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.student.name} - {self.course.code} - {self.score}'


class AssignmentSubmission(models.Model):
    student = models.ForeignKey('profiles.Student', on_delete=models.CASCADE, related_name='assignments')
    course = models.ForeignKey('profiles.Course', on_delete=models.CASCADE, related_name='submissions')
    assignment_name = models.CharField(max_length=120)
    submitted = models.BooleanField(default=False)
    due_date = models.DateField(null=True, blank=True)
    submitted_on = models.DateField(null=True, blank=True)
    institution = models.ForeignKey(
        'profiles.Institution',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='assignment_submissions',
    )

    class Meta:
        db_table = 'riskapp_assignmentsubmission'
        indexes = [models.Index(fields=['student', 'due_date'], name='assign_student_due_idx')]
        constraints = [
            models.UniqueConstraint(
                fields=['student', 'course', 'assignment_name'],
                name='unique_assignment_submission',
            )
        ]

    def __str__(self) -> str:
        return f'{self.student.name} - {self.assignment_name}'


class LmsActivity(models.Model):
    student = models.ForeignKey('profiles.Student', on_delete=models.CASCADE, related_name='lms_activity')
    course = models.ForeignKey('profiles.Course', on_delete=models.CASCADE, related_name='lms_activity')
    login_count = models.IntegerField(default=0)
    resource_views = models.IntegerField(default=0)
    activity_date = models.DateField(default=timezone.now)
    institution = models.ForeignKey(
        'profiles.Institution',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='lms_activity',
    )

    class Meta:
        db_table = 'riskapp_lmsactivity'
        indexes = [models.Index(fields=['student', 'activity_date'], name='lms_student_date_idx')]
        constraints = [
            models.UniqueConstraint(fields=['student', 'course', 'activity_date'], name='unique_lms_activity_day'),
            models.CheckConstraint(
                condition=models.Q(login_count__gte=0) & models.Q(resource_views__gte=0),
                name='nonnegative_lms_activity',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.student.name} - {self.course.code}'


class QuarantinedRecord(models.Model):
    STATUS_PENDING = 'pending'
    STATUS_RESOLVED = 'resolved'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending review'),
        (STATUS_RESOLVED, 'Resolved'),
    ]
    SOURCE_CHOICES = [
        ('attendance', 'Attendance'),
        ('assessment', 'Assessment'),
        ('assignment', 'Assignment'),
        ('lms', 'LMS Activity'),
    ]

    source_type = models.CharField(max_length=20, choices=SOURCE_CHOICES)
    raw_payload = models.JSONField(default=dict)
    error_message = models.TextField()
    fingerprint = models.CharField(max_length=64, null=True, blank=True, editable=False)
    created_at = models.DateTimeField(default=timezone.now)
    import_log = models.ForeignKey(
        DataImportLog,
        on_delete=models.CASCADE,
        related_name='quarantined_rows',
        null=True,
        blank=True,
    )
    row_number = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING)
    resolved_at = models.DateTimeField(null=True, blank=True)
    reprocessed_log = models.ForeignKey(
        DataImportLog,
        on_delete=models.SET_NULL,
        related_name='reprocessed_quarantined_rows',
        null=True,
        blank=True,
    )
    institution = models.ForeignKey(
        'profiles.Institution',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='quarantined_records',
    )

    class Meta:
        db_table = 'riskapp_quarantinedrecord'
        constraints = [
            models.UniqueConstraint(
                fields=['institution', 'source_type', 'fingerprint'],
                condition=models.Q(status='pending', fingerprint__isnull=False),
                name='uq_pending_quarantine_fingerprint',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.source_type} quarantine - {self.created_at.date()}'
