from __future__ import annotations

from django.db import models
from django.utils import timezone


class Intervention(models.Model):
    ACTION_TYPE_CHOICES = [
        ('mentoring', 'Mentoring'),
        ('academic_counselling', 'Academic Counselling'),
        ('attendance_support', 'Attendance Support'),
        ('assignment_support', 'Assignment Support'),
        ('study_planning', 'Study Planning'),
        ('personal_guidance', 'Personal Guidance'),
        ('resource_recommendation', 'Resource Recommendation'),
        ('other', 'Other'),
    ]
    STATUS_PLANNED = 'planned'
    STATUS_FOLLOW_UP = 'follow_up'
    STATUS_COMPLETED = 'completed'
    STATUS_CHOICES = [
        (STATUS_PLANNED, 'Planned'),
        (STATUS_FOLLOW_UP, 'Follow-up scheduled'),
        (STATUS_COMPLETED, 'Completed'),
    ]

    student = models.ForeignKey('profiles.Student', on_delete=models.CASCADE, related_name='interventions')
    mentor = models.ForeignKey('profiles.FacultyMentor', on_delete=models.CASCADE, related_name='interventions')
    alert = models.ForeignKey(
        'alerts.Alert',
        on_delete=models.CASCADE,
        related_name='interventions',
        null=True,
        blank=True,
    )
    summary = models.TextField()
    action_type = models.CharField(max_length=50, choices=ACTION_TYPE_CHOICES, default='mentoring')
    intervention_date = models.DateField(default=timezone.localdate)
    identified_issue = models.TextField(blank=True)
    action_agreed = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PLANNED)
    outcome = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    follow_up_due_at = models.DateTimeField(null=True, blank=True)
    followed_up_at = models.DateTimeField(null=True, blank=True)
    reminder_sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'riskapp_intervention'

    def __str__(self) -> str:
        return f'{self.student.name} - {self.action_type}'


class MentorChatRequest(models.Model):
    STATUS_REQUESTED = 'requested'
    STATUS_ACCEPTED = 'accepted'
    STATUS_CLOSED = 'closed'
    OPEN_STATUSES = (STATUS_REQUESTED, STATUS_ACCEPTED)

    STATUS_CHOICES = [
        (STATUS_REQUESTED, 'Requested'),
        (STATUS_ACCEPTED, 'Accepted'),
        (STATUS_CLOSED, 'Closed'),
    ]

    student = models.ForeignKey(
        'profiles.Student',
        on_delete=models.CASCADE,
        related_name='mentor_chat_requests',
    )
    mentor = models.ForeignKey(
        'profiles.FacultyMentor',
        on_delete=models.CASCADE,
        related_name='chat_requests',
    )
    institution = models.ForeignKey(
        'profiles.Institution',
        on_delete=models.PROTECT,
        related_name='mentor_chat_requests',
    )
    message = models.CharField(max_length=500, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_REQUESTED)
    created_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'riskapp_mentorchatrequest'
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=('student',),
                condition=models.Q(status__in=['requested', 'accepted']),
                name='uq_open_mentor_chat_request',
            ),
        ]
        indexes = [
            models.Index(fields=['institution', 'status', '-created_at']),
            models.Index(fields=['mentor', 'status', '-created_at']),
        ]

    def __str__(self) -> str:
        return f'Mentor chat request for {self.student.student_id}'
