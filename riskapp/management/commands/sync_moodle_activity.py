from django.core.management.base import BaseCommand, CommandError

from profiles.models import Institution
from riskapp.integrations.moodle import MoodleIntegrationError, sync_moodle_activity


class Command(BaseCommand):
    help = 'Import normalized daily LMS activity from the configured Moodle Web Services function.'

    def add_arguments(self, parser):
        parser.add_argument('--institution-id', type=int, required=True)

    def handle(self, *args, **options):
        institution = Institution.objects.filter(pk=options['institution_id'], active=True).first()
        if institution is None:
            raise CommandError('An active institution with the supplied ID was not found.')
        try:
            log = sync_moodle_activity(institution)
        except MoodleIntegrationError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(
            f'Moodle sync {log.status}: {log.processed_records} processed, '
            f'{log.quarantined_records} quarantined.'
        ))
