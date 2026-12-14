# Mentor Overview UI/UX Audit

## Issues identified and fixes

| Area | Finding | Change |
| --- | --- | --- |
| Current risk distribution | The chart is based on the latest non-future snapshot for each authorized mentee, but did not show how many assigned mentees lacked a snapshot. | Added snapshot coverage and a clear no-snapshot empty state. |
| Historical trend | A line was drawn with mostly missing history, which could imply that unavailable months were zero. | The chart now requires snapshots in at least two distinct months, retains gaps for months without data, and explains when history is insufficient. Month labels include the year. |
| Chart readability | Axes lacked titles and tooltips did not explain units. | Added optional axis titles, integer ticks, and tooltips with the configured unit suffix. The existing View as Table control remains available, including when a chart is empty. |
| Alert queue | The dashboard presented mentees with non-low risk bands as alerts, regardless of whether an Alert record existed. | The queue now uses active Alert records assigned to the signed-in mentor, with current status, score, message, top weighted factors, SLA deadline, and links/actions. Resolved alerts are excluded. |
| Mentee table | Search and filters existed, but there was no pagination. Mobile card styling also overrode the `hidden` attribute, leaving filtered rows visible; column-header sorting was unavailable in the mobile layout. | Added client-side pagination and a sort selector usable on mobile. Search, risk/trend filters, pagination, sorting, and the empty-result state now work together. Hidden rows remain hidden at mobile widths. |
| Follow-ups | The empty message inherited a three-column grid and wrapped into a narrow strip. Status was not displayed. | Empty-state copy spans the full card width and is centered. Scheduled interventions display date, time, type, summary, and status; no records are fabricated. |
| Theme | Mentor-specific styles used indigo/purple despite the app's orange/cream role theme. | Updated mentor accents to use the established orange/cream theme tokens. Removed the DEBUG-based "Demo data" badge because DEBUG does not establish that displayed records are demo data. |

## Pages and functionality tested

Browser verification used an isolated temporary SQLite database and synthetic test-only records; it did not use or change the project's configured application database.

- `/dashboard/` as a mentor, with ten assigned test students, snapshots across two months, an active alert, and a scheduled follow-up.
- `/dashboard/` empty state as a mentor with no assigned students, snapshots, alerts, or follow-ups.
- `/mentor/interventions/` to verify the intervention form renders and its student selector contains only assigned mentees.
- `/student/1/` to verify the mentee profile action resolves for an assigned student.
- `/alerts/` to verify dashboard acknowledgement and resolution actions update the alert and return to the mentor inbox.

Verified interactions:

- The test distribution matched the ten assigned snapshots: 1 high, 9 medium/watch, and 0 low; total coverage was 10/10.
- The trend chart rendered with multi-month history. The empty-state account displayed explanatory messages instead of either chart.
- View as Table opened and closed the data table.
- Search found a student by ID; risk filtering returned the one high-risk student; the trend filter and empty-result behavior were exercised.
- Pagination displayed 8 rows on the first page and 2 on the second. Mobile sort selection ordered student IDs both ascending and descending.
- The alert's acknowledgement and resolution actions completed successfully; resolution removed it from the active dashboard queue.
- Profile and intervention links opened their intended pages.
- No browser page errors or console errors were observed during the chart render check.

## Responsive results

Checked desktop, tablet, and mobile layouts at approximately 1092x720, 768x1024, and 390x844. `documentElement.scrollWidth` did not exceed the viewport width at any checked size. The two overview cards stacked at tablet/mobile widths, the charts retained non-zero canvas dimensions, and the mentee table remained searchable, sortable, filterable, and paginated on mobile. The empty follow-up state was visually checked at mobile width after the wrapping fix.

## Automated validation

- `python manage.py test riskapp.tests.RoleAccessTests`: **99 passed**.
- Focused mentor dashboard tests for scope, follow-ups, alerts/actions, and historical trend: **4 passed**.
- `python manage.py check`: **passed**.
- `python manage.py makemigrations --check --dry-run`: **no changes detected**.
- Python compile check, `node --check` for `app.js`, and `git diff --check`: **passed**.

## Remaining limitations

- Browser checks used synthetic data in an isolated test database; they do not prove that production or a deployed container has current snapshots, active alerts, or scheduled follow-ups.
- Browser verification covered the integrated Chromium browser only. Cross-browser testing, automated accessibility scanning, and a full journey through every mentor navigation destination were not performed.
- Pagination is client-side and operates on the mentees already loaded for the mentor dashboard. Very large individual mentor caseloads may eventually warrant server-side pagination.
