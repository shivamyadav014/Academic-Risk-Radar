from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


class Alert(models.Model):
    STATUS_PENDING = 'pending'
    STATUS_ACKNOWLEDGED = 'acknowledged'
    STATUS_ESCALATED = 'escalated'
    STATUS_RESOLVED = 'resolved'

    student = models.ForeignKey('profiles.Student', on_delete=models.CASCADE, related_name='alerts')
    mentor = models.ForeignKey('profiles.FacultyMentor', on_delete=models.CASCADE, related_name='alerts')
    risk_snapshot = models.OneToOneField(
        'scoring.RiskSnapshot',
        on_delete=models.CASCADE,
        related_name='alert',
    )
    message = models.TextField()
    status = models.CharField(max_length=20, default=STATUS_PENDING)
    created_at = models.DateTimeField(default=timezone.now)
    breach_at = models.DateTimeField(null=True, blank=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    escalated_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    notification_sent_at = models.DateTimeField(null=True, blank=True)
    false_positive_flagged_at = models.DateTimeField(null=True, blank=True)
    false_positive_flagged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='false_positive_alerts',
    )

    class Meta:
        db_table = 'riskapp_alert'
        indexes = [models.Index(fields=['mentor', 'status', 'breach_at'])]

    def __str__(self) -> str:
        return f'{self.student.name} - {self.status}'

    @property
    def acknowledgement_due_at(self):
        return self.breach_at

    @acknowledgement_due_at.setter
    def acknowledgement_due_at(self, value):
        self.breach_at = value

    @property
    def severity(self) -> str:
        factors = self.risk_snapshot.contributing_factors
        if self.risk_snapshot.band == 'low' and (
            factors.get('trends') or any(
                signal.get('sudden_drop')
                for signal in factors.get('rolling_trends', {}).values()
            )
        ):
            return 'watch'
        return self.risk_snapshot.band
