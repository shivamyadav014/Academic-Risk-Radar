from __future__ import annotations

from contextvars import ContextVar

from django.db import models
from django.utils import timezone

_snapshot_deletion_allowed = ContextVar('snapshot_deletion_allowed', default=False)


class RiskModelVersion(models.Model):
    version_name = models.CharField(max_length=50)
    institution = models.ForeignKey(
        'profiles.Institution',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='risk_models',
    )
    effective_from = models.DateTimeField(default=timezone.now)
    is_active = models.BooleanField(default=True)
    attendance_weight = models.FloatField(default=0.35)
    assessment_weight = models.FloatField(default=0.35)
    assignment_weight = models.FloatField(default=0.20)
    lms_weight = models.FloatField(default=0.10)
    low_threshold = models.FloatField(default=35.0)
    medium_threshold = models.FloatField(default=55.0)
    high_threshold = models.FloatField(default=75.0)
    sudden_drop_k = models.FloatField(default=3.0)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'riskapp_riskmodelversion'
        constraints = [
            models.UniqueConstraint(
                fields=['version_name', 'institution'],
                name='scoring_unique_model_per_institution',
            ),
        ]

    def __str__(self) -> str:
        return self.version_name


class RiskSnapshot(models.Model):
    class QuerySet(models.QuerySet):
        def update(self, **kwargs):
            raise TypeError('Risk snapshots are append-only and cannot be updated.')

        def delete(self):
            if _snapshot_deletion_allowed.get():
                return super().delete()
            raise TypeError('Risk snapshots are append-only and cannot be deleted.')

        def purge_expired(self, cutoff):
            return self._delete_authorized(self.filter(computed_at__lt=cutoff))

        def erase_for_student(self, student_id):
            return self._delete_authorized(self.filter(student_id=student_id))

        @staticmethod
        def _delete_authorized(queryset):
            token = _snapshot_deletion_allowed.set(True)
            try:
                return queryset.delete()
            finally:
                _snapshot_deletion_allowed.reset(token)

    RISK_LOW = 'low'
    RISK_WATCH = 'watch'
    RISK_MEDIUM = RISK_WATCH
    RISK_ELEVATED = 'elevated'
    RISK_HIGH = 'high'
    RISK_BANDS = [
        (RISK_LOW, 'Low'),
        (RISK_WATCH, 'Watch'),
        (RISK_ELEVATED, 'Elevated'),
        (RISK_HIGH, 'High'),
    ]

    student = models.ForeignKey('profiles.Student', on_delete=models.PROTECT, related_name='risk_snapshots')
    model_version = models.ForeignKey(RiskModelVersion, on_delete=models.PROTECT, related_name='snapshots')
    band = models.CharField(max_length=20, choices=RISK_BANDS, default=RISK_LOW)
    score = models.FloatField(default=0.0)
    contributing_factors = models.JSONField(default=dict)
    score_date = models.DateField(default=timezone.localdate)
    computed_at = models.DateTimeField(default=timezone.now)
    run_key = models.CharField(max_length=120, null=True, blank=True)
    objects = models.Manager.from_queryset(QuerySet)()

    class Meta:
        db_table = 'riskapp_risksnapshot'
        ordering = ['-computed_at']
        indexes = [models.Index(fields=['student', '-computed_at'])]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(score__gte=0, score__lte=100),
                name='risk_snapshot_score_range',
            ),
            models.UniqueConstraint(
                fields=['student', 'model_version', 'score_date'],
                name='scoring_unique_student_model_date',
            ),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise TypeError('Risk snapshots are append-only and cannot be updated.')
        return super().save(*args, **kwargs)

    def delete(self, using=None, keep_parents=False):
        if not self._state.adding:
            raise TypeError('Risk snapshots are append-only and cannot be deleted.')
        return super().delete(using=using, keep_parents=keep_parents)

    def __str__(self) -> str:
        return f'{self.student.name} - {self.band}'


class ScoringRun(models.Model):
    STATUS_QUEUED = 'queued'
    STATUS_RUNNING = 'running'
    STATUS_COMPLETED = 'completed'
    STATUS_FAILED = 'failed'
    STATUS_CHOICES = [
        (STATUS_QUEUED, 'Queued'),
        (STATUS_RUNNING, 'Running'),
        (STATUS_COMPLETED, 'Completed'),
        (STATUS_FAILED, 'Failed'),
    ]

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_QUEUED)
    total_students = models.IntegerField(default=0)
    processed_students = models.IntegerField(default=0)
    scored_students = models.IntegerField(default=0)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    run_key = models.CharField(max_length=120, unique=True, null=True, blank=True)
    error_message = models.TextField(blank=True)
    model_version = models.ForeignKey(RiskModelVersion, on_delete=models.CASCADE, related_name='runs')
    institution = models.ForeignKey(
        'profiles.Institution',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='scoring_runs',
    )

    class Meta:
        db_table = 'scoring_scoringrun'

    def __str__(self) -> str:
        return f'{self.model_version.version_name} - {self.status}'
