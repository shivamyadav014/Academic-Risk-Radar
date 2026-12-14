# Role and Permission Matrix

Protected views require authentication and the corresponding Django Group.
The query path must also restrict records by institution and role. Navigation
visibility is only a convenience; it is not an authorization boundary.

| Role / Group | Student records | Raw marks | Cohort analytics | Permitted actions |
| --- | --- | --- | --- | --- |
| Student | Own profile, factors, history, and support requests only | Own source records only | Denied | View own support guidance; request a mentor chat; export own data; submit privacy requests |
| Instructor | Students in own taught sections | Own taught-section scope | Section scope | Read teaching-support views |
| Mentor | Assigned mentees | Assigned-mentee scope | Assigned-mentee scope | Review alerts, acknowledge/resolve, flag false positives, record interventions and follow-ups |
| HoD | Own department | Department scope | Own department | Review aggregate dashboard, mentor response, audit and support effectiveness |
| Dean | Institution scope | Read-only institution scope | Institution aggregates | Read dashboards and audit summaries; no write actions |
| SysAdmin | Configuration and allowed aggregates only | **Denied** | Institution aggregates where allowed | Configure models, users, imports, and notification templates; no raw-mark access |

Unauthenticated users cannot access protected data. A missing Group is a
denial, not an implicit role. A matching Group without a valid institution
profile does not grant access. Student detail and API targets must be resolved
through the caller's scoped queryset, so guessing another student's ID does
not bypass authorization. SysAdmin denial also applies to raw-mark detail
routes after MFA has been satisfied. The Django admin blocks student-linked
academic records, risk snapshots, alerts, and quarantined row payloads for all
staff accounts; use the role-scoped application workflows for permitted access.

The read-only chatbot follows the same scope before retrieving evidence:
students get their own records; mentors get assigned-mentee records;
instructors get taught-section context; HoDs and Deans receive aggregate-only
context; and SysAdmins receive operational import/model counts, not academic
source data. Conversation history is owner-only and is not registered in
Django admin.

## Governance rules

- Bands are early-support indicators, not disciplinary, eligibility,
  recruitment, or transcript decisions.
- Students can see their own factors and supportive explanations.
- Do not include bands or risk factors in recruiter-facing, transcript, or
  other non-support exports or print views.
- Cross-institution access is denied even when the user has the correct role.
- State-changing requests use CSRF protection and re-check the role and
  institution scope at execution time.
- Administrative model, role, import, audit, privacy-review, and account
  changes should have an audit trail. Audit entries are immutable.

The role and negative-case coverage lives with the Django tests. Run
`python -m pytest` for the full suite. Review this matrix whenever a role,
route, or data export is introduced.
