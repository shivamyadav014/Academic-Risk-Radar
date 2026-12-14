# Architecture and Data Model

Academic Risk Radar is a Django 5.2 modular monolith for institution-scoped
early academic support. It uses Python 3.12, Django templates, PostgreSQL 16
in the container stack, Redis, Celery, HTMX, and Chart.js. Django views handle
HTTP input and authorization; app services own business operations. The
framework-independent scoring rules live in `scoring/engine.py`.

## Application boundaries

| App | Owned models | Main responsibility |
| --- | --- | --- |
| `profiles` | `Institution`, `UserProfile`, `FacultyMentor`, `Student`, `Course`, `Section`, `Enrolment`, `MentorAssignment` | Tenant, people, courses, sections, and mentoring relationships |
| `ingestion` | `DataImportLog`, `AttendanceRecord`, `AssessmentRecord`, `AssignmentSubmission`, `LmsActivity`, `QuarantinedRecord` | Validated source data, imports, and row quarantine |
| `scoring` | `RiskModelVersion`, `RiskSnapshot`, `ScoringRun` | Versioned scoring configuration and append-only results |
| `trends` | `WeeklySignal` | Weekly aggregates, rolling baselines, and sudden-drop flags |
| `alerts` | `Alert` | Mentor-routed, deduplicated support alerts and SLA state |
| `interventions` | `Intervention`, `MentorChatRequest` | Mentor actions, follow-ups, and student chat requests |
| `governance` | `AuditEntry`, `TOTPDevice` | Immutable audit history and encrypted administrator MFA |
| `riskapp` | `NotificationPreference`, `NotificationTemplate`, `Notification`, `PrivacyRequest`, `PrivacyNoticeAcknowledgement` | Cross-cutting notifications and privacy workflows |
| `chatbot` | `Conversation`, `ChatMessage` | Owner-scoped, read-only role-aware academic assistant |

Model classes are defined only in their owning app. Some tables retain
historical `riskapp_*` database table names; use Django app labels and model
imports, not the table prefix, to identify ownership. Institution identity is
stored on tenant roots and tenant-scoped records; records such as an
intervention inherit scope through their student and mentor relationships.

## Relationship diagram

```mermaid
erDiagram
    INSTITUTION ||--o{ USER_PROFILE : scopes
    INSTITUTION ||--o{ STUDENT : contains
    INSTITUTION ||--o{ FACULTY_MENTOR : contains
    INSTITUTION ||--o{ COURSE : contains
    INSTITUTION ||--o{ SECTION : contains
    USER ||--o| USER_PROFILE : authenticates
    USER ||--o| STUDENT : represents
    USER ||--o| FACULTY_MENTOR : represents
    COURSE ||--o{ SECTION : offers
    USER ||--o{ SECTION : teaches
    STUDENT ||--o{ ENROLMENT : takes
    COURSE ||--o{ ENROLMENT : includes
    SECTION ||--o{ ENROLMENT : groups
    FACULTY_MENTOR ||--o{ MENTOR_ASSIGNMENT : receives
    STUDENT ||--o{ MENTOR_ASSIGNMENT : assigned
    STUDENT ||--o{ ATTENDANCE_RECORD : has
    STUDENT ||--o{ ASSESSMENT_RECORD : has
    STUDENT ||--o{ ASSIGNMENT_SUBMISSION : has
    STUDENT ||--o{ LMS_ACTIVITY : has
    STUDENT ||--o{ WEEKLY_SIGNAL : trends
    STUDENT ||--o{ RISK_SNAPSHOT : assessed
    RISK_MODEL_VERSION ||--o{ RISK_SNAPSHOT : scores
    RISK_SNAPSHOT ||--o| ALERT : may_create
    FACULTY_MENTOR ||--o{ ALERT : supports
    STUDENT ||--o{ INTERVENTION : supported
    ALERT ||--o{ INTERVENTION : follows
    STUDENT ||--o{ MENTOR_CHAT_REQUEST : requests
    FACULTY_MENTOR ||--o{ MENTOR_CHAT_REQUEST : receives
    DATA_IMPORT_LOG ||--o{ QUARANTINED_RECORD : contains
    USER ||--o{ NOTIFICATION : receives
    ALERT ||--o{ NOTIFICATION : informs
    INSTITUTION ||--o{ AUDIT_ENTRY : scopes
```

## Request and background-work flow

1. Institution-scoped CSV/XLSX adapters validate rows, bulk-upsert valid data,
   and preserve rejected rows in `QuarantinedRecord`.
2. The scoring task obtains grouped source aggregates, applies an active
   institution model, refreshes weekly trends, and appends snapshots in
   bounded batches. Re-running a completed scoring key is safe.
3. Newly observed deterioration and qualifying band changes create deduplicated
   alerts for an assigned mentor. Notifications and SLA transitions are
   handled separately from request rendering.
4. Mentors record interventions and outcomes; student chat requests are
   routed to the assigned mentor. Privileged and support actions are audited.
5. Role and institution checks are applied at the view boundary and again
   through role-scoped querysets. Cross-app operations should use the owning
   app's service functions rather than reaching into another app's models for
   business operations.
6. The chatbot derives role from the authenticated user, scopes records before
   building provider context, and stores conversation history under that
   user's account. It does not write academic or risk data.

## Scheduled work

Celery Beat schedules nightly cohort scoring at 02:00, alert SLA and
HoD-to-Dean escalation sweeps every 15 minutes, pending alert notifications
every 5 minutes, follow-up reminders at 08:00, weekly department reports
Monday at 08:00, and retained-data purge at 03:30. A case is escalated from
the HoD to the Dean after the configured inbox escalation interval if the HoD
has not acknowledged it. Times use the configured `Asia/Kolkata` timezone.
Run exactly one Beat scheduler per environment.

Chatbot conversation retention runs daily at 04:00; conversations last updated
more than `CHATBOT_RETENTION_DAYS` ago are purged.

For factor formulas and threshold boundaries, see
[`model-specification.md`](./model-specification.md). For operational
constraints and verification caveats, see [`known-limitations.md`](./known-limitations.md).
