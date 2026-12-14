# Risk Model Specification

The score is a transparent early-support index, not a probability, diagnosis,
grade, or disciplinary finding. Larger values mean the observed indicators
may merit a supportive conversation. The active `RiskModelVersion` belongs to
an institution; its weights and thresholds are stored with each resulting
snapshot through the model-version foreign key.

## Input indicators and defaults

The default weights sum to 100%. A version may change these weights, but they
must remain finite and non-negative; available-factor weights are normalized
to their available total for each student. If a source has no observations,
that factor is omitted instead of inventing a value.

| Factor | Default weight | Source and calculation | Risk points before weighting |
| --- | ---: | --- | --- |
| Attendance | 35% | `ingestion.AttendanceRecord.percentage`, averaged over the recent scoring window | `100 - attendance percentage` |
| Assessment | 35% | `AssessmentRecord.score / max_score * 100`, averaged over the recent scoring window | `100 - normalized assessment percentage` |
| Assignment | 20% | Submitted assignments divided by assignments due in the recent scoring window | `100 * (1 - submission rate)` |
| LMS activity | 10% | Sum of `LmsActivity.login_count + resource_views` in the recent scoring window; reference activity is 20 events per month | `100 * (1 - min(events / 20, 1))` |

The normal scoring window is exactly 30 calendar days, including today:
`[today - 29 days, tomorrow)`. Its comparison baseline is the previous,
non-overlapping 30 calendar days: `[today - 59 days, today - 29 days)`.
Intervals are start-inclusive and end-exclusive. Data outside the recent
window is never used as a substitute for missing recent observations.
Available factors retain
their configured weights for coverage calculation and are normalized only
after the minimum coverage rule passes. A model configuration must enable at
least the configured minimum number of factors. Separately, each scored
evaluation must have at least that many available factors with valid recent
observations; this minimum factor count is about available factors, not merely
enabled factors. The evaluation must also meet the minimum configured-weight
coverage, calculated as available weight divided by the total enabled weight.
The provisional, versioned defaults are 3 available factors and 60% weight
coverage. If either evaluation rule fails, the current evaluation is
`Insufficient Data`; it has no score or band, and no alert is generated from
it. These configurable thresholds are implementation settings, not official
P01 requirements.

The score is the sum of each available factor's risk points times its
normalized effective weight, rounded to two decimal places. Factor
explanations record configured and effective weights, factor coverage, source
window, record counts, ranked weighted contribution, and up to five stable
source-record identifiers from the rows used for that factor. These
identifiers let an authorized reviewer follow the explanation to its evidence
without copying raw source data into the alert.

## Bands

Default `RiskModelVersion` thresholds are 35, 55, and 75. Thresholds must
satisfy `0 <= low < watch < elevated < high <= 100`.

| Score | Band | Student-facing framing |
| ---: | --- | --- |
| `< 35` | Low | Current indicators are broadly steady |
| `>= 35 and < 55` | Watch | A little extra support could help |
| `>= 55 and < 75` | Elevated | A supportive check-in may be useful |
| `>= 75` | High | Offer timely, personal support |

These are internal support bands only. Present the band's icon, label, and
accessible color together; never rely on color alone. Do not include bands or
ranked factors in transcript, recruiter, or other non-support exports.

## Weekly signals and personal change

`trends.WeeklySignal` stores institution-scoped weekly aggregates:

| Signal source | Weekly value |
| --- | --- |
| Attendance | Average attendance percentage |
| Assessment | Average `score / max_score * 100` |
| Assignment | Percentage of assignments due that were submitted |
| LMS activity | Average of `(login_count + resource_views) * 5`, capped at 100 |

Trend processing uses a database `Lag` for the preceding weekly observation
and a rolling baseline and population standard deviation computed from prior
values. The provisional versioned weekly minimum is six valid prior weekly
observations; missing weeks are not imputed. A sudden-drop flag requires the
current value to fall by at least the greater of `k` standard deviations or
10% of a positive baseline; `k` is the versioned `sudden_drop_k`, default 3.0.
A sudden drop in the recent four-week window can raise a Low snapshot to Watch.
A separate recent-versus-prior 30-day comparison marks deterioration only
when each non-overlapping window has at least two distinct valid observation
dates for that factor and a positive baseline falls by at least 10%. These
observation counts and thresholds are provisional implementation settings,
not official P01 requirements.

The weekly LMS indicator is deliberately a separate trend normalization from
the 20-events-per-month risk-score reference. Do not interpret one as a
reproduction of the other.

## Persistence and limitations

`scoring.RiskSnapshot` is append-only and preserves every historical row.
Scored evaluations contain a score and band; insufficient-data evaluations
contain neither. Each row stores its evaluation date, model version, source
coverage, trend details, and computation time. Same-day rows can coexist;
normal scoring is idempotent for a student/model/date, while an explicitly
authorized same-day re-score appends a separate row. Historical scores and
audit entries are not rewritten when scoring rules or coverage settings
change. Semester risk attribution remains pending reliable mapping between
snapshots and academic terms; semester academic-performance reporting is
separate.

The rules are deterministic given the source records and model version.
Missing or delayed institutional source data can reduce coverage and make
comparisons incomplete. Staff should review the evidence and speak with the
student; the score is not a substitute for context or professional judgment.
