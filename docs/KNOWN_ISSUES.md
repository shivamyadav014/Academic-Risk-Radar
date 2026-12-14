# Known Issues and Acceptance Gaps

These are not claims of complete P01 acceptance. Address provider and policy
items with the institution before production use.

## Functional gaps

- There is no enrolment API or standalone academic-term model. The
  institution-scoped administrator UI derives each enrolment term from the
  selected section; the built-in Django admin continues to block
  student-linked models.
- The analytics API covers risk distribution and daily trends. Course,
  programme, and mentoring-outcome API resources are not implemented.
- SMS delivery is not implemented; `sms_high_severity` is only a preference
  field. Student nudge rules are also not evidenced.
- Audit entries are immutable and exportable, but exhaustive test coverage
  for every privileged action has not been demonstrated.

## Provider and deployment gaps

- Moodle sync requires a configured endpoint/token and institution-defined
  normalized activity function. OIDC requires a registered institutional
  provider. Neither live integration was exercised.
- SMTP settings are structurally validated, and password-reset send failures
  now log safe diagnostics while preserving a generic, non-confirmatory
  completion response. The effective Gmail transport mode and sender/account
  match were checked without exposing credentials. A manual request reached
  Gmail authentication but was rejected with `535 BadCredentials`; no email
  was delivered. Replace the rejected credential with a valid active Google
  App Password before testing delivery again.
- `render.yaml` declares PostgreSQL, Redis, web, Celery worker, and Beat
  services. The Blueprint has not been applied and its live health, environment
  wiring, resource sizing, and cost have not been verified. SMTP remains an
  external provider configuration; no delivery test was performed.
- Compose is a local integration stack, not a high-availability deployment.
  Backup/restore and disaster-recovery drills were not performed.
- Field-level PII encryption, localization, and institutional lawful-basis
  approval remain outstanding.

## Performance, accessibility, and assurance

- No production-equivalent 30,000-student/30-minute scoring run was performed.
- The three-second department dashboard target, concurrent-user objectives,
  2.5-second LCP, and 99.5% academic-hours availability are not certified.
- WCAG 2.2 AA, axe-core, supported-browser UAT, screen-reader testing, external
  penetration testing, and OWASP ZAP remain outstanding.
- Historical SQLite benchmarks and viewport results in
  [verification-report.md](./verification-report.md) do not replace current
  production-scale evidence.

## Operational cautions

- The local demo users all use a public development password and must be
  changed or removed before sharing an environment.
- Seven-year retention is a configurable default, not an institutional policy.
  Preview and obtain approval before applying purge or erasure operations.
- Risk bands are supportive indicators only; they must not be used for
  discipline, eligibility, recruitment, or transcript decisions.
