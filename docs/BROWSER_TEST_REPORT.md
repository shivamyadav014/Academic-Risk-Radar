# Browser Test Report

## Test environment

Authenticated UI testing used a temporary SQLite database and a local Django
server at `127.0.0.1:8004`. Synthetic accounts and `seed_demo` data were
created only in this isolated database; the repository database and
institutional records were not used. No live integrations or secrets were
used.

## Role navigation and responsive checks

| Role | Dashboard destinations loaded | Result |
| --- | ---: | --- |
| Student | 14 | Passed |
| Mentor | 9 | Passed |
| Instructor | 4 | Passed |
| HoD | 4 | Passed |
| Dean | 4 | Passed |
| System Administrator | 8 | Passed |

Every dashboard had one active navigation item. Desktop, tablet, and 390px
mobile layouts were exercised. An initial narrow-screen overflow on the HoD
and Dean dashboards was reproduced: visually hidden sortable table headers
were still expanding the layout. After the CSS correction, those dashboards
no longer overflowed horizontally. Student and Mentor mobile pages were also
rechecked after the fixes; the document stayed within the viewport. The
Mentor inbox table uses its own horizontal scroll area on narrow screens, and
the Card view stays within the page width.

## Student workflow

- Opened the Student dashboard and verified the prototype-data notice and
  stored risk-factor labels and contribution points.
- Toggled a chart to its accessible table and back.
- Marked a recommended action complete and verified the persisted
  `Completed` state in the isolated database.
- Tried a direct URL for another student's profile; the server returned
  HTTP 403.

## Mentor workflow

- Checked profile-menu open/Escape behavior and mobile navigation.
- Exercised inbox search, status, risk-band, false-positive, and SLA filters;
  verified page-size and pagination behavior.
- Switched between Table and Card views; selection stayed synchronized.
- Opened alert details and used the intervention form.
- Acknowledged a synthetic alert and submitted a false-positive review. These
  mutations were confined to the temporary database.
- Rechecked the alert drawer on mobile; its content remains scrollable inside
  the viewport, and the intervention form is reachable.

## Fixes confirmed in the browser

- HoD/Dean mobile horizontal overflow from visually hidden sortable headers.
- Mentor alert-details drawer extending past the viewport and hiding its
  intervention form.
- Academic risk-factor labels rendered with readable wording.
- Prototype-mode notice visible on the Student dashboard.

## Limitations

- Testing used one Chromium-based browser; no cross-browser run, axe-core
  audit, or formal accessibility certification was performed.
- Not every form, import file, or role-specific write action was submitted.
  Importer behavior is additionally covered by Django tests; no data import
  was performed against a shared database.
- No SMTP email, Moodle, OIDC/LDAP, SIS, or external AI-provider request was
  made. Browser checks do not establish production readiness.
- The later HOD-to-Mentor notification/bell change was not browser-tested:
  the shared local development server was unavailable. Its routing,
  authorization, unread-count, and message-link behavior was verified with
  automated Django tests instead.
- The temporary test database and server are local-only and are not an
  institutional deployment.
