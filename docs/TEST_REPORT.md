# Test Report

## Final verification

| Check | Result | Evidence |
|---|---|---|
| Current `riskapp/tests.py` module | PASS | Python 3.14 / Django 6.1.1: `93 passed, 87 subtests passed` in 241.37 seconds, using in-memory SQLite. It emitted Django 7 deprecation warnings for the legacy `EMAIL_*` settings. |
| Password-reset regression selection | PASS | `5 passed, 3 subtests passed`; covers email generation, absolute reset URL, SMTP failure diagnostics, invalid/expired tokens, password update, and login with the new password. |
| SMTP settings tests | PASS | `riskapp/test_settings.py`: `3 passed, 5 subtests passed`, including Gmail 587/465 modes, sender consistency, and invalid transport rejection. Django 6.1 emitted `EMAIL_*` deprecation warnings. |
| Full pytest suite (previous audit baseline) | PASS | `231 passed, 138 subtests passed` in 427.51 seconds, using an in-memory SQLite database; this full-suite run predates the enrolment and password-reset changes. |
| Focused regression tests | PASS | 7 passed and 4 subtests passed, including snapshot chronology, admin access, import review, notification preferences, and scheduled reports. |
| Ruff | PASS | Prior `ruff check .` baseline passed; current changed Python files also pass Ruff. |
| Django system check | PASS | Current `manage.py check` — no issues identified. |
| Migration consistency | PASS | `makemigrations --check --dry-run` — no changes detected. |
| Diff whitespace check | PASS | `git diff --check` reported no whitespace errors. |

The final full-suite run followed a fix to the import review page: batch-level
validation notes are visible again, while quarantined row payloads remain
withheld.

## Additional checks from this audit

- `pip-audit` reported no known dependency vulnerabilities.
- Docker Compose configuration validation passed.
- The running stack returned HTTP 200 for `/healthz/`, `/readyz/`, and
  `/api/schema/`; the Celery worker responded to its ping check.
- Django's production-mode checks passed with temporary verification settings.
- No migration was generated or applied, and no application database was
  modified by the test run.

## Not exercised

- No authenticated end-to-end browser journey was completed. Browser
  verification was limited to the anonymous login page and HTTP smoke checks.
- Automated tests used in-memory email only. A separate manual Gmail SMTP
  attempt reached authentication but was rejected with `535 BadCredentials`;
  no email was delivered. No SMS, OIDC, or Moodle request was sent.
- No production-scale or 30,000-student load test was run.
- Tests ran against isolated in-memory SQLite, not a production PostgreSQL
  deployment.
- Deployment resources, production SMTP delivery, and institution-specific
  acceptance criteria still require owner validation.
