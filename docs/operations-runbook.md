# Operations Runbook

## Local all-services startup

1. Install Docker Desktop with Compose support.
2. Copy `.env.example` to `.env`, set unique local-only values for the Django
   and PostgreSQL secrets, and generate a Fernet key for `MFA_ENCRYPTION_KEY`.
3. Run `docker compose up --build`.
4. Wait for `http://localhost:8000/readyz/` to return HTTP 200.
5. For a demo dataset, run `docker compose exec web python manage.py seed_demo`.
6. Sign in at `/login/`. Seeded demo accounts use `demo1234`; do not retain
   those credentials in a shared environment.

The web container applies migrations and collects static files before
Gunicorn starts. The worker and a single Beat scheduler start after the web
container is ready. Local Compose data is held in the `postgres_data` volume.
This stack binds to loopback and runs with Django debug mode for local HTTP
development only; do not expose it to a network or use it in production.

## Production configuration

Required settings include a strong unique `DJANGO_SECRET_KEY`, exact allowed
hosts, PostgreSQL connection details, Redis broker/cache/result backend, HTTPS
termination, a transactional email provider, and backups. Configure a
production error-reporting DSN (for example, Sentry) and log ingestion before
launch; stdout logs are structured JSON. Set `DJANGO_DEBUG`
to `false`. Do not use SQLite, the console email backend, demo users, or local
Compose as production services. The Render Blueprint declares the web service,
database, Redis, worker, and one Beat scheduler; validate the applied
Blueprint, service health, environment-variable wiring, and plan costs before
enabling scheduled operations. Configure an SMTP provider and institutional
identity/connectors separately. Set a durable Fernet `MFA_ENCRYPTION_KEY` in
the secret manager;
the application fails during startup if it is absent or malformed.
Administrators must enroll a TOTP authenticator. For OIDC, configure the
institution's discovery URL, registered client, and exact callback URL; only
pre-provisioned active accounts with a unique verified email can sign in.
For Moodle, configure `MOODLE_BASE_URL`, `MOODLE_TOKEN`, and a read-only
Web Services function returning the documented normalized activity rows.
`sync_moodle_activity --institution-id <id>` is manual until an incremental
schedule and campus mapping have been validated.
`DATA_RETENTION_YEARS` defaults to seven. The Beat schedule runs the purge
daily, deleting eligible source records, snapshots, import logs, and records
cascaded from expired snapshots; immutable audit entries remain. Preview
counts with `python manage.py purge_retained_data` and confirm the institutional
policy and backup before enabling Beat.
Set `REDIS_URL` separately from `CELERY_BROKER_URL` if the cache and queue use
different Redis databases or services.

Run exactly one Beat scheduler per environment. Run workers separately from
Gunicorn. The ready check verifies database connectivity; it does not verify
mail delivery, OIDC callback configuration, or external SIS/LMS availability.
Moodle request failures are surfaced by the sync command, not treated as a
successful empty import.

## Same-day risk re-score

Normal scoring creates at most one snapshot per student and model per date.
After the scoring migration is applied, an authorized operator can explicitly
append a second same-day snapshot for one registration number:

```sh
python manage.py rescore_student S-2024-177 --actor operator-name --reason "New source records imported"
```

The command requires a reason, appends an immutable snapshot, and records the
old/new snapshot IDs and scores in the audit log. It does not alter prior
snapshots or automatically resolve existing alerts. Review the student's
current inputs and any existing alert before using it. Do not reverse the
scoring migration after same-day duplicate snapshots have been created; the
original daily uniqueness constraint cannot be restored while duplicates
remain.

## Backup and restore

Take a managed PostgreSQL backup at least daily and before schema changes.
Restrict backup access because source data contains student records. Regularly
restore a backup into a separate, access-controlled environment and record
the restore result and duration.

For a self-managed PostgreSQL installation:

```sh
pg_dump --format=custom --no-owner "$DATABASE_URL" --file=backup.dump
createdb risk_radar_restore
pg_restore --no-owner --dbname="$RESTORE_DATABASE_URL" backup.dump
```

Never restore over the active database as a test. Verify migrations and a
role-scoped read-only health check against the restored database. The
application implements a configurable daily purge of academic inputs, risk
snapshots, import logs, and data linked to expired snapshots; immutable audit
entries are retained. The default retention period is seven years. The
institution must approve the retention duration, deletion scope, and any
required legal holds before enabling the scheduled purge in production.

## Release and rollback

1. Run the CI checks and review migrations.
2. Take/verify a backup.
3. Deploy the new web and worker image and apply migrations once.
4. Check `/healthz/`, `/readyz/`, login, role-scoped dashboards, worker
   connectivity, and one controlled email delivery.
5. If application verification fails, redeploy the prior image. Reverse a
   migration only after reviewing its reversibility and data effects; restore
   the pre-deploy backup if a destructive migration has already run.

No live production service, backup, restore drill, SMTP account, monitoring
DSN, or institutional OIDC/Moodle credentials were available during local
development, so those checks remain deployment acceptance criteria.
