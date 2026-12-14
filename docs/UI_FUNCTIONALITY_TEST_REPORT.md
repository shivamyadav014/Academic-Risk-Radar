# UI Functionality Test Report

## Coverage

Automated Django view and template tests cover the principal student, instructor,
mentor, HoD, Dean, and System Administrator workflows. The role and permission
matrix is documented in [role-permissions.md](./role-permissions.md); current
test execution is summarized in [TEST_REPORT.md](./TEST_REPORT.md).

| Area | Verified behavior | Remaining limit |
| --- | --- | --- |
| Sign-in and account recovery | Login template, rate limiting, password reset flow, and MFA-protected privileged paths have test coverage. | A live identity provider and real email delivery were not exercised. |
| Student workspace | Own-record profile, factors, history, support language, and privacy/export paths are covered. | Full client acceptance and assistive-technology testing remain outstanding. |
| Teaching and support workspaces | Instructor section scope, mentor assignments, alert acknowledgement, inbox actions, intervention and follow-up are covered. | Browser testing of every role and every drawer/modal action was not repeated in this audit. |
| HoD and Dean analytics | Department/institution scope, aggregate exports, and risk/trend API behavior have tests. | Course/programme and intervention-outcome API resources are incomplete; department-scale performance is not certified. |
| Data imports | CSV/Excel validation, examples, course registration, pagination, quarantine, and reprocessing behavior have coverage. | Live institutional source integration is not configured. Quarantine source values are intentionally no longer displayed to System Administrators. |
| Model administration | Version creation, preview without persistence, activation/rollback, and configuration access are covered. | No full authenticated browser walkthrough was performed. |
| Notification preferences | Supported frequencies save; unsupported values do not change preferences. | SMTP delivery was not attempted. |
| Administrator workspace | Institution-assigned System Administrators can create and edit enrolments; successful changes are audited, and tenant/role restrictions have regression coverage. | The built-in Django admin still denies student-linked records. Enrolment maintenance has no API, and terms are derived from sections. |

## Accessibility and responsive behavior

The templates provide skip navigation, semantic landmarks, focus styling,
responsive layouts, and accessible text alternatives for charts. Existing
repository verification reports historical viewport checks, but this audit did
not rerun axe-core, screen-reader, zoom/reflow, or full keyboard testing.
Implementation notes are in [accessibility.md](./accessibility.md).

## User-visible changes from this audit

The existing visual system is retained. The quarantine correction form now
starts with an empty JSON object rather than the original row, and its help text
explains that corrected values must be taken from an approved source. Import
history shows batch identifiers instead of uploaded filenames.
