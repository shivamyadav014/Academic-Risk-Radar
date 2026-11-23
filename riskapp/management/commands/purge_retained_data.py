from django.core.management.base import BaseCommand

from riskapp.retention import purge_retained_academic_data


class Command(BaseCommand):
    help = 'Preview or apply the configured academic-data retention purge.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--apply',
            action='store_true',
            help='Delete eligible records. Without this flag, the command is a dry run.',
        )

    def handle(self, *args, **options):
        result = purge_retained_academic_data(apply=options['apply'])
        mode = 'Applied' if options['apply'] else 'Dry run; no records deleted'
        self.stdout.write(self.style.WARNING(f'{mode}; retention cutoff: {result["cutoff_date"]}'))
        for key, count in result.items():
            if key not in {'cutoff_date', 'applied'}:
                self.stdout.write(f'{key}: {count}')
