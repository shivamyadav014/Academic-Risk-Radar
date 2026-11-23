# P01 Verification Report

**Date:** 2026-11-06  
**Scope:** Follow-up implementation and verification against P01. The detailed
tables below preserve the original baseline run and are historical where
superseded by the current follow-up.

**Source of truth:** [p01-spec.md](./p01-spec.md) and
[p01-traceability.md](./p01-traceability.md).

**Versions:** Python 3.12.10; Django 5.2.19; Ruff 0.17.3; pip 25.0.1.

**Original baseline database:** Isolated SQLite file
`C:\Users\shiva\AppData\Local\Temp\academic_risk_radar_verification_20261106_0334.sqlite3`
via `DATABASE_URL`. The repository `db.sqlite3` SHA-256 was
`96A936C968C26A6895307018650D52DE2072149786701C310E840D330A1471AC` before
verification; final hash and temporary-file cleanup are recorded at the end.

## Current follow-up — 2026-11-06

The following reproduced gaps were implemented and regression-tested:

- Scoring factors now persist source-record identifiers, and student detail
  resolves those exact references. Legacy snapshots retain their fallback.
- Risk snapshots reject instance/queryset updates and deletes; student/model
  cascades are protected. Retention and reviewed-erasure paths use explicit
  deletion methods.
- Identical pending malformed imports are deduplicated by tenant, source,
  normalized payload, and error.
- API authentication/authorization returns JSON 401/403 while page behavior
  remains unchanged; public `/api/docs/` and `/api/schema/` routes are tested.
- Added direct student own-versus-other API access and mentor-chat validation
  tests; corrected pytest discovery and Ruff violations.

**Latest validation:** `pytest` — **196 passed, 116 subtests passed**;
coverage — **84% total**, with each measured service module at 73% or higher
(interventions 74%); `manage.py check` and
`makemigrations --check --dry-run` — passed; `ruff check .` — passed;
`pip-audit -r requirements.txt` — no known vulnerabilities; `docker compose
config --quiet` — passed.

The test run used an in-memory SQLite database. It did not apply migrations to
the project's local or any institutional database. The local HTTP server was
not running during the final checks, so no browser or live endpoint smoke test
was performed; route behavior is covered by Django tests.

**Still not certified:** 30,000-student/30-minute throughput, department-scale
dashboard and concurrent-user targets, availability/LCP/CES, live institutional
connectors and providers, full accessibility/client UAT, restore drills,
penetration testing, and complete auditing of every privileged action. The
analytics API currently exposes risk distribution and trends; course/programme
and mentoring-outcome API resources remain unimplemented. High-severity SMS,
field-level PII encryption, and localization remain additional privacy gaps,
not acceptance claims for the supplied P01 text.

## Current local code check — 2026-11-13

The following repository issues were fixed after the 2026-11-06 verification:

- Replaced fabricated administrator dashboard totals, integration status, and
  audit activity with institution-scoped account, student, faculty,
  department, import, alert/SLA, quarantine, and audit data. The view does not
  display individual student records.
- Made recommendation completion use the newest snapshot with a deterministic
  primary-key tie-breaker, so progress actions match the recommendation page.
- Made demo seed data use the current local date and stable signals for the
  non-deteriorating cohort, avoiding false trend alerts in repeat runs.
- Corrected student-safe inbox branding, administrator profile-menu labeling,
  mentor dashboard labels, and Ruff line-length violations.

**Latest local validation:** `pytest -q` — **210 passed, 134 subtests passed**;
`manage.py check` and `makemigrations --check --dry-run` — passed; `ruff check .`
— passed. Pytest used the configured test database; this run did not perform
live integrations, browser testing, or production-scale load testing.

## Historical baseline details

The following sections record the initial verification run; their failures are
not the current status for items explicitly resolved above.

**Baseline commands and checks:** version checks; `manage.py check`;
`makemigrations --check --dry-run`; fresh `migrate --noinput`;
`showmigrations --plan`; `seed_demo` twice; `import_sample --source all`
twice; `python manage.py test`; `python -m pytest -q`;
`python -m ruff check .`; `pip-audit -r requirements.txt`;
coverage run/report for services and scoring; scoring/import/trend/Celery
scripts against the isolated database; Django test-client route, API, and link
checks; Playwright browser checks against a local Django server.

Statuses below apply to the check as a whole; sub-checks and limitations are
spelled out in Evidence. The authorization CSV is the complete GET matrix
output, not a claim that every POST workflow was exercised.

## A. Environment and health

| # | Check | PASS / FAIL / NOT TESTED | Evidence (short) | Fix needed |
|---|---|---|---|---|
| 1 | Python, Django, Ruff, pip versions | PASS | `.venv312`: `Python 3.12.10`, Django `5.2.19`, Ruff `0.17.3`, pip `25.0.1`. | — |
| 2 | Django checks and fresh migrations | PASS | `manage.py check` → “System check identified no issues”; `makemigrations --check --dry-run` → “No changes detected”; fresh isolated `migrate --noinput` applied all migrations; `showmigrations --plan` showed every migration `[X]`. | — |
| 3 | Demo seed twice, row-count stability, logins | PASS | `seed_demo`: 28.187 s and 18.504 s. Both runs seeded 300 students; counts for every model were identical after both runs. Logins (all use development password `demo1234`): `student_demo`, `instructor_demo`, `mentor_demo`, `hod_demo`, `dean_demo`, `admin_demo`. | — |
| 4 | Full Django test suite | PASS | `python manage.py test` → 158 tests, 0 failures, 0 errors, 0 skips; 240.945 s test time, 247.23 s wall time; final result `OK`. | — |
| 5 | pytest, Ruff, pip-audit | PASS | `python -m pytest -q` → 158 passed, 83 subtests passed, 201.39 s. `python -m ruff check .` → “All checks passed!”. `pip-audit -r requirements.txt` → “No known vulnerabilities found”, exit 0. | — |
| 5a | Combined services/scoring-engine coverage threshold | PASS | Coverage report → **84% total**, above 70%. `scoring.engine` 100%, `ingestion.services` 89%, `riskapp.services` 77%, `scoring.services` 77%, `trends.services` 98%. | — |
| 5b | Per-module coverage completeness | FAIL | `interventions.services.py` is **66%**. Other service modules had no coverage rows in the captured run. The aggregate passes, but not every service meets 70% or has measured coverage. | Add focused tests and measure the unreported service modules. |

## B. Data pipeline (M1–M4)

| # | Check | PASS / FAIL / NOT TESTED | Evidence (short) | Fix needed |
|---|---|---|---|---|
| 6 | Four-source clean/bad imports, quarantine, idempotency, outage isolation | FAIL | Clean service imports for attendance, assessment, assignment, and LMS each returned `processed=1, quarantined=0`. `import_sample --source all` returned exit 0 with each source `1 processed, 1 quarantined`; a repeat kept source-record counts stable, but quarantine rows/logs doubled from 4 to 8. `test_quarantined_row_can_be_corrected_and_is_audited` passed. The command accepts packaged samples; clean files were tested through the importer service. No source outage was simulated. | Make repeated bad-row imports idempotent or document/implement a stable quarantine deduplication key. Add clean-file command support and an outage-isolation test. |
| 7 | Clean scoring, determinism, factor evidence, snapshot immutability | FAIL | Clean 300-student rescore: `scored=300, skipped=0, alerts=15`, 7.521 s, 321 queries. A second scoring date with the same inputs/model version produced identical bands for all 300. All 15 alerts had 4 ranked factors with model/field/count metadata, but no individual source-record IDs/references were present. Instance and queryset updates raised `TypeError`; instance delete succeeded, and queryset delete succeeded (deleting related rows too). | Add record-level factor references; reject both instance and queryset deletes. |
| 8 | Rolling baseline, sudden-drop signals, seeded alert cohort, query scaling | FAIL | `test_rolling_window_lag_and_sudden_drop_use_expected_values` checks the hand example: baseline 100, standard deviation 0, previous 100, current 10, sudden drop true. Seeded data had alerts for exactly the 15 expected deteriorating IDs and none for the other 285. Live query capture for `calculate_rolling_baselines` was 8 queries at 1 and 2 students; `refresh_weekly_signals` was 7 vs 8, so the exact doubled-cohort constant-query check did not hold. | Investigate the additional refresh query and add a 1-vs-2 regression test. |

## C. Workflows (M5–M8)

| # | Check | PASS / FAIL / NOT TESTED | Evidence (short) | Fix needed |
|---|---|---|---|---|
| 9 | Student overview, history, chat request, student-safe copy | FAIL | Browser opened student overview/history at 360/768/1440 px; no “at risk”, “failing”, or other-student copy, and a chat-request control was present. `test_student_can_create_one_open_mentor_chat_request` and `test_student_dashboard_shows_explainable_self_scoped_activity` passed. The visible student dashboard includes the literal label **“My alerts”**, violating the explicit banned-word check. | Rename the student-facing navigation/copy to non-alarming wording and rerun the banned-word check. |
| 10 | Mentor inbox, scoped alerts, acknowledgement, bulk undo, drawer intervention, outcome | PASS | The full suite passed mentor inbox/scoping tests, single and bulk acknowledgement tests, undo, drawer scoping, intervention saving from the drawer, and band-improvement outcome tests. | — |
| 11 | SLA escalation exactly once and restart persistence | PASS | With a due alert, eager task run 1 returned `escalated=1, emails_sent=1`, persisted `status=escalated`; a second Python process returned `escalated=0, emails_sent=0`. One HoD escalation notice and one audit row remained. | — |
| 12 | HoD/Dean dashboard, charts, exports, scoping, MFA | PASS | Django tests passed HoD department scoping, Dean aggregate/no-name behavior, analytics export scoping, and PDF response tests. Browser opened HoD overview/analytics at the tested sizes. Dean dashboard was not opened in the browser because the seeded account first requires TOTP setup; Client tests cover the gated workflow. | — |
| 13 | Admin editor, preview/no-write, activation/rollback, per-action audit, templates, connector/quarantine UI | NOT TESTED | `test_admin_workbench_and_model_version_actions` and `test_model_preview_aggregates_without_writing_and_matches_pure_engine` passed, as did template and connector/quarantine tests in the suite. A test proving audit entries for **every** requested privileged action was not found; the admin browser pages were gated by TOTP setup. | Add complete audit-action assertions and complete an authenticated browser pass after MFA enrollment. |
| 14 | In-app/email/digest/SMS/escalation/student nudges | FAIL | In-app inbox and email paths are covered; eager daily digest returned `emails_sent=1`, and HoD escalation email/notice ran. No SMS sender or student-nudge implementation/rules were found; `sms_high_severity` is only a preference field. SMS requirement: [p01-spec.md, lines 72–73](./p01-spec.md). The seven-day generic nudge rule is from the verification request. | Implement high-severity-only SMS and opt-in, at-most-once-per-7-days generic student nudges; test wording and preferences. |

## D. Security and access (spec sections 6 and 22)

| # | Check | PASS / FAIL / NOT TESTED | Evidence (short) | Fix needed |
|---|---|---|---|---|
| 15 | URL-name/API authorization matrix and test coverage flags | FAIL | Executed GET requests for 174 named URL patterns × 7 roles (1,218 cells); matrix saved as [verification-authorization-matrix.csv](./verification-authorization-matrix.csv). Only 50 names had a direct test-source reference; 124 are flagged `NO`. This is a literal test-reference search, not proof that indirect tests do not exist. A 405 from GET does not establish POST authorization. All unauthenticated `/api/v1` GETs redirected (302). | Add explicit role/method coverage for flagged routes, exercise POST endpoints, and return API-appropriate unauthenticated statuses. |
| 16 | Required negative-access cases | PASS | Django Client returned 403 for student-other-student UI/API, instructor outside scope, mentor non-mentee, HoD other department, and another institution for all six authenticated roles. SysAdmin received 403 for student UI, risk API, CSV, and PDF raw-mark paths. Recruiter denial test passed; no transcript/recruiter export route was registered. | — |
| 17a | Login lockout/rate limiting, CSRF, MFA, production cookie flags | PASS | `test_login_is_rate_limited_by_username_and_ip` and admin/Dean MFA enrollment tests passed. Enforced-CSRF Client: login GET 200, POST without token 403. With `DJANGO_DEBUG=false` and temporary verification-only keys: `SESSION_COOKIE_SECURE=True`, `CSRF_COOKIE_SECURE=True`, `SECURE_SSL_REDIRECT=True`. | — |
| 17b | Secret tracking and personal-data-in-log confirmation | NOT TESTED | Redacted literal scan found 15 password-shaped matches, all in README/performance documentation or tests; values were not emitted. `.env` and `.env.example` exist. `.env` contents were not inspected, and tracked status cannot be checked because Git was expressly prohibited. Logger inspection found generic OIDC rejection messages, but no runtime PII-in-log test was run. | Verify `.env` tracking/contents in an authorized repository check and add a PII-safe logging test. |
| 18 | API schema/docs, pagination, unauthenticated response status | FAIL | `/api/schema/` and `/api/docs/` returned 404. All exercised API list responses exposed nested pagination metadata; exhaustive pagination verification was not established. Anonymous requests to every `/api/v1` route returned 302 rather than 401/403. | Mount working schema/docs routes and use JSON 401/403 responses for unauthenticated API requests. |

## E. Performance (SQLite only)

| # | Check | PASS / FAIL / NOT TESTED | Evidence (short) | Fix needed |
|---|---|---|---|---|
| 19 | Ten timings each for five endpoints at 300 and 5,000 students; clean 5,000 rescore | NOT TESTED | Test-client median/p95 ms, queries/request: **300** — student overview 38.43/1121.27, 52; mentor inbox 20.20/33.71, 21; HoD 40.03/84.02, 44; Dean 38.37/70.31, 42; analytics API 33.14/49.92, 70. **5,000** — student 38.18/1288.90, 52; mentor 22.81/44.70, 21; HoD 182.96/213.56, 44; Dean 117.94/148.81, 42; analytics API 63.34/88.68, 70. Clean 5,000 rescore: `scored=5000, skipped=0, alerts=15`, 18.946 s, 977 queries. **SQLite results do not prove the 30,000-student, concurrency, or load-test criteria; those remain NOT TESTED.** These are Django test-client response times, not browser render/LCP timings. | Run a production-equivalent 30,000-student load test with the required database, concurrency, and report. |

## F. Quality, UI, and docs

| # | Check | PASS / FAIL / NOT TESTED | Evidence (short) | Fix needed |
|---|---|---|---|---|
| 20 | Main pages at 360/768/1440, console/errors, links, axe, keyboard | FAIL | Playwright tested student overview/history, instructor overview, mentor overview/inbox, and HoD overview/analytics at all three widths. Target pages returned 200; no browser console/page errors during those page runs. HoD analytics overflowed horizontally at 360 px. 68 unique internal links were checked: 0 broken, 0 404/500. A deliberate GET to POST-only `/logout/` returned 405. `axe` was unavailable. Ctrl+K opened and Escape closed the command palette; drawer/modal keyboard operation was not verified. Dean/SysAdmin pages landed on MFA setup rather than the target pages. | Fix the 360 px analytics overflow; run axe and drawer/modal keyboard tests; complete browser checks for Dean/SysAdmin after MFA enrollment. |
| 21a | Markdown links and active seeded model vs model specification | PASS | Link checker: 26 project Markdown files, 36 local file links/heading anchors, 0 broken targets. Active `v1-demo`: weights 35/35/20/10 (100%), thresholds 35/55/75; bands and tested boundaries matched `docs/model-specification.md`. | — |
| 21b | README setup from a clean venv; `.env` tracked-file check | NOT TESTED | Core migration, seed, and runserver commands worked using the mandated `..\\.venv312`; a newly created clean venv and dependency install were not run. `.env` tracked status was not checked because Git was prohibited. | Verify setup in a disposable clean venv and check environment-file tracking when Git checks are permitted. |
| 22a | Celery tasks in eager mode | PASS | With `task_always_eager=True` and console email backend: scoring completed; digest returned 1 email; HoD report returned 1; import returned success with 1 processed/0 quarantined; SLA task escalated 1 overdue alert. Restart-process rerun did not duplicate escalation. | — |
| 22b | Single Celery Beat instance/schedule deployment | NOT TESTED | Settings expose one `CELERY_BEAT_SCHEDULE` mapping with six named schedules. No Beat process, Docker, or deployment replica count was run/inspected, as requested. | Verify the deployment has exactly one Beat scheduler when deployment checks are permitted. |

### A–F totals

| PASS | FAIL | NOT TESTED |
|---:|---:|---:|
| 13 | 9 | 5 |

Totals count the 27 rows above; the separate Section 22 scoreboard below is not included.

## Spec acceptance criteria scoreboard (Section 22)

| # | Criterion | PASS / FAIL / NOT TESTED | Reason |
|---|---|---|---|
| 1 | Ingests all four data sources and quarantines malformed records without failing the batch (p01-spec.md:93) | PASS | Four source adapters accepted clean rows; all four packaged bad-row imports exited successfully with one quarantined row each. |
| 2 | Nightly scoring completes for 30,000 students in under 30 minutes (p01-spec.md:94) | NOT TESTED | 5,000 scored in 18.946 s on SQLite; this cannot establish 30,000-student throughput. |
| 3 | Every alert displays at least three ranked contributing factors traceable to source records (p01-spec.md:95) | FAIL | Alerts have four ranked factors and source model/field/count metadata, but no source-record IDs/references were persisted. |
| 4 | Mentor acknowledgement SLA and escalation demonstrably work (p01-spec.md:96) | PASS | An overdue alert escalated once; notice/audit persisted; a second-process retry produced no duplicate. |
| 5 | Role isolation proven by the authorisation test suite, including negative cases (p01-spec.md:97) | PASS | Runtime GET matrix exercised all 174 URL names against seven roles, and required negative cases returned 403. 124 route names lack a direct test-source reference; regression coverage remains incomplete. |
| 6 | Dashboards render under 3 s at department scale (p01-spec.md:98) | NOT TESTED | Local 5,000-student test-client responses were under 3 s, but these are not browser render/LCP or production department-scale measurements. |
| 7 | Model weights changeable without a code deploy, with version history and rollback (p01-spec.md:99) | PASS | Admin workbench/model-version tests passed, including preview and version actions. |
| 8 | Full audit trail exportable (p01-spec.md:100) | FAIL | Audit exports/tests passed, but complete audit coverage for every requested privileged action was not established. |
| 9 | CES non-functional baseline met and evidenced by the load-test report (p01-spec.md:101) | NOT TESTED | No qualifying load-test report was run; SQLite request checks are not a load test. |

## Initial top 10 findings (historical)

1. **API authentication response behavior — security/access.** [riskapp/views.py](../riskapp/views.py), `/api/v1/*`: anonymous requests redirect to HTML login (302). Return API-format 401/403 and test all methods.
2. **Snapshots can be deleted — data integrity.** [scoring/models.py](../scoring/models.py): instance and queryset `delete()` succeeded. Override both deletion paths and add tests.
3. **Factor references stop at source metadata.** [riskapp/services.py](../riskapp/services.py): persist source-record identifiers or stable links, not only model, field, and count.
4. **Bad-row re-import duplicates quarantine records.** [ingestion/services.py](../ingestion/services.py): deduplicate quarantine entries for an identical source row/import identity.
5. **Student-facing “My alerts” copy violates the banned-word requirement.** [riskapp/templates/riskapp/dashboard.html](../riskapp/templates/riskapp/dashboard.html): use neutral, support-focused wording and add a full rendered-copy assertion.
6. **SMS and student nudges are not implemented.** [riskapp/tasks.py](../riskapp/tasks.py) and [riskapp/models.py](../riskapp/models.py): implement high-severity-only SMS and opt-in, generic, seven-day-limited nudges.
7. **API schema and docs endpoints return 404.** [academic_risk_radar/urls.py](../academic_risk_radar/urls.py): mount the schema/docs routes and test them.
8. **HoD analytics overflows at 360 px.** [riskapp/static/riskapp/css/components.css](../riskapp/static/riskapp/css/components.css): make chart/table layout responsive and add a viewport regression check.
9. **Authorization test references are incomplete.** [verification-authorization-matrix.csv](./verification-authorization-matrix.csv): add direct role/method tests for the 124 URL names flagged `NO`.
10. **30,000-student/concurrency/load acceptance remains unproven.** [docs/performance.md](./performance.md): run and publish the specified load test on the target stack; current SQLite results are not a substitute.

## Cleanup and database integrity

Verification used only the isolated temporary SQLite database named above.
Post-verification, that file and its SQLite sidecars were removed. The
repository `db.sqlite3` SHA-256 after cleanup was
`96A936C968C26A6895307018650D52DE2072149786701C310E840D330A1471AC`, identical
to the pre-run hash. No Git command was run.
