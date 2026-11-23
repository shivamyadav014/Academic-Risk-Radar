# ADR 0002: Transparent rules engine instead of predictive ML

- Status: Accepted
- Date: 2026-11-05

## Context

An early-support platform needs explanations students and staff can inspect.
Institutional records may be sparse, delayed, or uneven across data sources.

## Decision

Use a deterministic weighted rules engine with versioned thresholds and
source-backed ranked factors. Do not use scikit-learn or an opaque predictive
model for the support band.

## Consequences

The same source values and model version produce a reproducible result, and
factor definitions can be reviewed and versioned. The score is not a
probability or causal conclusion; source coverage and student context must be
considered. Threshold or weight changes require governance review and audit.
