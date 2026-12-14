# Institute-Ready Prototype Readiness

## Status

Academic Risk Radar is prepared for controlled institute demonstrations. It
is **not a live institutional deployment or certified production system**.
Institution-owned SIS, Moodle, identity, email, AI-provider, and deployment
credentials have not been supplied or verified. Do not use prototype
indicators as grades, eligibility decisions, or a substitute for staff
review.

The persistent prototype notice explains that records created by `seed_demo`
are synthetic. CSV/Excel imports are logged, but current academic source rows
are not linked to an import batch individually; verify their provenance before
using them for decisions.

## Demonstration-ready functionality

- Student, Mentor, Instructor, HoD, Dean, and System Administrator dashboards
  and their implemented navigation destinations.
- Student academic indicators, charts with accessible table views, stored
  risk factors, and recommended-action completion.
- Mentor mentee/alert workflows, filtering, pagination, acknowledgement,
  intervention entry, and false-positive review.
- HOD case reassignment and follow-up reminders create a linked Mentor inbox
  notification; unread notices appear in the notification bell and live
  in-app alert while the page is open.
- Role-aware data access, including a browser-verified 403 when a student
  attempted to open another student's profile.
- CSV/Excel ingestion flows for attendance, assessment, assignment, and LMS
  activity, with validation and quarantine handling. Demonstrate imports only
  using an approved isolated prototype dataset.
- Existing risk scoring, trends, alerts, interventions, analytics, and the
  Academic Assistant remain part of the application. No risk formulas,
  thresholds, or academic records were changed for this readiness pass.

See [BROWSER_TEST_REPORT.md](./BROWSER_TEST_REPORT.md) for the actual browser
coverage and its limits.

## Integration status

| Integration | Current project support | Status for this prototype |
| --- | --- | --- |
| SIS | Generic CSV/Excel import and normalization for academic sources. No institution-specific SIS connector or mapping has been verified. | **Pending institutional schema, credentials, mapping, and acceptance testing.** |
| Moodle | Modular Moodle Web Services client and normalized activity sync; requires `MOODLE_BASE_URL` and `MOODLE_TOKEN`. | **Code/configuration point exists; no live Moodle endpoint or credentials were tested.** |
| SSO | Optional OIDC login can be configured through `OIDC_*` settings. | **No institutional identity provider was contacted. LDAP is not verified as supported.** |
| SMTP | Django email backend and SMTP environment settings are configurable; local development defaults to console email. | **No real message was sent; institution must supply and verify SMTP settings.** |
| AI Academic Assistant | Optional server-side OpenAI Responses API provider; the key is read from server configuration and is not exposed to the browser. | **No live provider call or paid usage was made in this readiness pass.** |
| PostgreSQL / Redis / Celery | Project configuration and Compose/Render definitions are present. | **No institution-operated production stack was provisioned or load-tested.** |

Environment variable names and safe configuration guidance are in
[environment-variables.md](./environment-variables.md). Never commit actual
credentials. Keep demo and institution records separate.

## Deployment and cost boundary

`render.yaml` was reviewed; it describes billable Render resources, including
a managed PostgreSQL database, Redis-compatible key-value service, web
service, worker, and Beat worker. No Render configuration was changed during
this readiness pass, no resources were created, and no deployment was
performed. Obtain institutional approval and confirm current provider pricing,
retention, region, access controls, and backup requirements before provisioning.

No destructive database operation, migration, or production-data change was
performed. The authenticated browser run used a temporary SQLite database
only. Synthetic demo data was not seeded into the repository database.

## Known readiness gaps

- Academic rows do not carry a per-row link to `DataImportLog`, so import
  history alone cannot prove the provenance of each displayed record.
- Institutional SIS schemas, data dictionaries, identity lifecycle, MFA
  policies, email delivery, Moodle permissions, privacy/retention terms, and
  role assignments still require stakeholder validation.
- The configured Render plan is not a cost-free deployment; resource cost
  approval is required.
- A browser pass is not a penetration test, cross-browser certification,
  accessibility certification, or 30,000-student performance benchmark.
- The local verification environment used Python 3.14 while project/CI
  dependency support targets an earlier Python/Django combination. Repeat
  release validation using the project's supported runtime.

## Verification record

The full Django suite completed after the final readiness changes with
**304 tests passing** in 509.5 seconds and no failures. Four focused tests for
the prototype-notice and factor-label changes had also passed separately.
Ruff, Django system checks, and migration consistency checks passed.
HOD-to-Mentor notification changes were subsequently covered by the focused
inbox regression suite; see the latest change summary for those results.
