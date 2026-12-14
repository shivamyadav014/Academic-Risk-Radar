from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from django.core.exceptions import ImproperlyConfigured

from academic_risk_radar.settings import read_local_env_settings, validate_smtp_settings


class LocalEnvSettingsTests(TestCase):
    def test_reads_smtp_settings_from_local_env(self):
        with TemporaryDirectory() as directory:
            env_file = Path(directory) / '.env'
            env_file.write_text(
                'DJANGO_EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend\n'
                'EMAIL_HOST=smtp.gmail.com\n'
                'EMAIL_PORT=587\n'
                'EMAIL_HOST_USER=admin@example.edu\n'
                'EMAIL_HOST_PASSWORD=test-app-password\n'
                'EMAIL_USE_TLS=true\n'
                'EMAIL_USE_SSL=false\n'
                'DEFAULT_FROM_EMAIL=admin@example.edu\n'
                'REDIS_URL=redis://localhost:6379/1\n'
                'CELERY_BROKER_URL=redis://localhost:6379/0\n'
                'CELERY_RESULT_BACKEND=redis://localhost:6379/0\n'
                'UNSUPPORTED_SETTING=ignored\n',
                encoding='utf-8',
            )

            settings_from_file = read_local_env_settings(env_file)

        self.assertEqual(settings_from_file['DJANGO_EMAIL_BACKEND'], 'django.core.mail.backends.smtp.EmailBackend')
        self.assertEqual(settings_from_file['EMAIL_HOST'], 'smtp.gmail.com')
        self.assertEqual(settings_from_file['EMAIL_PORT'], '587')
        self.assertEqual(settings_from_file['EMAIL_HOST_USER'], 'admin@example.edu')
        self.assertEqual(settings_from_file['EMAIL_HOST_PASSWORD'], 'test-app-password')
        self.assertEqual(settings_from_file['EMAIL_USE_TLS'], 'true')
        self.assertEqual(settings_from_file['EMAIL_USE_SSL'], 'false')
        self.assertEqual(settings_from_file['DEFAULT_FROM_EMAIL'], 'admin@example.edu')
        self.assertEqual(settings_from_file['REDIS_URL'], 'redis://localhost:6379/1')
        self.assertEqual(
            settings_from_file['CELERY_BROKER_URL'],
            'redis://localhost:6379/0',
        )
        self.assertEqual(
            settings_from_file['CELERY_RESULT_BACKEND'],
            'redis://localhost:6379/0',
        )
        self.assertNotIn('UNSUPPORTED_SETTING', settings_from_file)

    def test_accepts_matching_gmail_tls_modes(self):
        settings = {
            'backend': 'django.core.mail.backends.smtp.EmailBackend',
            'host': 'smtp.gmail.com',
            'username': 'admin@example.edu',
            'password': 'test-app-password',
            'default_from_email': 'Academic Risk Radar <admin@example.edu>',
        }

        for port, use_tls, use_ssl in ((587, True, False), (465, False, True)):
            with self.subTest(port=port):
                validate_smtp_settings(
                    **settings,
                    port=port,
                    use_tls=use_tls,
                    use_ssl=use_ssl,
                )

    def test_rejects_mismatched_gmail_transport_and_sender_settings(self):
        settings = {
            'backend': 'django.core.mail.backends.smtp.EmailBackend',
            'host': 'smtp.gmail.com',
            'port': 587,
            'username': 'admin@example.edu',
            'password': 'test-app-password',
            'use_tls': True,
            'use_ssl': False,
            'default_from_email': 'admin@example.edu',
        }

        for invalid_settings in (
            {**settings, 'use_tls': False, 'use_ssl': True},
            {**settings, 'use_tls': True, 'use_ssl': True},
            {**settings, 'default_from_email': 'other@example.edu'},
        ):
            with self.subTest(invalid_settings=invalid_settings):
                with self.assertRaises(ImproperlyConfigured):
                    validate_smtp_settings(**invalid_settings)
