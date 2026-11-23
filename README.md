# Academic Risk Radar

A Django platform for institution-scoped academic risk monitoring. It includes
weighted risk scoring and explanations, personal deterioration detection,
role-scoped dashboards, CSV ingestion with row quarantine, mentor alerts and
interventions, audit records, exports, and scheduled notification/report tasks.

## Local development

Requirements: Python 3.12 and the packages in `requirements.txt`. The project
targets Django 5.2 LTS.
SQLite is the default development database.

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
$env:DJANGO_DEBUG = "true"
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

## Start the full local stack

The Docker Compose stack provisions PostgreSQL 16, Redis, the Django web
process, a Celery worker, and one Celery Beat scheduler. Copy `.env.example` to
`.env`, replace the placeholder values (including a generated Fernet key) with
local-only values, then start the stack:

```powershell
Copy-Item .env.example .env
docker compose up --build
```

After the one-time `.env` setup, start the full app with
`docker compose up --build`. The web app is available at
`http://localhost:8765`. Migrations and static
collection run before Gunicorn starts. The worker and the single Beat process
start after the web service is healthy. Do not run a second Beat process for
the same environment. Liveness and readiness probes are exempt from HTTPS
redirection so they remain usable when debug mode is disabled. Compose defaults
to debug mode for local development and demo seeding. This example binds to
loopback and uses local credentials, so do not expose it to a network or treat
it as a production deployment.
Linux container PDF exports use WeasyPrint and its Cairo/Pango dependencies;
native Windows development uses the ReportLab renderer.

To seed demo records in a fresh local database:

```powershell
python manage.py seed_demo
```

For the Compose database, seed through the running web container:

```powershell
docker compose exec web python manage.py seed_demo
```

The command is idempotent and creates a 300-student cohort, four courses and
sections, 12 weekly records for each academic signal, 15 students with
deteriorating recent signals, mentor assignments, and a risk snapshot/alert.
It creates one login for each role:

| Role | Username | Development password |
| --- | --- | --- |
| Student | `student_demo` | `demo1234` |
| Instructor | `instructor_demo` | `demo1234` |
| Mentor | `mentor_demo` | `demo1234` |
| HoD | `hod_demo` | `demo1234` |
| Dean | `dean_demo` | `demo1234` |
| SysAdmin | `admin_demo` | `demo1234` |

These are local demonstration credentials; change or remove them before
sharing any environment. Use `docker compose down` to stop services.
Persistent PostgreSQL data is not removed by this command. `docker compose
down -v` deletes the local database volume and should only be used when that
data is intentionally disposable.

The debug toolbar is hidden during normal local development so it does not
cover the dashboard. Set `DJANGO_SHOW_DEBUG_TOOLBAR=true` before starting
Django when you need to inspect queries or request details.

The first superuser needs an institution and an `admin` user profile before the
institution-scoped admin tools are available. After creating the superuser,
create both records from the Django shell (replace `admin` and the institution
name as appropriate):

```powershell
python manage.py shell -c "from django.contrib.auth.models import User; from profiles.models import Institution, UserProfile; u=User.objects.get(username='admin'); i=Institution.objects.create(name='Example University'); UserProfile.objects.update_or_create(user=u, defaults={'role':'admin','institution':i})"
```

Sign in at `/admin/` to add staff profiles, students, mentors, courses,
sections, enrolments, and risk model versions. Set an institution on each
person/profile and assign the role (`student`, `mentor`, `instructor`, `hod`,
`dean`, or `admin`) appropriate to their account.

Run the full test suite and lint check with:

```powershell
python -m pytest
python -m ruff check .
```

## Project documentation

- [OpenAPI 3.1 API contract](./openapi.yaml) · browse it at `/api/docs/` or download `/api/schema/`
- [Architecture and data model](./docs/architecture.md)
- [Risk model specification](./docs/model-specification.md)
- [Roles and permissions](./docs/role-permissions.md)
- [Environment variables](./docs/environment-variables.md)
- [Operations runbook](./docs/operations-runbook.md)
- [Performance and load testing](./docs/performance.md)
- [Accessibility notes](./docs/accessibility.md)
- [Known limitations](./docs/known-limitations.md)
- [Administrator guide](./docs/admin-guide.md)
- [User quickstart](./docs/user-quickstart.md)
- [Architecture decision records](./docs/adr/)

## Representative load test

`perf/locustfile.py` models authenticated student dashboard, notification, and
optional student-detail traffic. Install development requirements, use a
dedicated non-production student account, and set its credentials only in
environment variables:

```powershell
python -m pip install -r requirements-dev.txt
$env:LOADTEST_STUDENT_USERNAME = "loadtest-student"
$env:LOADTEST_STUDENT_PASSWORD = "use-a-dedicated-test-secret"
New-Item -ItemType Directory -Force perf/results | Out-Null
locust -f perf/locustfile.py --host https://staging.example.edu --headless `
  --users 2000 --spawn-rate 50 --run-time 30m --csv perf/results/staging
```

Run only against an approved staging environment with production-equivalent
PostgreSQL, Redis, worker, and web sizing. Capture database/query metrics,
worker queue depth, error rate, throughput, and latency percentiles with the
Locust report; browser LCP and the 99.5% availability objective require
separate browser/uptime evidence. The harness is not evidence that the stated
scale or latency targets have passed.

## CSV imports

Uploads are available to institution administrators under **Data imports**.
Files must be UTF-8 CSV, at most 10 MB, include the required headers below,
and use ISO dates (`YYYY-MM-DD`). Student IDs and course codes must already
exist in the importing administrator's institution. Valid rows are imported
independently; invalid rows are quarantined with a reason. Re-importing a
matching source key updates that record rather than duplicating it.

The Data Imports page provides attendance, assessment, assignment, and LMS
example downloads. Each example is generated from an existing student/course
enrolment in the signed-in administrator's institution; examples are not
hardcoded and do not create students or courses. Review the values before
importing, because a valid example creates or updates the corresponding source
record.

| Source | Required columns |
| --- | --- |
| Attendance | `student_id,course_code,attended,total,recorded_on` |
| Assessment | `student_id,course_code,score,max_score,assessment_name,recorded_on` |
| Assignment | `student_id,course_code,assignment_name,submitted,due_date,submitted_on` |
| LMS activity | `student_id,course_code,login_count,resource_views,activity_date` |

`submitted` accepts `true/false`, `yes/no`, or `1/0`. Assignment dates
`due_date` and `submitted_on` may be empty.

## Moodle Web Services sync

The institution-scoped SIS feed can continue to use the CSV import workflow.
For Moodle, set `MOODLE_BASE_URL` and `MOODLE_TOKEN` in the deployment secret
store; requests send the token in the POST body, require HTTPS outside
development, and enforce a configurable timeout. Configure
`MOODLE_ACTIVITY_FUNCTION` for a Moodle Web Services function that returns a
JSON array with `student_id`, `course_code`, `activity_date` (`YYYY-MM-DD`),
`login_count`, and `resource_views` for each row. The default function name is
`local_risk_radar_get_activity`; this project does not install that Moodle
plugin or create a Moodle service token. Implement and allowlist a read-only
function with those normalized fields in the institution's Moodle deployment.
Rows are resolved within the selected institution, upserted by student/course/
date, and invalid or cross-institution rows are quarantined in the import log.

Run a sync for one institution after Moodle has been configured:

```powershell
python manage.py sync_moodle_activity --institution-id 1
```

The sync is explicit/manual; schedule it only after validating the Moodle
function's permissions, pagination, incremental-update behavior, and student
ID/course-code mappings with the institution.

## Academic-data retention

`DATA_RETENTION_YEARS` defaults to seven. The daily Celery Beat task removes
attendance, assessment, assignment, and LMS activity rows older than the
cutoff, generated risk snapshots, and import logs (including linked quarantined
payloads). Alerts, interventions, and notifications linked to expired risk
snapshots are removed by their foreign-key cascade. Immutable audit entries
are retained. Confirm that this scope matches institutional policy before
enabling the scheduled task in a production deployment.

Preview eligible record counts without deleting anything:

```powershell
python manage.py purge_retained_data
```

Apply the purge explicitly:

```powershell
python manage.py purge_retained_data --apply
```

The scheduled production task uses the same configured period and applies
deletion automatically once daily. Back up the database and review the dry-run
counts before enabling Celery Beat.

## Student data export

Signed-in student accounts can download a JSON copy of their own profile,
enrolments, attendance, assessments, assignment submissions, LMS activity,
risk snapshots, alerts, and interventions from **My data export** in the
navigation. Exports are institution/identity scoped and recorded in the audit
log. Students can also submit an erasure request; an institution administrator
reviews and explicitly confirms permanent deletion of linked student/support
records. Immutable audit history and a minimal, pseudonymous notice
acknowledgement receipt remain. A configurable, versioned privacy notice can
be supplied with `PRIVACY_NOTICE_VERSION` and `PRIVACY_NOTICE_TEXT`. The
acknowledgement is not itself consent and does not set the institution's legal
basis for processing; approve the notice and legal policy before deployment.

## PostgreSQL, Redis, and scheduled jobs

Set `DB_ENGINE=postgresql` and provide `DB_NAME`, `DB_USER`, `DB_PASSWORD`,
`DB_HOST`, and optionally `DB_PORT` before running migrations. Without that
setting, Django uses SQLite.

Celery uses Redis by default at `redis://localhost:6379/0`. Override it with
`CELERY_BROKER_URL`; `CELERY_RESULT_BACKEND` defaults to the broker URL. Start
Redis, then run a worker and one Beat scheduler in separate terminals:

```powershell
celery -A academic_risk_radar worker -l info --pool=solo
celery -A academic_risk_radar beat -l info
```

The `solo` pool is for local Windows development. On a supported production
host, run a normal Celery worker. Run exactly one Beat scheduler per
environment to avoid duplicate scheduled jobs. The configured schedules
recompute risk nightly, check alert SLAs, dispatch alert email, send follow-up
reminders, and deliver weekly aggregate department reports.

The operational API contract is in [`openapi.yaml`](./openapi.yaml). `/healthz/`
is a liveness endpoint; `/readyz/` checks the database and, when configured,
the shared Redis cache.

For SMTP, configure `DJANGO_EMAIL_BACKEND`, `EMAIL_HOST`, `EMAIL_PORT`,
`EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, and
`DEFAULT_FROM_EMAIL`. The development default writes email to the console.
Set `ALERT_ACK_SLA_HOURS` to change the alert acknowledgement deadline.

## Institution SSO and administrator MFA

Password sign-in remains available. Administrators must enroll a TOTP
authenticator and verify a fresh code on each sign-in before accessing the
application. Use an authenticator that supports standard six-digit,
30-second TOTP codes. TOTP secrets are Fernet-encrypted at rest. Generate a
unique encryption key and store it in your secret manager:

```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Set the resulting value as `MFA_ENCRYPTION_KEY`. Production startup requires a
valid key; development derives an encryption key from the development Django
secret when this setting is omitted. Back up the production key securely:
losing or rotating it without re-enrollment makes existing administrator
authenticators unusable.

Optional OIDC SSO can be enabled for a standards-compliant institutional
provider. Configure `OIDC_ISSUER_URL` (or `OIDC_DISCOVERY_URL`),
`OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, and the registered
`OIDC_REDIRECT_URL` (for example, `https://risk.example.edu/oidc/callback/`).
The login accepts only an active, already-provisioned local account whose
email is uniquely matched and marked verified by the provider; it does not
auto-create accounts or grant roles from identity claims. Admins signing in
through OIDC are still required to complete TOTP. Test the provider callback,
logout/session policy, and account linking with institution-owned credentials
before enabling it for production.

## Configuration and deployment notes

- Set a unique `DJANGO_SECRET_KEY` and `DJANGO_ALLOWED_HOSTS` for any
  non-debug deployment. `DJANGO_DEBUG` defaults to `false`; non-debug settings
  enable HTTPS redirects, secure cookies, and HSTS.
- Production also requires a valid, durable `MFA_ENCRYPTION_KEY`; provide it
  through the deployment secret manager, never commit it to `.env.example` or
  source control.
- Set `REDIS_URL` in multi-process deployments so login-failure throttles use a
  shared cache. `AUTH_FAILURE_LIMIT` and `AUTH_FAILURE_WINDOW_SECONDS` default
  to five failures in 900 seconds. Without `REDIS_URL`, only the process-local
  development cache is used.
- `CELERY_BROKER_URL` and `CELERY_RESULT_BACKEND` configure background work.
  `DJANGO_EMAIL_BACKEND`, SMTP variables, `DEFAULT_FROM_EMAIL`, and
  `ALERT_ACK_SLA_HOURS` configure messaging and acknowledgement deadlines.
- OIDC is optional; set all OIDC settings together or leave them all empty.
  Provider registration, redirect URI allowlisting, and identity claims must
  be configured with the institution before live SSO can be verified.
- Application logs use structured JSON on stdout. Set `SENTRY_DSN` and
  `SENTRY_ENVIRONMENT` to enable optional Django/Celery error reporting;
  `send_default_pii` is disabled. No production monitoring DSN is included.
- A Render Blueprint is provided in [`render.yaml`](./render.yaml). Push this
  project to a Git repository, select **New > Blueprint** in Render, connect
  the repository, and review the Blueprint before applying it. It provisions
  a web service and PostgreSQL database in Singapore; the database and web
  service use paid plans, so check Render's current pricing before deploying.
  The Blueprint generates the Django secret, collects static assets, migrates
  the database before deploy, and exposes `/readyz/` for service readiness
  checks. Set a generated `MFA_ENCRYPTION_KEY` secret in Render before the
  first deploy; the Blueprint intentionally prompts for this key.
- After the first deployment, create an administrator from the Render
  dashboard's service shell with `python manage.py createsuperuser`. Then
  create an `Institution` and associate the account with an `admin` profile
  using the Django shell (replace both values):

  ```powershell
  python manage.py shell -c "from django.contrib.auth.models import User; from profiles.models import Institution, UserProfile; u=User.objects.get(username='YOUR_ADMIN'); i,_=Institution.objects.get_or_create(name='YOUR_INSTITUTION'); UserProfile.objects.update_or_create(user=u, defaults={'role':'admin','institution':i})"
  ```

  Create individual user accounts and assign their roles from Django admin;
  public self-registration is intentionally not enabled.
- Render's web/database Blueprint does not provision Redis, Celery workers,
  Beat, or an SMTP account. Scheduled recomputations and notifications require
  those services and their credentials to be configured separately. Until SMTP
  is configured, the default email backend is for development only and does
  not deliver email to users.
- Apply migrations with `python manage.py migrate` after updates. The project
  currently includes migrations through the TOTP authenticator schema.
- The JSON API is under `/api/` and requires an authenticated Django session.
  Cohort data is role- and institution-scoped; list endpoints accept `page`
  and `page_size` parameters.
- Django admin and the in-app user, model, and notification-template controls
  are restricted to institution administrators. Mentor alert bulk actions
  still re-check assigned-mentor scope on the server.
- Run the included Django tests before deployment. No production infrastructure
  or institutional-scale load test is provisioned by this repository.

OIDC login and TOTP MFA are implemented but require institution-owned
credentials for end-to-end validation. The Moodle connector requires a
configured token and Moodle-side normalized activity function; SIS data can
continue through the institution-scoped CSV import. SMS, field-level
encryption, and localization remain incomplete. Student erasure requests are
implemented with administrator review, but the institution must approve the
retention and erasure policy before deployment. The Compose stack is for local
integration; it is not a production HA topology. See
[`docs/operations-runbook.md`](./docs/operations-runbook.md),
[`docs/role-permissions.md`](./docs/role-permissions.md), and
[`docs/known-limitations.md`](./docs/known-limitations.md) before a handover.
