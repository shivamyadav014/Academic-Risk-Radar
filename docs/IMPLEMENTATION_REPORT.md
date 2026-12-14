# Implementation Report

## Changes completed

1. Centralized latest-snapshot selection on `computed_at` with deterministic
   `pk` tie-breaking. Updated dashboard summaries, student latest-snapshot
   queries, daily trends, scoring comparisons, and scheduled department
   reports.
2. Restricted the built-in Django admin to staff accounts with the System
   Administrator role and denied access to student-linked source records,
   enrolments, risk snapshots, alerts, and quarantined payloads.
3. Removed original quarantined JSON values from the System Administrator
   import screen. Corrections can be entered from an approved source system;
   import metadata and aggregate counts remain visible.
4. Fixed notification-frequency validation and corrected the ambiguous-date
   importer regression fixture to match the documented accepted formats.
5. Added institution-scoped enrolment create/edit workflows for System
   Administrators, deriving academic term from the selected section and
   recording changes in the audit log.
6. Added enrolment validation and authorization regression tests and updated
   administrator, functionality, audit, and limitations documentation.

## Compatibility and operational safety

- No database schema, dependency, or migration changes.
- Existing user changes were retained; edits were limited to related code,
  tests, and documentation.
- Tests use an isolated in-memory SQLite database. No application data was
  changed.
- No real email, SMS, OIDC, Moodle request, migration, seed, purge, or database
  deletion was run.
- No commit was created.

Validation results are recorded in [TEST_REPORT.md](./TEST_REPORT.md). Known
deployment and acceptance gaps are in [KNOWN_ISSUES.md](./KNOWN_ISSUES.md).
