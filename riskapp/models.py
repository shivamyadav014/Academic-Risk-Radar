from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class MessageQuerySet(models.QuerySet):
    def delete(self):
        if self.filter(is_mandatory=True).exists():
            raise ValueError('Mandatory inbox messages cannot be deleted.')
        if _has_mandatory_descendant(list(self.values_list('pk', flat=True))):
            raise ValueError('Messages with mandatory replies cannot be deleted.')
        return super().delete()


class Message(models.Model):
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='inbox_messages',
    )
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sent_inbox_messages',
    )
    category = models.CharField(max_length=32, default='system')
    subject = models.CharField(max_length=200)
    body = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)
    read_at = models.DateTimeField(null=True, blank=True)
    archived_at = models.DateTimeField(null=True, blank=True)
    related_content_type = models.ForeignKey(
        ContentType,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    related_object_id = models.CharField(max_length=64, blank=True)
    related_object = GenericForeignKey('related_content_type', 'related_object_id')
    is_mandatory = models.BooleanField(default=False)
    group_key = models.CharField(max_length=100, blank=True, db_index=True)
    institution = models.ForeignKey(
        'profiles.Institution',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='inbox_messages',
    )
    parent_message = models.ForeignKey(
        'self',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='replies',
    )
    action_state = models.CharField(max_length=24, blank=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    meeting_at = models.DateTimeField(null=True, blank=True)
    meeting_location = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        indexes = [
            models.Index(fields=['recipient', 'read_at', '-created_at']),
            models.Index(fields=['recipient', 'category', '-created_at']),
        ]

    objects = MessageQuerySet.as_manager()

    def __str__(self):
        return self.subject

    def delete(self, *args, **kwargs):
        if self.is_mandatory:
            raise ValueError('Mandatory inbox messages cannot be deleted.')
        if self.pk and _has_mandatory_descendant([self.pk]):
            raise ValueError('Messages with mandatory replies cannot be deleted.')
        return super().delete(*args, **kwargs)


def _has_mandatory_descendant(message_ids):
    seen = set(message_ids)
    pending = set(message_ids)
    while pending:
        replies = Message.objects.filter(parent_message_id__in=pending)
        if replies.filter(is_mandatory=True).exists():
            return True
        pending = set(replies.values_list('pk', flat=True)) - seen
        seen.update(pending)
    return False


class NotificationPreference(models.Model):
    FREQUENCIES = [('immediate', 'Immediate'), ('daily', 'Daily'), ('weekly', 'Weekly')]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='notification_preferences',
    )
    email_enabled = models.BooleanField(default=True)
    digest_frequency = models.CharField(max_length=20, choices=FREQUENCIES, default='immediate')
    last_digest_at = models.DateTimeField(null=True, blank=True)
    sms_high_severity = models.BooleanField(default=False)


class StudentActionProgress(models.Model):
    STATUS_TODO = 'todo'
    STATUS_IN_PROGRESS = 'in_progress'
    STATUS_DONE = 'done'
    STATUS_SKIPPED = 'skipped'
    STATUS_CHOICES = [
        (STATUS_TODO, 'To do'),
        (STATUS_IN_PROGRESS, 'In progress'),
        (STATUS_DONE, 'Completed'),
        (STATUS_SKIPPED, 'Skipped'),
    ]

    student = models.ForeignKey(
        'profiles.Student',
        on_delete=models.CASCADE,
        related_name='action_progress',
    )
    action_key = models.CharField(max_length=100)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_DONE)
    due_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(default=timezone.now, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=('student', 'action_key'),
                name='unique_student_action_progress',
            ),
        ]
        indexes = [
            models.Index(
                fields=('student', 'status', 'due_date'),
                name='student_action_due_idx',
            ),
        ]


class ActionNote(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='recommended_action_notes',
    )
    action = models.ForeignKey(
        StudentActionProgress,
        on_delete=models.CASCADE,
        related_name='notes',
    )
    text = models.CharField(max_length=500, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=('user', 'action'),
                name='unique_recommendation_action_note',
            ),
        ]


class ActionFeedback(models.Model):
    REASON_ALREADY_DONE = 'already_done'
    REASON_NOT_RELEVANT = 'not_relevant'
    REASON_TOO_HARD = 'too_hard'
    REASON_OTHER = 'other'
    REASON_CHOICES = [
        (REASON_ALREADY_DONE, 'Already done'),
        (REASON_NOT_RELEVANT, 'Not relevant'),
        (REASON_TOO_HARD, 'Too hard right now'),
        (REASON_OTHER, 'Something else'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='recommended_action_feedback',
    )
    action = models.ForeignKey(
        StudentActionProgress,
        on_delete=models.CASCADE,
        related_name='feedback',
    )
    reason = models.CharField(max_length=24, choices=REASON_CHOICES)
    message = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ('-created_at', '-pk')


class NotificationTemplate(models.Model):
    key = models.CharField(max_length=50)
    subject = models.CharField(max_length=200)
    body = models.TextField()
    enabled = models.BooleanField(default=True)
    institution = models.ForeignKey(
        'profiles.Institution', on_delete=models.PROTECT, null=True, blank=True, related_name='notification_templates'
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=('institution', 'key'), name='unique_tenant_notification_template'
            )
        ]


class Notification(models.Model):
    KINDS = [
        ('alert', 'Support alert'),
        ('escalation', 'Alert escalation'),
        ('follow_up', 'Follow-up due'),
        ('mentor_chat_request', 'Mentor chat request'),
        ('mentor_message', 'Mentor message'),
        ('attendance_follow_up', 'Attendance follow-up'),
        ('staff_update', 'Staff update'),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='risk_notifications')
    kind = models.CharField(max_length=20, choices=KINDS)
    title = models.CharField(max_length=160)
    message = models.TextField()
    alert = models.ForeignKey(
        'alerts.Alert', on_delete=models.CASCADE, null=True, blank=True, related_name='in_app_notifications'
    )
    intervention = models.ForeignKey(
        'interventions.Intervention',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='in_app_notifications',
    )
    mentor_chat_request = models.ForeignKey(
        'interventions.MentorChatRequest',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='notifications',
    )
    inbox_message = models.ForeignKey(
        'riskapp.Message',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='notifications',
    )
    created_at = models.DateTimeField(default=timezone.now)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['user', 'read_at', '-created_at'])]
        constraints = [
            models.UniqueConstraint(
                fields=('user', 'alert', 'kind'),
                condition=models.Q(alert__isnull=False),
                name='unique_alert_notification_per_user',
            ),
            models.UniqueConstraint(
                fields=('user', 'intervention', 'kind'),
                condition=models.Q(intervention__isnull=False),
                name='unique_intervention_notification_per_user',
            ),
            models.UniqueConstraint(
                fields=('user', 'mentor_chat_request', 'kind'),
                condition=models.Q(mentor_chat_request__isnull=False),
                name='unique_mentor_chat_notification_per_user',
            ),
            models.UniqueConstraint(
                fields=('user', 'inbox_message', 'kind'),
                condition=models.Q(inbox_message__isnull=False),
                name='unique_inbox_message_notification_per_user',
            ),
        ]


class PrivacyRequest(models.Model):
    STATUS_REQUESTED = 'requested'
    STATUS_IN_REVIEW = 'in_review'
    STATUS_FULFILLED = 'fulfilled'
    STATUS_DECLINED = 'declined'
    STATUS_WITHDRAWN = 'withdrawn'

    STATUSES = [
        (STATUS_REQUESTED, 'Requested'),
        (STATUS_IN_REVIEW, 'In review'),
        (STATUS_FULFILLED, 'Fulfilled'),
        (STATUS_DECLINED, 'Declined'),
        (STATUS_WITHDRAWN, 'Withdrawn'),
    ]

    subject_reference = models.CharField(max_length=80, db_index=True)
    status = models.CharField(max_length=20, choices=STATUSES, default=STATUS_REQUESTED)
    created_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True)
    institution = models.ForeignKey('profiles.Institution', on_delete=models.PROTECT, related_name='privacy_requests')
    requester = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='privacy_requests'
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_privacy_requests',
    )

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=('subject_reference',),
                condition=models.Q(status__in=['requested', 'in_review']),
                name='unique_open_privacy_request_per_subject',
            )
        ]


class PrivacyNoticeAcknowledgement(models.Model):
    subject_reference = models.CharField(max_length=80, db_index=True)
    notice_version = models.CharField(max_length=50)
    acknowledged_at = models.DateTimeField(default=timezone.now)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='privacy_notice_acknowledgements',
    )

    class Meta:
        ordering = ['-acknowledged_at']
        constraints = [
            models.UniqueConstraint(
                fields=('user', 'notice_version'), name='unique_user_privacy_notice_acknowledgement'
            )
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError('Privacy notice acknowledgements are immutable.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError('Privacy notice acknowledgements are immutable.')
        return super().delete(*args, **kwargs)


class StudentAssignmentNote(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='assignment_notes',
    )
    assignment = models.ForeignKey(
        'ingestion.AssignmentSubmission',
        on_delete=models.CASCADE,
        related_name='student_notes',
    )
    text = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=('user', 'assignment'),
                name='unique_student_assignment_note',
            ),
        ]


class ExtensionRequest(models.Model):
    STATUS_PENDING = 'pending'
    STATUS_SUPERSEDED = 'superseded'
    STATUS_APPROVED = 'approved'
    STATUS_DECLINED = 'declined'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'),
        (STATUS_SUPERSEDED, 'Superseded'),
        (STATUS_APPROVED, 'Approved'),
        (STATUS_DECLINED, 'Declined'),
    ]

    student = models.ForeignKey(
        'profiles.Student',
        on_delete=models.CASCADE,
        related_name='assignment_extension_requests',
    )
    assignment = models.ForeignKey(
        'ingestion.AssignmentSubmission',
        on_delete=models.CASCADE,
        related_name='extension_requests',
    )
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created_at', '-pk']
        constraints = [
            models.UniqueConstraint(
                fields=('student', 'assignment'),
                condition=models.Q(status='pending'),
                name='unique_pending_extension_request',
            ),
        ]


class DataReviewRequest(models.Model):
    FACTOR_CHOICES = [
        ('attendance', 'Attendance'),
        ('assessment', 'Assessment'),
        ('assignment', 'Assignment'),
        ('lms_activity', 'LMS activity'),
    ]
    STATUS_PENDING = 'pending'
    STATUS_REVIEWED = 'reviewed'
    STATUS_RESOLVED = 'resolved'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'),
        (STATUS_REVIEWED, 'Reviewed'),
        (STATUS_RESOLVED, 'Resolved'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='data_review_requests',
    )
    factor = models.CharField(max_length=24, choices=FACTOR_CHOICES)
    message = models.CharField(max_length=500)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created_at', '-pk']
        constraints = [
            models.UniqueConstraint(
                fields=('user', 'factor'),
                condition=models.Q(status='pending'),
                name='unique_pending_data_review_factor',
            ),
        ]

    def clean(self):
        super().clean()
        self.message = self.message.strip()
        if not self.message:
            raise ValidationError({'message': 'Enter a short note for the review request.'})

    def __str__(self):
        return f'Data review request for {self.factor}'
