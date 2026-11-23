from django.db import models
from django.utils import timezone


class WeeklySignal(models.Model):
    SOURCE_ATTENDANCE = 'attendance'
    SOURCE_ASSESSMENT = 'assessment'
    SOURCE_ASSIGNMENT = 'assignment'
    SOURCE_LMS_ACTIVITY = 'lms_activity'
    SOURCES = [
        (SOURCE_ATTENDANCE, 'Attendance'),
        (SOURCE_ASSESSMENT, 'Assessment'),
        (SOURCE_ASSIGNMENT, 'Assignment'),
        (SOURCE_LMS_ACTIVITY, 'LMS activity'),
    ]

    student = models.ForeignKey(
        'profiles.Student',
        on_delete=models.CASCADE,
        related_name='weekly_signals',
    )
    institution = models.ForeignKey(
        'profiles.Institution',
        on_delete=models.PROTECT,
        related_name='weekly_signals',
    )
    source = models.CharField(max_length=24, choices=SOURCES)
    week_start = models.DateField()
    value = models.FloatField()
    source_record_count = models.PositiveIntegerField(default=0)
    baseline = models.FloatField(null=True, blank=True)
    baseline_stddev = models.FloatField(null=True, blank=True)
    previous_value = models.FloatField(null=True, blank=True)
    sudden_drop = models.BooleanField(default=False)
    computed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['student_id', 'source', 'week_start']
        constraints = [
            models.UniqueConstraint(
                fields=['student', 'source', 'week_start'],
                name='trends_unique_student_source_week',
            ),
            models.CheckConstraint(
                condition=models.Q(value__gte=0, value__lte=100),
                name='trends_weekly_signal_value_range',
            ),
        ]
        indexes = [
            models.Index(fields=['institution', 'student', 'source', 'week_start']),
        ]

    def __str__(self):
        return f'{self.student_id} {self.source} {self.week_start}'
