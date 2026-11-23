# Academic Risk Radar project rules

## Platform

- Use Python 3.12, Django 5.2 LTS, and PostgreSQL 16 in production.
- The application uses Celery with Redis, Django templates, Tailwind CSS,
  Chart.js, and HTMX. Alpine.js is limited to small local UI state.
- Do not add React or scikit-learn.

## App and model boundaries

- Each domain model is defined in exactly one Django app: `profiles`,
  `ingestion`, `scoring`, `alerts`, `interventions`, `governance`, or
  `riskapp`.
- Import models from their owning app. Do not add cross-app model re-exports
  or compatibility aliases to `riskapp.models`.
- Cross-app foreign keys use string model labels. Apps interact through
  service functions rather than importing another app's models for business
  operations.
- `scoring/engine.py` is the pure, framework-independent scoring engine.
  Keep ORM queries, model access, and persistence in app services.
- Every institution-scoped record must retain its institution relationship;
  enforce tenant scope in queries and writes.
- Keep business logic in `services.py`. Views should validate/read the request,
  call a service, and render or return its result.

## Authorization and data access

- Enforce authorization twice: use the appropriate permission/group check and
  a role- and institution-filtered queryset.
- Students can access only their own records; instructors only their sections;
  mentors only assigned mentees; HoDs only their department; Deans have
  institution-wide read-only access; SysAdmins manage configuration but never
  raw marks.
- Use ORM aggregation for cohort metrics. Avoid per-student query loops and
  N+1 access; use `select_related` and `prefetch_related` where appropriate.
- Add query-count coverage for pages and negative tests for role isolation.
- Run slow scoring, report generation, and imports in Celery tasks, not views.

## Product and interface

- Present risk indicators as early-support signals, never as disciplinary
  labels. Students can see their own factors; never expose bands in exports,
  print views, recruiter views, or transcripts.
- Put user-facing copy in the shared i18n-ready copy module.
- Preserve accessible, responsive templates and existing project conventions.
- Do not change scoring or authorization behavior as part of UI-only work.

## Validation

- Run `python manage.py check`, `python manage.py makemigrations --check`,
  the relevant Django tests, and `ruff check riskapp perf --select E4,E7,E9,F`
  for changes that affect the corresponding areas.
- Include migrations for intentional model changes and verify a fresh database
  can migrate successfully.
