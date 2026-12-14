# Codebase Audit

**Scope:** Academic Risk Radar, Django Track P / Path P1  
**Environment:** Python 3.12, Django 5.2, PostgreSQL 16, Redis, Celery  
**Status:** Source inspection and local checks completed; scale and provider
acceptance remain unverified.

## Architecture

The project is a Django modular monolith. `profiles` owns institution and
student relationships; `ingestion` validates academic source records;
`scoring` owns the pure scoring engine and versioned snapshots; `trends`
computes rolling signals; `alerts` routes support alerts; `interventions`
records follow-up; and `governance` owns audit and MFA data. `riskapp` connects
these modules through role-scoped views, dashboards, imports, and Celery tasks.

The web tier uses Django templates and static JavaScript/CSS. PostgreSQL stores
application data, Redis supplies cache/broker services, Celery runs imports,
scoring and notifications, and one Celery Beat service schedules recurring
work. Docker Compose keeps the web, worker, Beat, database, and Redis as
separate services. The repository also contains a Render Blueprint, OpenAPI
schema, operational docs, and a GitHub Actions workflow.

## Audit findings and changes

| Finding | Disposition |
| --- | --- |
| Admin import review rendered `QuarantinedRecord.raw_payload` to the System Administrator | Fixed: the view defers the payload field and supplies an empty correction object; the page explains that corrected values must come from the approved source. |
| Built-in Django admin granted every staff account access to all registered models, including individual academic records | Fixed: it now requires a staff account with the System Administrator role and denies student-linked records, source rows, snapshots, alerts, and quarantine payloads. |
| Several "latest snapshot" queries selected maximum primary key instead of latest `computed_at` | Fixed: reusable window/subquery query methods rank by `computed_at`, with primary key as a deterministic tie-breaker. Dashboard, analytics, scoring comparisons, and scheduled reports use them. |
| Notification-preference POST referenced an undefined frequency-choice attribute | Fixed to validate against the model's declared frequency choices, with valid and invalid POST coverage. |
| Ambiguous slash dates were quarantined even when the institution supplied US-style month-first dates | The importer now interprets slash dates as `MM/DD/YYYY` when the first number is 1 to 12, while retaining unambiguous `DD/MM/YYYY`; tests cover the requested October/November examples. |

No schema or dependency changes were needed. Existing uncommitted user changes
were preserved. No production data was edited, no destructive database command
was run, and no email was sent.

## Verification snapshot

- Django system checks passed.
- `makemigrations --check --dry-run` reported no model changes.
- Ruff passed for the modified Python modules.
- `pip-audit -r requirements.txt` previously reported no known dependency
  vulnerabilities.
- `/healthz/`, `/readyz/`, and `/api/schema/` returned HTTP 200 on the running
  local service.
- PostgreSQL and Redis containers were healthy; the Celery worker answered a
  ping and the single Beat container was running.
- `.env` is ignored and not tracked. Its contents were not inspected.
- Detailed test results are in [TEST_REPORT.md](./TEST_REPORT.md).

## Boundaries

This audit is not a penetration test, institutional privacy approval, or
production acceptance. Live Moodle/OIDC/SMTP delivery, backup restoration,
assistive-technology UAT, 30,000-student throughput, and high-availability
behavior remain unverified. See [KNOWN_ISSUES.md](./KNOWN_ISSUES.md).
