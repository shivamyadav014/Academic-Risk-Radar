from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


class AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValueError('Audit entries are immutable.')

    def delete(self):
        raise ValueError('Audit entries are immutable.')


class AuditEntryManager(models.Manager.from_queryset(AppendOnlyQuerySet)):
    pass


class AuditEntry(models.Model):
    action = models.CharField(max_length=200)
    actor = models.CharField(max_length=100, default='system')
    details = models.JSONField(default=dict)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    institution = models.ForeignKey(
        'profiles.Institution',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='audit_entries',
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'riskapp_auditentry'
        ordering = ['-created_at']
        indexes = [models.Index(fields=['-created_at'])]

    objects = AuditEntryManager()

    def __str__(self) -> str:
        return self.action

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError('Audit entries are immutable.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError('Audit entries are immutable.')
        return super().delete(*args, **kwargs)


class TOTPDevice(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='totp_device')
    secret_ciphertext = models.TextField()
    confirmed = models.BooleanField(default=False)
    last_verified_counter = models.BigIntegerField(default=-1)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'riskapp_totpdevice'

    def __str__(self) -> str:
        return f'TOTP device for {self.user.username}'
