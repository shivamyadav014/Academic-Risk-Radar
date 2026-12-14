# Mentor Alert Inbox Audit

## Scope and evidence

Audited the existing mentor inbox at `/alerts/`, its alert-details drawer, related action endpoints, and the responsive table/card layouts. No duplicate pages were added. Risk-scoring formulas, SLA thresholds, and escalation policy were not changed.

Browser checks used Playwright against a temporary Django server backed by an isolated SQLite database containing synthetic QA records. The browser actions below did not touch institutional data.

## Findings and fixes

| Area | Finding | Fix |
| --- | --- | --- |
| Filtering and pagination | The inbox already filtered alerts server-side and scoped them to the mentor. Page-size selection and preserving the selected filters across pages needed support. | Added validated page-size options and retained filter parameters when paginating. |
| Table/card bulk selection | Table and card views render separate checkboxes for the same alert. Individual selections synchronized, but select-all could leave the other view with stale selections. | Select-all now synchronizes each alert's checkbox peer before refreshing the selection state. |
| No actionable alerts | When every alert on a page was resolved, the row checkboxes were correctly omitted, but the select-all and bulk-action controls still appeared usable. | The view now disables those controls and explains that resolved alerts cannot be selected. |
| Mobile table | A shared mobile stylesheet changed the inbox table to an unscrollable layout, which could widen the page beyond the viewport. | Added inbox-scoped mobile table rules: the table keeps its headings and can scroll inside its wrapper. Long card badges wrap within their cards. |
| Alert details | The drawer did not present a complete alert summary and action history. | Added alert score/status/creation/deadline details, leading factors and source evidence, acknowledgement/escalation history, and available intervention information. |
| Bulk-action audit | Bulk changes did not produce per-alert audit entries for the drawer history. | Added per-alert audit events for bulk acknowledgement, undo, and resolution. |
| Status and permissions | Alert actions and API access needed consistent mentor scoping and valid transitions. Resolved alerts should not be re-flagged as false positives. | Scoped actions to the mentor's visible assigned alerts, return not-found for foreign alert IDs, restrict mentor API results, and reject invalid transitions. No status policy was broadened. |

## Functionality tested

- Combined student search, status, support-band, SLA, and false-positive filters returned the expected single synthetic record.
- Page size 10 displayed 10 records on page one and the remaining 2 on page two; the page size remained selected.
- Table and card views both rendered. Individual, multiple, and select-all selection worked; selecting all 11 actionable rows remained synchronized after switching views.
- A page containing only resolved alerts showed the reason selection was unavailable and disabled select-all and both bulk-action buttons.
- A bulk acknowledgement updated the 9 eligible pending/escalated records among the 11 selected; already-acknowledged records were unchanged. A subsequent bulk resolve changed only the 2 selected records. Confirmation prompts and success messages were observed.
- The details drawer opened the matching student and showed leading factors and acknowledgement/escalation history. An escalated fixture displayed its stored escalation audit event.
- Mobile navigation opened and closed through outside-click behavior. The details drawer opened and closed from card view.
- Filtered pagination, details history, action transitions, audit behavior, and permission boundaries also have Django regression coverage.

## Responsive checks

Playwright was configured at 1280x900, 768x1024, 390x844, and 320x760. The browser host reported CSS viewport widths of 1012, 602, 300, and 244 pixels respectively. At each size, the document's horizontal scroll width did not exceed the CSS viewport. At tablet/mobile sizes, the table remained horizontally scrollable inside its wrapper; the card view fit the viewport. The tablet body reported a one-pixel subpixel-rounding difference, while the document root itself did not overflow.

## Security findings

- Inbox querysets are scoped to the authenticated mentor and their visible assigned students.
- Regression tests verify foreign-mentor alert access returns 404, non-mentor API mutation is forbidden, and GET on the acknowledgement API returns 405.
- Bulk actions operate on the scoped queryset and status-eligible alerts; the browser fixture verified unselected alerts were not resolved.
- The drawer withholds original import row values and presents stored audit history; no fabricated escalation events are generated.

These are focused inbox checks, not a full application security certification.

## Validation

- `manage.py test riskapp.test_inbox riskapp.test_platform --verbosity 1`: **85 passed, 0 failed**.
- Django system checks: **no issues**.
- `node --check riskapp/static/riskapp/js/app.js`: passed.
- Playwright browser checks: passed after fixing the selection synchronization and mobile overflow issues.
- Git diff validation is unavailable for these files in the current checkout: the Git root is `C:\Users\shiva`, and this project resides under its untracked `OneDrive/` directory. This was not counted as a passing check.

## Not tested / limitations

- The browser used synthetic data in temporary SQLite, not production or institutional records.
- The project directory is currently untracked by the home-root Git checkout; no changes were staged or committed.
- Live PostgreSQL query plans, Redis, a running Celery worker/beat schedule, SMTP/email delivery, and production-scale concurrency were not exercised.
- This audit did not measure 30,000-student performance, test every role's entire application, or review exports and unrelated pages.
- Browser viewport measurements are constrained by the test host; the configured sizes and measured CSS widths are recorded above.
