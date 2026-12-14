# Role-Aware Academic Assistant Architecture

## Components

The assistant is implemented as a dedicated `chatbot` Django app. It is
read-only and does not change marks, source records, risk scores, alerts, or
interventions.

| Component | Responsibility |
| --- | --- |
| `Conversation` / `ChatMessage` | Persist messages under the authenticated owner; retain provider/model and token usage metadata |
| `chatbot.services.context` | Detect the question intent, derive the role from `UserProfile` plus its matching Group, apply existing institution-scoped querysets, and retrieve only intent-relevant evidence |
| `chatbot.services.ai_provider` | Call the OpenAI Responses API server-side with bounded output, timeout, and sanitized provider errors; include the detected intent with the scoped evidence |
| `chatbot.services.response` | Build grounded instructions, redact common identifiers, and provide intent-specific local answers when no provider is configured |
| `chatbot.views` | Authenticated, CSRF-protected conversation and message APIs with ownership checks, size validation, and per-user rate limiting |
| Shared widget | One accessible, responsive UI included by `riskapp/base.html` for authenticated roles |

The existing one-shot support guidance in `riskapp.ai_assistant` remains
available and now uses the same provider and identifier-redaction helpers.
`interventions.MentorChatRequest` remains a separate student-to-mentor workflow.

## Authorization and context

The server derives role from `governance.permissions.user_role`; submitted
role, user, student, department, and institution values are never used as
authorization inputs. Context is built only after authentication and is
queried through `visible_students()` or
`InstitutionRoleQuerysetMixin.scope_queryset()`:

| Role | Assistant context |
| --- | --- |
| Student | Own source records or latest stored risk snapshot/factors, according to intent |
| Mentor | Assigned-mentee queue, stored risk factors, pending alerts, or intervention records; a requested mentee is resolved only inside the mentor-scoped queryset |
| Instructor | Intent-specific aggregates for taught sections; individual summaries are limited to the caller's assigned sections and records |
| HoD | Own-department aggregates only, including supported queue, band, and stored-factor summaries |
| Dean | Institution-level aggregates only; individual student requests are refused |
| System Administrator | Scoped import status and risk-model configuration counts; no source academic records |

## Intent routing

The context builder distinguishes `support_queue_summary`,
`ranked_risk_factors`, `student_risk_explanation`,
`risk_band_explanation`, `pending_alerts`, `intervention_guidance`, and
`general_academic_help`. The detected intent is passed to the provider along
with its matching evidence. Queue requests receive assigned-student, latest
risk-band, and alert-status counts; ranked-factor requests read the stored
factor order and contributions from latest risk snapshots. Cohort factor
summaries are aggregates and do not expose individual student rankings.

For students, support-signal and improvement-priority questions use only the
authenticated student's latest stored snapshot and its ranked factors.
Priorities use stored weighted contributions and the existing action guidance;
they do not recalculate a score or promise a band change. Local student record
summaries use labeled sections, formatted values, and readable dates. The
shared widget displays these as text with line breaks rather than rendering
assistant content as HTML.

If a snapshot has no stored factor rankings, the local response explicitly
reports that the data is unavailable rather than deriving or inventing
rankings. General academic questions receive no academic-record evidence.
Neither intent routing nor response generation recalculates scoring formulas.

The score and ranked risk factors are read from the existing append-only
`RiskSnapshot`; the chatbot does not re-run or modify scoring formulas.
Intervention free-text notes, alert message bodies, emails, and direct student
identifiers are not added to retrieved evidence. Academic facts such as
assessment labels are limited to numeric values and dates.

## API

All endpoints are under `/api/chatbot/` and use the authenticated Django
session:

| Method | Path | Purpose |
| --- | --- | --- |
| `GET`, `POST` | `/api/chatbot/conversations/` | List the caller's recent conversations or create one |
| `GET`, `DELETE` | `/api/chatbot/conversations/<uuid>/` | Read or clear/delete an owned conversation |
| `POST` | `/api/chatbot/conversations/<uuid>/messages/` | Submit a message and receive a grounded answer |

Cross-user conversation access returns `404`. State-changing requests use
Django CSRF middleware. Message input is limited to 2,000 characters, provider
output to 8,000 characters, and the per-user default request limit is 20
messages per 60 seconds. A client message UUID makes retries idempotent.

## Provider, cost, and retention

Set `AI_ASSISTANT_ENABLED=true`, `OPENAI_API_KEY`, and `OPENAI_MODEL` in the
server environment to use the OpenAI Responses API. Requests use the configured
timeout, a 512-token default output limit, and `store: false`. Without a
configured key, the assistant returns a clearly bounded local evidence
summary. Provider timeout, authentication, rate-limit, and other failures are
returned as sanitized retryable errors; prompts and provider response bodies
are not logged.

Input/output token counts are stored for external responses. Optional
`OPENAI_INPUT_COST_PER_MILLION` and
`OPENAI_OUTPUT_COST_PER_MILLION` decimal settings enable a USD cost estimate;
without both rates, estimated cost remains unset rather than assuming a price.

Conversations are retained for 90 days after their last update by default.
Celery Beat schedules `chatbot.tasks.purge_expired_conversations` daily at
04:00 in the configured timezone. `CHATBOT_RETENTION_DAYS` configures the
period. Conversation content is intentionally not exposed through Django
admin.

## Operational setup

Configure the provider key only in the web service environment; do not put it
in browser code, source control, or shared worker environments. Docker Compose
reads the key from the local `.env`, while Render marks it as a dashboard-managed
secret. Redis is used for shared rate-limit state when `REDIS_URL` is set;
development without Redis uses the project's existing local-memory cache.

Run `python manage.py migrate`, start the web service and Celery Beat, then
sign in with any supported role to use the widget. See
[`CHATBOT_USER_GUIDE.md`](./CHATBOT_USER_GUIDE.md) for role-specific usage and
[`CHATBOT_SECURITY_AUDIT.md`](./CHATBOT_SECURITY_AUDIT.md) for security scope
and limitations.

## Limitations

- The assistant is advisory and does not replace human review or existing
  application workflows.
- The model can still produce inaccurate language; users should verify
  important conclusions against the source records.
- Identifier redaction covers common student-ID, email, phone, and explicit
  student-name patterns; it cannot guarantee detection of every identifier
  embedded in arbitrary free text.
- `store: false` is sent to the provider, but external provider processing and
  abuse-monitoring retention remain subject to the configured provider's
  current terms and the institution's policy.
- Local provider fallback is a factual summary, not generative conversation.
