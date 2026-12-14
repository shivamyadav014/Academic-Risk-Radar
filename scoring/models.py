from __future__ import annotations

import math
from contextvars import ContextVar

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Subquery, Window
from django.db.models.functions import RowNumber, TruncDate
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
    minimum_factor_count = models.PositiveSmallIntegerField(default=3)
    minimum_weight_coverage = models.FloatField(default=0.60)
    minimum_comparison_observations = models.PositiveSmallIntegerField(default=2)
    minimum_weekly_observations = models.PositiveSmallIntegerField(default=6)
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

    def clean(self):
        super().clean()
        errors = {}
        weights = (
            self.attendance_weight,
            self.assessment_weight,
            self.assignment_weight,
            self.lms_weight,
        )
        if not all(math.isfinite(weight) and weight >= 0 for weight in weights):
            errors['attendance_weight'] = 'Risk weights must be finite and non-negative.'
        elif sum(weight > 0 for weight in weights) < self.minimum_factor_count:
            errors['minimum_factor_count'] = (
                'The model must enable at least the configured minimum number of factors.'
            )
        if not 2 <= self.minimum_factor_count <= 4:
            errors['minimum_factor_count'] = 'Minimum factor count must be between 2 and 4.'
        if not math.isfinite(self.minimum_weight_coverage) or not (
            0 < self.minimum_weight_coverage <= 1
        ):
            errors['minimum_weight_coverage'] = (
                'Minimum weight coverage must be greater than 0 and no greater than 1.'
            )
        if not 1 <= self.minimum_comparison_observations <= 30:
            errors['minimum_comparison_observations'] = (
                'Comparison observations must be between 1 and 30.'
            )
        if not 1 <= self.minimum_weekly_observations <= 52:
            errors['minimum_weekly_observations'] = (
                'Weekly observations must be between 1 and 52.'
            )
        if not 0 <= self.low_threshold < self.medium_threshold < self.high_threshold <= 100:
            errors['low_threshold'] = 'Risk thresholds must increase from 0 to 100.'
        if not math.isfinite(self.sudden_drop_k) or self.sudden_drop_k <= 0:
            errors['sudden_drop_k'] = 'The sudden-drop multiplier must be finite and positive.'
        if errors:
            raise ValidationError(errors)


class RiskSnapshot(models.Model):
    class QuerySet(models.QuerySet):
        def update(self, **kwargs):
            raise TypeError('Risk snapshots are append-only and cannot be updated.')

        def delete(self):
            if _snapshot_deletion_allowed.get():
                return super().delete()
            raise TypeError('Risk snapshots are append-only and cannot be deleted.')

        def latest_per_student(self):
            latest_ids = self.annotate(
                _latest_snapshot_rank=Window(
                    expression=RowNumber(),
                    partition_by=[F('student_id')],
                    order_by=[F('computed_at').desc(), F('pk').desc()],
                ),
            ).filter(_latest_snapshot_rank=1).order_by().values('pk')
            return self.model._default_manager.using(self.db).filter(
                pk__in=Subquery(latest_ids)
            )

        def latest_per_student_per_day(self):
            latest_ids = self.annotate(
                day=TruncDate('computed_at'),
            ).annotate(
                _latest_snapshot_rank=Window(
                    expression=RowNumber(),
                    partition_by=[F('student_id'), F('day')],
                    order_by=[F('computed_at').desc(), F('pk').desc()],
                ),
            ).filter(_latest_snapshot_rank=1).order_by().values('pk')
            return self.model._default_manager.using(self.db).filter(
                pk__in=Subquery(latest_ids)
            ).annotate(day=TruncDate('computed_at'))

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
    STATUS_SCORED = 'scored'
    STATUS_INSUFFICIENT_DATA = 'insufficient_data'
    STATUS_CHOICES = [
        (STATUS_SCORED, 'Scored'),
        (STATUS_INSUFFICIENT_DATA, 'Insufficient Data'),
    ]

    student = models.ForeignKey('profiles.Student', on_delete=models.PROTECT, related_name='risk_snapshots')
    model_version = models.ForeignKey(RiskModelVersion, on_delete=models.PROTECT, related_name='snapshots')
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default=STATUS_SCORED)
    band = models.CharField(max_length=20, choices=RISK_BANDS, default=RISK_LOW, null=True, blank=True)
    score = models.FloatField(default=0.0, null=True, blank=True)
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
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status='scored',
                        score__isnull=False,
                        band__isnull=False,
                    )
                    | models.Q(
                        status='insufficient_data',
                        score__isnull=True,
                        band__isnull=True,
                    )
                ),
                name='risk_snapshot_status_score_consistency',
            ),
        ]

    def clean(self):
        super().clean()
        if self.status == self.STATUS_SCORED and (
            self.score is None or self.band is None
        ):
            raise ValidationError('Scored snapshots require a score and band.')
        if self.status == self.STATUS_INSUFFICIENT_DATA and (
            self.score is not None or self.band is not None
        ):
            raise ValidationError('Insufficient-data snapshots cannot have a score or band.')

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise TypeError('Risk snapshots are append-only and cannot be updated.')
        return super().save(*args, **kwargs)

    def delete(self, using=None, keep_parents=False):
        if not self._state.adding:
            raise TypeError('Risk snapshots are append-only and cannot be deleted.')
        return super().delete(using=using, keep_parents=keep_parents)

    def __str__(self) -> str:
        if self.status == self.STATUS_INSUFFICIENT_DATA:
            return f'{self.student.name} - Insufficient Data'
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
    insufficient_data_students = models.IntegerField(default=0)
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
