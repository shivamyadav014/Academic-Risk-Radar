# ADR 0004: Periodic alert SLA sweeper

- Status: Accepted
- Date: 2026-11-05

## Context

An individual timer per alert would create large numbers of scheduled
messages, complicate recovery after worker restarts, and make retries harder
to reason about.

## Decision

Run a single periodic Celery Beat task that queries overdue alerts in
batches, locks and transitions eligible records, and emits escalation
notifications. Keep one Beat scheduler per environment.

## Consequences

The sweeper is restart-safe and can recover missed intervals from persisted
`breach_at` and status values. Escalation is bounded by the sweep interval
rather than firing at an exact per-alert second. The transition and
notification operation must remain idempotent under retries.
