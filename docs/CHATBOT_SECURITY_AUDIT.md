# Chatbot Security Audit

## Scope and conclusion

This review covers the role-aware chatbot API, academic context retrieval,
provider boundary, conversation storage, and shared widget. It is an
implementation review, not a penetration test or a production security
certification. No live provider credentials or real student records were used
for verification.

The implementation applies server-side role checks and scoped querysets before
building context, restricts conversation access to its owner, and keeps the
assistant read-only. Focused automated tests cover the principal access,
input, and provider-failure controls.

## Controls reviewed

| Area | Control and evidence |
| --- | --- |
| Authentication and role | API views use the existing role and MFA permission boundary; supported roles are explicitly listed. The role is derived from the authenticated account, not request data. |
| Tenant and record scope | Context retrieval uses existing institution/role querysets and `visible_students()`. Student, mentor, instructor, HoD, dean, and administrator scope boundaries have automated tests. HoD and dean receive aggregates only; administrator context excludes source academic rows. |
| Conversation ownership | List queries filter by authenticated user; detail, delete, and message endpoints resolve conversations using both the ID and owner. Cross-user access is tested to return 404. |
| Request protection | Django CSRF middleware protects state-changing requests. JSON content type, request-body size, and a 2,000-character message limit are checked. Per-user throttling uses the configured Django cache. |
| Provider handling | The server reads the API key from environment settings, sends bounded output requests with `store: false`, and applies a timeout. Provider auth, timeout, rate-limit, and other errors are sanitized; prompts and provider response bodies are not logged. |
| Prompt and output handling | The prompt treats user messages, history, and retrieved values as untrusted. Context is assembled only from authorized records. Browser rendering uses `textContent`, and a regression test verifies assistant output is returned as JSON text rather than executable HTML. |
| Persistence and retention | Conversation ownership is a database relation; retry IDs are unique per conversation. A scheduled task removes conversations past the configured retention period (90 days by default). Conversation content is not registered in Django admin. |
| Academic write access | Chatbot endpoints only create conversation/message records; there are no chatbot actions for changing source academic records, scores, alerts, or interventions. |

## Limitations and required operational decisions

- When external AI is enabled, authorized academic evidence is sent to the
  configured provider. Identifier redaction reduces exposure but cannot
  guarantee detection of every identifier or sensitive phrase. The institution
  must approve this data flow, retention terms, and legal basis before enabling
  a live provider.
- Prompt instructions and response checks cannot guarantee factual accuracy.
  The provider may produce unsupported language; users must verify decisions
  against source records and use existing human workflows.
- Pattern-based redaction is not a substitute for a formal de-identification
  review. The chatbot deliberately omits alert text and intervention free-text
  notes from provider context.
- Conversation message bodies use ordinary database text storage; application-
  level field encryption is not implemented. Production operators must protect
  database files, backups, and transport, and decide whether field encryption
  is required by institutional policy.
- The default rate limit is shared across workers only when a shared cache such
  as Redis is configured. Local-memory cache is not a cross-worker production
  limiter.
- Browser verification used an isolated SQLite database and the local evidence
  fallback. A live external provider request and production deployment were
  not tested.
- The available Python environment used Django 6.1, while `requirements.txt`
  declares Django 5.2.x. Verification against the declared Django version
  remains outstanding.

## Security test coverage

Automated chatbot tests cover unauthenticated access, conversation isolation,
student/mentor/instructor/HoD/dean scoping, administrator context, prompt
injection handling, CSRF, XSS-safe rendering, empty/oversized messages,
per-user rate limiting, provider timeout/authentication failures, retry
idempotency, privacy redaction, and retention. See
[`CHATBOT_TEST_REPORT.md`](./CHATBOT_TEST_REPORT.md) for the executed test
results and remaining gaps.
