# Known Limitations and Handover Checklist

The application includes the core P01 Path P1 workflow, but this repository
alone cannot prove all institutional acceptance criteria. Do not report these
items as complete until the evidence exists.

## Requires institution/provider setup

- Moodle Web Services sync adapter and the institution-scoped SIS CSV import
  are implemented. The institution must supply the API endpoint, token, a
  Moodle-side normalized activity function, field mappings, and service
  account before live sync can be verified; no Moodle plugin is included.
- OIDC sign-in and mandatory administrator TOTP are implemented, but no
  institution identity provider or client credentials were available for a
  live login test. LDAP and SAML are not configured.
- SMS delivery is not implemented; only the opt-in preference placeholder is
  present.
- Transactional email requires SMTP/provider credentials and delivery
  monitoring.
- `render.yaml` declares Redis, a Celery worker, and one Beat service, but a
  Render deployment and its health, environment wiring, sizing, and cost have
  not been verified. The local Compose stack is not a high-availability
  topology.
- The Python 3.12 image and an isolated PostgreSQL 16/Redis Compose stack were
  built and smoke-tested locally. This does not establish production
  availability, backup/restore readiness, or high availability.
- Login failures are throttled by username and source IP; in a multi-process
  deployment this depends on a correctly configured shared `REDIS_URL`.
- Structured JSON stdout logging and optional Sentry Django/Celery integration
  are implemented. A production DSN, log ingestion, alert rules, and on-call
  thresholds have not been configured or tested.

## Requires measured evidence

- No 30,000-student/30-minute benchmark or concurrent-user report is checked
  in. Execute load tests against a representative PostgreSQL dataset and
  production-equivalent worker/database sizing using `perf/locustfile.py`
  before claiming this target.
- The three-second dashboard target, 2,000 sustained/5,000 peak users, 99.5%
  academic-hours availability, and 2.5-second LCP have not been measured.
- WCAG 2.2 AA/axe-core, supported-browser UAT, external penetration testing,
  OWASP ZAP, restore drill, and ten-day client UAT need a deployment
  environment and evidence. The repository dependency audit has passed, but
  that is not a substitute for application security testing.
- Student self-service JSON export, reviewed erasure requests, and versioned
  notice acknowledgements are implemented. The acknowledgement is not legal
  consent and does not implement or determine the institution's lawful basis.
  Field-level encryption and localization remain unimplemented and require
  institutional policy and validation. A configurable seven-year job purges
  defined academic input, risk snapshot, and import data; its scope needs
  institutional approval before production activation.
- The global interface now has a skip link, visible keyboard focus, reduced
  motion support, and current-page navigation semantics. A full WCAG 2.2 AA
  audit and assistive-technology/browser UAT have not been performed.

## Implemented safeguards

- New risk snapshots persist source-record references, and authorized student
  detail pages resolve those exact references. Legacy snapshots without
  references keep the date-window fallback.
- Ordinary instance/queryset deletion of risk snapshots and student/model
  cascades are blocked. Retention and reviewed privacy-erasure workflows use
  explicit deletion paths.
- Re-importing an identical pending invalid row is deduplicated by tenant,
  source, normalized payload, and error. Resolved quarantine records remain
  available for audit.
- Unauthenticated API requests return JSON 401 and authenticated requests
  denied by role/scope return JSON 403; ordinary page requests retain their
  login redirect behavior. Public `/api/docs/` and `/api/schema/` routes are
  covered by tests.

## Operational scope

- Recompute can be queued for one department or the whole institution. Course,
  programme, and semester-specific job filters are not yet available.
- Enrolment maintenance is available to institution-assigned System
  Administrators in the application workspace; there is no enrolment API or
  separate academic-term model. The selected section supplies the term, and
  the built-in Django admin continues to block student-linked records.
- The mentor inbox supports filtering by student, risk band, status, and
  false-positive review state, plus bounded bulk acknowledgement and
  resolution. Search, filters, and selected-alert behavior should be included
  in institution UAT before handover.
- Notification email templates are configurable for alert messages; SMS and
  editable escalation/reminder templates are not.
- Risk factors record their source model, field, record count, scoring window,
  and (for new snapshots) up to five source-record identifiers per factor.
  Authorized student-detail views show those exact referenced rows, with
  legacy snapshots clearly marked when the original scoring window was not
  recorded. Institution UAT must verify those records against source-system
  exports. Mentor alerts are withheld when fewer than three evidence-backed
  factors are available; the risk snapshot remains visible so missing source
  coverage is not disguised as a complete explanation.

Review and retire each entry with an owner, evidence link, and date at
deployment handover.
