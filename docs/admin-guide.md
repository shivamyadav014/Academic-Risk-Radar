# Administrator Guide

This guide is for institution administrators and system administrators. Use
named individual accounts, require MFA for privileged roles, and follow the
institution's approved student-data policy. Do not use the local demo
credentials in a shared or production environment.

## First institution administrator

1. Create an account with `python manage.py createsuperuser` or through the
   institution's approved account-provisioning process.
2. Create the institution and attach the user to it with a `UserProfile` role
   of `admin`. The Django Group migration creates the six application role
   groups; assign users through the institution user-management workflow.
3. Sign in, enroll a TOTP authenticator, and verify a fresh code before using
   privileged pages.
4. Replace development passwords and configure a durable MFA encryption key,
   HTTPS, PostgreSQL, Redis, SMTP, backups, logs, and monitoring before any
   shared deployment.

## Routine tasks

| Task | Page or command | Notes |
| --- | --- | --- |
| Review and edit model versions | `/model-versions/` | Inspect per-institution weights and thresholds. Preview is intended to show band changes without saving; activate or rollback only with a documented reason. |
| Import academic data | `/data-imports/` | Use UTF-8 CSV or supported Excel files and the page's generated examples. Rejected rows are retained for review. |
| Repair a quarantined row | `/data-imports/` | Institution administrators can inspect the original values and see the validation error. Correct the named field in the prefilled JSON editor using the approved source system, reprocess, and verify the new import log and audit history. Row values remain scoped to the administrator's institution. |
| Review users and role assignments | `/admin-users/` | Assign only the minimum role and institution scope required. |
| Configure alert email templates | `/admin-notifications/` | Verify SMTP delivery separately; the development console backend does not email users. |
| Inspect audit history | `/audit-log/` | The audit log is read-only and immutable; use filters and the available export only for authorized governance work. |
| Review privacy requests | `/my-data/` and request review links | Verify the requester and institution policy before fulfilling or declining. Erasure is not a casual account-cleanup action. |
| Inspect system probes | `/healthz/`, `/readyz/` | Readiness confirms database and configured cache connectivity, not external email or identity-provider delivery. |
| Preview retained-data deletion | `python manage.py purge_retained_data` | Review counts and institutional policy first. Append `--apply` only after approval and backup. |
| Seed demonstration data | `python manage.py seed_demo` | Runs only with `DEBUG=true`; never seed a shared or production database. |

The model band is a support signal, not a sanction or eligibility decision.
Avoid changing weights or thresholds to meet an outcome target. Record the
reason for model changes, test the change against representative cohorts, and
review the audit record after activation.

## Prototype meeting workflow

Mentors and instructors can open a student-linked Inbox message (for example,
a support flag or help request) and, when a supportive conversation is
appropriate, manually send a meeting invitation with a date/time, optional
location or link, and agenda. Risk signals provide context; they do not
automatically create or schedule meetings. An Inbox item can have one
invitation at a time; a revised invitation can be sent after the student
requests a different time.
The student receives an in-app notification in **Inbox → Meetings** and can
confirm or request another time. The staff member receives the student's
response in their Meetings inbox. Once confirmed, the original Inbox item
shows the invitation status rather than another invitation form. Times use
the configured application timezone.

A meeting invitation is separate from an intervention record: scheduling a
meeting does not create an intervention, and recording an intervention does
not send an invitation. This prototype does not create external calendar
events or send meeting email; the location/link is user-entered text.

The built-in Django admin intentionally denies access to student-linked
enrolments, academic source rows, risk snapshots, alerts, and quarantined
payloads. Use the **Student enrolments** page in the System Administrator workspace to
create and edit institution-scoped student enrolments. Select a student by
student ID, then choose a course and one of its sections; the academic term is
derived from the selected section. Duplicate student/course/term enrolments
are rejected, and successful changes are recorded in the audit log.

## Deployment and recovery

Follow [`operations-runbook.md`](./operations-runbook.md) for deployment,
backup, restore, release, and rollback procedures. Run one Celery Beat
scheduler per environment; workers may be scaled independently after queue
and database capacity are measured.
