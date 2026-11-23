# P01 – Academic Risk Radar (EduRev, Track P, Path P1)

Governance: early-support system, never disciplinary. Risk bands are visible to the student with their
contributing factors; never exposed to recruiters, never printed on any transcript, never used as an eligibility
filter. Built as an access-control rule.

## Objectives
- Ingest and normalise attendance, marks, assignment and LMS-activity data from existing institutional sources
- Per-student risk band with explicit, ranked contributing factors (no unexplained score)
- Detect deterioration against the student's own rolling baseline, not only cohort thresholds
- Route alerts to the correct mentor with a defined acknowledgement SLA
- Capture intervention records and follow-up outcomes as structured data
- Course, department and institution analytics on risk patterns and mentoring effectiveness
- Complete audit trail of thresholds, weights, alerts and actions

## Section 4 – Key features
Unified student academic profile · configurable risk model with versioned weights and thresholds · factor
attribution on every alert · sudden-drop and trend detection · mentor alert inbox with acknowledgement SLA ·
intervention logging and outcome follow-up · cohort and department dashboards · mentoring-effectiveness
reporting · full audit log · scheduled recomputation with manual override

## Section 5 – Modules
M1 Data Ingestion & Normalisation: connectors/importers for attendance, marks, assignments, LMS activity;
   scheduled sync; validation and quarantine of bad records (independent, build first)
M2 Student Academic Profile: consolidated per-student view: enrolment, sections, history, current standing
M3 Risk Model & Scoring Engine: versioned rule and weight engine producing a band plus ranked factor
   attribution; runs as a queued batch job (depends on M1, M2)
M4 Trend & Anomaly Detection: rolling-baseline comparison per student; sudden-drop detection (depends on M1)
M5 Alert Routing & Mentor Inbox: mentor mapping, alert generation, deduplication, acknowledgement SLA,
   escalation (depends on M3, M4)
M6 Intervention & Outcome Tracking: structured intervention records, follow-up scheduling, outcome capture
M7 Dashboards & Reporting: student, instructor, mentor, HoD and Dean views with role-scoped data (M2, M3)
M8 Configuration & Audit: threshold and weight administration with versioning; immutable audit log

## Section 6 – Roles
Student: own profile, own risk band, own factors, own recommended actions; nothing of other students.
Course Instructor: academic indicators for students in own sections only.
Faculty Mentor: full profile and risk detail for assigned mentees; create interventions; record outcomes.
Head of Department: department aggregates, course concentrations, mentoring activity; individual detail only
  for own department.
Dean of Academics: institution-level aggregates, audit reports; individual detail read-only.
System Administrator: thresholds, weights, connectors, follow-up settings; NO access to individual assessment
  data, enforced in the authorisation layer.

## Section 7/8 – Technical (Track P)
Celery + Celery Beat for nightly scoring; Chart.js dashboards; pandas for import; scoring engine is plain Python
with no Django imports; no scikit-learn (weighted rules engine in v1). ORM aggregation with annotate/Avg/Count and
window functions for rolling baselines; bulk_create in batches; no per-student query loops; quarantined rows go to
a separate model, never dropped.
Data model: Student, Enrolment, Course, Section, AttendanceRecord, AssessmentRecord, AssignmentSubmission,
LmsActivity, RiskSnapshot (append-only, time-series, indexed on student + computed-at), RiskModelVersion, Alert,
Intervention, MentorAssignment, AuditEntry.
API: /api/v1/students/:id/risk, /alerts, /interventions, /analytics/*, /admin/model-versions. Every analytics
endpoint paginated and role-filtered server-side.
Performance: idempotent nightly batch scoring across 30,000+ students within 30 minutes; recomputation triggerable
per cohort; dashboards under 3 s at department scale; scoring job isolated from the request-serving process.
Security: field-level access control tested explicitly: a student cannot read another student's risk record and
an administrator cannot read raw marks.
Frontend: role-scoped routing; factor-attribution visualisation; mentor inbox with bulk acknowledgement; student
view deliberately non-alarming (copy and colour tested with the client).

## Section 9 – Admin dashboard
Model version management with effective dates and rollback · threshold and weight editor with a preview showing
how many students would change band · connector health and last-sync status · alert volume and acknowledgement
SLA compliance · user and role administration · audit log viewer with filters and export

## Section 10 – Reporting & analytics
Risk distribution by course, programme, semester and department · trend over time · mentor response-time and
closure-rate · intervention-outcome analysis (did the band improve after action) · false-positive review queue ·
exports to CSV and PDF · scheduled email reports to HoDs

## Section 11 – Notifications
In-app inbox · email through a transactional provider · optional SMS for high-severity only · digest preferences
per user · escalation to HoD when an alert is unacknowledged beyond SLA · notification templates editable by
administrators

## Section 12 – Integrations
University ERP/SIS (read-only), LMS (Moodle, Canvas or institutional), email provider, SSO/LDAP. All behind an
adapter interface with a working file-import fallback; assume at least one source system will be unavailable.

## Section 15 – Testing
E2E journeys: student views own risk; mentor receives, acknowledges and closes an alert; HoD runs a department
report; admin changes a weight and sees the preview; a student tries another student's record and is denied.
Scoring reproducible: same inputs and model version give the same bands.

## Section 16 – Deployment
Celery workers as separate containers from Gunicorn; Celery Beat as a single instance (never more than one replica).

## Section 17 – Documentation
Written model specification: every factor, weight, source field, exact definition of each band.

## Section 22 – Acceptance criteria
1. Ingests all four data sources and quarantines malformed records without failing the batch
2. Nightly scoring completes for 30,000 students in under 30 minutes
3. Every alert displays at least three ranked contributing factors traceable to source records
4. Mentor acknowledgement SLA and escalation demonstrably work
5. Role isolation proven by the authorisation test suite, including negative cases
6. Dashboards render under 3 s at department scale
7. Model weights changeable without a code deploy, with version history and rollback
8. Full audit trail exportable
9. CES non-functional baseline met and evidenced by the load-test report
