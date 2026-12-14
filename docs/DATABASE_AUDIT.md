# Database Audit

## Environment and migration state

The local deployment uses PostgreSQL 16 and Redis. The configured PostgreSQL
instance was reachable, `SELECT 1` succeeded, and the migration plan showed all
project migrations applied. The Django test role cannot create a PostgreSQL
test database, so automated tests use an isolated in-memory SQLite database.
No application rows were inspected for this audit.

`manage.py check` passed, and `makemigrations --check --dry-run` reported no
pending schema changes. The implementation changes in this audit are query and
authorization changes; they require no migration.

## Main data groups

| Domain | Models / data | Integrity and access notes |
| --- | --- | --- |
| Tenant and people | Institution, UserProfile, Student, FacultyMentor, Course, Section, Enrolment, MentorAssignment | Tenant roots use institution foreign keys; view querysets scope users by role, tenant, department, section, or assignment. |
| Source ingestion | AttendanceRecord, AssessmentRecord, AssignmentSubmission, LmsActivity, DataImportLog, QuarantinedRecord | Valid rows are idempotently upserted; invalid rows are retained separately with a fingerprint and review state. Quarantine JSON contains raw imported values and is now withheld from the System Administrator UI and Django admin. |
| Scoring | RiskModelVersion, RiskSnapshot, ScoringRun | Snapshots are append-only, range-checked, unique per student/model/score date, indexed by student/computation time, and protected against ordinary deletion/cascade. |
| Trends and support | WeeklySignal, Alert, Intervention, MentorChatRequest | Signals are aggregate time-series; alert/intervention access is role and relationship scoped. |
| Governance | AuditEntry, TOTPDevice, privacy and notification records | Audit entries are immutable; TOTP secrets use the configured encryption key. |

Foreign-key behavior and constraints are defined in app migrations. The model
inventory and relationship diagram are in
[architecture.md](./architecture.md).

## Query correctness

The previous-snapshot, dashboard-summary, daily-trend, and scheduled-report
queries used maximum primary key as a proxy for chronology. Backfilled or
out-of-order records could therefore be treated as current. These queries now
rank snapshots by `computed_at DESC, pk DESC`; regression tests insert a
chronologically older snapshot after the current one and verify the selected
band and report distribution.

## Retention and operations

The default academic-data retention is seven years and requires institutional
approval. The purge command supports a preview before `--apply`; privacy
erasure is reviewed and audited. No purge or erasure was run during this audit.

Compose persistent storage is not a backup strategy. Backup/restore drills,
point-in-time recovery, production retention approval, and production database
capacity have not been verified. Do not run destructive migrations or purge
operations against institutional data without an approved backup and change
window.
