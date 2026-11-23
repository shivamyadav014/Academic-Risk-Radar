# Build Log

## Phase A — Seed and alerts

- Made `seed_demo` refuse to run unless Django `DEBUG` is enabled.
- Updated the deterministic cohort so its 15 deteriorating students have
  clear declines across attendance, marks, submissions, and LMS activity;
  healthy students retain steady signals.
- Scoring now creates an alert for a newly observed deterioration even when
  its aggregate score has not crossed the medium-band threshold. Alert
  severity presents those low-band deterioration signals as `Watch`.
- Routed all 15 deteriorating students to the seeded mentor login. Added
  regression coverage for seeded alert coverage, ranked factors, mentor
  inbox rendering, and the DEBUG gate.

Validation ran with Python 3.12.10 and Django 5.2.19:

```text
manage.py check: System check identified no issues (0 silenced).
manage.py makemigrations --check: No changes detected
Fresh SQLite database migrate: all migrations applied, including governance.0002_role_groups.
seed_demo run 1: 9.440 seconds
seed_demo run 2: 12.115 seconds
Counts matched on both runs: 300 students, 300 snapshots, 15 alerts, 0
healthy-student alerts, at least 4 ranked factors per alert, 3,600 rows
each for attendance, marks, submissions, and LMS activity, 6 groups, and
6 users.
manage.py test: Ran 115 tests; OK.
ruff check .: All checks passed!
```

## Phase F — Alerts and interventions

- Made each alert unique to its immutable risk snapshot and added a migration
  that consolidates any legacy duplicate alerts while preserving their
  interventions, notifications, statuses, and timestamps. Renamed the SLA
  deadline to `breach_at` while retaining the legacy attribute for callers.
- Made alert escalation lock and transition overdue alerts transactionally,
  so repeated Beat sweeps do not resend escalation notifications or audit
  entries. Bulk acknowledgement and intervention creation/follow-up now
  commit with their audit entries as atomic operations.
- Changed intervention effectiveness to count an improved support band using
  the ordered Low/Watch/Elevated/High bands, separately retaining average
  score reduction as a supporting metric. Made `mark_outcome` persist its
  update.
- Added regressions for repeat-safe escalation, band improvement when the
  score itself increases, and mentor inbox pagination with distinct alerts.

Validation ran with Python 3.12.10 and Django 5.2.19:

```text
manage.py check: System check identified no issues (0 silenced).
manage.py makemigrations --check --dry-run: No changes detected
Fresh isolated SQLite database migrate: all migrations applied, including
alerts.0002_remove_alert_riskapp_ale_mentor__ccf057_idx_and_more.
seed_demo: 13.669s and 8.811s; both runs reported 300 students, 4
courses/sections, 12 weeks of each signal, and 15 deteriorating students.
Seed idempotence: COUNTS_EQUAL True; 1 institution, 300 students, 4 courses,
4 sections, 5 mentors, 3,600 attendance, assessment, assignment, and LMS
rows each, 300 snapshots, 15 alerts, 14,100 weekly signals, 6 groups, and
6 users.
Focused alert/intervention tests: Ran 14 tests; OK.
manage.py test: Ran 138 tests in 156.863s; OK.
ruff check .: All checks passed!
```

The first full-suite run exposed one pagination test that created multiple
alerts for a single snapshot, contradicting the new deduplication constraint.
The fixture now uses a distinct snapshot per alert; the assertion and expected
pagination behavior are unchanged.

## Phase E — Rolling trends

- Added tenant-scoped `WeeklySignal` rows aggregated from attendance,
  assessments, assignment submissions, and LMS activity using four grouped
  ORM queries and batched upserts.
- Added lagged signal values, a six-prior-week `Window(Avg)` baseline using
  `RowRange(-5, 0)` over the lagged series, and a rolling standard deviation
  computed from the windowed mean square. This compares each week to six
  completed prior weeks rather than leaking the current observation into its
  own baseline.
- Added versioned sudden-drop multiplier `k` (default 3.0), persisted weekly
  flags, recent-drop detection, and a Watch-band floor plus mentor alert for
  newly observed sudden drops. Updated the model-version editor and API to
  expose `k`.
- Added fixed-query-count, known-value, upsert, and scoring/alert integration
  tests. Seeded healthy-student weekly variation initially produced false
  alerts; using the prior-six-week baseline and a calibrated default `k=3.0`
  retained all 15 deteriorating-student alerts and removed healthy-student
  alerts.

Validation ran with Python 3.12.10 and Django 5.2.19:

```text
manage.py check: System check identified no issues (0 silenced).
manage.py makemigrations --check --dry-run: No changes detected
Fresh isolated SQLite database migrate: all migrations applied, including
scoring.0003_riskmodelversion_sudden_drop_k and trends.0001_initial.
seed_demo: 13.813s and 9.240s; both runs reported 300 students, 4
courses/sections, 12 weeks of each signal, and 15 deteriorating students.
Seed idempotence: counts matched: 1 institution, 300 students, 4 courses,
4 sections, 3,600 attendance, assessment, assignment, and LMS rows each,
300 snapshots, 15 alerts, 0 healthy-student alerts, 14,100 weekly signals,
and 6 groups.
Focused trend/scoring tests: Ran 16 tests; OK.
manage.py test: Ran 137 tests in 152.727s; OK.
ruff check .: All checks passed!
```

The existing local database was preserved; fresh-migration validation used a
separate temporary SQLite database.

## Phase B — Authorization and role scoping

- Applied the governance Group requirement to the protected `riskapp` views,
  including the student detail/risk API, analytics, and health API.
- Resolved student detail and risk API targets through the role- and
  institution-scoped student queryset before rendering or returning data.
- Added MFA-satisfied SysAdmin denial coverage for student detail, student
  export, the student risk API, analytics, CSV/PDF analytics exports, and the
  analytics API.
- Added queryset scope tests for instructor sections, assigned mentees, HoD
  departments, and verified student, Dean, SysAdmin, and missing-Group
  restrictions.

Validation ran with Python 3.12.10 and Django 5.2.19:

```text
Focused Phase B tests: Ran 10 tests; OK.
manage.py check: System check identified no issues (0 silenced).
manage.py makemigrations --check: No changes detected
Fresh isolated SQLite database migrate: all migrations applied successfully.
seed_demo runs: 10.84s and 13.16s; both reported 300 students, 4
courses/sections, 12 weeks of each signal, and 15 deteriorating students.
Seed idempotence check: counts before and after the repeat run were equal:
1 institution, 300 students, 4 courses, 4 sections, 3,600 attendance,
3,600 assessments, 3,600 assignments, 3,600 LMS records, 300 snapshots,
15 alerts, 6 groups, and 6 users; repeat run 10.39s.
manage.py test: Ran 116 tests in 201.260s; OK.
ruff check .: All checks passed!
```

The full-suite validation initially surfaced one unused import introduced by
the view authorization changes; it was removed, and the full-repository Ruff
check then passed.

## Phase C — Ingestion

- Added source-specific attendance, assessment, assignment, and LMS adapters.
  Imports accept UTF-8 CSV and `.xlsx`/`.xlsm`, use pandas to parse tabular
  files, resolve tenant entities in batched queries, bulk-upsert in 500-row
  batches, and quarantine row validation or database-constraint failures.
- Moved import processing into `ingestion.services`; queued uploaded content
  for Celery processing and added an `import_sample` command with four fixtures,
  each containing a valid and invalid row.
- Added tenant-filtered connector health summaries, a pending quarantine
  review view with corrected-JSON reprocessing, and audit entries for imports
  and successful quarantine repair.
- Added quarantine resolution state and reprocessing-log references in
  `ingestion.0002_quarantine_review_state`; declared `openpyxl` for workbook
  parsing and removed the obsolete `riskapp.ingestion` implementation.

Validation ran with Python 3.12.10 and Django 5.2.19:

```text
manage.py check: System check identified no issues (0 silenced).
manage.py makemigrations --check: No changes detected
Fresh isolated SQLite database migrate: all migrations applied, including
ingestion.0002_quarantine_review_state.
seed_demo: 9.46s then 13.00s; repeat run 10.84s.
Seed idempotence: Equal=True; 1 institution, 300 students, 4 courses,
4 sections, 3,600 attendance, assessment, assignment, and LMS rows each,
300 snapshots, 15 alerts, 6 groups, and 6 users.
import_sample: all four sources reported 1 processed and 1 quarantined.
Focused ingestion/authorization tests: Ran 26 tests; OK.
manage.py test: Ran 125 tests in 258.820s; OK.
ruff check .: All checks passed!
```

## Phase D — Versioned scoring

- Added the four support bands (`Low`, `Watch`, `Elevated`, `High`) and
  configurable thresholds to the pure scoring engine and model-version UI/API.
  The migration maps legacy `medium` snapshots to `watch`, consolidates
  duplicate same-day snapshots while preserving alert references, and adds
  per-student/model/date uniqueness.
- Added append-only snapshot update guards, tenant-specific model-version
  names, persisted scoring-run status/progress, bounded cohort batches,
  restart-safe Celery `score_cohort`, nightly Beat wiring, and the
  `benchmark_scoring` command.
- Kept import and scoring as separate jobs so imports from multiple sources
  can finish before the day's immutable snapshot is created. Scoring uses
  grouped source queries; a query-count regression test caught and removed
  deferred mentor lookups that grew with the number of students.
- Added threshold, boundary, deterministic ranking, daily idempotency,
  append-only, scoring progress, task, and query-count tests.

Validation ran with Python 3.12.10 and Django 5.2.19:

```text
manage.py check: System check identified no issues (0 silenced).
manage.py makemigrations --check --dry-run: No changes detected
Fresh isolated SQLite database migrate: all migrations applied, including
scoring.0002_versioned_daily_snapshots.
seed_demo: 6.456s and 8.489s; both runs reported 300 students, 4
courses/sections, 12 weeks of each signal, and 15 deteriorating students.
Seed idempotence: counts matched: 1 institution, 300 students, 4 courses,
4 sections, 3,600 attendance, assessment, assignment, and LMS rows each,
300 snapshots, 15 alerts, 0 healthy-student alerts, 6 groups, and 6 role
users.
manage.py benchmark_scoring --institution-id 1: status=completed,
scored=0, skipped=300, alerts=0, elapsed_seconds=0.019 (the daily snapshots
already existed from seed_demo).
Focused scoring tests: Ran 16 tests; OK.
manage.py test: Ran 133 tests in 129.247s; OK.
ruff check .: All checks passed!
```

## Phase G — Governance and privacy controls

- Required TOTP for Dean accounts as well as SysAdmins across password and
  OIDC sign-in, MFA setup/challenge, and the request middleware. Added Dean
  enrollment/login coverage; a Dean without a verified MFA session is blocked
  from protected views.
- Reworked model-band preview into ORM expressions and aggregates rather than
  iterating per student. It is read-only, scoped to the administrator's
  institution, and tested against the Django-free scoring engine for a known
  example. Model creation, activation, rollback, and their audit records are
  atomic.
- Confirmed existing governance coverage for model activation/rollback,
  audit filters and CSV export, username/IP login lockout, self-only student
  data export, and institution-reviewed erasure requests.

Validation ran with Python 3.12.10 and Django 5.2.19:

```text
manage.py check: System check identified no issues (0 silenced).
manage.py makemigrations --check --dry-run: No changes detected
Fresh isolated SQLite database migrate: all migrations applied successfully.
seed_demo: 12.633s and 7.198s; both runs reported 300 students, 4
courses/sections, 12 weeks of each signal, and 15 deteriorating students.
Seed idempotence: COUNTS_EQUAL True; 1 institution, 300 students, 4 courses,
4 sections, 5 mentors, 3,600 attendance, assessment, assignment, and LMS
rows each, 300 snapshots, 15 alerts, 14,100 weekly signals, 6 groups, and
6 users.
Focused governance/MFA tests: Ran 10 tests; OK.
manage.py test: Ran 141 tests in 156.063s; OK.
ruff check .: All checks passed!
```

## Phase H — Student, mentor, and leadership UI

- Added the student mentor-chat request flow with one-open-request
  idempotency, mentor notification, audit logging, and a student history
  timeline. Added a migration for `MentorChatRequest`.
- Completed the mentor alert table/card switch, accessible HTMX detail drawer,
  source-record links, inline intervention form, and five-minute bulk
  acknowledgement undo with guarded status restoration and audit logging.
- Added Chart.js visualizations and data-table fallbacks, HoD course-band
  heatmap and mentor response metrics, Dean department and governance
  summaries, and token-based responsive styling for the new components.
- Fixed the chat-request localized copy rendering inside the inherited
  dashboard block and corrected an aggregate heatmap grouping alias.
- Added regressions for chat-request idempotency and visibility, scoped drawer,
  HTMX intervention save, bulk undo, chart partial data/accessibility, and
  mentor inbox layout controls.

Validation ran with Python 3.12.10 and Django 5.2.19:

```text
manage.py check: System check identified no issues (0 silenced).
manage.py makemigrations --check --dry-run: No changes detected
Fresh isolated SQLite database migrate: all migrations applied, including
interventions.0002_mentorchatrequest.
seed_demo: 13.518s and 9.068s; both runs reported 300 students, 4
courses/sections, 12 weeks of each signal, and 15 deteriorating students.
Seed idempotence: COUNTS_EQUAL True; 1 institution, 300 students, 4 courses,
4 sections, 5 mentors, 3,600 attendance, assessment, assignment, and LMS
rows each, 300 snapshots, 15 alerts, 14,100 weekly signals, 6 groups, and
6 profiles.
Focused UI regressions: Ran 9 tests; OK.
manage.py test: Ran 146 tests in 160.620s; OK.
ruff check .: All checks passed!
Browser smoke check: Student dashboard at 360 CSS px had no horizontal
document overflow and rendered the mentor-chat request; HoD dashboard loaded
Chart.js with 2 charts, and “View as table” expanded the corresponding data
table.
```

The first full Phase H suite run caught an invalid duplicate annotation name
in the HoD course heatmap query. The query now groups by the existing `band`
field directly; the HoD regression and full suite pass without changing
assertions.

## Phase I — Delivery and operations

- Replaced the single-stage image with a Python 3.12 multi-stage Dockerfile,
  a non-root runtime, PostgreSQL runtime support, and Cairo/Pango/font
  libraries for PDF rendering.
- Kept Compose explicitly local-only, made debug mode configurable for local
  seeding, and preserved PostgreSQL 16, Redis, web, worker, a single Beat
  service, and health checks. HTTPS redirects now exempt only the public
  liveness/readiness probes.
- Updated the GitHub Actions workflow to use Python 3.12, PostgreSQL 16 and
  Redis services, the full pytest-django suite, whole-repository Ruff,
  migration checks, pip-audit, and a container build. Expanded `.env.example`
  and clarified the local Compose security boundary in the README.
- Added a WeasyPrint PDF renderer for Linux deployments and retained the
  ReportLab renderer for native Windows development. Pinned WeasyPrint to the
  patched 70.x release line after pip-audit identified vulnerabilities in 69.
- Reused the existing structured JSON logger, Sentry environment settings,
  health/readiness endpoints, and Locust student-journey script.

Validation ran with Python 3.12.10 and Django 5.2.19:

```text
Production-settings check: System check identified no issues; HTTPS redirect
is enabled and both health probe exemptions are present.
manage.py check: System check identified no issues (0 silenced).
manage.py makemigrations --check --dry-run: No changes detected
Fresh isolated SQLite database migrate: all migrations applied, including
interventions.0002_mentorchatrequest.
seed_demo: 11.533s and 6.855s; each run reported 300 students, 4
courses/sections, 12 weeks of each signal, and 15 deteriorating students.
Seed idempotence: Counts equal; 1 institution, 300 students, 4 courses,
4 sections, 5 mentors, 3,600 rows each for attendance, marks, submissions,
and LMS, 14,100 weekly signals, 300 snapshots, 15 alerts, 6 groups, and
6 role profiles.
python -m pytest: 148 passed in 168.14s.
python -m ruff check .: All checks passed!
pip-audit -r requirements.txt: No known vulnerabilities found.
docker compose --env-file .env.example config --quiet: exit code 0.
manage.py collectstatic --noinput: 131 static files copied.
```

After restarting Docker Desktop, `docker build --progress=plain --tag
academic-risk-radar:phase-i .` completed successfully (exit code 0). An
isolated `phasei-validation` Compose project then started PostgreSQL 16,
Redis, web, worker, and Beat; PostgreSQL and Redis reported healthy, the web
container reported healthy, and worker/Beat connected to Redis. `/healthz/`
returned HTTP 200 with `{"status": "ok"}` and `/readyz/` returned HTTP 200
with database and cache both `ok`. The validation stack and its isolated
volume were stopped and removed after the smoke test. These checks do not
establish production availability, high availability, or a restore drill.

## Phase J — Documentation and handover

- Documented the actual modular app/model ownership, service/task boundaries,
  ERD, versioned factor formulas, band thresholds, weekly trend calculation,
  roles, environment settings, performance methodology, accessibility
  verification limits, and administrator/user workflows.
- Added four accepted ADRs covering the modular monolith, transparent rules
  engine, append-only snapshots, and periodic SLA sweeper.
- Linked the docs from README and updated the startup instructions and local
  demo-seed command.

Phase J was documentation-only. The latest code validation remains the Phase I
result above: `python -m pytest` reported 148 passing tests, whole-repository
Ruff passed, pip-audit reported no known vulnerabilities, and fresh isolated
migration/seed checks passed.

## UI Step 1 — App shell and navigation

- Extended the existing role-aware sidebar with accessible collapsed-state
  labels and retained its local persistent collapse preference. Added
  semantic breadcrumbs and reduced-motion-aware page arrival styling.
- Added a native, keyboard-operable command palette populated from the
  current role-filtered navigation, with Ctrl/Cmd+K, arrow-key navigation,
  Escape/focus handling, and debounced student search. The JSON search endpoint
  uses the Group permission decorator and `visible_students()` scope; students
  can only find themselves and SysAdmins receive no individual search results.
- Added the `?` shortcut dialog, `g` then `i`, `/`, and `j`/`k` shortcuts.
- Extended the notification bell with an HTMX-loaded, user-owned dropdown,
  source links, mark-as-read, unread badge updates, and a live region.
- Added role/tenant isolation, missing-Group denial, all-six-role route
  coverage, notification ownership, query bounds, partial ARIA, and shell
  template tests. Centralized new shell text in `riskapp/ui_copy.py`.

Files changed: `riskapp/ui_copy.py`; `riskapp/views.py`; `riskapp/urls.py`;
`riskapp/context_processors.py`; `riskapp/templates/riskapp/base.html`;
`riskapp/templates/riskapp/partials/notification_dropdown.html`;
`riskapp/static/riskapp/js/app.js`; `riskapp/static/riskapp/css/components.css`;
`riskapp/tests.py`; `riskapp/test_ui_components.py`; and this build log.

Validation ran with Python 3.12.10 and Django 5.2.19:

```text
manage.py check: System check identified no issues (0 silenced).
manage.py makemigrations --check --dry-run: No changes detected
Focused shell/permission/notification/partial tests: Ran 16 tests; OK.
Full python -m pytest: 158 passed in 282.26s.
python -m ruff check .: All checks passed!
node --check riskapp\static\riskapp\js\app.js: passed.
```

The full visual pass at 360, 768, and 1440 CSS pixels remains to be recorded
with the next browser walkthrough. This step did not change scoring,
authorization rules, or the database schema.
