import os
from datetime import date
from decimal import Decimal, InvalidOperation
from email.utils import parseaddr
from pathlib import Path

import dj_database_url
from celery.schedules import crontab
from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

LOCAL_ENV_KEYS = frozenset({
    'DJANGO_SECRET_KEY', 'DJANGO_DEBUG', 'PROTOTYPE_MODE', 'MFA_ENCRYPTION_KEY',
    'DB_ENGINE', 'DB_NAME', 'DB_USER', 'DB_PASSWORD', 'DB_HOST', 'DB_PORT',
    'REDIS_URL', 'CELERY_BROKER_URL', 'CELERY_RESULT_BACKEND',
    'AI_ASSISTANT_ENABLED', 'OPENAI_API_KEY', 'OPENAI_MODEL',
    'OPENAI_MAX_OUTPUT_TOKENS', 'OPENAI_INPUT_COST_PER_MILLION',
    'OPENAI_OUTPUT_COST_PER_MILLION', 'CHATBOT_RETENTION_DAYS',
    'CHATBOT_RATE_LIMIT', 'CHATBOT_RATE_WINDOW_SECONDS',
    'DJANGO_EMAIL_BACKEND', 'EMAIL_HOST', 'EMAIL_PORT', 'EMAIL_HOST_USER',
    'EMAIL_HOST_PASSWORD', 'EMAIL_USE_TLS', 'EMAIL_USE_SSL', 'DEFAULT_FROM_EMAIL',
})


def read_local_env_settings(env_file: Path) -> dict[str, str]:
    if not env_file.is_file():
        return {}

    settings_from_file = {}

    for line in env_file.read_text(encoding='utf-8-sig').splitlines():
        key, separator, value = line.partition('=')
        key = key.strip()
        value = value.strip()

        if separator and key in LOCAL_ENV_KEYS:
            settings_from_file[key] = value

    return settings_from_file


def validate_smtp_settings(
    backend: str,
    host: str,
    port: int,
    username: str,
    password: str,
    use_tls: bool,
    use_ssl: bool,
    default_from_email: str,
) -> None:
    if use_tls and use_ssl:
        raise ImproperlyConfigured('EMAIL_USE_TLS and EMAIL_USE_SSL cannot both be enabled.')

    if backend != 'django.core.mail.backends.smtp.EmailBackend' or host.casefold() != 'smtp.gmail.com':
        return

    expected_modes = {
        587: (True, False),
        465: (False, True),
    }
    if port not in expected_modes:
        raise ImproperlyConfigured('Gmail SMTP requires port 587 with STARTTLS or port 465 with SSL.')
    if (use_tls, use_ssl) != expected_modes[port]:
        raise ImproperlyConfigured('Gmail SMTP port and TLS/SSL settings do not match.')
    if not username or not password:
        raise ImproperlyConfigured('Gmail SMTP requires an account and Google App Password.')

    account_address = parseaddr(username)[1].casefold()
    sender_address = parseaddr(default_from_email)[1].casefold()
    if not account_address or account_address != sender_address:
        raise ImproperlyConfigured('Gmail SMTP sender must match the authenticated account.')


def optional_decimal_setting(name: str) -> Decimal | None:
    value = os.environ.get(name, '').strip()
    if not value:
        return None
    try:
        amount = Decimal(value)
    except InvalidOperation as exc:
        raise ImproperlyConfigured(f'{name} must be a non-negative decimal value.') from exc
    if not amount.is_finite() or amount < 0:
        raise ImproperlyConfigured(f'{name} must be a non-negative decimal value.')
    return amount


# Load local service settings for native development. Docker Compose injects
# its own database and broker environment, which takes precedence.
local_env_file = BASE_DIR / '.env'
for key, value in read_local_env_settings(local_env_file).items():
    os.environ.setdefault(key, value)

SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY', 'development-only-change-this-key')
DEBUG = os.environ.get('DJANGO_DEBUG', 'false').lower() == 'true'
PROTOTYPE_MODE = os.environ.get('PROTOTYPE_MODE', str(DEBUG)).lower() == 'true'
if not DEBUG and SECRET_KEY == 'development-only-change-this-key':
    raise ImproperlyConfigured('Set DJANGO_SECRET_KEY before running with DJANGO_DEBUG=false.')
MFA_ENCRYPTION_KEY = os.environ.get('MFA_ENCRYPTION_KEY', '')
if not DEBUG and not MFA_ENCRYPTION_KEY:
    raise ImproperlyConfigured('Set MFA_ENCRYPTION_KEY before running with DJANGO_DEBUG=false.')
if MFA_ENCRYPTION_KEY:
    try:
        Fernet(MFA_ENCRYPTION_KEY.encode())
    except (ValueError, TypeError) as exc:
        raise ImproperlyConfigured('MFA_ENCRYPTION_KEY must be a valid Fernet key.') from exc
OIDC_ISSUER_URL = os.environ.get('OIDC_ISSUER_URL', '').rstrip('/')
OIDC_DISCOVERY_URL = os.environ.get(
    'OIDC_DISCOVERY_URL',
    f'{OIDC_ISSUER_URL}/.well-known/openid-configuration' if OIDC_ISSUER_URL else '',
)
OIDC_CLIENT_ID = os.environ.get('OIDC_CLIENT_ID', '')
OIDC_CLIENT_SECRET = os.environ.get('OIDC_CLIENT_SECRET', '')
OIDC_REDIRECT_URL = os.environ.get('OIDC_REDIRECT_URL', '')
OIDC_SETTINGS = (OIDC_DISCOVERY_URL, OIDC_CLIENT_ID, OIDC_CLIENT_SECRET, OIDC_REDIRECT_URL)
if any(OIDC_SETTINGS) and not all(OIDC_SETTINGS):
    raise ImproperlyConfigured(
        'Configure OIDC_DISCOVERY_URL, OIDC_CLIENT_ID, OIDC_CLIENT_SECRET, and OIDC_REDIRECT_URL together.'
    )
OIDC_LOGIN_ENABLED = all(OIDC_SETTINGS)
MOODLE_BASE_URL = os.environ.get('MOODLE_BASE_URL', '').rstrip('/')
MOODLE_TOKEN = os.environ.get('MOODLE_TOKEN', '')
MOODLE_ACTIVITY_FUNCTION = os.environ.get(
    'MOODLE_ACTIVITY_FUNCTION', 'local_risk_radar_get_activity'
)
MOODLE_TIMEOUT_SECONDS = int(os.environ.get('MOODLE_TIMEOUT_SECONDS', '15'))
if bool(MOODLE_BASE_URL) != bool(MOODLE_TOKEN):
    raise ImproperlyConfigured('Configure both MOODLE_BASE_URL and MOODLE_TOKEN to enable Moodle sync.')
if MOODLE_TIMEOUT_SECONDS < 1:
    raise ImproperlyConfigured('MOODLE_TIMEOUT_SECONDS must be a positive integer.')
DATA_RETENTION_YEARS = int(os.environ.get('DATA_RETENTION_YEARS', '7'))
if DATA_RETENTION_YEARS < 1:
    raise ImproperlyConfigured('DATA_RETENTION_YEARS must be a positive integer.')
PRIVACY_NOTICE_VERSION = os.environ.get('PRIVACY_NOTICE_VERSION', '2026-10-v1')
DEFAULT_PRIVACY_NOTICE_TEXT = (
    'Academic Risk Radar presents academic indicators to authorized support staff to guide student support. '
    'It is not a disciplinary or eligibility decision. Acknowledging this notice confirms that you have seen '
    'it; it does not itself constitute consent or determine your institution’s legal basis for processing. '
    'Contact your institution administrator with questions about the applicable policy.'
)
PRIVACY_NOTICE_TEXT = os.environ.get('PRIVACY_NOTICE_TEXT') or DEFAULT_PRIVACY_NOTICE_TEXT
if not PRIVACY_NOTICE_VERSION.strip() or not PRIVACY_NOTICE_TEXT.strip():
    raise ImproperlyConfigured('A non-empty privacy notice version and text are required.')
AI_ASSISTANT_ENABLED = os.environ.get('AI_ASSISTANT_ENABLED', 'true').lower() == 'true'
OPENAI_API_KEY = os.environ.get('OPENAI_API_KEY', '')
OPENAI_MODEL = os.environ.get('OPENAI_MODEL', 'gpt-5-mini')
AI_ASSISTANT_TIMEOUT_SECONDS = int(os.environ.get('AI_ASSISTANT_TIMEOUT_SECONDS', '20'))
if AI_ASSISTANT_TIMEOUT_SECONDS < 1:
    raise ImproperlyConfigured('AI_ASSISTANT_TIMEOUT_SECONDS must be a positive integer.')
AI_OPENAI_ENABLED = AI_ASSISTANT_ENABLED and bool(OPENAI_API_KEY and OPENAI_MODEL)
OPENAI_MAX_OUTPUT_TOKENS = int(os.environ.get('OPENAI_MAX_OUTPUT_TOKENS', '512'))
if not 1 <= OPENAI_MAX_OUTPUT_TOKENS <= 4096:
    raise ImproperlyConfigured('OPENAI_MAX_OUTPUT_TOKENS must be between 1 and 4096.')
OPENAI_INPUT_COST_PER_MILLION = optional_decimal_setting('OPENAI_INPUT_COST_PER_MILLION')
OPENAI_OUTPUT_COST_PER_MILLION = optional_decimal_setting('OPENAI_OUTPUT_COST_PER_MILLION')
CHATBOT_RETENTION_DAYS = int(os.environ.get('CHATBOT_RETENTION_DAYS', '90'))
CHATBOT_RATE_LIMIT = int(os.environ.get('CHATBOT_RATE_LIMIT', '20'))
CHATBOT_RATE_WINDOW_SECONDS = int(os.environ.get('CHATBOT_RATE_WINDOW_SECONDS', '60'))
if CHATBOT_RETENTION_DAYS < 1 or CHATBOT_RATE_LIMIT < 1 or CHATBOT_RATE_WINDOW_SECONDS < 1:
    raise ImproperlyConfigured(
        'Chatbot retention and rate-limit settings must be positive integers.'
    )
ALLOWED_HOSTS = [
    host.strip() for host in os.environ.get('DJANGO_ALLOWED_HOSTS', 'localhost,127.0.0.1').split(',')
    if host.strip()
]
render_hostname = os.environ.get('RENDER_EXTERNAL_HOSTNAME')
if render_hostname:
    ALLOWED_HOSTS.append(render_hostname)

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'profiles',
    'ingestion',
    'scoring',
    'trends',
    'alerts',
    'interventions',
    'dashboards',
    'governance',
    'riskapp',
    'chatbot',
]

if DEBUG and os.environ.get('DJANGO_SHOW_DEBUG_TOOLBAR', '').lower() == 'true':
    INSTALLED_APPS.append('debug_toolbar')

LOGIN_URL = '/login/'
INBOX_LOGIN_URL = os.environ.get('INBOX_LOGIN_URL', LOGIN_URL)
INBOX_FLAG_ESCALATION_HOURS = int(os.environ.get('INBOX_FLAG_ESCALATION_HOURS', '48'))
if INBOX_FLAG_ESCALATION_HOURS < 1:
    raise ImproperlyConfigured('INBOX_FLAG_ESCALATION_HOURS must be a positive integer.')
LOGIN_REDIRECT_URL = '/dashboard/'
LOGOUT_REDIRECT_URL = '/login/'

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'riskapp.request_context.AuditRequestContextMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'riskapp.mfa.AdminMfaMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]
if DEBUG and 'debug_toolbar' in INSTALLED_APPS:
    MIDDLEWARE.insert(0, 'debug_toolbar.middleware.DebugToolbarMiddleware')
INTERNAL_IPS = ['127.0.0.1']

ROOT_URLCONF = 'academic_risk_radar.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'riskapp' / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'riskapp.context_processors.current_user_role',
            ],
        },
    },
]

WSGI_APPLICATION = 'academic_risk_radar.wsgi.application'

database_url = os.environ.get('DATABASE_URL')
if database_url:
    DATABASES = {
        'default': dj_database_url.parse(
            database_url,
            conn_max_age=600,
            ssl_require=not DEBUG,
        )
    }
elif os.environ.get('DB_ENGINE', '').lower() in {'postgres', 'postgresql'}:
    required_database_settings = ['DB_NAME', 'DB_USER', 'DB_PASSWORD', 'DB_HOST']
    if any(not os.environ.get(setting) for setting in required_database_settings):
        raise ImproperlyConfigured('PostgreSQL requires DB_NAME, DB_USER, DB_PASSWORD, and DB_HOST.')
    DATABASES = {'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.environ.get('DB_NAME', ''),
        'USER': os.environ.get('DB_USER', ''),
        'PASSWORD': os.environ.get('DB_PASSWORD', ''),
        'HOST': os.environ.get('DB_HOST', 'localhost'),
        'PORT': os.environ.get('DB_PORT', '5432'),
        'CONN_MAX_AGE': 60,
    }}
else:
    DATABASES = {'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]
AUTH_FAILURE_LIMIT = int(os.environ.get('AUTH_FAILURE_LIMIT', '5'))
AUTH_FAILURE_WINDOW_SECONDS = int(os.environ.get('AUTH_FAILURE_WINDOW_SECONDS', '900'))
if AUTH_FAILURE_LIMIT < 1 or AUTH_FAILURE_WINDOW_SECONDS < 1:
    raise ImproperlyConfigured('Authentication failure limits must be positive integers.')
REDIS_URL = os.environ.get('REDIS_URL', '')
CACHES = {
    'default': (
        {
            'BACKEND': 'django.core.cache.backends.redis.RedisCache',
            'LOCATION': REDIS_URL,
        }
        if REDIS_URL else {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'academic-risk-radar',
        }
    ),
}

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Kolkata'
USE_I18N = True
USE_TZ = True
CURRENT_TERM_START = date(2026, 7, 1)

STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': (
            'django.contrib.staticfiles.storage.StaticFilesStorage'
            if DEBUG else 'whitenoise.storage.CompressedManifestStaticFilesStorage'
        ),
    },
}
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

EMAIL_BACKEND = os.environ.get(
    'DJANGO_EMAIL_BACKEND', 'django.core.mail.backends.console.EmailBackend'
)
EMAIL_HOST = os.environ.get('EMAIL_HOST', '')
EMAIL_PORT = int(os.environ.get('EMAIL_PORT', '587'))
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
EMAIL_USE_TLS = os.environ.get('EMAIL_USE_TLS', 'true').lower() == 'true'
EMAIL_USE_SSL = os.environ.get('EMAIL_USE_SSL', 'false').lower() == 'true'
DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', 'risk-radar@localhost')
validate_smtp_settings(
    EMAIL_BACKEND,
    EMAIL_HOST,
    EMAIL_PORT,
    EMAIL_HOST_USER,
    EMAIL_HOST_PASSWORD,
    EMAIL_USE_TLS,
    EMAIL_USE_SSL,
    DEFAULT_FROM_EMAIL,
)
PASSWORD_RESET_TIMEOUT = 3600
ALERT_ACK_SLA_HOURS = int(os.environ.get('ALERT_ACK_SLA_HOURS', '48'))
SECURE_REDIRECT_EXEMPT = [r'^healthz/$', r'^readyz/$']
if not DEBUG:
    SECURE_SSL_REDIRECT = True
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = 'same-origin'

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get('DJANGO_CSRF_TRUSTED_ORIGINS', '').split(',')
    if origin.strip()
]
if render_hostname:
    CSRF_TRUSTED_ORIGINS.append(f'https://{render_hostname}')

CELERY_BROKER_URL = os.environ.get('CELERY_BROKER_URL', 'redis://localhost:6379/0')
CELERY_RESULT_BACKEND = os.environ.get('CELERY_RESULT_BACKEND', CELERY_BROKER_URL)
CELERY_TASK_ALWAYS_EAGER = os.environ.get('CELERY_TASK_ALWAYS_EAGER', 'false').lower() == 'true'
SENTRY_DSN = os.environ.get('SENTRY_DSN', '')
SENTRY_ENVIRONMENT = os.environ.get(
    'SENTRY_ENVIRONMENT', 'development' if DEBUG else 'production'
)
SENTRY_TRACES_SAMPLE_RATE = float(os.environ.get('SENTRY_TRACES_SAMPLE_RATE', '0'))
if not 0 <= SENTRY_TRACES_SAMPLE_RATE <= 1:
    raise ImproperlyConfigured('SENTRY_TRACES_SAMPLE_RATE must be between 0 and 1.')
if SENTRY_DSN:
    import sentry_sdk
    from sentry_sdk.integrations.celery import CeleryIntegration
    from sentry_sdk.integrations.django import DjangoIntegration

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        environment=SENTRY_ENVIRONMENT,
        integrations=[DjangoIntegration(), CeleryIntegration()],
        traces_sample_rate=SENTRY_TRACES_SAMPLE_RATE,
        send_default_pii=False,
    )

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'structured': {'()': 'riskapp.logging.JsonLogFormatter'},
    },
    'handlers': {
        'console': {'class': 'logging.StreamHandler', 'formatter': 'structured'},
    },
    'root': {'handlers': ['console'], 'level': os.environ.get('LOG_LEVEL', 'INFO')},
}
CELERY_TIMEZONE = TIME_ZONE
CELERY_BEAT_SCHEDULE = {
    'nightly-risk-recomputation': {
        'task': 'scoring.tasks.score_cohort',
        'schedule': crontab(hour=2, minute=0),
    },
    'alert-acknowledgement-sla': {
        'task': 'riskapp.tasks.escalate_overdue_alerts',
        'schedule': 60 * 15,
    },
    'inbox-flag-escalation': {
        'task': 'riskapp.tasks.escalate_unacknowledged_inbox_flags',
        'schedule': 60 * 15,
    },
    'hod-to-dean-escalation': {
        'task': 'riskapp.tasks.escalate_unacknowledged_hod_cases',
        'schedule': 60 * 15,
    },
    'alert-notifications': {
        'task': 'riskapp.tasks.send_alert_notifications',
        'schedule': 60 * 5,
    },
    'intervention-follow-up-reminders': {
        'task': 'riskapp.tasks.send_follow_up_reminders',
        'schedule': crontab(hour=8, minute=0),
    },
    'weekly-department-reports': {
        'task': 'riskapp.tasks.send_scheduled_department_reports',
        'schedule': crontab(day_of_week='monday', hour=8, minute=0),
    },
    'retained-academic-data-purge': {
        'task': 'riskapp.tasks.purge_retained_academic_data',
        'schedule': crontab(hour=3, minute=30),
    },
    'chatbot-conversation-retention': {
        'task': 'chatbot.tasks.purge_expired_conversations',
        'schedule': crontab(hour=4, minute=0),
    },
}
