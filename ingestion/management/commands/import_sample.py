from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError

from ingestion.services import SOURCE_ADAPTERS, import_source_file
from profiles.models import Institution

DEMO_INSTITUTION = 'Demo University'


class Command(BaseCommand):
    help = 'Import packaged source samples, including one quarantined bad row per source.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--source',
            choices=(*SOURCE_ADAPTERS, 'all'),
            default='all',
            help='Import one source sample or all four.',
        )

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError('import_sample is available only when DEBUG is true.')
        institution = Institution.objects.filter(name=DEMO_INSTITUTION).first()
        user = get_user_model().objects.filter(username='admin_demo', is_active=True).first()
        if institution is None or user is None:
            raise CommandError('Run seed_demo before importing samples.')
        if not hasattr(user, 'profile') or user.profile.institution_id != institution.pk:
            raise CommandError('The demo administrator must be assigned to Demo University.')

        source_types = list(SOURCE_ADAPTERS) if options['source'] == 'all' else [options['source']]
        fixture_dir = Path(__file__).resolve().parents[2] / 'fixtures'
        for source_type in source_types:
            filename = f'sample_{source_type}.csv'
            try:
                content = (fixture_dir / filename).read_bytes()
            except OSError as exc:
                raise CommandError(f'Could not read packaged sample {filename}.') from exc
            upload = SimpleUploadedFile(filename, content, content_type='text/csv')
            log = import_source_file(upload, source_type, user.username, user)
            self.stdout.write(self.style.SUCCESS(
                f'{source_type}: {log.processed_records} processed, '
                f'{log.quarantined_records} quarantined ({log.status}).'
            ))
