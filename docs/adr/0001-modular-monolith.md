# ADR 0001: Modular Django monolith

- Status: Accepted
- Date: 2026-11-05

## Context

The product needs clear ownership of student profiles, ingestion, scoring,
trends, alerts, interventions, and governance while remaining straightforward
to operate for an institutional team.

## Decision

Keep one deployable Django application with domain-focused apps. Each model
has one owning app; cross-app relationships use string model labels. Business
operations belong in owning-app services, and background work belongs in
Celery tasks. The scoring engine remains framework-independent.

## Consequences

The system can share transactions and tenant policy without operating a
network of services. App boundaries are enforced by imports and service APIs
rather than network contracts. If scaling later requires process separation,
define stable message contracts before extracting a service.
