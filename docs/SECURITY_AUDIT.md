# Security Audit

**Scope:** source-level access-control review and local configuration checks.
This is not an external penetration test.

## Controls observed

- Application roles are backed by Django Groups; missing or mismatched role
  groups deny access. Institution, department, taught-section, and mentor
  assignment scopes are enforced server-side.
- CSRF protection, login throttling, privileged-role MFA, password reset
  tokens, and production cookie/HTTPS settings are implemented.
- API authorization returns JSON 401/403 responses. The OpenAPI schema and
  documentation routes are public by design.
- Import rows are validated and rejected rows are quarantined. Upload size and
  accepted file formats are bounded.
- The CI workflow includes GitLeaks, Django checks, migration checks, tests,
  coverage threshold, Ruff, dependency audit, and a Docker build.
- `.env` is ignored and not tracked. Its contents were not inspected or
  included in output.

## Findings fixed

| Severity | Finding | Resolution |
| --- | --- | --- |
| High | The Data Imports screen rendered raw quarantined JSON, including student IDs and source values, to the System Administrator. | The view defers `raw_payload`, sends only an empty correction object to the template, and the UI instructs the administrator to consult the approved source system. A regression test verifies the raw marker is absent. |
| High | The built-in Django admin relied on `is_staff` alone and exposed individual source rows, snapshots, alerts, and quarantine records without app-level tenant scoping. | Admin model access now requires a staff account with the System Administrator role; individual student-linked models are denied to all staff in that unscoped interface. Regression tests cover denied data models and allowed configuration access. |
| Medium | "Latest" snapshots were selected by primary key, which can disagree with `computed_at`. | Shared ranked-query methods now use computation time and deterministic primary-key tie-breaks; dashboards, scoring comparisons, trends, and scheduled reports use them. |
| Medium | Saving notification preferences referenced an undefined model attribute and raised an error. | The view now validates against the model's declared frequency list; tests cover allowed and rejected values. |

## Verification and residual risk

Production-mode Django checks passed with temporary verification-only
settings. `pip-audit` previously found no known vulnerable dependencies. SMTP
settings are present locally, but no message was sent and no provider handshake
was attempted. OIDC, Moodle, Sentry, and production Redis require institution
credentials and remain unverified.

No OWASP ZAP run, external penetration test, independent authorization review,
restore drill, or production secret-manager review was performed. SMS delivery,
field-level PII encryption, and localization remain incomplete. See
[role-permissions.md](./role-permissions.md) and
[known-limitations.md](./known-limitations.md).
