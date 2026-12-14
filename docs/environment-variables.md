# Environment Variables

Use the repository's `.env.example` as the Compose starting point. Keep real
secrets in a local ignored `.env` or an approved deployment secret store; do
not commit secret values. In production set `DJANGO_DEBUG=false`, a unique
`DJANGO_SECRET_KEY`, a valid durable Fernet `MFA_ENCRYPTION_KEY`, exact hosts,
and production-grade backing services.

| Variable | Purpose and default |
| --- | --- |
| `DJANGO_DEBUG` | `false` by default in Django; Compose example sets `true` for local demo use only. |
| `PROTOTYPE_MODE` | Shows a persistent notice that seeded data is synthetic and integrations require separate verification; defaults to the `DJANGO_DEBUG` value. |
| `DJANGO_SECRET_KEY` | Django signing key; development has a fallback, production requires a supplied secret. |
| `MFA_ENCRYPTION_KEY` | Fernet key for TOTP secrets; required in production and by Compose. |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated hostnames; default `localhost,127.0.0.1`. |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Comma-separated full origins; configure exact HTTPS origins for deployment. |
| `RENDER_EXTERNAL_HOSTNAME` | Optional Render hostname added to allowed hosts and HTTPS CSRF origins. |
| `DB_ENGINE` | Select `postgresql`/`postgres` for discrete PostgreSQL settings; otherwise SQLite is used unless `DATABASE_URL` is set. |
| `DATABASE_URL` | Optional database URL; takes precedence over `DB_ENGINE` settings. |
| `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` | PostgreSQL connection settings; port defaults to `5432`. |
| `POSTGRES_PASSWORD` | Compose-only PostgreSQL initialization password; set it to a unique local value. |
| `REDIS_URL` | Optional shared Django cache URL; absent means process-local memory cache. |
| `CELERY_BROKER_URL` | Celery broker; defaults to `redis://localhost:6379/0`. |
| `CELERY_RESULT_BACKEND` | Celery result backend; defaults to the broker URL. |
| `AUTH_FAILURE_LIMIT` | Failed-login threshold; default `5`. |
| `AUTH_FAILURE_WINDOW_SECONDS` | Login-throttle window; default `900` seconds. |
| `OIDC_ISSUER_URL` | Optional issuer; used to derive the well-known discovery URL if one is not supplied. |
| `OIDC_DISCOVERY_URL` | Optional OpenID Connect discovery endpoint. |
| `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OIDC_REDIRECT_URL` | Configure together with the discovery endpoint to enable OIDC. |
| `MOODLE_BASE_URL`, `MOODLE_TOKEN` | Moodle endpoint and service token; both must be set or both empty. |
| `MOODLE_ACTIVITY_FUNCTION` | Moodle normalized activity function; default `local_risk_radar_get_activity`. |
| `MOODLE_TIMEOUT_SECONDS` | Moodle request timeout; default `15`, must be positive. |
| `DATA_RETENTION_YEARS` | Academic-data purge age; default `7`, must be positive and approved by the institution. |
| `PRIVACY_NOTICE_VERSION`, `PRIVACY_NOTICE_TEXT` | Version and content of the displayed privacy notice. |
| `ALERT_ACK_SLA_HOURS` | Mentor acknowledgement deadline; default `48` hours. |
| `INBOX_FLAG_ESCALATION_HOURS` | Default `48` hours before an unacknowledged mentor flag is sent to the HoD, and before an unacknowledged HoD case is escalated to the Dean. |
| `DJANGO_EMAIL_BACKEND` | Defaults to Django's console backend; configure a production backend to deliver mail. |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` | SMTP connection settings; port defaults to `587`. |
| `EMAIL_USE_TLS`, `EMAIL_USE_SSL`, `DEFAULT_FROM_EMAIL` | SMTP STARTTLS defaults to `true`; implicit SSL defaults to `false`; sender defaults to `risk-radar@localhost`. Use only one TLS mode. |
| `LOG_LEVEL` | Root logger level; default `INFO`. |
| `SENTRY_DSN` | Optional Sentry endpoint; empty disables Sentry. |
| `SENTRY_ENVIRONMENT` | Sentry environment; defaults to `development` in debug and `production` otherwise. |
| `SENTRY_TRACES_SAMPLE_RATE` | Trace sample in `[0, 1]`; default `0`. |
| `DJANGO_SHOW_DEBUG_TOOLBAR` | Set to `true` to enable the toolbar; only active with `DJANGO_DEBUG=true`. |
| `AI_ASSISTANT_ENABLED` | Enables the in-app evidence-based support assistant; default `true`. It never changes a risk score. |
| `OPENAI_API_KEY` | Optional OpenAI secret. When present, users may explicitly request an external AI explanation using only a de-identified risk summary. |
| `OPENAI_MODEL` | Optional Responses API model name; defaults to `gpt-5-mini`. Use a model available to the institution's OpenAI project. |
| `AI_ASSISTANT_TIMEOUT_SECONDS` | OpenAI request timeout in seconds; default `20`. |

Compose also sets the database, Redis, and Celery service hostnames internally.
Do not copy those container-only values into a host-native process unless the
services are reachable at those names.

Password recovery uses Django's built-in one-time reset tokens, which expire
after one hour. The default local console email backend writes the reset link
to the Django server terminal; configure a real email backend and SMTP
credentials in the deployment secret store to deliver links to users.
For Gmail SMTP, use `smtp.gmail.com`, port `465` with SSL enabled and STARTTLS
disabled, or port `587` with STARTTLS enabled and SSL disabled. Use a Google App
Password as `EMAIL_HOST_PASSWORD` (not the normal account password). Native
Windows development reads the email settings above from the project `.env`;
restart Django after changing them.

For Gmail, the authenticated account and `DEFAULT_FROM_EMAIL` address must
match. Startup validation rejects conflicting TLS flags, an unsupported Gmail
port/mode combination, missing SMTP credentials, or a mismatched sender. These
checks cannot determine whether the configured password is a valid, active
Google App Password; that credential must be generated for the account and
stored in the deployment secret store. Password-reset SMTP authentication,
connection/login, and delivery failures are logged by category and exception
type only; recipients, passwords, and reset tokens are not included. Failed
delivery keeps the same generic completion response to prevent account
enumeration; that page explicitly does not claim that email delivery was
confirmed.

The former redirect-after-failure behavior came from Django's built-in
`PasswordResetForm.send_mail`, which caught and suppressed email exceptions.
The existing reset view and token flow are retained; its diagnostic form now
logs expected transport failures safely and preserves the non-disclosing
completion response.

Generate a Fernet key for a local development `.env` with:

```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Changing the production MFA encryption key without re-enrolling authenticator
devices can make stored TOTP secrets unreadable. Back up the key in the
institution's approved secret-management system.
