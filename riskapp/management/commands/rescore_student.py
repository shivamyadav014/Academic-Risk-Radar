from __future__ import annotations

from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from profiles.models import Student
from riskapp.services import active_risk_model, record_audit, score_students
from scoring.models import RiskSnapshot


class Command(BaseCommand):
    help = 'Append an audited same-day risk snapshot for one student.'

    def add_arguments(self, parser):
        parser.add_argument('student_id', help='Student registration number.')
        parser.add_argument('--actor', required=True, help='Operator identity recorded in the audit log.')
        parser.add_argument('--reason', required=True, help='Reason for requesting a same-day re-score.')

    def handle(self, *args, **options):
        student_id = options['student_id'].strip()
        actor = options['actor'].strip()
        reason = options['reason'].strip()
        if not student_id or not actor or not reason:
            raise CommandError('Student ID, actor, and reason must not be blank.')
        if len(reason) > 500:
            raise CommandError('Reason must be 500 characters or fewer.')

        try:
            student = Student.objects.get(student_id=student_id)
        except Student.DoesNotExist as exc:
            raise CommandError(f'No student found with registration number {student_id}.') from exc

        model = active_risk_model(student.institution_id)
        today = timezone.localdate()
        run_key = f'manual-rescore:{uuid4()}'
        with transaction.atomic():
            previous = RiskSnapshot.objects.select_for_update().filter(
                student=student,
                model_version=model,
                score_date=today,
            ).order_by('-computed_at', '-pk').first()
            if previous is None:
                raise CommandError(
                    'No snapshot exists for this student today; use the normal scoring run instead.'
                )

            result = score_students(
                students=[student.pk],
                model=model,
                run_key=run_key,
                allow_same_day=True,
            )
            if result['scored'] + result['insufficient'] != 1:
                raise CommandError(
                    'The same-day re-score did not create a snapshot. '
                    'Confirm the scoring migration is applied and source records are available.'
                )

            current = RiskSnapshot.objects.get(
                student=student,
                model_version=model,
                run_key=run_key,
            )
            record_audit(
                'risk.same_day_rescore',
                actor=actor,
                details={
                    'student_id': student.student_id,
                    'student_name': student.name,
                    'reason': reason,
                    'previous_snapshot_id': previous.pk,
                    'previous_score': previous.score,
                    'new_snapshot_id': current.pk,
                    'new_score': current.score,
                    'new_band': current.band,
                    'new_status': current.status,
                    'score_date': today.isoformat(),
                    'run_key': run_key,
                    'alerts_created': result['alerts'],
                },
                institution_id=student.institution_id,
            )

        previous_label = (
            f'{previous.score:.2f} ({previous.band})'
            if previous.status == RiskSnapshot.STATUS_SCORED
            else 'Insufficient Data'
        )
        current_label = (
            f'{current.score:.2f} ({current.band})'
            if current.status == RiskSnapshot.STATUS_SCORED
            else 'Insufficient Data'
        )
        self.stdout.write(self.style.SUCCESS(
            f'Added snapshot {current.pk} for {student.name}: '
            f'{previous_label} -> {current_label}. '
            'Existing snapshots and alerts were not changed or resolved.'
        ))
