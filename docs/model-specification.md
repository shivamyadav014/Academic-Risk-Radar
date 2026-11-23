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

The normal scoring window is the most recent 30 days. If a factor has no
records in that window, scoring may use its available all-history aggregate;
the snapshot records source coverage and indicates when historical data was
used. Factors with no observations at all do not contribute. The score is the
sum of each available factor's risk points times its normalized weight,
rounded to two decimal places. Factor explanations include the observed
source, field, record count, ranked weighted contribution, and up to five
stable source-record identifiers from the rows used for that factor. These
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
and a six-observation rolling baseline and population standard deviation
computed from the prior values. A sudden-drop flag is set when
`current value < baseline - k * standard deviation`; `k` is the versioned
`sudden_drop_k`, default 3.0. A sudden drop in the recent four-week window can
raise a Low snapshot to Watch. A separate recent-versus-prior 30-day
comparison marks meaningful deterioration when a positive baseline falls by
at least 10%.

The weekly LMS indicator is deliberately a separate trend normalization from
the 20-events-per-month risk-score reference. Do not interpret one as a
reproduction of the other.

## Persistence and limitations

`scoring.RiskSnapshot` is append-only and unique per student, model version,
and score date. It stores the score, band, ranked factor evidence, source
coverage, trend details, and computation time. Recomputing a cohort is
scheduled work and can be retried; a scoring run key and the uniqueness
constraint prevent duplicate daily snapshots.

The rules are deterministic given the source records and model version.
Missing or delayed institutional source data can reduce coverage and make
comparisons incomplete. Staff should review the evidence and speak with the
student; the score is not a substitute for context or professional judgment.
