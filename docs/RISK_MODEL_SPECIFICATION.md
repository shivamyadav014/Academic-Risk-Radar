# Risk Model Specification

The score is a transparent early-support index. It is not a probability,
diagnosis, grade, disciplinary finding, or eligibility decision. Larger scores
mean that observed indicators may merit a supportive conversation.
Factor weights, score thresholds, and detector settings are versioned with the
model.

## Inputs and default weights

| Factor | Weight | Source | Risk points before weighting |
| --- | ---: | --- | --- |
| Attendance | 35% | Recent average `AttendanceRecord.percentage` | `100 - attendance percentage` |
| Assessment | 35% | Recent average of `score / max_score * 100` | `100 - normalized assessment percentage` |
| Assignment | 20% | Submitted assignments divided by assignments due | `100 * (1 - submission rate)` |
| LMS activity | 10% | `login_count + resource_views`; reference is 20 events/month | `100 * (1 - min(events / 20, 1))` |

The current scoring window is the most recent 30 calendar days, including
today: `[today - 29 days, tomorrow)`. Its comparison baseline is the previous,
non-overlapping 30 calendar days: `[today - 59 days, today - 29 days)`.
Data outside the current window is never used as a fallback for missing
recent observations.

A model configuration must enable at least its configured minimum number of
factors. For an individual scored evaluation, that many factors must also be
available from valid recent observations. The minimum factor count applies to
available factors, not just enabled factors. The evaluation must additionally
meet the minimum configured-weight coverage, calculated as available weight
divided by total enabled weight. The provisional, versioned defaults are 3
available factors and 60% weight coverage. These are configurable
implementation settings, not official P01 requirements.

If either evaluation rule fails, the current evaluation is `Insufficient Data`:
it has no score or band, and it does not generate an alert. Available-factor
weights are normalized to their available total only after both coverage
rules pass. Scored evaluations sum each factor's risk points times its
normalized effective weight and round the result to two decimal places.
Factor explanations record configured and effective weights, factor coverage,
source window, record counts, ranked contribution, and up to five stable
source-record identifiers.

## Bands

| Score | Band | Support framing |
| ---: | --- | --- |
| `< 35` | Low | Current indicators are broadly steady |
| `>= 35 and < 55` | Watch | A little extra support could help |
| `>= 55 and < 75` | Elevated | A supportive check-in may be useful |
| `>= 75` | High | Offer timely, personal support |

Default `RiskModelVersion` thresholds are 35, 55, and 75. Thresholds are
versioned by institution and must satisfy
`0 <= low < watch < elevated < high <= 100`. An alert requires at least three
traceable explained factors. This fixed alert-generation guard is separate
from the versioned, configurable scoring minimum.

## Personal trend signals

Weekly signals use source-specific aggregates, a database `Lag` for the
preceding week, and a rolling baseline and population standard deviation from
valid prior weekly observations. The provisional, versioned minimum is six
valid prior observations; missing weeks are not imputed. A sudden-drop signal
requires the current value to fall by at least the greater of `k` standard
deviations or 10% of a positive baseline; `k` defaults to 3.0. A recent
four-week sudden drop can move a Low snapshot to Watch.

A separate recent-versus-prior 30-day comparison marks deterioration only
when each non-overlapping window has at least two distinct valid observation
dates for that factor and a positive baseline falls by at least 10%. The
observation counts and thresholds are provisional, configurable
implementation settings, not official P01 requirements. Insufficient
historical data does not generate a deterioration alert.

The weekly LMS trend normalization is intentionally distinct from the
20-events/month risk-score reference.

## Interpretation and constraints

Missing or delayed source data can reduce coverage and make comparisons
incomplete. Students can see their own factors; authorized staff should review
the evidence and context before offering support. Bands and factors must not
appear in recruiter-facing or transcript exports and must not be used for
discipline or eligibility. Semester risk attribution remains pending reliable
snapshot-to-term mapping; semester academic-performance reporting is separate.

The active implementation details and additional caveats are maintained in
[model-specification.md](./model-specification.md).
