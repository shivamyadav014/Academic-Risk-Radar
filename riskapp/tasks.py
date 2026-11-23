from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Count, Max, Q
from django.utils import timezone

from alerts.models import Alert
from interventions.models import Intervention
from profiles.models import Student, UserProfile
from scoring.models import RiskSnapshot

from .models import NotificationPreference
from .services import create_in_app_notification, record_audit


@shared_task
def nightly_recompute_risks() -> dict:
    from scoring.tasks import score_cohort

    return score_cohort.run()


@shared_task
def purge_retained_academic_data() -> dict[str, int | str]:
    from .retention import purge_retained_academic_data as purge

    return purge(apply=True)


@shared_task(bind=True)
def recompute_institution_risks(
    self, institution_id: int | None, department: str | None = None,
) -> dict:
    from scoring.services import run_scoring_cohort

    return run_scoring_cohort(
        institution_id,
        department=department,
        run_key=f'manual:{self.request.id}:{department or "institution"}',
    )


def _alert_email(alert):
    send_mail(
        subject='Aapke liye naya message hai',
        message=f'Aapke liye naya message hai.\nSign in: {settings.INBOX_LOGIN_URL}',
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[alert.mentor.email],
        fail_silently=False,
    )


@shared_task
def send_alert_notifications() -> dict[str, int]:
    now = timezone.now()
    sent = 0
    alerts = Alert.objects.filter(
        notification_sent_at__isnull=True,
    ).filter(
        Q(mentor__user__isnull=True) | Q(mentor__user__is_active=True)
    ).select_related(
        'student', 'mentor', 'risk_snapshot'
    ).order_by('created_at')
    mentors = {}
    for alert in alerts.iterator():
        if alert.mentor.user_id is None:
            _alert_email(alert)
            alert.notification_sent_at = now
            alert.save(update_fields=['notification_sent_at'])
            sent += 1
            continue
        preference, _ = NotificationPreference.objects.get_or_create(user=alert.mentor.user)
        if not preference.email_enabled:
            alert.notification_sent_at = now
            alert.save(update_fields=['notification_sent_at'])
            continue
        if preference.digest_frequency == 'immediate':
            _alert_email(alert)
            alert.notification_sent_at = now
            alert.save(update_fields=['notification_sent_at'])
            sent += 1
        else:
            mentors[alert.mentor.user_id] = preference

    for user_id, preference in mentors.items():
        interval = timedelta(days=1 if preference.digest_frequency == 'daily' else 7)
        if preference.last_digest_at and preference.last_digest_at > now - interval:
            continue
        batch = Alert.objects.filter(
            mentor__user_id=user_id,
            notification_sent_at__isnull=True,
        ).select_related('student', 'mentor', 'risk_snapshot').order_by('created_at')
        alerts_for_mentor = list(batch)
        if not alerts_for_mentor:
            continue
        if preference.email_enabled:
            send_mail(
                subject='Aapke liye naya message hai',
                message=f'Aapke liye naya message hai.\nSign in: {settings.INBOX_LOGIN_URL}',
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[alerts_for_mentor[0].mentor.email],
                fail_silently=False,
            )
            sent += 1
        Alert.objects.filter(pk__in=[item.pk for item in alerts_for_mentor]).update(
            notification_sent_at=now
        )
        preference.last_digest_at = now
        preference.save(update_fields=['last_digest_at'])
    return {'emails_sent': sent}


@shared_task
def escalate_overdue_alerts() -> dict[str, int]:
    now = timezone.now()
    notified = 0
    escalated_by_institution = {}
    with transaction.atomic():
        overdue = Alert.objects.select_for_update().filter(
            status=Alert.STATUS_PENDING,
            breach_at__isnull=False,
            breach_at__lte=now,
        ).select_related('student', 'mentor')
        for alert in overdue.iterator():
            previous_status = alert.status
            department = alert.student.department or alert.mentor.department
            recipients_query = UserProfile.objects.filter(
                role='hod', department=department, user__is_active=True,
                institution_id=alert.student.institution_id,
            ).exclude(user__email='')
            recipients = recipients_query.values_list('user__email', flat=True)
            addresses = list(recipients)
            if addresses:
                send_mail(
                    subject='Aapke liye naya message hai',
                    message=f'Aapke liye naya message hai.\nSign in: {settings.INBOX_LOGIN_URL}',
                    from_email=settings.DEFAULT_FROM_EMAIL,
                    recipient_list=addresses,
                    fail_silently=False,
                )
                notified += len(addresses)
                for profile in recipients_query.select_related('user').iterator():
                    create_in_app_notification(
                        profile.user,
                        'escalation',
                        'Mentor alert acknowledgement overdue',
                        (
                            f'Alert {alert.pk} for {alert.student.name} was not acknowledged '
                            'within the configured SLA.'
                        ),
                        alert=alert,
                    )
            alert.status = Alert.STATUS_ESCALATED
            alert.escalated_at = now
            alert.save(update_fields=['status', 'escalated_at'])
            institution_id = alert.student.institution_id
            escalated_by_institution[institution_id] = (
                escalated_by_institution.get(institution_id, 0) + 1
            )
            record_audit(
                'alert.escalated',
                details={
                    'alert_id': alert.pk,
                    'before': {'status': previous_status},
                    'after': {'status': alert.status, 'escalated_at': now.isoformat()},
                },
                institution_id=institution_id,
            )
    return {'escalated': sum(escalated_by_institution.values()), 'emails_sent': notified}


@shared_task
def escalate_unacknowledged_inbox_flags() -> dict[str, int]:
    from .inbox import _create_inbox_message, _role_users
    from .models import Message

    now = timezone.now()
    cutoff = now - timedelta(hours=settings.INBOX_FLAG_ESCALATION_HOURS)
    escalated = 0
    messages_created = 0
    with transaction.atomic():
        flags = Alert.objects.select_for_update().filter(
            status=Alert.STATUS_PENDING,
            acknowledged_at__isnull=True,
            created_at__lte=cutoff,
        ).select_related('student', 'mentor')
        for alert in flags.iterator():
            recipients = _role_users(
                'hod',
                alert.student.institution_id,
                alert.student.department or alert.mentor.department,
            )
            if not recipients.exists():
                continue
            created_for_alert = 0
            for recipient in recipients:
                exists = Message.objects.filter(
                    recipient=recipient,
                    category='escalated_cases',
                    group_key=f'unacknowledged-alert-{alert.pk}',
                ).exists()
                if exists:
                    continue
                _create_inbox_message(
                    recipient,
                    None,
                    'escalated_cases',
                    'A support case needs department review',
                    (
                        'A support case has been waiting for mentor acknowledgement. '
                        'Please review the next supportive step.'
                    ),
                    related=alert.student,
                    group_key=f'unacknowledged-alert-{alert.pk}',
                    institution_id=alert.student.institution_id,
                )
                created_for_alert += 1
            alert.status = Alert.STATUS_ESCALATED
            alert.escalated_at = now
            alert.save(update_fields=['status', 'escalated_at'])
            record_audit(
                'inbox.flag_escalated_to_hod',
                details={'alert_id': alert.pk},
                institution_id=alert.student.institution_id,
            )
            escalated += 1
            messages_created += created_for_alert
    return {'escalated': escalated, 'messages_created': messages_created}


@shared_task
def send_follow_up_reminders() -> dict[str, int]:
    due = Intervention.objects.filter(
        followed_up_at__isnull=True,
        follow_up_due_at__lte=timezone.now(),
        reminder_sent_at__isnull=True,
    ).select_related('mentor__user', 'student')
    sent = 0
    for intervention in due.iterator():
        user = intervention.mentor.user
        recipient = user.email if user else intervention.mentor.email
        create_in_app_notification(
            user,
            'follow_up',
            'Mentoring follow-up due',
            f'Follow-up is due for {intervention.student.name}.',
            intervention=intervention,
        )
        if recipient and (user is None or user.is_active):
            send_mail(
                subject='Aapke liye naya message hai',
                message=f'Aapke liye naya message hai.\nSign in: {settings.INBOX_LOGIN_URL}',
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[recipient],
                fail_silently=False,
            )
            intervention.reminder_sent_at = timezone.now()
            intervention.save(update_fields=['reminder_sent_at'])
            sent += 1
    return {'reminders_sent': sent}


@shared_task
def send_scheduled_department_reports() -> dict[str, int]:
    sent = 0
    profiles = UserProfile.objects.filter(
        role='hod', user__is_active=True, institution__isnull=False
    ).exclude(user__email='').select_related('user')
    for profile in profiles.iterator():
        if not profile.department.strip():
            continue
        students = Student.objects.filter(
            institution_id=profile.institution_id,
            department=profile.department,
        )
        latest_snapshot_ids = RiskSnapshot.objects.filter(
            student__in=students,
        ).order_by().values('student_id').annotate(
            latest_id=Max('pk'),
        ).values('latest_id')
        distribution = dict(
            RiskSnapshot.objects.filter(pk__in=latest_snapshot_ids)
            .values('band')
            .annotate(student_count=Count('pk'))
            .values_list('band', 'student_count')
        )
        total_students = sum(distribution.values())
        band_lines = [
            f'{label}: {distribution.get(band, 0)}'
            for band, label in RiskSnapshot.RISK_BANDS
        ]
        send_mail(
            subject=f'Weekly Academic Risk Radar report: {profile.department}',
            message='\n'.join([
                f'{profile.department} department weekly summary',
                f'Students with a current assessment: {total_students}',
                *band_lines,
                '',
                f'Sign in to review the department dashboard: {settings.INBOX_LOGIN_URL}',
            ]),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[profile.user.email],
            fail_silently=False,
        )
        sent += 1
    return {'reports_sent': sent}
