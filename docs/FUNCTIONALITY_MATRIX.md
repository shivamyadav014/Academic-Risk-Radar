# Functionality Matrix

Status describes the implemented code and available automated evidence. A
passing unit or view test does not certify a live institutional provider or
production-scale target.

| Module | Implemented functionality | Status / limits |
| --- | --- | --- |
| M1 Ingestion and normalisation | Institution-scoped CSV/XLSX adapters for attendance, assessment, assignment, and LMS activity; row validation, bulk persistence, deduplication, quarantine, and background processing. Moodle Web Services adapter is available. | **Partial:** file-based flows are tested; live SIS/Moodle endpoints and provider mappings are not configured. Admin import screens no longer reveal rejected raw row values. |
| M2 Student academic profile | Student, course, section, enrolment, mentor, source history, and risk history models; institution-scoped administrator enrolment create/edit; student and staff profile views are role-scoped. | **Implemented:** tests cover create/update, student-ID and tenant validation, duplicate prevention, course/section compatibility, administrator-only access, and own-record profile access. Terms are derived from sections; no enrolment API or separate term model exists. |
| M3 Risk model and scoring | Framework-independent weighted rule engine; institution-scoped model versions, preview/activation, append-only daily snapshots, ranked explanations, and source references. | **Implemented:** scoring and model-version workflows have tests. Thresholds are support indicators, not predictions or decisions. |
| M4 Trends and anomaly detection | Weekly aggregates, `Lag`, rolling six-observation baseline and standard deviation, sudden-drop signals, and recent-versus-prior deterioration checks. | **Implemented:** unit tests cover expected trend values. Full-scale performance is not certified. |
| M5 Alert routing and mentor inbox | Mentor assignment, alert deduplication, acknowledgement SLA, escalation, inbox filtering, bulk actions, and in-app/email notifications. | **Implemented:** role scope and escalation idempotency are tested. Email delivery to a real provider is not tested. |
| M6 Intervention and outcome tracking | Structured interventions, follow-up reminders, mentor-chat requests, and effectiveness measures based on band improvement. | **Implemented:** service and view workflows are covered by tests. |
| M7 Dashboards and reporting | Student, instructor, mentor, HoD, Dean, and administrator views; scoped exports; risk distribution and daily-trend APIs; scheduled HoD summaries. | **Partial:** browser/performance acceptance is incomplete; course/programme and mentoring-outcome API resources are not implemented. |
| M8 Configuration and audit | Versioned model configuration, MFA for privileged roles, audit records/exports, notification templates, and privacy-review workflows. | **Partial:** core controls are tested, but exhaustive audit coverage for every privileged action is not established. |

## Supporting workflows

- Login includes account-type selection, throttling, password reset, and
  privileged-role MFA. OIDC requires an institution provider.
- Import batches and quarantine state are paginated. Rejected row values are
  withheld from System Administrators; a corrected JSON row can be entered
  from an approved source system.
- Django admin is restricted to staff accounts with the System Administrator
  role. Student-linked academic data, snapshots, alerts, and quarantine
  payloads are denied in that unscoped interface.
- Celery and Celery Beat are configured separately in Compose. `render.yaml`
  declares Redis, a Celery worker, and one Beat service; no live Render
  deployment was verified.

See [p01-traceability.md](./p01-traceability.md) for the broader requirement
mapping and [TEST_REPORT.md](./TEST_REPORT.md) for current test execution.
