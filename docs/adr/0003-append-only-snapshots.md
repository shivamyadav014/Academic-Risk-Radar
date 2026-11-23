# ADR 0003: Append-only risk snapshots

- Status: Accepted
- Date: 2026-11-05

## Context

Support decisions may need to be understood against the evidence and model
that existed when a score was produced. Updating an old result in place would
erase that history.

## Decision

Persist each result as an append-only `RiskSnapshot` tied to a student, model
version, and score date. Enforce uniqueness for that combination and prevent
instance and queryset updates.

## Consequences

Historical results preserve their scoring version and evidence. Reprocessing
must be idempotent and explicit; source retention and deletion policies must
account for linked snapshots. Snapshots are not a substitute for the
separately immutable privileged-action audit log.
