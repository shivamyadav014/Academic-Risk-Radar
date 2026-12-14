# P01 Project Audit

**Audit date:** 2026-12-04  
**Project:** Academic Risk Radar, Django Track P / Path P1  
**Scope:** Django apps and tests, ingestion/scoring/trends/support workflows,
role access, APIs, database/query behavior, templates, Docker, CI, Render
Blueprint, dependencies, and available local verification evidence.

The tagged `.env` file was not opened. `.gitignore` and Git's ignore check
confirm that `.env` is ignored; this does not establish that its values are
valid or safe. No production database operation, outbound email, provider
request, or deployment was performed.

## Feature audit

| Feature | Status | Evidence reviewed | Required fix / acceptance |
|---|---|---|---|
| Data ingestion and normalization | **Partial** | `ingestion/services.py` implements attendance, assessment, assignment, and LMS adapters, validation, quarantine, and idempotent imports. `riskapp/integrations/moodle.py` provides an adapter. Automated import and quarantine tests pass in the recorded suite. | Connect and verify institution-specific SIS/Moodle endpoints, mappings, permissions, and failure behavior before claiming live integration. |
| Student academic profile | **Working** | `profiles` models and role-scoped views expose student records and histories. The System Administrator workspace now provides tenant-scoped enrolment create/edit; `riskapp/tests.py` covers student ID, duplicate and section validation, tenant isolation, role denial, and own-profile access. | Academic terms are currently represented by `Section.semester`; no enrolment API or standalone academic-term model is provided. |
| Risk scoring and versioned weights | **Working** | Pure scoring engine in `scoring/engine.py`; versioned model configuration and snapshots in `scoring/`; calculation, preview, activation, and explanation tests pass. No scoring weights were changed in this audit. | Continue testing new model versions against representative institutional data; do not treat bands as eligibility or disciplinary decisions. |
| Risk bands and ranked factors | **Working** | Scoring and alert tests verify band outcomes and ranked, evidence-backed factors; student detail resolves referenced records where authorized. | Retain source references and ensure student-facing copy and band colors receive client acceptance. |
| Rolling trend and sudden-drop detection | **Working** | `trends/services.py` and regression tests cover rolling baselines, lagged values, and sudden drops. Query-growth tests cover the measured cohorts. | Verify behavior and query plans on representative PostgreSQL volumes; no production-scale result exists. |
| Mentor assignment and alert routing | **Working** | `profiles` assignment services and `alerts/services.py` enforce scoped routing; deduplication and assignment tests pass. | Verify institution-specific assignment rules and outbound provider behavior during UAT. |
| Mentor inbox, acknowledgement, and SLA | **Working** | Role-scoped inbox actions, acknowledgement, idempotent escalation, and Celery task tests are present and pass. | Validate actual scheduled execution and delivery in the target deployment; Compose evidence is local only. |
| Interventions and outcome tracking | **Working** | `interventions` models/services and tests cover recording, follow-up, and band-improvement outcomes. | Define institutional outcome measures before interpreting band improvement as program effectiveness. |
| Student, instructor, mentor, HoD, Dean, and administrator dashboards | **Partial** | Role-scoped Django views and dashboard tests exist. Browser evidence is limited to anonymous sign-in and HTTP smoke checks. | Complete authenticated role-by-role browser/UAT, accessibility checks, and department-scale response measurement. |
| Role-based permissions and data isolation | **Partial** | Server-side role/tenant/department/assignment scopes, JSON API 401/403 behavior, negative-access tests, and Django-admin restrictions are present. | Complete a systematic route-and-method authorization matrix; source-level and focused tests do not establish exhaustive authorization coverage. |
| Audit logs and model-version history | **Partial** | `governance` provides immutable audit entries; model-version tests cover preview and lifecycle actions. | Add evidence that every required privileged action is audited and that the resulting export is complete. |
| Email and scheduled Celery tasks | **Partial** | Existing Django password-reset flow logs expected transport failures without exposing recipients, credentials, or tokens. Effective Gmail settings were verified as port 587 with STARTTLS only and a matching sender; automated transport/token tests pass. A manual request reached SMTP authentication but Gmail rejected the credentials with `535 BadCredentials`; no email was delivered. | Replace the rejected credential with a valid active Google App Password and verify delivery in an approved environment; validate scheduled tasks, monitoring, and exactly one Beat replica. |
| Analytics, reports, and exports | **Partial** | Risk-distribution/trend APIs, scoped CSV/PDF paths, and scheduled department summaries have tests. | Course/programme and mentoring-outcome API resources remain unimplemented; validate report content and performance with institutional users. |
| API authentication, validation, pagination, permissions | **Partial** | Core API routes implement JSON authentication/authorization responses, bounded pagination, input validation, and role scopes; API tests are included in the suite. | Add dedicated authorization tests for every privileged API and finish the missing course/programme/outcome resources. Public schema/docs routes are intentional. |
| Database integrity and migration state | **Working** | Models/migrations define constraints, indexes, and append-only snapshot protections. Django checks and `makemigrations --check --dry-run` pass with no pending changes. | Keep schema changes migration-backed and verify against the managed PostgreSQL deployment. Automated tests used in-memory SQLite, not PostgreSQL. |
| Query efficiency and 30,000-student target | **Partial** | Snapshot chronology uses `computed_at` with deterministic tie-breaking; query-growth tests and a 300-student local benchmark are documented. | Run a repeatable PostgreSQL/Redis/Celery benchmark proving 30,000 students within 30 minutes and instrument dashboard latency. Existing SQLite results do not prove this target. |
| Authentication, CSRF, MFA, uploads, and dependency checks | **Partial** | Login throttling, CSRF, privileged-role MFA, bounded upload validation, production settings, and dependency checks are implemented/tested. CI configuration includes Gitleaks, Django checks, tests/coverage, Ruff, pip-audit, and Docker build. | Perform independent penetration testing, production-secret-manager review, and target-environment verification. Field-level PII encryption is not implemented. |
| Docker Compose and Render deployment | **Partial** | Compose defines PostgreSQL, Redis, web, worker, and one Beat service; local health checks and worker ping were recorded. `render.yaml` currently declares PostgreSQL, Redis, web, worker, and Beat. | Validate the Render Blueprint against the provider and an approved environment, including service health, env-var wiring, cost, backups, and rollback. Configuration presence is not deployment evidence. |
| Accessibility and responsive UI | **Partial** | Semantic templates, focus styles, responsive CSS, and automated template/view coverage exist; historical viewport checks are documented. | Run current authenticated browser, keyboard, screen-reader, axe/WCAG, and supported-browser tests. These were not completed in this audit. |

## Priority findings

No Critical exploitable defect was established by the available source review
and test evidence. This is not a penetration test or a production-readiness
claim.

### High

1. **Scale acceptance is unproven.** No representative 30,000-student,
   30-minute scoring run or department-scale dashboard test is available.
   Benchmark on approved PostgreSQL/Redis/Celery sizing before making the P01
   performance claim.
2. **Authorization evidence is incomplete.** Existing negative-access and API
   tests are valuable, but exhaustive route/method coverage has not been
   demonstrated. Add a maintained authorization matrix and tests for uncovered
   sensitive routes.

### Medium

1. **Functional scope gaps:** SMS/student nudges and course/programme and
   mentoring-outcome API resources are not implemented.
2. **Audit completeness:** immutable records exist, but tests do not prove all
   required privileged actions create complete audit events.
3. **Provider/deployment acceptance:** SMTP, OIDC, Moodle, Render deployment,
   production backups, and restore procedures remain unverified.
4. **Database parity:** the final test suite ran on in-memory SQLite; repeat
   acceptance tests against PostgreSQL in CI/deployment.

### Low

1. **Deployment documentation drift (corrected):** some docs stated that
   Render lacked Redis/worker/Beat even though `render.yaml` declares those
   resources. The wording now distinguishes configuration from a deployed
   and verified environment.
2. **Accessibility evidence:** run current axe, keyboard, screen-reader, and
   authenticated browser checks before handover.

## Fixes already completed and verified

- Corrected latest-snapshot selection to use `computed_at` and deterministic
  tie-breaking across dashboard, trend, scoring-comparison, and scheduled
  report queries.
- Restricted Django admin access and removed raw quarantined row values from
  the System Administrator review page while retaining safe batch-level
  validation notes.
- Fixed notification-preference frequency validation and corrected the
  ambiguous-date regression fixture.
- Added regression coverage for chronology, privacy redaction, admin access,
  preferences, and scheduled reports.
- Corrected Render deployment documentation to match the currently declared
  Redis, worker, and Beat services without claiming a live deployment.
- Removed trailing whitespace from the safe `.env.example` CSRF-origin sample;
  settings already trim comma-separated origins.

The complete final verification evidence is in [TEST_REPORT.md](./TEST_REPORT.md).
Existing implementation and requirement detail is in
[FUNCTIONALITY_MATRIX.md](./FUNCTIONALITY_MATRIX.md),
[SECURITY_AUDIT.md](./SECURITY_AUDIT.md), and
[KNOWN_ISSUES.md](./KNOWN_ISSUES.md).
