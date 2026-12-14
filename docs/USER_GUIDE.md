# User Guide

Academic Risk Radar supports early, student-centered academic support. A risk
band is an indicator for a conversation, not a grade, diagnosis, or judgment.

## Access and roles

Use the institution-provided URL and account. Students see only their own
support overview and data. Instructors see their taught sections; mentors see
assigned mentees; HoDs see their department; Deans see institution-level
aggregates. System Administrators configure the platform but cannot view
individual academic source rows, risk snapshots, alerts, or quarantined
payloads through Django admin or the import screen.

Privileged users may need to enroll a TOTP authenticator. Never share a
password or one-time verification code. The seeded `*_demo` accounts and
`demo1234` password are local development fixtures only.

## Student workflow

1. Open **My support overview** to review recent indicators, explanations,
   history, and suggested next steps.
2. Ask your assigned mentor for a conversation if additional context or help
   would be useful.
3. Use your own-data export or submit a privacy request when needed.
4. Discuss missing or delayed source information with your support team.

## Administrator workflow

- Use `/admin-users/` to manage institution accounts and roles.
- Use `/model-versions/` to preview and manage model weights and thresholds;
  document a reason for changes.
- Use `/data-imports/` to register a course and upload a UTF-8 CSV or supported
  `.xlsx`/`.xlsm` file up to 10 MB. Required columns are shown on the page.
- Dates may use `DD-MM-YYYY` or `YYYY-MM-DD`. Slash dates use `MM/DD/YYYY`
  when the first number is 1 to 12 (for example, `11/4/2026` means November 4);
  an unambiguous `DD/MM/YYYY` date such as `28/10/2026` is also accepted.
  Excel date cells are accepted.
- Student IDs and course codes must belong to the importing institution.
  Invalid rows remain quarantined. Original values are withheld from
  administrators; use the approved source system to enter corrected JSON for
  reprocessing.
- Review audit history and import status after privileged changes.

## Support and limitations

Contact the institution's support team if a page appears outside your role.
For setup, operational commands, and data retention warnings, see
[admin-guide.md](./admin-guide.md) and
[operations-runbook.md](./operations-runbook.md). Do not use risk bands as a
disciplinary, eligibility, recruitment, or transcript decision.
