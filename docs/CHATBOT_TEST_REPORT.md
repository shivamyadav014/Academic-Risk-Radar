# Chatbot Test Report

## Summary

The current chatbot changes passed the chatbot-specific suite, existing
one-shot AI-support regressions, Django system checks, migration consistency,
and targeted Ruff checks. The full project suite result below is from the
preceding chatbot implementation work, before the latest chatbot changes. The
current environment reports the external provider as disabled; no credential
value was inspected and no live provider request was made.

## Automated checks

| Check | Result | Notes |
| --- | --- | --- |
| `python manage.py test` | Passed: 288 tests, 0 failures | 429.8 seconds. Ran with Python 3.14.7 and installed Django 6.1. |
| `python manage.py test chatbot riskapp.test_ai_assistant` | Passed: 44 tests, 0 failures | Includes all chatbot tests plus the existing AI-support regression tests. |
| `python manage.py test riskapp.test_ai_assistant` | Passed: 3 tests, 0 failures | Confirms the shared provider/privacy-helper integration. |
| `python manage.py check` | Passed | No system-check issues. |
| `python manage.py makemigrations --check --dry-run` | Passed | No model changes are missing from migrations. |
| `python -m ruff check chatbot/services/context.py chatbot/services/response.py chatbot/tests.py` | Passed | Current intent-routing files; no Ruff findings. |
| `docker compose -f docker-compose.yml config -q` | Passed | Compose configuration parsed successfully. Render retention configuration was also checked to occur once. |

The repository declares Django `>=5.2,<5.3`, but the active Python 3.14
environment has Django 6.1. Python 3.12 is available but does not have Django
installed. Therefore the project has not yet been verified under its declared
Django 5.2 dependency.

## Browser verification

Playwright was run against a local Django server using a separate, temporary
SQLite database and a synthetic student account. The temporary server and
database were removed after the test.

- Confirmed the signed-in student's dashboard renders the shared chatbot.
- Opened the widget, sent a question, and received the local evidence-summary
  response without making an external provider request.
- Opened conversation history and confirmed a saved conversation appeared.
- Cleared the conversation and confirmed the message list was empty and the
  Clear control became disabled.
- Confirmed Escape closes the widget and focus returns to its launcher.
- At desktop (1280×900), tablet (768×1024), and mobile (390×844) viewports, the
  panel remained within the viewport and the document had no horizontal
  overflow.

Browser tests were not run for all six authenticated roles; the automated
context tests cover role-level retrieval and refusal boundaries. No real
student data or live AI provider credentials were used.

## Covered behavior

The chatbot tests exercise unauthenticated API rejection, owner-only history,
student self-scope, mentor assignments, instructor sections, HoD department
scope, dean aggregate-only access, administrator operational-only context,
intent-specific context selection and local answers, student support-signal
explanations and prioritized guidance, readable academic-record formatting,
missing stored factor/academic data, unauthorized student requests,
pending-alert/intervention retrieval, prompt-injection handling, CSRF, safe
text rendering, empty/oversized messages, request throttling, retry
idempotency, provider timeout/authentication failures, identifier redaction,
and retention.

## Not verified

- Live OpenAI API connectivity, model output quality, billing, or provider-side
  retention. Provider calls were mocked in automated tests; the browser used
  the local fallback.
- Production PostgreSQL/Redis behavior, deployment startup, backups, or
  production-level load/performance.
- Formal institutional approval for sending scoped academic evidence to an
  external provider.
- Application-level encryption of stored conversation text; see
  [`CHATBOT_SECURITY_AUDIT.md`](./CHATBOT_SECURITY_AUDIT.md).
- Detection of every identifier in arbitrary free text, or complete prevention
  of inaccurate model-generated statements.
- Browser behavior in other engines or on physical mobile devices.
