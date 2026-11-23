# Performance and Load Testing

## Current design

- Cohort scoring groups source records by student and uses ORM aggregates
  rather than querying each student's records individually.
- Weekly signals use grouped aggregates, database `Window` functions, `Lag`,
  and bounded bulk upserts.
- Scoring and imports run as Celery work. Snapshot writes and updates are
  batched; retry safety comes from run keys and database uniqueness.
- Dashboard and API responses are institution/role scoped. Use
  `select_related`, `prefetch_related`, and the existing aggregate services
  before adding any list/detail query path.
- The test suite includes query-count and role-isolation regression coverage.

These design choices are not a benchmark. The 30,000-student cohort in 30
minutes, dashboards under three seconds, 2,000 sustained/5,000 peak users,
99.5% academic-hours availability, and 2.5-second LCP objectives are not
certified by the current local test environment. See
[`known-limitations.md`](./known-limitations.md).

## Representative Locust run

Install development dependencies and use a dedicated, non-production student
account. Run only against an approved staging environment:

```powershell
python -m pip install -r requirements-dev.txt
$env:LOADTEST_STUDENT_USERNAME = "loadtest-student"
$env:LOADTEST_STUDENT_PASSWORD = "use-a-dedicated-test-secret"
New-Item -ItemType Directory -Force perf/results | Out-Null
locust -f perf/locustfile.py --host https://staging.example.edu --headless `
  --users 2000 --spawn-rate 50 --run-time 30m --csv perf/results/staging
```

Do not place real credentials in shell history or the Locust CSV output.
Capture database CPU/IO, query latency, connection saturation, Redis memory,
queue depth, task duration/retries, web error rate, throughput, and latency
percentiles alongside the Locust report. Test with representative tenant
data, PostgreSQL, Redis, worker counts, and production-equivalent resource
limits. Browser LCP and availability need separate browser and uptime
measurement.

## Before increasing scale

1. Establish a production-like baseline and record commit, dataset shape,
   service sizing, and test duration.
2. Verify query counts and inspect slow-query plans before scaling workers.
3. Check that Celery retries do not duplicate snapshots, notifications, or
   audit actions.
4. Repeat the run after material schema, scoring, or query changes and retain
   comparable results.
