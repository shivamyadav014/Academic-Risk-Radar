# P01 repository traceability

Source of truth: [`p01-spec.md`](./p01-spec.md). This is a repository inspection,
not a claim of production acceptance. “Done” means implementation and a relevant
automated test or captured execution evidence were found. “Partial” means an
implementation exists but an explicit scope, provider, test, or scale condition
is missing. “Missing” means no implementation/evidence was found.

## Performance evidence

The largest cohort actually scored in this review was **300 students** in an
isolated, fresh SQLite database. After seeding, the seed-created notifications,
alerts, and snapshots were cleared in that disposable database so the benchmark
could not count existing same-day snapshots as new work. `benchmark_scoring`
then reported:

```text
status=completed run_id=1 scored=300 skipped=0 alerts=15 elapsed_seconds=6.791
```

The earlier `docs/build-log.md` measurement (`scored=0, skipped=300,
elapsed_seconds=0.019`) was a no-op, not throughput evidence. The 300-student
clean run is a local SQLite result, not a 30,000-student/PostgreSQL/Celery
production-equivalent benchmark; it cannot establish the 30-minute target.

On that same 300-student SQLite dataset, Django test-client GETs returned:

| Request | Result | Elapsed |
|---|---:|---:|
| Student `/dashboard/` | HTTP 200 | 0.9029 s |
| HoD `/dashboard/` | HTTP 200 | 0.0473 s |
| HoD `/analytics/` | HTTP 200 | 0.0337 s |

These are local request-render timings, not browser LCP or an instrumented
department-scale deployment benchmark. The Dean test-client requests redirected
to the MFA challenge (HTTP 302), so they are not dashboard timing evidence.
Neither performance acceptance criterion is certified at its specified scale.

## Objectives

| P01 item | Status | Implementation evidence | Test/evidence |
|---|---|---|---|
| Ingest and normalize attendance, marks, assignments, and LMS activity | Partial | `ingestion/services.py` adapters and CSV/Excel import; `riskapp/integrations/moodle.py` | `ImportServiceTests.test_source_adapters_import_valid_rows_and_quarantine_bad_rows`; `ImportServiceTests.test_reimporting_the_same_invalid_row_does_not_duplicate_quarantine`; live institutional source setup not tested |
| Produce a band with explicit, ranked factors | Done | `scoring/engine.py`; `riskapp/services.py`; student detail and alert drawer in `riskapp/views.py` | `test_factor_contributions_are_ranked_highest_first`; `test_scoring_creates_explained_high_snapshot_and_alert`; `test_mentor_student_detail_traces_ranked_factors_to_source_records` |
| Detect change against the student's own rolling baseline | Done | `trends/services.py`; `docs/model-specification.md` | `test_rolling_window_lag_and_sudden_drop_use_expected_values`; `test_strong_indicators_produce_low_risk_and_detects_personal_drop` |
| Route alerts to mentors with acknowledgement SLA | Done | `alerts/services.py`; `riskapp/tasks.py`; `riskapp/views.py` | `test_mentor_inbox_shows_seeded_deterioration_alerts`; `test_overdue_alert_escalation_notifies_department_head_in_app_and_email` |
| Record interventions and follow-up outcomes | Done | `interventions/models.py`, `interventions/services.py`; intervention views in `riskapp/views.py` | `test_mentor_can_log_intervention_and_follow_up`; `test_due_follow_up_creates_in_app_reminder`; `test_intervention_effectiveness_uses_band_improvement_not_score_reduction` |
| Provide course, department, and institution analytics/effectiveness | Partial | `riskapp/views.py`, `dashboards/services.py`, `riskapp/templates/riskapp/analytics.html` | `test_analytics_filters_and_exports_only_the_role_scoped_results`; no browser/performance test at department scale |
| Keep a complete audit trail of model changes, alerts, and actions | Partial | `governance/models.py`; `riskapp/services.py`; `riskapp/views.py` | `test_audit_entries_cannot_be_updated_or_deleted`; `test_queryset_update_and_delete_are_rejected`; no single test proves every privileged action is audited |

## Governance statement

| Requirement | Status | Implementation evidence | Test |
|---|---|---|---|
| Students can view their own band and contributing factors | Done | Student detail/dashboard in `riskapp/views.py`; band partial and centralized copy in `riskapp/templates/riskapp/partials/band_badge.html` and `riskapp/ui_copy.py` | `test_student_dashboard_shows_explainable_self_scoped_activity` |
| Risk bands/factors are blocked from recruiters and transcripts, not used as eligibility filters | Partial | `riskapp/views.py` guards role access to detail, analytics, and exports; no transcript-generation route or eligibility integration was found | `test_recruiter_cannot_access_student_or_cohort_risk_data`; no transcript/eligibility integration test |
| Student-facing copy and band colors are client-tested | Partial | `riskapp/ui_copy.py`; `riskapp/static/riskapp/css/components.css` | `test_band_badge_has_text_and_icon`; no client color/copy acceptance test |

## Section 5 — Modules M1–M8

| Module | Status | Implementation evidence | Test/evidence |
|---|---|---|---|
| M1 Data Ingestion & Normalisation | Partial | `ingestion/services.py`, `ingestion/tasks.py`, `ingestion/models.py`; `riskapp/integrations/moodle.py`; `ingestion/management/commands/import_sample.py` | `test_source_adapters_import_valid_rows_and_quarantine_bad_rows`; `test_excel_import_uses_source_adapter_and_accepts_excel_dates`; `test_import_sample_imports_all_sources_and_quarantines_fixture_errors`; live SIS/ERP sync is not configured |
| M2 Student Academic Profile | Done | `profiles/models.py`, `profiles/services.py`; `riskapp/views.py` student detail/dashboard | `test_student_profile_shows_academic_sources_and_risk_history`; `test_student_dashboard_shows_explainable_self_scoped_activity` |
| M3 Risk Model & Scoring Engine | Done | `scoring/engine.py`, `scoring/services.py`, `scoring/tasks.py`, `scoring/models.py` | `test_factor_contributions_are_ranked_highest_first`; `test_scoring_creates_explained_high_snapshot_and_alert`; clean 300-student benchmark above |
| M4 Trend & Anomaly Detection | Done | `trends/services.py`, `trends/models.py` | `test_rolling_window_lag_and_sudden_drop_use_expected_values`; `test_signal_refresh_and_window_query_counts_do_not_grow_per_student` |
| M5 Alert Routing & Mentor Inbox | Done | `alerts/services.py`, `alerts/models.py`; inbox/drawer/acknowledgement/escalation in `riskapp/views.py` and `riskapp/tasks.py` | `test_mentor_inbox_filters_by_status_band_review_state_and_student`; `test_mentor_can_acknowledge_only_assigned_alert`; `test_overdue_alert_escalation_notifies_department_head_in_app_and_email` |
| M6 Intervention & Outcome Tracking | Done | `interventions/models.py`, `interventions/services.py`; follow-up task in `riskapp/tasks.py` | `test_mentor_can_log_intervention_and_follow_up`; `test_due_follow_up_creates_in_app_reminder`; `test_intervention_effectiveness_uses_band_improvement_not_score_reduction` |
| M7 Dashboards & Reporting | Partial | `riskapp/views.py`, `dashboards/services.py`, `riskapp/templates/riskapp/analytics.html` | `test_dashboard_renders_role_scoped_overview`; `test_hod_dashboard_contains_only_department_students`; `test_dean_dashboard_uses_institution_aggregates_without_names`; measured only at the local 300-student scale above |
| M8 Configuration & Audit | Done | `scoring/models.py`; model-version and audit views in `riskapp/views.py`; `governance/models.py` | `test_admin_workbench_and_model_version_actions`; `test_model_preview_aggregates_without_writing_and_matches_pure_engine`; `test_audit_entries_cannot_be_updated_or_deleted` |

## Section 4 — Key features

| Feature | Status | Implementation evidence | Test |
|---|---|---|---|
| Unified student academic profile | Done | `profiles/models.py`; `riskapp/views.py` | `test_student_profile_shows_academic_sources_and_risk_history` |
| Configurable model with versioned weights and thresholds | Done | `scoring/models.py`; `/model-versions/` (`riskapp/views.py`) | `test_admin_workbench_and_model_version_actions` |
| Factor attribution on every alert | Done | `riskapp/services.py`; `alerts/services.py`; `scoring/models.py` | `test_scoring_creates_explained_high_snapshot_and_alert`; `test_scoring_does_not_create_alert_with_fewer_than_three_traceable_factors` |
| Sudden-drop and trend detection | Done | `trends/services.py`; `riskapp/services.py` | `test_rolling_window_lag_and_sudden_drop_use_expected_values`; `test_sudden_drop_moves_low_score_to_watch_and_creates_alert` |
| Mentor inbox with acknowledgement SLA | Done | `/alerts/`; `riskapp/views.py`, `alerts/models.py` | `test_mentor_inbox_filters_alerts_by_time_remaining`; `test_mentor_can_acknowledge_only_assigned_alert` |
| Intervention logging and outcome follow-up | Done | `interventions/models.py`; `/student/<id>/intervene/` and follow-up route | `test_mentor_can_log_intervention_and_follow_up`; `test_intervention_effectiveness_uses_band_improvement_not_score_reduction` |
| Cohort and department dashboards | Done | `/dashboard/`, `/analytics/`; `riskapp/templates/riskapp/analytics.html` | `test_hod_dashboard_contains_only_department_students`; `test_instructor_dashboard_lists_assigned_sections` |
| Mentoring-effectiveness reporting | Done | `riskapp/views.py`; analytics template | `test_intervention_effectiveness_uses_band_improvement_not_score_reduction` |
| Full audit log | Partial | `/audit-log/`; `governance/models.py`, `riskapp/views.py` | `test_audit_entries_cannot_be_updated_or_deleted`; `test_audit_log_filters_are_applied_to_the_export`; exhaustive action coverage has no single test |
| Scheduled recomputation with manual trigger | Done | Celery Beat in `academic_risk_radar/settings.py`; `scoring/tasks.py`; admin recompute action in `riskapp/views.py` | `test_score_cohort_task_runs_and_returns_tenant_progress`; `test_admin_can_queue_cohort_recomputation` |

## Sections 7–8 — Technical rules, models, and API

### Technical rules

| Requirement | Status | Implementation evidence | Test |
|---|---|---|---|
| Celery and Beat nightly scoring | Done | `academic_risk_radar/celery.py`; Beat schedule in `academic_risk_radar/settings.py`; `scoring/tasks.py` | `test_score_cohort_task_runs_and_returns_tenant_progress` |
| Chart.js dashboards | Done | `riskapp/templates/riskapp/base.html`; `riskapp/templates/riskapp/analytics.html`; `riskapp/templates/riskapp/partials/chart_card.html` | `test_chart_card_exposes_json_data_and_accessible_table` |
| pandas import validation | Done | `ingestion/services.py` | `test_source_adapters_import_valid_rows_and_quarantine_bad_rows` |
| Pure Python engine with no Django imports; no scikit-learn | Done | `scoring/engine.py`; `requirements.txt` | `scoring/test_engine.py` unit tests; no Django dependency in engine |
| ORM aggregate and window-function trends | Done | `trends/services.py` | `test_rolling_window_lag_and_sudden_drop_use_expected_values`; `test_signal_refresh_and_window_query_counts_do_not_grow_per_student` |
| Batched bulk creation and no per-student query growth | Done | `ingestion/services.py`, `scoring/services.py`, `trends/services.py` | `test_signal_refresh_and_window_query_counts_do_not_grow_per_student`; `test_scoring_query_count_is_constant_as_cohort_grows` |
| Quarantine malformed source rows instead of dropping them; deduplicate identical pending rows | Done | `ingestion/models.py`, `ingestion/services.py` | `test_source_adapters_import_valid_rows_and_quarantine_bad_rows`; `test_reimporting_the_same_invalid_row_does_not_duplicate_quarantine`; `test_quarantined_row_can_be_corrected_and_is_audited` |
| Scoring is isolated from request process | Done | `scoring/tasks.py`; worker service in `docker-compose.yml` | build-log Docker worker/Beat smoke test; `test_score_cohort_task_runs_and_returns_tenant_progress` |
| Idempotent 30,000+ scoring under 30 minutes | Missing | `scoring/management/commands/benchmark_scoring.py` measures a requested cohort; no 30,000-student result exists | Clean benchmark evidence is 300 scored in 6.791 s on local SQLite, not proof at target scale |
| Department dashboards under 3 seconds | Partial | role-scoped dashboard/analytics views in `riskapp/views.py` | Local 300-student test-client timings are recorded above; no department-scale load/browser measurement |
| Student risk and raw marks access explicitly denied by role | Done | `governance/permissions.py`; `riskapp/views.py` | `test_sysadmin_and_other_institution_cannot_open_student_risk_page`; `test_admin_cannot_view_raw_marks`; `test_recruiter_cannot_access_student_or_cohort_risk_data` |
| Role-scoped routing, factor visuals, supportive language | Partial | `governance/permissions.py`; `riskapp/templates/riskapp/partials/band_badge.html`; `riskapp/ui_copy.py` | `test_band_badge_has_text_and_icon`; `test_student_dashboard_shows_explainable_self_scoped_activity`; client copy/color acceptance has no test |

### Data models

| Spec model | Status | Model evidence | Test |
|---|---|---|---|
| Student | Done | `profiles/models.py` — `Student` | `test_student_profile_shows_academic_sources_and_risk_history` |
| Enrolment | Done | `profiles/models.py` — `Enrolment`; System Administrator create/edit workflow in `riskapp/views.py` | `test_admin_can_create_and_update_student_enrolments`; `test_admin_cannot_create_duplicate_student_course_term_enrolment`; `test_admin_enrolment_form_rejects_invalid_student_id_and_mismatched_section`; `test_admin_cannot_view_or_edit_foreign_institution_enrolment`; `test_only_system_administrator_can_access_enrolment_management`; `test_student_academic_profile_shows_only_own_enrolments` |
| Course | Done | `profiles/models.py` — `Course` | `test_instructor_detail_and_analytics_exclude_unassigned_course_data` |
| Section | Done | `profiles/models.py` — `Section` | `test_instructor_dashboard_lists_assigned_sections` |
| AttendanceRecord | Done | `ingestion/models.py` — `AttendanceRecord` | `test_csv_import_processes_valid_rows_and_quarantines_bad_rows` |
| AssessmentRecord | Done | `ingestion/models.py` — `AssessmentRecord` | `test_csv_import_accepts_assessment_assignment_and_lms_records` |
| AssignmentSubmission | Done | `ingestion/models.py` — `AssignmentSubmission` | `test_csv_import_accepts_assessment_assignment_and_lms_records` |
| LmsActivity | Done | `ingestion/models.py` — `LmsActivity` | `test_csv_import_accepts_assessment_assignment_and_lms_records` |
| RiskSnapshot (append-only time series, indexed by student/computed time) | Done | `scoring/models.py` — `RiskSnapshot`, composite index on `student` and `-computed_at`; ordinary deletes/cascades are blocked | `test_risk_snapshots_reject_instance_and_queryset_updates_and_deletes`; `test_scoring_creates_explained_high_snapshot_and_alert` |
| RiskModelVersion | Done | `scoring/models.py` — `RiskModelVersion` | `test_admin_workbench_and_model_version_actions`; `test_model_preview_aggregates_without_writing_and_matches_pure_engine` |
| Alert | Done | `alerts/models.py` — `Alert` | `test_mentor_inbox_shows_seeded_deterioration_alerts`; `test_mentor_can_acknowledge_only_assigned_alert` |
| Intervention | Done | `interventions/models.py` — `Intervention` | `test_mentor_can_log_intervention_and_follow_up` |
| MentorAssignment | Done | `profiles/models.py` — `MentorAssignment` | `test_admin_can_assign_and_clear_a_students_primary_mentor`; `test_instructor_mentor_and_hod_queryset_scopes` |
| AuditEntry (immutable) | Done | `governance/models.py` — `AuditEntry` | `test_audit_entries_cannot_be_updated_or_deleted`; `test_queryset_update_and_delete_are_rejected` |
| Supporting quarantine/import records | Done | `ingestion/models.py` — `QuarantinedRecord`, `DataImportLog` | `test_source_adapters_import_valid_rows_and_quarantine_bad_rows`; `test_connector_health_is_aggregated_and_institution_scoped` |

### API list

| Spec API | Status | Implemented URL/evidence | Test |
|---|---|---|---|
| `/api/v1/students/:id/risk` | Done | `/api/v1/students/<int:student_id>/risk/` in `riskapp/urls.py`; `api_student_risk` scopes through `visible_students()` | `test_student_risk_api_is_scoped_to_own_record`; `test_recruiter_cannot_access_student_or_cohort_risk_data`; `test_admin_cannot_view_raw_marks` |
| `/api/v1/alerts` | Done | `/api/v1/alerts/`; paginated `api_alerts` in `riskapp/views.py` | `test_alert_api_is_paginated_and_rejects_bad_pagination`; `test_mentor_can_acknowledge_alert_through_api` |
| `/api/v1/interventions` | Done | `/api/v1/interventions/`; GET paginates and POST authorizes assigned mentees | `test_mentor_can_create_intervention_through_api`; `test_intervention_api_rejects_invalid_json_and_unassigned_student` |
| `/api/v1/analytics/*` | Partial | `/api/v1/analytics/risk-distribution/` and `/api/v1/analytics/trends/` are paginated and role-filtered in `riskapp/urls.py` and `riskapp/views.py`; the trend endpoint returns daily band counts with a bounded 90-day range | `test_analytics_filters_and_exports_only_the_role_scoped_results`; `test_trend_api_is_paginated_and_scoped_to_hod_department`; `test_trend_api_rejects_invalid_date_ranges_and_student_cohort_access`; course/programme and mentoring-outcome API resources remain unimplemented |
| `/api/v1/admin/model-versions` | Done | `/api/v1/admin/model-versions/` in `riskapp/urls.py` | `test_admin_workbench_and_model_version_actions`; no dedicated test for this JSON endpoint |

Unauthenticated API requests return JSON 401, and authenticated role/scope
denials return JSON 403. Public `/api/docs/` and `/api/schema/` are tested in
`test_api_documentation_and_openapi_schema_are_public` and
`test_unauthenticated_api_requests_return_json_401`.

## Section 6 — Roles

| Role requirement | Status | Evidence | Test |
|---|---|---|---|
| Student sees own profile/risk/factors/actions only | Done | `governance/permissions.py`; `riskapp/views.py` | `test_student_dashboard_and_directory_are_scoped_to_their_record`; `test_student_queryset_contains_only_the_authenticated_student` |
| Course Instructor limited to own sections | Done | `governance/permissions.py`; `profiles/services.py` | `test_instructor_dashboard_lists_assigned_sections`; `test_instructor_mentor_and_hod_queryset_scopes` |
| Faculty Mentor limited to assigned mentees and may intervene | Done | `governance/permissions.py`; `interventions/services.py` | `test_mentor_cannot_access_unassigned_student_record`; `test_mentor_can_log_intervention_and_follow_up` |
| HoD limited to own department | Done | `governance/permissions.py` | `test_hod_dashboard_contains_only_department_students`; `test_instructor_mentor_and_hod_queryset_scopes` |
| Dean gets institution aggregates and read-only individual detail | Partial | `riskapp/views.py`; `riskapp/templates/riskapp/analytics.html` | `test_dean_dashboard_uses_institution_aggregates_without_names`; no direct test covering all individual-detail read-only paths |
| SysAdmin can configure but cannot see individual assessment data | Done | `governance/permissions.py`; admin views in `riskapp/views.py` | `test_admin_cannot_view_raw_marks`; `test_command_palette_never_searches_individuals_for_sysadmin`; `test_dean_scope_and_sysadmin_raw_marks_are_tenant_restricted` |

## Section 9 — Admin dashboard

| Admin item | Status | Evidence | Test |
|---|---|---|---|
| Model versions, effective dates, rollback | Done | `/model-versions/`; `scoring/models.py`; `riskapp/templates/riskapp/model_versions.html` | `test_admin_workbench_and_model_version_actions` (includes activating a prior version) |
| Weight/threshold editor and preview of students changing band | Done | `_model_preview` and `model_versions` in `riskapp/views.py` | `test_model_preview_aggregates_without_writing_and_matches_pure_engine` |
| Connector health and last sync | Partial | `connector_health` in `ingestion/services.py`; `/data-imports/` | `test_connector_health_is_aggregated_and_institution_scoped`; no live connector-uptime/provider test |
| Alert volume and acknowledgement SLA compliance on admin dashboard | Done | Institution-scoped alert volume, acknowledged count, overdue count, and on-time SLA rate in `riskapp/views.py` and `riskapp/templates/riskapp/admin_dashboard.html` | `test_admin_dashboard_reports_institution_scoped_alert_sla_metrics` |
| User and role administration | Done | `/admin-users/`; `riskapp/views.py` | `test_admin_can_update_institution_account_role`; `test_admin_account_management_rejects_invalid_and_foreign_student_links` |
| Filterable audit log and export | Done | `/audit-log/`, `/audit-log/export.csv`, `/audit-log/export.pdf` | `test_audit_log_filters_are_applied_to_the_export`; `test_audit_entries_cannot_be_updated_or_deleted` |

## Section 10 — Reporting and analytics

| Reporting item | Status | Evidence | Test |
|---|---|---|---|
| Risk distribution by course | Done | `riskapp/views.py`; `riskapp/templates/riskapp/analytics.html` | `test_analytics_filters_and_exports_only_the_role_scoped_results` |
| Risk distribution by programme | Done | Analytics template includes programme distribution | `test_analytics_filters_and_exports_only_the_role_scoped_results` |
| Risk distribution by semester | Pending | Semester-based risk attribution is omitted until snapshots have reliable academic-term mapping; semester academic-performance reporting remains separate | No semester risk attribution is currently exposed |
| Risk distribution by department | Done | Analytics template includes department distribution | `test_hod_dashboard_contains_only_department_students` |
| Trend over time | Partial | `trends/services.py`; dashboard analytics views | `test_rolling_window_lag_and_sudden_drop_use_expected_values`; no dashboard-specific time-series response test |
| Mentor response time and closure rate | Done | `riskapp/views.py`; `riskapp/templates/riskapp/analytics.html` | `test_mentor_inbox_filters_alerts_by_time_remaining`; `test_analytics_filters_and_exports_only_the_role_scoped_results` |
| Intervention outcome analysis | Done | `riskapp/views.py`; `dashboards/services.py` | `test_intervention_effectiveness_uses_band_improvement_not_score_reduction` |
| False-positive review queue | Partial | Alert flag/filter in `riskapp/views.py`; `/alerts/` | `test_mentor_inbox_filters_by_status_band_review_state_and_student`; no dedicated test of flagging and subsequent queue review |
| CSV and PDF exports | Done | `/analytics/export.csv`, `/analytics/export.pdf`; `_pdf_download` in `riskapp/views.py` | `test_analytics_filters_and_exports_only_the_role_scoped_results`; `test_pdf_report_download_returns_a_pdf` |
| Scheduled HoD email report | Partial | `send_scheduled_department_reports` sends current risk-band counts scoped to each HoD's institution and department; weekly Beat entry in `academic_risk_radar/settings.py` | `test_scheduled_department_reports_include_only_latest_department_aggregates`; real SMTP/provider delivery remains unverified |

## Section 11 — Notifications

| Notification requirement | Status | Evidence | Test |
|---|---|---|---|
| In-app inbox | Done | `riskapp/models.py`; `/notifications/` | `test_notification_inbox_shows_only_the_current_users_messages`; `test_notification_dropdown_returns_only_the_signed_in_users_items` |
| Transactional email | Partial | `riskapp/tasks.py` uses Django `send_mail`; provider settings in `academic_risk_radar/settings.py` | `test_overdue_alert_escalation_notifies_department_head_in_app_and_email`; SMTP/provider delivery is not configured or verified |
| Optional SMS for high severity only | Missing | `NotificationPreference.sms_high_severity` is only a preference field; no SMS sender found | no test |
| Per-user digest preferences | Partial | `NotificationPreference` and digest handling in `riskapp/models.py`, `riskapp/tasks.py` | no direct test of daily/weekly digest delivery |
| Mentor-to-HoD-to-Dean escalation when a case remains unacknowledged | Done | `escalate_overdue_alerts`, `escalate_unacknowledged_hod_cases`, and the 15-minute Beat schedules; HoD acknowledgement action in `riskapp/inbox.py` | `test_overdue_alert_escalation_notifies_department_head_in_app_and_email`; `test_unacknowledged_flag_is_escalated_to_hod_after_configured_hours`; `test_hod_acknowledgement_prevents_escalation_to_dean` |
| Administrator-editable notification templates | Partial | `/admin-notifications/`; `NotificationTemplate` in `riskapp/models.py`; `riskapp/tasks.py` renders alert template | `test_admin_can_create_and_edit_tenant_notification_templates`; only alert templates are supported, not escalation/reminder templates |

## Section 12 — Integrations

| Integration requirement | Status | Evidence | Test |
|---|---|---|---|
| University ERP/SIS, read-only | Partial | Institution-scoped import adapters and CSV examples in `ingestion/services.py`; no live ERP/SIS connector | `test_source_adapters_import_valid_rows_and_quarantine_bad_rows`; live SIS connectivity not tested |
| LMS (Moodle, Canvas, or institutional) | Partial | Moodle adapter at `riskapp/integrations/moodle.py`; LMS CSV/Excel adapter at `ingestion/services.py` | `MoodleClientTests.test_posts_token_in_body_and_rejects_moodle_error_payload`; `MoodleImportTests.test_activity_import_is_idempotent_and_quarantines_bad_rows`; no Canvas adapter |
| Transactional email provider | Partial | Django mail backend settings and `riskapp/tasks.py` | `test_overdue_alert_escalation_notifies_department_head_in_app_and_email`; real provider credentials/delivery absent |
| SSO/LDAP | Partial | OIDC login/callback in `riskapp/oidc_views.py`; no LDAP implementation | `test_oidc.py` tests; LDAP is not configured (`docs/known-limitations.md`) |
| Adapter interface and working file fallback | Done | `ImportAdapter` protocol and four source adapters in `ingestion/services.py`; CSV/Excel readers | `test_source_adapters_import_valid_rows_and_quarantine_bad_rows`; `test_excel_import_uses_source_adapter_and_accepts_excel_dates` |
| Continues safely when a source is unavailable | Partial | Import batches retain failed/quarantined records; Moodle errors are explicit | `test_malformed_and_missing_header_files_are_failed_audited_batches`; `MoodleClientTests.test_posts_token_in_body_and_rejects_moodle_error_payload`; no multi-source outage/continuity test |

## Section 15 — Testing journeys

| Journey/criterion | Status | Test evidence |
|---|---|---|
| Student views their own risk | Done | `test_student_dashboard_shows_explainable_self_scoped_activity` |
| Mentor receives, acknowledges, and closes alert | Partial | `test_mentor_inbox_shows_seeded_deterioration_alerts`; `test_mentor_can_acknowledge_only_assigned_alert`; `test_mentor_can_bulk_resolve_only_selected_owned_alerts`; no browser E2E journey |
| HoD runs department report | Partial | `test_hod_dashboard_contains_only_department_students`; `test_analytics_filters_and_exports_only_the_role_scoped_results`; no browser E2E journey |
| Admin changes a weight and previews changes | Done | `test_admin_workbench_and_model_version_actions`; `test_model_preview_aggregates_without_writing_and_matches_pure_engine` |
| Student is denied another student's record | Done | `test_student_dashboard_and_directory_are_scoped_to_their_record`; `test_student_queryset_contains_only_the_authenticated_student` |
| Same inputs/model version reproduce same bands | Partial | `scoring/engine.py` is a deterministic pure function | `test_factor_contributions_are_ranked_highest_first`; no explicit repeated-input reproducibility test |

## Section 16 — Deployment

| Deployment requirement | Status | Evidence | Test/evidence |
|---|---|---|---|
| Celery workers run separately from Gunicorn/web | Done | `docker-compose.yml`; `Dockerfile` | `docs/build-log.md` records isolated Compose web/worker smoke test |
| Celery Beat has a single replica | Done | `docker-compose.yml` declares one `beat` service; `docs/operations-runbook.md` says run one scheduler | `docs/build-log.md` records isolated Beat startup; no automated replica-count test |

## Section 17 — Documentation

| Documentation requirement | Status | Evidence | Test |
|---|---|---|---|
| Document each factor, weight, source field, and exact band definition | Done | `docs/model-specification.md` | no test |

## Section 22 — Acceptance criteria

| # | Acceptance criterion | Status | Implementation evidence | Test/evidence |
|---:|---|---|---|---|
| 1 | Ingests all four sources and quarantines malformed rows without failing the batch | Done | `ingestion/services.py`; `QuarantinedRecord` in `ingestion/models.py` | `test_source_adapters_import_valid_rows_and_quarantine_bad_rows`; `test_import_sample_imports_all_sources_and_quarantines_fixture_errors` |
| 2 | Nightly scoring completes for 30,000 students in under 30 minutes | Missing | `scoring/tasks.py`; `scoring/management/commands/benchmark_scoring.py` | Clean local benchmark: 300 scored, 0 skipped, 6.791 s on SQLite; no 30,000-student result |
| 3 | Every alert displays at least three ranked factors traceable to source records | Done | Scoring only creates evidence-backed alerts; mentor drawer links factors to source records | `test_scoring_does_not_create_alert_with_fewer_than_three_traceable_factors`; `test_mentor_student_detail_traces_ranked_factors_to_source_records` |
| 4 | Mentor acknowledgement SLA escalates to HoD, then to Dean if HoD does not acknowledge | Done | `alerts/models.py`; `riskapp/tasks.py`; HoD acknowledgement in `riskapp/inbox.py`; Beat schedule | `test_mentor_can_acknowledge_only_assigned_alert`; `test_overdue_alert_escalation_notifies_department_head_in_app_and_email`; `test_unacknowledged_flag_is_escalated_to_hod_after_configured_hours`; `test_hod_acknowledgement_prevents_escalation_to_dean` |
| 5 | Role isolation proven, including negative cases | Done | `governance/permissions.py`; role-scoped `riskapp/views.py` | `test_missing_role_group_denies_protected_view_and_queryset`; `test_student_queryset_contains_only_the_authenticated_student`; `test_admin_cannot_view_raw_marks`; `test_sysadmin_and_other_institution_cannot_open_student_risk_page` |
| 6 | Dashboards render under 3 seconds at department scale | Partial | Role-scoped dashboard and analytics pages exist | At 300 SQLite students, Student dashboard 0.9029 s, HoD dashboard 0.0473 s, HoD analytics 0.0337 s via Django test client; department scale is unmeasured |
| 7 | Weights change without code deploy, with history and rollback | Done | `/model-versions/`; `RiskModelVersion`; activation by selecting an existing version | `test_admin_workbench_and_model_version_actions`; `test_model_preview_aggregates_without_writing_and_matches_pure_engine` |
| 8 | Full audit trail is exportable | Done | Immutable `governance.AuditEntry`; `/audit-log/export.csv`, `/audit-log/export.pdf` | `test_audit_entries_cannot_be_updated_or_deleted`; `test_audit_log_filters_are_applied_to_the_export` |
| 9 | CES non-functional baseline is met and evidenced by load-test report | Missing | `perf/locustfile.py` is available; no CES definition or load-test report found | no test/report; `docs/known-limitations.md` says load targets are not certified |

## Prioritized Partial/Missing work

1. **P0 — Scale evidence:** run the 30,000-student scoring and department dashboard targets on representative PostgreSQL/Redis/Celery sizing; retain a repeatable, instrumented load report. The only clean score run here was 300 SQLite students.
2. **P0 — Define and evidence CES:** the supplied spec does not define “CES”; establish the intended baseline and produce its load-test report before marking acceptance criterion 9 complete.
3. **P1 — Complete integrations:** configure/test a live read-only SIS/ERP, select and validate LMS coverage (Moodle live setup or Canvas/institutional adapter), and establish real email delivery; LDAP has no implementation.
4. **P1 — Finish notifications:** implement high-severity SMS delivery if required, test daily/weekly digest sending, and support editable escalation/reminder templates.
5. **P1 — Complete API surface/tests:** add course/programme and mentoring-outcome analytics resources if required by API consumers; add a direct test for the JSON model-version endpoint.
6. **P1 — Verify report operations:** add tests for false-positive flag-to-review workflow, provider failure handling, and exported audit completeness; verify scheduled report delivery with the configured provider.
7. **P2 — Admin and role coverage:** complete Dean read-only individual-detail coverage; add browser-level end-to-end journeys and client validation of student-facing wording/color.
