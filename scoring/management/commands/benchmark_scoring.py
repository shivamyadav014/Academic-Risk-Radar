from __future__ import annotations

from time import perf_counter
from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError

from profiles.models import Institution
from scoring.services import run_scoring_cohort


class Command(BaseCommand):
    help = 'Score an institution cohort and report elapsed time and run totals.'

    def add_arguments(self, parser):
        parser.add_argument('--institution-id', type=int, required=True)
        parser.add_argument('--department')

    def handle(self, *args, **options):
        institution_id = options['institution_id']
        if not Institution.objects.filter(pk=institution_id).exists():
            raise CommandError(f'Institution {institution_id} does not exist.')

        started = perf_counter()
        result = run_scoring_cohort(
            institution_id,
            department=options.get('department'),
            run_key=f'benchmark:{uuid4()}',
        )
        elapsed = perf_counter() - started
        self.stdout.write(self.style.SUCCESS(
            f"status={result['status']} run_id={result['run_id']} "
            f"scored={result['scored']} insufficient={result['insufficient']} "
            f"skipped={result['skipped']} "
            f"alerts={result['alerts']} elapsed_seconds={elapsed:.3f}"
        ))
