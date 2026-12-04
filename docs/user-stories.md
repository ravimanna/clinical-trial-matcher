## Overview
The **Bi-Directional Clinical Trial Eligibility & Site Matching Agent** automates clinical trial pre-screening and hospital site matching using 100% public **ClinicalTrials.gov v2 REST API** data and **synthetic FHIR-aligned patient profiles**. It holds no patient PHI or PII; the only personal data is the public professional contact details (name, email) that the registry publishes for trial sites.

It supports two core healthcare workflows:
1. **Point-of-Care Matching (`Patient → Top K Trials`):** Helps clinicians and coordinators match an individual patient to eligible trials and nearby treatment centers.
2. **Sponsor Cohort Screening (`Trial NCT ID → Ranked Patient Cohort`):** Helps clinical trial recruiters screen a synthetic EHR patient registry to fill study enrollment targets.

All AI recommendations produce clause-level protocol citations, flag missing pre-screen labs, pause at a mandatory **Human-in-the-Loop (HITL)** approval gate, and record every action in an append-only **21 CFR Part 11-inspired SHA-256 audit ledger**.

## How to Read These Stories

In clinical AI, *how* a rule is enforced is part of the requirement, so every story keeps its implementation detail attached:

* **Status** and **Depends on**.
* **As a / I want / So that**, written from a real user's point of view (see Personas). Platform work with no direct user is labelled an **Enabler**.
* **Acceptance Criteria**: observable behaviour, written from clinical and regulatory need rather than from what the code happens to do, in Given/When/Then where it helps. They are UI- and API-agnostic: endpoints, HTTP status codes, enum values and error codes belong in Implementation & Guardrails. Criteria tagged **[Safety]**, **[Compliance]**, **[Privacy]** or **[Security]** are non-negotiable domain constraints. A criterion marked **(Not yet met)** is a requirement the current code does not satisfy.
* **Implementation & Guardrails**: how each tagged criterion is enforced (mechanism and location), which test proves it (*Verified by*), current behaviour that is a choice rather than a requirement, and the design decisions a future change must not undo. `evals/test_user_stories.py` fails if a *Verified by* test no longer exists.
* **Open Decisions**: places where the current behaviour and the clinical or regulatory view disagree, each with a proposal. They are resolved by changing the code or by promoting the behaviour to an acceptance criterion, never by leaving them open indefinitely. Once resolved, each becomes a dated line under **Decisions** recording what changed and why.

### Personas
* **Clinical Coordinator:** pre-screens patients for trials day to day and prepares referrals.
* **Treating Physician:** owns the clinical decision and needs to check the evidence behind every verdict.
* **Clinical Trial Recruiter:** fills enrollment targets for a specific trial.
* **Patient Navigator:** gets the patient to a site they can actually reach.
* **Quality & Regulatory Compliance Officer:** answers to inspectors and needs tamper-evident traceability.
* **Clinical Informatics Lead:** owns the (synthetic) patient data used for testing and demos.
* **Clinical Data Operations Engineer:** keeps trial and site data fresh and correct.
* **Integration Developer:** builds the UI, MCP tools or partner systems on top of the API.
* **Platform Engineer:** builds and runs the service; the usual persona for **Enabler** stories.

### Definition of Done (applies to every story)
* Errors are RFC 7807 `ProblemDetails` carrying `request_id`; `422` responses never echo submitted values.
* Every write is audited in the same transaction as the change it records; a failure leaves neither behind.
* Logs carry only identifiers, verdicts, counts and latency, never clinical values.
* Every **[Safety]**, **[Compliance]**, **[Privacy]** and **[Security]** criterion names at least one test under *Verified by*, and that test has been seen to fail with the guardrail removed.
* The verification gates in `CLAUDE.md` §6 pass.

## Phase 0: Foundation: Observability, Error Contract & Database Infrastructure *(Done)*
*Every tagged criterion's test has been seen to fail with its safeguard removed (2026-12-04). Not covered by tests: the access-log fields, migration downgrades, and all-or-nothing writes outside HTTP, which have to wait for the MCP server (US-4.3).*
*Focus: Request tracing without patient data in logs, one error contract for every client, a versioned PostgreSQL + `pgvector` schema, and all-or-nothing writes.*

* **US-0.1a: Trace Any Request Without Leaking Patient Data**
  * **Status:** Implemented · **Enabler**
  * **As a** Platform Engineer,
  * **I want** every request to carry a correlation ID and be logged as one structured line recording its outcome and duration,
  * **So that** an incident or an auditor's question can be traced end to end, without patient data ever appearing in the logs.
  * **Acceptance Criteria:**
    * **Given** a caller supplies a correlation ID in a safe format, **then** the same ID is returned to the caller and appears on every log line for that request.
    * **[Security]** **Given** no correlation ID, or one that is unsafe (control characters, spaces, too long), **then** a fresh ID is generated instead, so log lines and response headers cannot be injected or forged.
    * Every request produces exactly one completion entry recording what was called, the outcome and the duration; server failures are logged as errors.
    * Every log entry is a single structured line, and fields supplied by application code can never overwrite the core envelope (time, level, source, correlation ID, message).
    * **[Privacy]** Log entries carry only identifiers, verdicts, counts and timings, never clinical values or request bodies.
    * **[Privacy]** **Given** a request fails unexpectedly, **then** the diagnostic log entries still contain no clinical values, while still recording what kind of failure happened and where in the code.
    * **[Privacy]** **Given** debug logging is switched on, **then** third-party libraries still never log the data the service sends to external systems (such as the chart sent for AI reasoning); debug detail applies to the service's own code only.
  * **Implementation & Guardrails:**
    * **Correlation.** `RequestContextMiddleware` (`app/core/middleware.py`) is pure ASGI. It accepts `X-Request-ID` matching `^[A-Za-z0-9._-]{1,128}$` and otherwise generates a UUID hex. The ID is stored in the `request_id_ctx` ContextVar and in `scope["state"]` (the 500 handler runs after the ContextVar is reset), and echoed on every response. *Verified by* `test_health_returns_status_and_request_id`, `test_valid_inbound_request_id_is_propagated`, `test_unsafe_inbound_request_id_is_replaced`.
    * **Access log.** One `request.completed` event on the shared `app.http` logger, with `request_method`, `request_path`, `request_status_code` and `request_duration_ms`, at `ERROR` for `5xx`. The query string is not logged. No test asserts the event's fields; `test_log_extra_keys_are_domain_prefixed` and `test_log_event_names_are_noun_past_verb` enforce the naming of every event's fields and name.
    * **Structured JSON.** `StructuredJsonFormatter` (`app/core/logging.py`) writes single-line JSON to stdout and merges `extra` fields without letting them override the envelope. `configure_logging()` routes uvicorn through it and silences `uvicorn.access` as a duplicate (not covered by a test). *Verified by* `test_formatter_emits_single_line_json_with_extras`.
    * **Reserved `extra` keys.** A key that shadows a `LogRecord` attribute raises `KeyError`, but only when that level is enabled, so an AST scan fails the build instead. *Verified by* `test_log_extra_keys_do_not_shadow_log_record_attributes`, with negative control `test_log_extra_guardrail_flags_reserved_keys`.
    * **Log naming.** `extra` keys are domain-prefixed (`request_path`, `ctgov_attempt`, `reasoning_latency_ms`), never generic names such as `path` or `latency_ms`, and never a `**splat` (its keys cannot be checked). Event names are `noun.past_verb` (`request.not_found`, `ctgov_request.retried`), including the error-handler table, whose events pass through a variable. *Verified by* `test_log_extra_keys_are_domain_prefixed`, `test_log_event_names_are_noun_past_verb`, `test_app_error_log_events_are_noun_past_verb`, with negative controls `test_log_extra_prefix_guardrail_flags_generic_keys_and_splats` and `test_log_event_guardrail_flags_misnamed_events`.
    * **Per-feature privacy checks.** Each feature that logs clinical context proves its own log lines are clean, e.g. `test_success_log_carries_telemetry_but_no_clinical_values` and `test_evaluation_log_carries_ids_and_verdict_only`.
    * **Exception messages never reach the logs.** Messages routinely carry data: SQLAlchemy errors embed bound parameters, and the asyncpg driver quotes the offending value. The redaction therefore lives in `StructuredJsonFormatter`, the one place every log line passes through. That covers the middleware's `request.failed` and the copy that Starlette re-raises for the server to log. Each exception is logged as `exception_type`, `exception_chain` (types of its causes) and `exception_stack` (frames, which show source lines but never values). Full messages are logged only when `ENVIRONMENT=local` (`create_app()` → `configure_logging(include_exception_messages=…)`). *Verified by* `test_exception_log_keeps_types_and_frames_but_no_messages`, with negative control `test_exception_messages_are_logged_only_when_enabled`, and end to end by `test_database_error_reaches_no_log_line_or_response` (seen to fail with messages enabled).
    * **Library payload dumps are capped.** `configure_logging()` sets a level floor on third-party loggers (`THIRD_PARTY_LOG_LEVEL_FLOORS` in `app/core/logging.py`) whatever `DEBUG` says: `openai` and `httpcore` at `WARNING`, `httpx` at `INFO` (method, URL, status only). At `DEBUG` the OpenAI SDK logs each request's full JSON body, i.e. the patient chart. *Verified by* `test_debug_logging_never_dumps_llm_request_payloads` (seen to fail with the floor removed), with negative control `test_payload_check_detects_sdk_debug_logging`.
    * **Bound parameters hidden at the source.** The engine is created with `hide_parameters=True`, so database errors no longer embed parameter values, even in local logs. The driver's own message can still quote a value, which is why the formatter redaction above is the real guarantee. *Verified by* `test_engine_hides_bound_parameters_in_errors`.
  * **Decisions** (2026-12-04):
    * Unexpected failures are logged by type and stack frames, without messages, except on a developer's own machine. Previously a database failure while saving a chart would have written the chart's values to stdout.
    * Third-party loggers are capped regardless of `DEBUG`. Found in the first live OpenAI run: with `DEBUG=true`, every LLM call wrote the full patient chart to stdout through the SDK's `openai._base_client` logger, bypassing the service's own log privacy rules.

* **US-0.1b: One Predictable Error Format for Every Failure**
  * **Status:** Implemented · **Enabler**
  * **As an** Integration Developer,
  * **I want** every error, whatever its cause, returned in one machine-readable shape that says what went wrong, whose side the problem is on, and which request it was,
  * **So that** the UI, MCP tools and partner systems handle failures consistently and support can find the matching logs, without errors revealing internals or submitted data.
  * **Acceptance Criteria:**
    * Every failure (invalid input, business-rule violation, not found, upstream system failure, unexpected error) is returned in one standard format, with a stable machine-readable code, a human-readable explanation and the correlation ID.
    * Caller errors, upstream failures and internal failures are distinguishable, so a client knows whether retrying could help.
    * **[Privacy]** An invalid-input error names the field and the problem, never the submitted value.
    * **[Security]** An unexpected failure returns a generic message; stack traces and internal details are never returned, even if debug mode is switched on.
  * **Implementation & Guardrails:**
    * **Contract.** RFC 7807 `ProblemDetails` (`application/problem+json`: `type` = `about:blank`, `title`, `status`, `error_code`, `detail`, `request_id`), registered from `create_app()` via `register_exception_handlers()` in `app/core/error_handlers.py`. *Verified by* `test_errors_render_as_problem_details`.
    * **Mapping.** One table row per `AppError` subclass (`_APP_ERROR_RESPONSES`): `ResourceNotFoundError` → `404`, `DomainError` → `400`, `ExternalIntegrationError` → `502`. Also `RequestValidationError` → `422 REQUEST_VALIDATION_ERROR`, Starlette `HTTPException` → `HTTP_<status>`, and anything else → `500 INTERNAL_SERVER_ERROR`.
    * **Caller vs upstream.** `DomainError` and `ExternalIntegrationError` are siblings, so `except DomainError` never swallows an outage. *Verified by* `test_upstream_failures_are_not_business_rule_failures`.
    * **No echo, no internals.** Validation `detail` is built from each error's field location and message only. `AppError.message` is returned verbatim, so it must never contain upstream bodies or PHI; the cause is chained with `raise … from`. *Verified by* `test_seed_rejects_stray_pii_field_without_echoing_it`, `test_unhandled_error_does_not_leak_internals`, `test_upstream_failures_map_to_external_integration_error`.
    * **Debug mode.** `create_app()` never forwards `DEBUG` to FastAPI, because Starlette's debug mode replaces the 500 handler with an HTML traceback page. *Verified by* `test_debug_mode_still_hides_internals`.

* **US-0.2a: Versioned Database Schema on PostgreSQL + pgvector**
  * **Status:** Implemented · 1 open decision (deferred to US-5.3b) · **Enabler**
  * **As a** Platform Engineer,
  * **I want** the database, with vector-search support, started with one command, and every schema change applied from version-controlled migrations,
  * **So that** every environment has the same schema, changes are reviewable and reversible, and later phases can add vector search without manual setup.
  * **Acceptance Criteria:**
    * One command starts a local database with vector support and reports when it is ready to accept connections.
    * Applying migrations to an empty database produces the full current schema, including vector support, with no manual SQL.
    * The schema defined in code and the migrated schema never drift apart.
    * Constraint and index names are deterministic, so later migrations can alter or drop them reliably.
    * **[Safety]** Automated tests run against a disposable database and can never read or change development data.
    * **[Security]** The application refuses to start unless its environment and database connection are configured explicitly, so a deployment can never fall back to development settings or credentials.
    * **[Security]** The local development database is reachable only from the developer's own machine.
  * **Implementation & Guardrails:**
    * **Local database.** `docker-compose.yml` runs `pgvector/pgvector:pg16` with a `pg_isready` healthcheck and a named volume. It is published on `127.0.0.1:5432` only, because it uses a well-known password. *Verified by* `test_local_database_is_published_on_loopback_only`, with negative control `test_port_guardrail_flags_a_network_exposed_mapping`.
    * **Explicit configuration.** `ENVIRONMENT` and `DATABASE_URL` have no defaults in `Settings` (`app/core/config.py`), so a missing value is a `ValidationError` at startup. Without that, a deployment that forgot `ENVIRONMENT` would run as `local` (logging full exception messages, US-0.1a), and one that forgot `DATABASE_URL` would use the development password. `.env.example` supplies both for local work, and `evals/conftest.py` pins `ENVIRONMENT=test` before it first reads settings. *Verified by* `test_settings_refuse_to_load_without_required_value`, with negative control `test_settings_load_when_required_values_are_given`.
    * **Migrations.** Alembic, async; `0001_enable_pgvector.py` runs `CREATE EXTENSION IF NOT EXISTS vector`. The tests derive the expected state instead of hard-coding it: the stored version must equal the single Alembic head, and every `Base.metadata` table must exist. *Verified by* `test_migration_chain_has_a_single_head`, `test_schema_is_migrated_to_head`, `test_tables_exist_at_head`, `test_criteria_embedding_is_a_pgvector_column`. Downgrades are not exercised by any test.
    * **No drift.** `alembic check` is a verification gate (`CLAUDE.md` §6), and `alembic/env.py` compares server defaults as well as types. The suite runs the same comparison (`compare_metadata`) against the migrated test database. *Verified by* `test_models_match_the_migrated_schema`, with negative control `test_drift_check_detects_a_column_missing_from_migrations`. Every model module must be imported in `app/models/__init__.py`, or autogenerate silently omits its table. *Verified by* `test_every_model_module_is_registered_in_models_package`, with negative control `test_model_registry_guardrail_flags_unimported_module`.
    * **Deterministic names.** `NAMING_CONVENTION` on `Base.metadata` (`app/core/database.py`). *Verified by* `test_base_metadata_uses_project_naming_convention`, `test_naming_convention_renders_deterministic_constraint_names`.
    * **Test isolation.** `evals/conftest.py` pins `ENVIRONMENT=test` and a `<db>_test` database, and refuses any name not ending in `_test` because it drops and recreates the database. The name check is `is_disposable_test_database()` in `evals/helpers.py`, tested as a pure function so it can be proven without ever pointing the suite at a real database. Each test runs inside an outer transaction that is rolled back, and the engine uses `NullPool` under test. *Verified by* `test_process_is_pinned_to_disposable_test_database`, `test_non_disposable_database_names_are_refused`, `test_disposable_test_database_names_are_accepted`, `test_each_test_starts_clean_even_after_commit`, `test_job_style_session_reaches_test_database`.
  * **Decisions** (2026-12-04):
    * `ENVIRONMENT` and `DATABASE_URL` are required in every environment, local included. This is stricter than requiring them only in staging and production: a forgotten `ENVIRONMENT` is exactly the case that cannot be detected otherwise. Previously they defaulted to `local` and a URL containing the development password.
    * The dev database is bound to loopback. Previously `5432:5432` listened on every network interface.
  * **Open Decisions:**
    1. **Readiness probe.** `/health` is liveness only and deliberately never touches the database. A deployment (US-5.3b) also needs a readiness check for database connectivity and migration head. *Proposed:* add it in US-5.3b, not now.

* **US-0.2b: Every Write Request Is Saved Completely or Not at All**
  * **Status:** Implemented · **Depends on:** US-0.2a
  * **As a** Quality & Regulatory Compliance Officer,
  * **I want** each request's changes saved together or not at all,
  * **So that** a clinical record and its audit entry can never be separated by a partial failure.
  * **Acceptance Criteria:**
    * **Given** a request whose work succeeds, **then** all its changes are saved together, before the caller is told it succeeded.
    * **[Compliance]** **Given** any failure during a request (a rule violation, an upstream failure or an unexpected error), **then** none of its changes are saved.
    * **[Compliance]** A request never splits its work across independent transactions.
    * Entry points other than HTTP requests (MCP tools, jobs) follow the same all-or-nothing rule.
  * **Implementation & Guardrails:**
    * **Request unit of work.** `get_db_session()` (`app/core/database.py`) yields one `AsyncSession`, commits on success and rolls back on any exception. Repositories only `flush()` and never commit.
      * The HTTP tests run a real write followed by each kind of failure (business rule → `400`, upstream → `502`, unexpected → `500`). They use the test suite's savepoint-based stand-in for `get_db_session`. *Verified by* `test_request_unit_of_work_commits_on_success`, `test_request_unit_of_work_rolls_back_on_any_failure`.
      * The production dependency itself is driven directly against a recording session. *Verified by* `test_get_db_session_commits_once_on_success`, `test_get_db_session_rolls_back_and_reraises_on_any_failure`.
    * **Single Session Rule.** The session is injected only through `DbSessionDep` (`Depends(get_db_session, scope="function")`). FastAPI caches dependencies by `(callable, scope)`, so a plain `Depends(get_db_session)` would open a second session, and that session's commit would run after the response was sent. *Verified by* `test_application_routes_use_function_scoped_db_session`, with negative control `test_session_guardrail_flags_plain_depends_and_accepts_db_session_dep`.
    * **Session settings.** `expire_on_commit=False` keeps loaded attributes usable after commit without implicit async I/O; `autoflush=False`.
    * **Other entry points.** Use `async with AsyncSessionLocal() as session: async with session.begin():`. The first, the MCP server (US-4.3), does not exist yet, so only the test-database targeting is verified so far (`test_job_style_session_reaches_test_database`).

---
## Phase 1 (Week 1): ClinicalTrials.gov v2 Ingestion, Facility MDM & 21 CFR Part 11 Ledger *(Implemented)*
*Focus: Resilient registry integration, idempotent trial persistence, one record per physical hospital, catalog reads, and a tamper-evident audit ledger.*

* **US-1.1: Fetch Trials From ClinicalTrials.gov Reliably**
  * **Status:** Implemented · 1 accepted limitation · **Depends on:** US-0.1b
  * **As a** Clinical Data Operations Engineer,
  * **I want** trials fetched from ClinicalTrials.gov by condition, intervention and recruitment status, and converted into clean, consistently typed protocol data,
  * **So that** matching works from accurate eligibility limits even when the registry is briefly unavailable or omits fields.
  * **Acceptance Criteria:**
    * **Given** optional condition, intervention and status filters and a page size of 1–50, **when** I fetch trials, **then** only recruiting trials are returned unless I ask for other statuses.
    * **Given** the registry is briefly overloaded or unreachable, **then** the request is retried a bounded number of times with increasing delays before it fails.
    * **Given** the registry stays unavailable, rejects the request, or returns data in an unexpected shape, **then** the fetch fails with an upstream error that says which of the three happened, and nothing is saved.
    * **[Safety]** Age limits are converted to whole years so that a patient who actually meets a limit is never excluded by the conversion (e.g. "18 Months" → 1, "6 Months" → 0).
    * **[Safety]** A missing or unrecognised sex restriction means "open to all", and a missing age limit means "no limit", so incomplete registry data never excludes a patient.
  * **Implementation & Guardrails:**
    * **Client.** `ClinicalTrialsClient.fetch_studies()` (`app/clients/clinical_trials.py`) calls `GET {CTGOV_BASE_URL}/studies` with `format=json`, `pageSize`, `filter.overallStatus` (default `RECRUITING`), `query.cond` and `query.intr`. It fetches one page only (at most 50 studies); it never follows `nextPageToken`. *Verified by* `test_default_query_params_map_to_ctgov_v2`, `test_explicit_filters_map_to_ctgov_v2_query_params`, `test_out_of_bounds_page_size_is_rejected_before_any_request`.
    * **Normalization at the boundary.** Private `_Upstream*` DTOs (`extra="ignore"`) mirror the v2 wire format and are converted immediately into `NormalizedStudy` / `NormalizedFacilityLocation` (`app/schemas/ingestion.py`), so nothing else sees the upstream shape. Sites without a facility name are dropped, because a canonical facility needs a name. *Verified by* `test_parses_and_normalizes_realistic_study`, `test_minimal_study_with_missing_optional_modules_uses_safe_defaults`.
    * **Age and sex.** `normalize_age_years()` floors to whole years (hours and minutes become `0`; unparseable or `N/A` becomes `None`). Flooring both bounds is what guarantees no false exclusion: patient ages are whole years, so a patient within a month-based limit is always within its floor. The code comment calls this "conservative", which is misleading; it is deliberately permissive, and the LLM and clinician judge the boundary. `normalize_sex()` maps anything outside `FEMALE`/`MALE`/`ALL` to `ALL`. *Verified by* `test_normalize_age_years`, `test_normalize_sex`.
    * **Retries.** Up to 3 retries (`1s, 2s, 4s`, injected `sleep_fn`) on `429`, `502`, `503`, `504`, timeouts and transport errors. `Retry-After` is not honoured. *Verified by* `test_recovers_from_429_then_503`, `test_recovers_from_timeout_then_transport_error`.
    * **Failure codes.** `ExternalIntegrationError` → `502 ProblemDetails`. `CTGOV_UNAVAILABLE` is used when retries are exhausted, `CTGOV_REQUEST_REJECTED` for any other non-success status (no retry), and `CTGOV_INVALID_RESPONSE` when the body fails the DTOs. Messages never include the upstream body. *Verified by* `test_exhausted_retries_raise_external_integration_error`, `test_non_retryable_status_fails_fast`, `test_malformed_payload_raises_invalid_response`, `test_exhausted_retries_render_as_502_problem_details`.
    * **Accepted limitation: status filters are not validated locally.** `StudyIngestRequest.overall_status` is a free `list[str]`. A typo such as `RECRUITNG` reaches the registry, which answers `400` (checked against the live API), so the caller gets `502 CTGOV_REQUEST_REJECTED` instead of `422`. `condition` and `intervention` have no length bound either.
  * **Decisions** (2026-12-04):
    * Status-filter validation is accepted as a low-priority limitation. Only an operator runs ingestion, the failure is loud, and nothing is written. If ingestion is ever exposed more widely, revisit with an enum of the v2 overall-status values.
    * The misleading "conservative" comment on age flooring is left as is; this story documents the real rule (deliberately permissive).

* **US-1.2: Keep the Local Trial Catalog in Step With the Registry**
  * **Status:** Implemented · **Depends on:** US-1.1, US-1.3, US-1.5
  * **As a** Clinical Data Operations Engineer,
  * **I want to** trigger an ingestion that creates new trials and refreshes existing ones in place,
  * **So that** re-running it updates statuses and eligibility criteria without ever duplicating a trial.
  * **Acceptance Criteria:**
    * **Given** I run an ingestion, **then** each fetched trial is created if new or updated in place if known, and I am told how many were fetched, created and updated, and which trials they were.
    * **Given** the same trials are ingested again, **then** no trial is duplicated, and every field the registry controls (titles, status, phase, conditions, interventions, eligibility criteria, sex, age limits, healthy-volunteer flag) reflects the latest fetch, along with when it was synced.
    * **[Compliance]** **Given** the registry fails during an ingestion, **then** nothing from that ingestion is saved.
    * **[Compliance]** Every ingested trial is recorded in the audit trail, attributed to whoever ran the ingestion, together with exactly what was received (US-1.5).
  * **Implementation & Guardrails:**
    * **Endpoint:** `POST /api/v1/studies/ingest` with `{"condition"?, "intervention"?, "overall_status"?, "page_size": 1..50}` → `StudyIngestResponse` (`fetched`, `created`, `updated`, `nct_ids`). Out-of-range input is `422`; registry failures are `502`. Actor headers come via `IngestionActorContextDep` and default to `system` / `INGESTION_SERVICE`. *Verified by* `test_ingest_returns_summary_and_audits_as_default_actor`, `test_ingest_forwards_body_filters_to_ctgov`, `test_reingest_reports_updates`, `test_ingest_rejects_out_of_range_page_size`.
    * **Fetch before write.** `StudyService.ingest_studies()` fetches the whole page before any write, so an outage leaves the database untouched; all writes share the request's single session. *Verified by* `test_upstream_outage_writes_nothing`, `test_upstream_outage_returns_502_problem_details_and_writes_nothing`.
    * **Idempotent upsert.** `StudyRepository.upsert_study()` looks a study up by `nct_id` (unique) and overwrites every registry field. `last_synced_at` comes from the application clock, because Postgres `now()` would give the whole batch one timestamp. *Verified by* `test_upsert_inserts_new_study_with_site_links`, `test_reupsert_updates_in_place_without_duplicating`, `test_reingestion_counts_created_versus_updated`.
    * **Logs.** `studies.ingested` carries counts and latency only. *Verified by* `test_ingest_emits_structured_summary_log`.
    * **Where:** `Study` (`app/models/study.py`; `criteria_embedding` `Vector(1536)` stays `NULL` until US-3.1), `StudyRepository`, `StudyService`, `app/routers/studies.py`, migration `0002_studies_mdm_and_audit.py`.

* **US-1.3: One Record per Physical Hospital**
  * **Status:** Implemented · **Depends on:** US-1.1
  * **As a** Patient Navigator,
  * **I want** a hospital that runs several trials, or is listed several times in one trial, to appear as one site with the best location data available,
  * **So that** I can refer patients to real, correctly located sites without wading through duplicates (and distance ranking in US-3.2 works from one point per hospital).
  * **Acceptance Criteria:**
    * **Given** the same hospital (same name, city, state and country, ignoring case and spacing) appears in several trials, **then** it resolves to one site record shared by all of them.
    * **Given** a trial lists the same hospital more than once, **then** the trial links to it once, keeping the recruitment status and contact details from the first listing that has them.
    * Each trial keeps its own recruitment status and local contact for each of its sites.
    * **Given** a re-ingested trial no longer lists a site, **then** that trial's link to the site is removed, while the site itself remains for other trials.
    * **[Safety]** **Given** a later listing supplies a missing postcode or missing coordinates, **then** they are filled in, but existing location data is never overwritten, and a latitude is never combined with a longitude from a different listing.
  * **Implementation & Guardrails:**
    * **Natural key.** `facility_canonical_key()` (`app/core/hashing.py`, reached from a location through `NormalizedFacilityLocation.canonical_key`) is the SHA-256 of `name|city|state|country`, each lower-cased and whitespace-collapsed; `"|"` keeps `("A B","C")` distinct from `("A","B C")`. Punctuation variants (`St. Jude` vs `St Jude`) still produce two sites, a known limitation. *Verified by* `test_canonical_key_matches_documented_normalized_form`, `test_canonical_key_ignores_case_and_whitespace`, `test_canonical_key_treats_none_as_empty`, `test_canonical_key_distinguishes_different_sites`.
    * **Batched upsert.** `FacilityRepository.upsert_many()` resolves every location on the page before any study links to it. A known race remains: two concurrent ingestions that insert the same new key can collide on the unique index (follow-up: `INSERT … ON CONFLICT`). *Verified by* `test_upsert_many_collapses_duplicates_and_merges_missing_geo`, `test_upsert_many_reuses_canonical_facility_across_studies`, `test_ingest_dedupes_facilities_shared_across_studies`, `test_upsert_many_with_no_locations_is_a_no_op`.
    * **Fill-only-missing geo.** `_missing_geo_updates()` is the one implementation of the rule, shared by the in-memory merge and the database backfill. It builds on `missing_field_updates()` (`app/schemas/ingestion.py`), the fill-only-missing rule that the study repository also uses to merge repeated site listings. Coordinates are only ever taken as a pair. *Verified by* `test_missing_field_updates_fills_only_fields_the_current_record_lacks`, `test_upsert_many_backfills_only_missing_values`, `test_upsert_many_never_overwrites_existing_values`, `test_upsert_many_ignores_half_coordinate_pairs`.
    * **Study links.** `StudyFacility` (`UniqueConstraint("study_id", "facility_id")`) is synced to match the payload exactly. Existing links are updated in place rather than deleted and re-inserted, so the unit of work's insert-before-delete order never trips the constraint. Site details mirror the registry verbatim. *Verified by* `test_duplicate_hospital_in_one_study_becomes_one_merged_link`, `test_reupsert_removes_stale_links_but_keeps_canonical_facility`, `test_upsert_rejects_locations_without_canonical_facility`.
    * **Site contacts are personal data.** `local_contact_name` / `local_contact_email` are real staff names and emails from the public registry. They are stored, returned by the study detail API, and written into the immutable `STUDY_INGESTED` snapshot, where they can never be erased. They are not patient data, are never sent to the LLM, and are never logged.
  * **Decisions** (2026-12-04):
    * The Overview now states plainly that the system holds public professional contact details for trial sites, replacing the earlier "zero PHI/PII".
    * Facility master-data backfills (postcode, coordinates) write no audit entry of their own. This is accepted for reference data: the source payload is in the `STUDY_INGESTED` snapshot, so every change is reconstructable. Revisit if facilities become editable.

* **US-1.4: Browse the Trial Catalog and Site Directory**
  * **Status:** Implemented · **Depends on:** US-1.2, US-1.3
  * **As a** Clinical Coordinator,
  * **I want to** browse ingested trials, open one trial with its sites, and search sites by state or city,
  * **So that** I can check what was ingested and where each trial recruits.
  * **Acceptance Criteria:**
    * I can page through trials, most recently synced first, in an order that never repeats or skips a trial between pages.
    * I can open one trial and see its full details, including every site with its recruitment status and local contact; a trial that does not exist is reported as not found.
    * I can page through sites alphabetically and narrow them by state and/or city, ignoring case and surrounding spaces; the total reflects the filters.
    * Invalid paging values are rejected as invalid input.
    * A malformed trial identifier is rejected as invalid input, consistently with eligibility evaluation, rather than reported as not found.
  * **Implementation & Guardrails:**
    * **Endpoints.**
      * `GET /api/v1/studies` returns `Page[StudySummaryRead]`, ordered `last_synced_at DESC, nct_id ASC`. Summaries `raiseload` the sites, overriding the model's `lazy="selectin"`.
      * `GET /api/v1/studies/{nct_id}` returns `StudyDetailRead`: sites are eager-loaded via `selectinload` + `joinedload`, `criteria_embedding` is never exposed, and an unknown ID is `404`.
      * `GET /api/v1/facilities` returns `Page[FacilityRead]` with optional `state` / `city` (`max_length=100`), ordered `facility_name ASC, id ASC`.
      * All lists use the shared `LimitQuery` / `OffsetQuery` and `paginate()`, which counts from the filtered statement.
      * *Verified by* `test_list_studies_paginates_most_recently_synced_first`, `test_list_studies_breaks_sync_time_ties_by_nct_id`, `test_list_studies_does_not_load_sites`, `test_get_by_nct_id_eagerly_loads_sites_and_facilities`, `test_get_study_returns_nested_facilities`, `test_get_unknown_study_returns_404_problem_details`, `test_list_facilities_paginates_in_name_order`, `test_list_facilities_breaks_name_ties_by_id`, `test_list_facilities_filters_case_insensitively_and_trimmed`, `test_list_facilities_blank_filter_means_no_filter`, `test_list_facilities_page_past_end_keeps_filtered_total`, `test_list_studies_rejects_out_of_range_pagination`, `test_list_facilities_rejects_out_of_range_pagination`.
    * **Trial ID bounds.** The `{nct_id}` path parameter is `NctIdPath` (`app/routers/params.py`: `Path(pattern=NCT_ID_PATTERN, max_length=NCT_ID_MAX_LENGTH)`), the same constants the eligibility request uses, so malformed or oversized IDs are `422`, as `CLAUDE.md`'s input-bounds rule requires. *Verified by* `test_get_study_rejects_malformed_nct_id_as_invalid_input` (seen to fail without the bounds).
  * **Decisions** (2026-12-04):
    * Malformed trial IDs are invalid input. Previously a malformed or 10,000-character ID returned `404`.
    * **Where:** `StudyRepository`, `FacilityRepository`, `StudyService`, `FacilityService`, `app/routers/studies.py`, `app/routers/facilities.py`.

* **US-1.5: Append-Only, Tamper-Evident Audit Ledger**
  * **Status:** Implemented · **Depends on:** US-0.2b
  * **As a** Quality & Regulatory Compliance Officer,
  * **I want** every recorded change written to an audit trail that can only be added to, and that reveals any later alteration,
  * **So that** our records give inspectors trustworthy, attributable traceability (21 CFR Part 11).
  * **Acceptance Criteria:**
    * **[Compliance]** Every audited change records what changed (entity and action), who did it and in what role, why, when (UTC), and a snapshot of the data, saved together with the change it records or not at all.
    * **[Compliance]** Audit entries can only be added: the application offers no way to change or remove one, and the database refuses to change or remove one through ordinary access.
    * **[Compliance]** Each entry carries a fingerprint computed so that the same entry always yields the same fingerprint, and is stored exactly as fingerprinted so it can be re-checked later.
    * **[Compliance]** The fingerprint covers who acted, in what role, the action, the entity, the reason, the time and the snapshot, so altering any of them is detectable.
    * **[Compliance]** Each entry records when the event actually happened, and entries keep the order in which they were written, including several written by one request.
  * **Implementation & Guardrails:**
    * **Insert-only surface.** `AuditLogRepository` (`app/repositories/audit_log_repository.py`) exposes only `log_event()` and the read-only `list_events()`, `latest_event()` and `get_event()` (the last two added for US-2.4's chart references), and only `flush()`es, so entries share the caller's transaction. *Verified by* `test_repository_exposes_only_append_and_read`, `test_log_event_flushes_row_with_generated_id_and_utc_timestamp`, `test_uncommitted_event_is_discarded_on_rollback`, `test_reason_for_change_is_optional`.
    * **Database-level immutability.** Migration `0006` adds `trg_audit_logs_append_only` (`BEFORE UPDATE OR DELETE`, per row) and `trg_audit_logs_no_truncate`, both raising "audit_logs is append-only". A superuser or the table owner can still disable them, which is how `evals/audit_tampering.py` simulates an attacker, so the digests remain the tamper-evidence mechanism. *Verified by* `test_database_rejects_changing_written_entries` (seen to fail with the trigger neutralised).
    * **Digest.** `payload_sha256` is the SHA-256 of `canonical_json()` (`app/core/hashing.py`: `sort_keys`, compact separators, `default=str`). Which fields it covers depends on `digest_version`; `verify_entry()` (with its private `_expected_digest()`) is the one implementation, used by both writer and reader.
      * **Version 2** (every entry written from migration `0006` on) covers `entity_type`, `entity_id`, `action`, `actor_id`, `actor_role`, `reason_for_change`, `recorded_at_utc` (rendered in UTC ISO-8601) and `payload_snapshot`.
      * **Version 1** (earlier entries) covers the snapshot only, and those entries keep verifying under it. The snapshot is stored in its canonical JSON-native form, so the stored bytes re-hash to the same digest. An unknown version fails verification instead of being trusted.
      * *Verified by* `test_altering_any_attribution_field_fails_verification` (seen to fail with a snapshot-only digest), `test_legacy_entries_still_verify_by_their_snapshot`, `test_unknown_digest_version_fails_closed`, `test_digest_is_independent_of_key_order_including_nested_uuid_and_datetime`, `test_digest_is_lowercase_64_char_hex_of_the_documented_canonical_form`, `test_any_change_produces_a_distinct_digest`, `test_snapshot_is_stored_as_verifiable_jsonb`.
    * **Time and order.** `recorded_at_utc` comes from the repository's injected clock (default: the application's UTC clock; naive datetimes are rejected), not Postgres `now()`, which is the transaction start. `sequence` (`bigint` identity, unique, fetched at flush via `eager_defaults`) records insertion order. Tests inject a stepping clock (`evals/helpers.py`) instead of rewriting entries after they are written. *Verified by* `test_entries_in_one_transaction_get_their_own_time_in_written_order` (seen to fail with a fixed time), `test_naive_clock_is_rejected`.
    * **Producers.** `STUDY_INGESTED` (US-1.2), `PATIENT_SEEDED` (US-2.1a/b) and `MATCH_EVALUATED` (US-2.4), each attributed from the actor headers. *Verified by* `test_ingest_writes_verifiable_study_ingested_audit_per_study`, `test_ingest_records_actor_headers_in_audit_log`, `test_ingest_rejects_oversized_actor_header`.
    * **Remaining limits.**
      * Deleting an entry with the trigger disabled is not detectable, because entries are not hash-chained.
      * Attribution changes to version-1 entries are not detectable (their digest never covered those fields).
      * A downgrade of `0006` leaves version-2 entries unverifiable under the old code.
  * **Decisions** (2026-12-04):
    * The ledger was strengthened in migration `0006`: application-clock timestamps, an insertion `sequence`, version-2 full-entry digests, and an append-only trigger. Previously only the snapshot was fingerprinted, every entry in a request shared the transaction-start time, and nothing at the database level blocked changes.
    * A hash chain (each entry including the previous entry's digest, so that deletions are detectable) is deferred. It would need serialized writes across all producers. Revisit before any real regulated use.

* **US-1.6: Inspect the Audit Trail With Live Integrity Checks**
  * **Status:** Implemented · **Depends on:** US-1.5
  * **As a** Quality & Regulatory Compliance Officer,
  * **I want to** page through audit entries, newest first, filtered by entity or action, with each entry re-verified as I read it,
  * **So that** I can trace any trial, patient or match and spot tampering immediately.
  * **Acceptance Criteria:**
    * I can page through entries newest first, in an order that never repeats or skips an entry between pages; entries written at the same moment appear newest-written first.
    * I can narrow entries by entity type, entity and action using exact matches; a blank filter means no filter.
    * **[Compliance]** Every entry I read is re-verified against its stored fingerprint at that moment, and shows whether it still matches and which fields its fingerprint covers, even if it was altered after the application loaded it.
    * Read access cannot change the ledger.
    * Invalid paging or oversized filters are rejected as invalid input.
  * **Implementation & Guardrails:**
    * **Endpoint:** `GET /api/v1/audit-logs` returns `Page[AuditLogRead]` (including `digest_version`) with `entity_type` / `entity_id` / `action` filters (`max_length` mirrors the columns, values trimmed), ordered `recorded_at_utc DESC, sequence DESC`. *Verified by* `test_lists_newest_first_with_full_shape`, `test_filters`, `test_paginates`, `test_rejects_invalid_query_with_problem_details`, `test_list_events_returns_newest_first`, `test_list_events_breaks_timestamp_ties_newest_written_first` (five entries, seen to fail when ordered by `id`), `test_list_events_filters_exactly`, `test_list_events_paginates`, `test_list_events_echoes_pagination`.
    * **Live verification.** `AuditLogService` calls `verify_entry()` per row (`integrity_verified`). The repository reads with `populate_existing=True`, so an out-of-band SQL change is seen even by the session that wrote the row. `audit_logs.listed` is logged at `ERROR` when any row fails. *Verified by* `test_untampered_entries_verify`, `test_tampered_snapshot_fails_verification_even_in_the_writing_session`, `test_tampered_row_reports_integrity_failure` (tampering simulated by `evals/audit_tampering.py`).

---

## Phase 2 (Week 2): Structured Clinical Eligibility Reasoning & Synthetic Patient Cohort *(Implemented)*
*Focus: Hallucination-resistant clinical assessments, missing-workup detection, and zero-PHI synthetic testing.*

* **US-2.1a: Seed and Browse a Synthetic Patient Registry**
  * **Status:** Implemented · **Depends on:** US-1.5
  * **As a** Clinical Informatics Lead,
  * **I want to** load a known set of synthetic patient charts and browse them,
  * **So that** coordinators and the test suite can exercise matching against realistic oncology cases without ever touching real patient data.
  * **Acceptance Criteria:**
    * **Given** a batch of 1–100 synthetic patients, **when** I seed it, **then** each patient is created, or updated in place if it already exists, and I am told how many were created and how many updated.
    * **Given** the same batch is seeded twice, **then** no duplicate patients exist.
    * **[Privacy]** **Given** a record carrying any field outside the agreed chart schema (e.g. name, SSN, MRN), at any level, **then** the whole batch is rejected and the rejection does not repeat the submitted value.
    * **[Privacy]** **Given** a patient ID that does not follow the synthetic ID convention (`SYNTH-PT-*`), **then** the batch is rejected, so every record is recognisably synthetic and real-looking identifiers cannot enter the registry.
    * **[Compliance]** Every created or updated patient is recorded in the audit trail as a seeding event, attributed to whoever seeded it, and saved together with the change.
    * I can browse patients most-recently-updated first, page by page, and open any patient's full chart; a patient that does not exist is reported as not found.
  * **Implementation & Guardrails:**
    * **Endpoints:** `POST /api/v1/patients/seed` (→ `SyntheticPatientSeedResult`: `seeded_count`, `created_count`, `updated_count`, `patients`), `GET /api/v1/patients` (`Page[SyntheticPatientSummaryRead]`, `LimitQuery`/`OffsetQuery`), `GET /api/v1/patients/{patient_id}` (`404 ProblemDetails` when unknown). A rejected batch is `422 ProblemDetails`; the audit action is `PATIENT_SEEDED`. *Verified by* `test_seed_creates_patients_and_audits_as_default_actor`, `test_list_patients_paginates_with_lightweight_summaries`, `test_get_patient_returns_full_profile`, `test_get_unknown_patient_returns_404_problem_details`.
    * **The schema is the PII gate.** `SyntheticPatientSeedRequest` uses `extra="forbid"` at every level, including nested clinical lists, plus the `^SYNTH-PT-[A-Za-z0-9_-]+$` pattern. *Verified by* `test_rejects_stray_pii_fields_on_the_patient`, `test_rejects_stray_fields_inside_clinical_lists`, `test_rejects_non_synthetic_patient_ids`, `test_seed_rejects_stray_pii_field_without_echoing_it`.
    * **Atomic audit.** `SyntheticPatientService.seed()` upserts and calls `AuditLogRepository.log_event()` on the request's single `DbSessionDep` session; repositories only `flush()`. Missing `X-Actor-ID` / `X-Actor-Role` headers default to `system` / `SEED_SERVICE` (an unattended data load, not a clinical action). *Verified by* `test_seeding_twice_is_idempotent_and_audits_every_upsert`, `test_seeded_events_are_visible_and_verified_in_audit_api`.
    * **Deterministic ordering.** `updated_at` comes from the repository's injected clock (default: `utc_now()` in `app/core/clock.py`), not Postgres `now()`, which would give every row in one transaction the same timestamp; `patient_id ASC` breaks ties. *Verified by* `test_list_patients_newest_first`.
    * **Where:** migration `0003_synthetic_patients.py`; `SyntheticPatient` (`app/models/synthetic_patient.py`, `JSONB` clinical fields), `SyntheticPatientRepository`, `SyntheticPatientService`, `app/routers/patients.py`; actor headers via `SeedActorContextDep`, shared with study ingestion.
    * **Reference fixture:** `app/data/synthetic_core_scenarios.json` (`SYNTH-PT-001..010`: clear eligibility, missing LVEF/PD-L1, age boundaries, sex filters, ECOG 3, disqualifying comorbidities) is a ready `POST /seed` body and safe to repeat: `curl -X POST localhost:8000/api/v1/patients/seed -H 'Content-Type: application/json' --data @app/data/synthetic_core_scenarios.json`. *Verified by* `test_seed_fixture_covers_the_planned_clinical_scenarios`.

* **US-2.1b: Generate Synthetic Patients from Clinical Scenarios**
  * **Status:** Implemented · **Depends on:** US-2.1a
  * **As a** Clinical Informatics Lead,
  * **I want to** generate batches of realistic synthetic patients for a chosen cancer type, with a controllable share of incomplete workups and comorbidities,
  * **So that** I can test matching at cohort scale (US-3.3) and reproduce exactly any batch that exposed a problem.
  * **Acceptance Criteria:**
    * **Given** a cancer type (non-small-cell lung, breast, prostate, colorectal, ovarian, acute myeloid leukaemia, or a mix), a count of 1–100, and the share of patients with missing workup and with comorbidities, **when** I generate a batch, **then** that many new patients are added to the registry.
    * **Given** a batch I want to reproduce, **then** generating again with the same seed and parameters yields identical charts apart from their IDs; the seed used is always returned, including when I did not supply one.
    * Generation always adds new patients; it never modifies existing ones.
    * **[Compliance]** Each generated patient is recorded in the audit trail as a seeding event that captures how it was generated (cancer type, count, seed, rates), so any audited patient can be regenerated.
  * **Implementation & Guardrails:**
    * **Endpoint:** `POST /api/v1/patients/generate` with `{"scenario": "nsclc|breast|prostate|colorectal|ovarian|aml|mixed", "count", "seed"?, "missing_workup_rate", "comorbidity_rate"}` → `SyntheticPatientGenerateResult` (including `seed`); deliberately not idempotent. The audit action is `PATIENT_SEEDED`, with the parameters in `reason_for_change`.
    * **No ID collisions.** IDs continue from the highest stored `SYNTH-PT-<n>` under a transaction-scoped Postgres advisory lock, so concurrent calls cannot claim the same IDs. *Verified by* `test_generate_continues_numbering_after_existing_patients` (sequential numbering only; no test runs concurrent requests).
    * **Reproducibility.** *Verified by* `test_same_seed_reproduces_the_batch_apart_from_ids`, `test_generate_without_seed_returns_a_seed_that_reproduces_it`.
    * **Audit.** *Verified by* `test_generate_records_parameters_on_every_verified_audit_entry`.
    * **Where:** `SyntheticPatientService.generate()`; profile content in `app/domain/synthetic_patient_profiles/`.

* **US-2.2: Rule Out Trials a Patient Plainly Fails, With the Reason**
  * **Status:** Implemented · **Depends on:** US-1.2, US-2.1a
  * **As a** Clinical Coordinator,
  * **I want** trials the patient cannot join on recorded facts (not recruiting, outside the age range, restricted to the other sex) ruled out instantly with the exact reason,
  * **So that** no review time or AI cost is spent on matches that can never be valid, and every exclusion can be explained.
  * **Acceptance Criteria:**
    * **Given** a study that is not recruiting, **then** the patient is ruled out because the study is not recruiting.
    * **Given** a study age range, **then** a patient exactly at the minimum or maximum age is within range (ClinicalTrials.gov bounds are inclusive); a younger patient is ruled out as below the minimum age, an older one as above the maximum.
    * **Given** a study restricted to one sex, **then** a patient of the other sex is ruled out for sex mismatch; a study open to all imposes no restriction.
    * **[Safety]** **Given** a study with an age or sex restriction and a patient whose age or sex is not recorded, **then** the patient is never treated as meeting that restriction **and** is never ruled out for it. The result is Potentially Eligible, naming the specific field to record, so a charting gap cannot cost the patient a trial.
    * **Given** several rules fail, **then** every reason is reported, in a fixed order, so the same pair always produces the same explanation.
  * **Implementation & Guardrails:**
    * **One implementation of the hard rules.** `evaluate_prefilter(study: StudyEvaluationRecord, patient: PatientClinicalContext)` in `app/domain/eligibility_prefilter.py` is the only place these rules live. It takes plain records, not ORM rows, and the domain layer may not import the ORM, the database, the network or an LLM SDK (guardrail 5), so the rules provably run without I/O. *Verified by* `test_layers_import_only_downward`, with negative control `test_layer_guardrail_flags_upward_and_sideways_imports`. Single-pair evaluation (US-2.4), cohort screening (US-3.3) and the SQL stage of hybrid retrieval (US-3.1) must call it, or be proven equivalent to it by a shared test table. They must never re-implement it.
    * **Pure and fast.** It reads already-loaded models with no I/O. *Verified by* `test_result_identifies_the_pair_and_touches_no_database`.
    * **Reason codes** (`PreFilterExclusionReason`): `STUDY_NOT_RECRUITING`, `AGE_BELOW_MINIMUM`, `AGE_ABOVE_MAXIMUM`, `SEX_MISMATCH`. *Verified by* `test_non_recruiting_study_is_excluded`, `test_age_below_minimum_is_excluded`, `test_age_above_maximum_is_excluded`, `test_sex_mismatch_is_excluded`.
    * **Missing data is a separate finding.** `PreFilterResult.missing_demographics` (`MissingDemographic`: `AGE`, `SEX`) is reported apart from `exclusion_reasons`; `passed` requires neither, and `excluded` is true only for a recorded-fact exclusion. Each missing field becomes a flag such as "Age not recorded in chart" (US-2.4). *Verified by* `test_missing_age_with_any_age_bound_is_reported_missing_not_excluded`, `test_missing_sex_in_sex_restricted_study_is_reported_missing_not_excluded`, `test_missing_demographic_flags_name_the_field_to_record`, `test_exclusions_and_missing_demographics_are_reported_separately`.
    * **Normalisation.** Status is compared case-insensitively; `M`/`F` are read as `MALE`/`FEMALE`; study sex `ALL` or unset means no restriction. *Verified by* `test_recruiting_status_is_normalized`, `test_sex_aliases_are_normalized_on_both_sides`, `test_unset_or_all_study_sex_imposes_no_restriction`.
    * **Self-consistent result.** `PreFilterResult` (`app/schemas/eligibility.py`) is frozen and its validator rejects a pass with findings, a fail without findings, duplicates, and the retired `MISSING_DEMOGRAPHICS` code. *Verified by* `test_result_rejects_inconsistent_verdicts`.
    * **Boundaries and ordering** (status, age, sex). *Verified by* `test_minimum_age_is_inclusive`, `test_maximum_age_is_inclusive`, `test_every_applicable_reason_is_reported_in_fixed_order`.
  * **Decisions** (2026-12-04):
    * Missing demographics are a data gap, not an exclusion. They previously produced an `INELIGIBLE` verdict with confidence `1.0` under a single `MISSING_DEMOGRAPHICS` code that did not say which field was missing.
    * `NOT_YET_RECRUITING` studies stay ruled out; revisit if ingestion starts fetching them.

* **US-2.3: Clause-by-Clause Clinical Reasoning With a Missing-Workup Safety Floor**
  * **Status:** Implemented · **Depends on:** US-2.2 · **Delivered to users through** US-2.4 (no endpoint of its own)
  * **As a** Treating Physician,
  * **I want** each inclusion and exclusion criterion judged separately against the patient's chart, with the chart evidence quoted and any missing labs or scans named,
  * **So that** I can check every decision myself and know exactly which workup to order before referral.
  * **Acceptance Criteria:**
    * **Given** a patient chart and a trial's free-text eligibility criteria, **when** clinical reasoning runs, **then** the result lists every criterion as inclusion or exclusion, says whether it is satisfied, violated or cannot be judged without further workup, and quotes the chart evidence relied on, or states that nothing relevant is documented.
    * The result also gives an overall verdict, a short rationale a clinician can read, and the list of missing labs, scans or history.
    * **[Safety]** **Given** any criterion is violated, **then** the overall verdict is Ineligible, whatever the model concluded.
    * **[Safety]** **Given** no violation, but any criterion cannot be judged or any item is missing, **then** the verdict is Potentially Eligible, never Eligible.
    * **[Safety]** **Given** a criterion is judged satisfied or violated while the evidence states that nothing relevant is documented, **then** it is treated as unable to be judged without further workup. Absence of a record decides nothing: it can neither rule a patient out nor clear a criterion.
    * **[Safety]** **Given** the analysis evaluated no inclusion criterion or no exclusion criterion, **then** the verdict is never Eligible, and the result says which kind was not checked. An Eligible verdict with nothing checked is an unsupported positive.
    * **[Safety]** **Given** a trial's criteria are published as a list, **then** every listed requirement receives an answer. Requirements the AI skips are asked again once; any still unanswered are named in the result as not evaluated, and the verdict is then never Eligible.
    * **[Safety]** **Given** a trial's criteria cannot be split into a list, **then** the result says completeness could not be checked, and the verdict is never Eligible.
    * **[Safety]** Any confidence figure shown is labelled as the model's own estimate, not a probability, and is absent when no model produced the verdict.
    * **[Privacy]** Only the clinical facts needed to judge eligibility are sent to the AI provider. Location (city, ZIP, coordinates) and any identifier other than the synthetic patient ID are never sent.
    * **Given** the AI provider fails, **then** no verdict is produced and the failure says which of three things happened: the provider is temporarily unavailable (try again later), the provider rejected the request (fix the configuration or account), or the provider's answer was unusable.
  * **Implementation & Guardrails:**
    * **Verdict and clause values:** `EligibilityStatus` (`ELIGIBLE`, `POTENTIALLY_ELIGIBLE`, `INELIGIBLE`), `ClauseType` (`INCLUSION`, `EXCLUSION`), `ClauseStatus` (`SATISFIED`, `VIOLATED`, `UNKNOWN_NEEDS_LABS`).
    * **Upstream failure codes.** Every failure is an `ExternalIntegrationError` (`502 ProblemDetails`) with one of:
      * `OPENAI_UNAVAILABLE`: timeouts, connection errors, `5xx`, and transient `429` rate limits (`rate_limit_exceeded`), after the SDK's own retries.
      * `OPENAI_REQUEST_REJECTED`: non-retryable statuses (`400`/`401`/`403`, …) and `429` with `insufficient_quota`, which persists until the account is funded.
      * `OPENAI_INVALID_RESPONSE`: refusals, truncated output (`finish_reason="length"`), content-filter stops, or output that fails the assessment schema.
      * The message agrees with the code: an `OPENAI_UNAVAILABLE` status error says the provider "was unavailable", never "rejected the request". *Verified by* `test_upstream_failures_map_to_external_integration_error`.
    * **The verdict cap is code, not prompt.** `TrialClinicalAssessment._apply_clinical_safety_guardrail` (`@model_validator(mode="after")`, `app/schemas/eligibility.py`) runs whenever an assessment is constructed, so no unchecked LLM verdict leaves the client. The system prompt states the same rules only to improve clause quality; the validator is the guarantee. *Verified by* `test_violated_clause_forces_ineligible`, `test_unknown_needs_labs_clause_caps_eligible_to_potentially_eligible`, `test_missing_information_flag_caps_eligible_to_potentially_eligible`, `test_violation_outranks_missing_information`, `test_all_satisfied_without_flags_preserves_eligible`.
    * **Evidence consistency.** The same validator first sets any `SATISFIED`/`VIOLATED` clause whose `patient_evidence` is `NOT_DOCUMENTED_EVIDENCE` ("Not documented in chart", matched case- and trailing-period-insensitively by `cites_no_chart_evidence`) to `UNKNOWN_NEEDS_LABS`, before the verdict cap runs. The rule lives on `TrialClinicalAssessment` (the LLM output contract), not `ClauseEvaluation`, because `TrialMatchRead` re-reads stored clauses with `ClauseEvaluation` and stored, audited matches must read back exactly as evaluated. The system prompt states the rule using the same constant. *Verified by* `test_violated_clause_without_evidence_becomes_unknown_not_ineligible`, `test_satisfied_clause_without_evidence_cannot_support_eligible`, `test_evidenced_violation_still_forces_ineligible_alongside_an_unevidenced_one`, `test_unevidenced_violation_from_the_model_is_corrected_end_to_end` (all seen to fail with the rule removed), `test_evidence_that_merely_mentions_the_marker_is_left_alone`, `test_stored_clause_reads_are_never_rewritten`, `test_system_prompt_states_the_evidence_rule_with_the_exact_marker`.
    * **Criteria coverage.** `split_eligibility_criteria` (`app/domain/eligibility_criteria.py`, pure) numbers the top-level bullets of each "Inclusion/Exclusion Criteria" section `I1..In` / `E1..En`; indented sub-points and continuation lines fold into their parent bullet, and text it cannot split reliably (no section headers, or a section without bullets) yields `[]`. `EligibilityService` passes the items in `TrialCriteriaContext.criteria`; the payload then carries the numbered items instead of the raw text, and every `ClauseEvaluation` carries a `criterion_id` (required-but-nullable under strict mode; null on matches stored before this change). `LLMClinicalReasoner` compares answered IDs (case-insensitive) with the items sent, re-asks once for only the skipped items, and merges the follow-up's clauses for those items. Its overall verdict and answers to items it was not asked are ignored; the first pass's own claim is kept, minus any stale clause-type coverage cap. A failed follow-up keeps the first answer (`clinical_reasoning.coverage_retry_failed`). Still-unanswered items become a `criteria_not_evaluated_flag` ("Criteria not evaluated: I6, E12"); unsplittable text becomes `CRITERIA_NOT_NUMBERED_FLAG`. Both are `missing_information_flags`, so the existing guardrail applies the cap. Telemetry: `criteria_count`, `criteria_retried_count`, `criteria_unevaluated_count`. *Verified by* `evals/test_eligibility_criteria.py`, `test_skipped_criteria_are_asked_again_and_merged`, `test_a_violation_found_by_the_follow_up_decides_the_verdict` (both seen to fail with the follow-up disabled), `test_criteria_still_skipped_after_the_follow_up_are_flagged` (seen to fail with the flag disabled), `test_failed_follow_up_keeps_the_first_answer_and_flags_the_gap`, `test_follow_up_answers_to_items_not_asked_are_ignored`, `test_criterion_ids_are_matched_case_insensitively`, `test_unnumbered_criteria_fall_back_to_free_text_and_are_flagged`, `test_stored_criteria_are_numbered_for_the_reasoner`.
    * **Clause coverage.** The same validator caps an `ELIGIBLE` that lacks at least one `INCLUSION` and one `EXCLUSION` clause, adding `CLAUSE_COVERAGE_FLAGS` ("No exclusion criteria were evaluated", …). It only ever lowers `ELIGIBLE`, so a hard-rule `INELIGIBLE` with no clauses is untouched. A trial that genuinely lists no exclusion criteria therefore tops out at Potentially Eligible: a deliberate, conservative trade-off. *Verified by* `test_eligible_without_inclusion_and_exclusion_coverage_is_capped` (seen to fail with the cap removed), `test_coverage_check_never_lifts_an_ineligible_verdict`.
    * **Confidence.** `model_reported_confidence` is nullable, carries an "uncalibrated, not a probability" schema description, and stays required-but-nullable under OpenAI strict mode. *Verified by* `test_model_reported_confidence_may_be_null`.
    * **Strict structured output.** `chat.completions.parse(response_format=TrialClinicalAssessment, temperature=0)`, with `extra="forbid"` on the schema. *Verified by* `test_assessment_contract_rejects_malformed_output`; the opt-in `pytest -m live` test (`evals/test_llm_clinical_reasoner_live.py`) confirms OpenAI strict mode accepts the schema.
    * **Minimal payload by construction.** The client takes schema records (`TrialCriteriaContext`, `PatientClinicalContext`), not ORM models, because clients may not import `app.models`. Location is absent from `PatientClinicalContext`, so it cannot be sent. *Verified by* `test_clear_match_is_eligible_and_request_is_deterministic_and_minimal`.
    * **Free text and PII.** The payload is currently structured synthetic fields only. If free-text clinical notes are ever added to the chart, the PII scrubber (US-5.1) must ship first.
    * **Error mapping.** `LLMClinicalReasoner` (`app/clients/llm_clinical_reasoner.py`) relies on the SDK's bounded `max_retries` and raises `ExternalIntegrationError` without upstream response bodies. *Verified by* `test_upstream_failures_map_to_external_integration_error`.
    * **Logs carry no clinical values**, only IDs, model, verdict, counts and latency. *Verified by* `test_success_log_carries_telemetry_but_no_clinical_values`, `test_failure_log_carries_error_code_but_no_clinical_values`, with negative control `test_privacy_check_detects_a_leaky_log_record`.
    * **No live calls in the default suite:** an injected fake OpenAI transport (`evals/openai_fakes.py`).
  * **Decisions** (2026-12-04):
    * The confidence field was renamed from `confidence_score` to `model_reported_confidence` (migration `0005`). It is null for hard-rule-only verdicts, which previously stored a synthetic `1.0`.
    * Clauses decided without chart evidence become `UNKNOWN_NEEDS_LABS`. In the first live run, `gpt-4o-mini` marked a HER2-positive patient INELIGIBLE through a `VIOLATED` clause citing "Not documented in chart", while the chart recorded HER2 IHC 3+. Consequence: with sparse charts, exclusion clauses the chart is silent on now yield Potentially Eligible rather than Eligible, which sends them to human review. Matches stored before this rule are not rewritten.
    * Every published requirement must be answered: skipped ones are retried once, then named as not evaluated and the verdict capped. Chosen over rejecting the whole answer (too many long trials would fail to evaluate) and over flagging without a retry (the skipped requirement can be the decisive one). Motivating case from the first live run: `gpt-4o-mini` answered 3 of 34 items for NCT06259929 and never evaluated "Confirmed HER2- disease" (I6) for a HER2-positive patient, returning Potentially Eligible. With the check, the follow-up answered all 31 skipped items and the verdict became Ineligible on I6, I5 (ER+ required) and I8 (no prior chemotherapy).
    * Unsplittable criteria text is now flagged and capped at Potentially Eligible, where it could previously come back Eligible.
    * `OPENAI_TIMEOUT_SECONDS` raised from 30 to 120 (per attempt). At 30 s, a 31-item follow-up with `gpt-4o-mini` timed out three times (about 90 s) and fell back to flagging all 31 items; at 120 s the same evaluation completed in 44 s end to end. Trade-off: during a real OpenAI outage a request can take up to 120 s × (1 + `OPENAI_MAX_RETRIES`) = 6 min to fail. Asking about skipped items in batches of about 10, which would allow a short timeout again, is the follow-up if long trials become common.
    * Checking that quoted evidence exists in the chart is deferred to a citation-fidelity eval in Phase 5 (US-5.3a). Until then, a hallucinated citation would not be detected.

* **US-2.4: Evaluate and Record a Patient–Trial Eligibility Assessment**
  * **Status:** Implemented · **Depends on:** US-1.5, US-2.2, US-2.3
  * **As a** Clinical Coordinator,
  * **I want to** evaluate a patient against a specific trial, keep the result, and review past results by patient, trial or verdict,
  * **So that** every assessment and its missing-workup flags are on record and tamper-evident before clinician sign-off (US-4.2).
  * **Acceptance Criteria:**
    * **Given** a known patient and trial, **when** I request an evaluation, **then** the hard criteria (US-2.2) are checked first, clause reasoning (US-2.3) runs only if they pass, and the result is saved and returned.
    * **[Safety]** **Given** the patient fails a hard criterion **and** I explicitly ask for the full clause analysis anyway, **then** the analysis is run and stored for review, but the verdict stays Ineligible. Hard rules always win.
    * **[Safety]** **Given** the trial publishes no eligibility criteria text, **then** no AI reasoning is attempted and the verdict is at most Potentially Eligible, flagged as criteria unavailable.
    * **Given** the pair was evaluated before, **then** I see one current result for the pair, while the audit trail keeps every evaluation.
    * **[Compliance]** Every evaluation is attributable to an identified person: a request that does not identify who is asking is rejected, and nothing is evaluated or saved.
    * **[Compliance]** Every evaluation adds an audit entry that records who requested it and why the verdict came out as it did: hard rules only, missing demographics, no criteria text, AI reasoning, or AI reasoning requested past a hard-rule exclusion. The result and its audit entry are saved together or not at all.
    * **[Compliance]** Every saved result records which AI model produced it, or that none did, and when it was evaluated.
    * **[Compliance]** **Given** AI reasoning ran, **then** the saved result and its audit entry record the exact requirements the AI was asked to judge (as numbered, or the original text if they could not be numbered) and a fingerprint of the trial's criteria text at that time. **Given** the trial is later re-synced with different text, **then** the earlier result still shows what it was judged against, and the fingerprint shows the text has changed.
    * **[Safety]** Every result is presented as an unreviewed recommendation pending clinician sign-off.
    * **[Safety]** **Given** the trial was re-synced or the patient's chart changed after the evaluation, **then** the result is marked stale so it is re-evaluated before anyone acts on it.
    * **[Safety]** **Given** the AI provider fails, **then** the evaluation fails, nothing is saved, and any previous result for the pair is left intact.
    * **Given** the AI provider is not configured, **then** I can still browse results and run evaluations that need no AI reasoning; evaluations that do need it fail clearly as provider unavailable.
    * A patient or trial that does not exist is reported as not found; a malformed ID is rejected as invalid input.
    * **[Compliance]** Every saved result, whether from AI reasoning or the hard rules alone, identifies the exact version of the patient's chart and of the trial record it was based on, by reference to those versions in the audit ledger, with fingerprints that prove each reference is the right one. Neither is copied into the result or its audit entry.
    * **Given** a saved result, **when** a reviewer opens it, **then** they see the requirements, the patient chart and the trial facts (status, age limits, sex) exactly as the evaluation used them, not as they are today; whether each of those records passes its integrity check; and whether the trial's criteria, the trial facts or the patient's chart have changed since.
    * **Given** saved results, **when** I list them, **then** I can filter by patient, trial and verdict, page through them, and see the verdict, missing-workup flags, staleness, review state and evaluation time without the full clause detail.
    * **Out of scope:** matching one patient across many trials (Phase 3, US-3.1/US-3.2) and one trial across many patients (US-3.3).
  * **Implementation & Guardrails:**
    * **Endpoints:** `POST /api/v1/eligibility/evaluate` (`{"patient_id", "nct_id", "force_llm": false}` → `TrialMatchRead`) and `GET /api/v1/eligibility/matches` (`Page[TrialMatchSummaryRead]`, `LimitQuery`/`OffsetQuery`, filters `patient_id`, `nct_id`, `overall_status`; the ID filters use the shared `PatientIdQuery` / `NctIdQuery` aliases, so a malformed or oversized filter is `422`). Unknown patient or trial → `404`, malformed ID or missing `X-Actor-ID` → `422`, AI provider failure or missing `OPENAI_API_KEY` → `502` with the US-2.3 codes (`OPENAI_UNAVAILABLE` when unconfigured). The audit action is `MATCH_EVALUATED`. *Verified by* `test_evaluate_returns_match_and_audits_actor_with_default_coordinator_role`, `test_list_filters_matches`, `test_list_pages_deterministically_and_omits_clause_detail`, `test_unknown_patient_or_study_is_404`, `test_malformed_request_is_422`, `test_list_rejects_invalid_filters`.
    * **Attribution.** `ClinicalActorContextDep` requires `X-Actor-ID` (no `system` fallback) and defaults `X-Actor-Role` to `COORDINATOR`. Ingestion and seeding keep their unattended defaults. Real authentication will replace the headers. *Verified by* `test_evaluate_without_actor_id_is_422_and_writes_nothing`, `test_evaluate_records_actor_headers`.
    * **One decision path** (`app/services/eligibility_service.py`). `EligibilityService._decide()` produces the verdict and reads and writes nothing (it may call the LLM); `_record()` then saves the match and the audit entry. The hard rules and verdict policy it applies live in `app/domain/` (`evaluate_prefilter`, `deterministic_assessment`, `finalize_llm_assessment`), so any future caller (cohort screening, sign-off, MCP) reuses them instead of re-implementing them.
    * **Evaluation paths.** The LLM runs only when the pre-filter passed (or `force_llm`) **and** criteria text exists. Otherwise `deterministic_assessment()` (`app/domain/eligibility_verdict.py`) produces the verdict and its `reason_for_change`: `PREFILTER_ONLY_REASON`, `MISSING_DEMOGRAPHICS_REASON` or `CRITERIA_UNAVAILABLE_REASON`. Without an AI provider configured, only evaluations that need the LLM fail. *Verified by* `test_prefilter_failure_skips_llm_and_audits_deterministic_ineligible`, `test_missing_demographics_skip_llm_and_store_potentially_eligible_with_flag`, `test_trial_without_criteria_text_skips_llm_and_is_never_eligible`, `test_prefilter_only_evaluation_needs_no_openai_configuration`, `test_llm_evaluation_without_openai_configuration_is_unavailable`.
    * **Hard rules win, and the order matters.** `finalize_llm_assessment()` (`app/domain/eligibility_verdict.py`) is the only place the order lives. First `flag_missing_demographics()` adds the "not recorded" flags and re-validates, so the US-2.3 guardrail caps the verdict (the rule lives in one place). Then `hold_prefilter_exclusion()` forces `INELIGIBLE` for any recorded-fact exclusion. It must run last because re-validation can lift an `INELIGIBLE` that has no violated clause. For the same reason, `EligibilityEvaluation.assessment` is `SkipValidation`: the assessment's validator mutates it in place, so wrapping it in a validated model re-capped a held `INELIGIBLE` to `POTENTIALLY_ELIGIBLE`. *Verified by* `test_force_llm_runs_reasoning_but_holds_the_prefilter_exclusion`, `test_failed_prefilter_holds_ineligible_and_keeps_clause_analysis`, `test_force_llm_with_missing_demographics_caps_an_llm_eligible`, `test_force_llm_with_exclusion_and_missing_data_stays_ineligible`, `test_finalize_caps_missing_data_before_holding_the_exclusion` (both seen to fail with the two steps swapped; the first also fails with `SkipValidation` removed).
    * **Nothing written on upstream failure.** The LLM call completes before any write, and the upsert and audit entry share the request's single `DbSessionDep` session. *Verified by* `test_upstream_failure_writes_no_match_and_no_audit_entry`, `test_upstream_failure_is_502_and_writes_nothing`, `test_failed_reevaluation_keeps_the_previous_match`.
    * **Provenance.** `llm_model` and `model_reported_confidence` (both `NULL` when no model ran), `force_llm`, pre-filter reasons and `evaluated_at` (application clock) are stored on the match; the audit payload is the full `TrialMatchRead` snapshot. *Verified by* `test_reevaluation_updates_the_pair_and_appends_a_second_audit_entry`.
    * **Inputs referenced, not copied.** Patient: `evaluated_patient_audit_entry_id` (FK to the `PATIENT_SEEDED` entry) and `evaluated_patient_sha256` over the `PatientClinicalContext` used, migration `0008`. Trial: `evaluated_study_audit_entry_id` (FK to the `STUDY_INGESTED` entry) and `evaluated_study_sha256` over `StudyEvaluationRecord` (`nct_id`, `brief_title`, `overall_status`, `conditions`, `eligibility_criteria_raw`, `sex`, `min_age_years`, `max_age_years`), migration `0009`. Digests are `record_sha256` (`app/domain/input_fingerprint.py`; the ledger's canonical-JSON SHA-256). Audit entity and action names are shared from `app/core/audit_events.py`. `EligibilityService._version_reference` takes `AuditLogRepository.latest_event()` and keeps a reference only if the record rebuilt from that entry reproduces the fingerprint; otherwise (no audited version, or a write committed in between) it stays NULL and `eligibility.input_version_unreferenced` is logged with the entity. Recorded for **every** evaluation, hard-rule-only included. All four fields are in `TrialMatchRead`, so the `MATCH_EVALUATED` snapshot binds the verdict to both versions without duplicating them. *Verified by* `test_llm_evaluation_references_the_audited_chart_version`, `test_evaluation_references_the_audited_trial_version` (both seen to fail with the reference not saved), `test_hard_rule_only_evaluation_still_references_its_inputs` (seen to fail with references recorded only when the model ran), `test_unaudited_chart_is_fingerprinted_but_left_unreferenced`, `test_unaudited_trial_is_fingerprinted_but_left_unreferenced`.
    * **Review detail.** `GET /api/v1/eligibility/matches/{match_id}` → `TrialMatchDetailRead`: `TrialMatchRead` plus `evaluated_patient_chart` / `evaluated_study` (rebuilt from the referenced entries via `get_event()`; the chart never includes location), `evaluated_patient_chart_verified` / `evaluated_study_verified` (entry passes `verify_entry` **and** reproduces the fingerprint), and `criteria_changed_since_evaluation` (null when no model ran), `patient_chart_changed_since_evaluation`, `study_changed_since_evaluation` (current digest ≠ stored digest; null when not recorded). `TrialMatchRepository.get_detail` additionally loads the patient's `PatientClinicalContext` columns and the study's `StudyEvaluationRecord` columns. These change flags are informational; `is_stale` is unchanged. *Verified by* `test_detail_shows_the_chart_as_evaluated_after_a_reseed`, `test_detail_shows_the_trial_as_evaluated_after_a_reingest`, `test_detail_marks_a_tampered_chart_entry_as_unverified` (seen to fail with verification bypassed), `test_detail_marks_a_tampered_trial_entry_as_unverified`, `test_match_detail_returns_the_chart_as_evaluated_without_location`, `test_unknown_match_detail_is_404`, `test_malformed_match_id_is_422`, `test_unknown_match_is_not_found`.
    * **Every chart and study change must be audited**, or there is no version to reference: only `SyntheticPatientService` may call `upsert_patient` and only `StudyService` may call `upsert_study` (guardrail 7). *Verified by* `test_only_the_audited_services_write_charts_and_studies`, with negative control `test_audited_write_guardrail_flags_bypasses`. Test fixtures that write charts and studies directly (`seed_eligibility_fixtures`) exercise the unreferenced path on purpose.
    * **Ledger TRUNCATE test.** `trial_matches` now references `audit_logs`, so a plain `TRUNCATE audit_logs` is refused by the foreign key before the append-only trigger runs; `test_database_rejects_changing_written_entries` therefore uses `TRUNCATE … CASCADE`, which only the trigger can stop.
    * **Evaluated criteria are frozen with the match.** Columns `evaluated_criteria` (JSONB list of `CriterionItem`: `criterion_id`, `clause_type`, `text`, exactly as sent), `evaluated_criteria_raw` (the free text sent when it could not be numbered) and `evaluated_criteria_sha256` (`criteria_text_sha256` of the study's `eligibility_criteria_raw` at evaluation), migration `0007`. Filled by `EligibilityService` only when the model ran; empty/null for hard-rule-only verdicts. They are part of `TrialMatchRead`, hence the response and the `MATCH_EVALUATED` audit snapshot, and deferred with `raiseload` on list pages. Clause `criterion_id`s and "Criteria not evaluated: …" flags refer to this list, not to the study's current text. *Verified by* `test_llm_evaluation_freezes_the_numbered_criteria_and_text_digest`, `test_unnumbered_criteria_are_frozen_as_the_raw_text_sent`, `test_reingested_criteria_leave_the_stored_record_intact` (all seen to fail with the record not saved), `test_prefilter_only_evaluation_records_no_evaluated_criteria`, `test_list_never_loads_bulky_columns_or_parent_collections` (seen to fail with the deferral removed).
    * **Staleness and review state are computed on read** (no columns). `is_stale` compares `evaluated_at` with study `last_synced_at` and patient `updated_at`, which the repository loads via `load_only`. The inputs are `exclude=True` fields, kept out of responses and audit snapshots. `review_status` is always `PENDING_REVIEW` until US-4.2 adds sign-off. A re-sync marks a match stale even when the criteria did not change, which is conservative by design. *Verified by* `test_fresh_match_is_current_and_pending_review`, `test_match_turns_stale_when_its_inputs_change_after_evaluation`.
    * **OpenAI is optional.** `app.main.lifespan` opens the upstream clients through `open_upstream_clients()` (`app/core/upstream_clients.py`), which creates the `AsyncOpenAI` client only when `OPENAI_API_KEY` is set; otherwise the reasoner is `None`. *Verified by* `test_without_api_key_openai_is_absent_and_http_closes_with_the_stack`, `test_with_api_key_both_clients_open_and_close_with_the_stack`, `test_prefilter_only_evaluation_needs_no_openai_configuration`, `test_prefilter_exclusion_works_without_openai_configured`, `test_llm_evaluation_without_openai_configured_is_502`.
    * **Data model.** Migrations `0004_trial_matches.py` and `0005_model_reported_confidence.py`. `0005` refuses to run while any stored match carries the retired `MISSING_DEMOGRAPHICS` code, because rewriting a clinical verdict in a migration would bypass the audit trail. `TrialMatch` (`app/models/trial_match.py`) has `UniqueConstraint("synthetic_patient_id", "study_id")` named by `Base`. The foreign key is `synthetic_patient_id` (UUID) so that `patient_id` always means the natural `SYNTH-PT-*` key the API exposes. Relationships are `lazy="raise"`, so every query must name its loads.
    * **Logs** carry IDs, verdict, whether the LLM ran, and latency only. *Verified by* `test_evaluation_log_carries_ids_and_verdict_only`.
    * **Where:** `TrialMatchRepository`, `EligibilityService`, `app/domain/eligibility_verdict.py`, `app/routers/eligibility.py`.
  * **Decisions** (2026-12-04):
    * Clinical evaluations require an identified actor. Previously they were audited as `system` / `COORDINATOR`, so the ledger claimed a coordinator acted when nobody was identified.
    * `is_stale` and `review_status` were added now, so clinician sign-off (US-4.2) needs no contract change.
    * Malformed `patient_id` / `nct_id` filters on the match list are invalid input (`422`), as in the evaluate request. Previously a filter such as `nct_id=nct123` returned an empty page.
    * The trial version is referenced the same way (migration `0009`), and both references are now recorded for every evaluation, hard-rule-only included: an "INELIGIBLE: SEX_MISMATCH" or "AGE_ABOVE_MAXIMUM" depends on the chart's demographics and the trial's limits and status, which re-sync overwrites. The numbered criteria list stays copied on the match (it is derived by our splitter, which may change, and is public registry text). Checked before building: all 31 dev-database studies rebuilt from their latest `STUDY_INGESTED` entry exactly.
    * The patient chart each evaluation judged is recorded by reference to its `PATIENT_SEEDED` audit entry plus a fingerprint, rather than copied onto the match (chosen 2026-12-04). The reviewer's screen is the same either way; referencing keeps one copy per chart version instead of one per evaluation, which limits how many copies of clinical data exist once real patient data is involved. The cost is a dependency on every chart change being audited, enforced by guardrail 7. Matches stored before migration `0008` have no reference and are not backfilled. Checked before building: for all 15 dev-database patients, the chart rebuilt from the latest audit entry reproduced the data sent to the model exactly.
    * Each match stores the criteria it was evaluated against, plus a SHA-256 of the criteria text. Without them, re-ingestion (which overwrites the study's text) left stored `criterion_id`s and "not evaluated" flags pointing at requirements that might no longer exist or be renumbered, and the audit entry could not show what the verdict was judged against. Matches stored before migration `0007` keep an empty list and null digest: they are not backfilled from the study's current text, which may differ from what was evaluated. Duplicating the criteria on every match (several KB each) is accepted for now; revisit with a shared, content-addressed criteria table if cohort screening (US-3.3) stores one trial against many patients.
    * The pure verdict rules moved to `app/domain/eligibility_verdict.py`, where the domain import guardrail proves they do no I/O; the public API is unchanged (OpenAPI diffed identical). A further split into a separate decision engine, input-provenance component and reasoner Protocol was tried and reverted as premature: no second caller exists yet. Extract them when cohort screening (US-3.3) or sign-off (US-4.2) actually needs the decision without single-pair persistence, and split the read side into a `TrialMatchService` when US-4.2 adds review reads.
    * **Open:** `is_stale` still uses timestamps only, so any re-sync marks a match stale even when the criteria are unchanged. Comparing `evaluated_criteria_sha256` with the study's current text would make it exact; changing the stale rule is a separate decision.

---

## Phase 3 (Week 3): Two-Stage Hybrid RAG (`pgvector`), Geospatial Site Ranking & Cohort Screening
*Focus: Combining deterministic SQL filters with vector similarity, Haversine distance ranking, and reverse Trial-to-Patient screening.*

* **US-3.1: Two-Stage Hybrid Protocol Retrieval (`SQL + pgvector`)**
  * **As an** AI Platform Engineer,
  * **I want** eligibility criteria embedded into `pgvector` during ingestion and queried after deterministic SQL demographic filtering,
  * **So that** impossible matches are eliminated instantly while clinically relevant studies rank at the top.
  * **Acceptance Criteria:**
    * Stage 1 excludes trials where `overall_status != "RECRUITING"`, `sex` is neither `"ALL"` nor `patient.sex`, `min_age_years > patient.age_years`, or `max_age_years < patient.age_years`.
    * Stage 2 ranks surviving studies via `pgvector` cosine distance, falling back gracefully to `last_synced_at DESC` ordering when `criteria_embedding` is `NULL`.
  * **Implementation & Guardrails (planned):**
    * **SQL stage 1 is only a speed-up.** `evaluate_prefilter` (US-2.2) stays the authority on hard rules. A parity test runs the SQL filter and `evaluate_prefilter` over the synthetic cohort and asserts SQL never excludes a pair the Python check passes, so the rule is not quietly expressed twice.

* **US-3.2: Geospatial Recruiting Site Ranking Within Travel Radius**
  * **As a** Patient Navigator,
  * **I want** eligible trials paired with the nearest recruiting hospitals within the patient's maximum driving distance,
  * **So that** patients are only referred to convenient treatment centers.
  * **Acceptance Criteria:**
    * Sites with valid coordinates where `distance_miles > patient.max_travel_miles` are excluded, and remaining sites are sorted ascending by Haversine distance (miles).
    * Sites missing `latitude`/`longitude` are retained at the bottom of the list (`distance_miles = None`) rather than silently dropped.

* **US-3.3: Reverse Trial-to-Patient Cohort Screening (`1 Trial -> N Patients`)**
  * **As a** Clinical Trial Recruiter,
  * **I want to** screen our synthetic EHR patient registry against a specific `NCT ID`,
  * **So that** I can rapidly build an outreach shortlist to meet study enrollment targets.
  * **Acceptance Criteria:**
    * `POST /api/v1/matches/screen-cohort` applies the study's demographic/condition filters in SQL, runs clinical reasoning across surviving candidates, calculates distance to the nearest recruiting site, and logs a `COHORT_SCREENING` audit event.
  * **Implementation & Guardrails (planned):**
    * **Same decision as a single pair.** Each candidate is decided and recorded through the same steps as a single pair (`EligibilityService._decide` / `_record`, US-2.4; extract them then if a separate service needs them), so a cohort verdict can never differ from a single-pair verdict for the same inputs.
    * **Bounded and failure-tolerant.** A semaphore caps concurrent LLM calls. One candidate's upstream failure is reported for that candidate and does not abort the cohort.
    * **Audit.** One `MATCH_EVALUATED` entry per stored candidate, plus one `COHORT_SCREENING` entry for the run.

---

## Phase 4 (Week 4): Stateful LangGraph HITL Workflow, Coordinator Co-Pilot & MCP Server
*Focus: Durable PostgreSQL thread checkpointing, multi-turn coordinator chat, mandatory human sign-off, and MCP tool interoperability.*

* **US-4.1: Multi-Turn Coordinator Co-Pilot Q&A**
  * **As a** Clinical Trial Coordinator,
  * **I want to** ask follow-up questions about why a patient met or failed specific protocol rules within the same session,
  * **So that** I can clarify borderline clinical edge cases before consulting the principal investigator.
  * **Acceptance Criteria:**
    * LangGraph persists thread state and message history in PostgreSQL via `AsyncPostgresSaver` keyed by `thread_id`.
* **US-4.2: Mandatory Human-in-the-Loop (HITL) Sign-Off Gate**
  * **As a** Clinical Safety & Compliance Reviewer,
  * **I want** every AI trial recommendation to pause at an approval checkpoint until an authorized coordinator submits a signed determination,
  * **So that** no patient referral is finalized without human clinical oversight.
  * **Acceptance Criteria:**
    * LangGraph suspends execution at `human_review_gate` (`interrupt()`) until `POST /api/v1/matches/review` resumes the thread (`Command(resume=...)`) with `reviewer_id`, `approved`, and `reason_for_change`, writing a `HUMAN_IN_THE_LOOP_SIGNOFF` audit entry.
  * **Implementation & Guardrails (planned):**
    * **The AI verdict is never edited.** The reviewer's decision is a separate append-only `MatchDetermination` referencing the match and the `MATCH_EVALUATED` audit entry it reviewed, so the record always shows both what the AI said and what the human decided. The graph node in `app/agents/` calls services; it does not decide eligibility itself.

* **US-4.3: Model Context Protocol (MCP) Tool Server**
  * **As an** Enterprise AI Platform Architect,
  * **I want** local trial search and live ClinicalTrials.gov lookups exposed as standardized MCP tools,
  * **So that** external AI assistants (such as Claude Desktop or hospital co-pilots) can query recruiting trials directly.
  * **Acceptance Criteria:**
    * `app/mcp_server.py` exposes `search_local_trials` and `fetch_live_ctgov_study` via `FastMCP`, delegating strictly through Application Services within explicit `AsyncSessionLocal` transaction blocks.

---

## Phase 5 (Weeks 5–6): PII Scrubber, Two-Pane Streamlit UI, Automated Evals & Cloud Deployment
*Focus: Input sanitization, multi-mode reviewer UI, CI evaluation gates, Docker/AWS deployment, and 90-second portfolio demo.*

* **US-5.1: Automated PII Redaction Guardrail**
  * **As a** Healthcare Security Architect,
  * **I want** accidental identifiers (SSNs, phone numbers, MRNs, emails) scrubbed from free-text clinical notes prior to LLM transmission,
  * **So that** sensitive patient information never reaches external model APIs.
  * **Acceptance Criteria:**
    * `app/core/pii_scrubber.py` redacts US SSNs (`[REDACTED_SSN]`), phone numbers (`[REDACTED_PHONE]`), email addresses (`[REDACTED_EMAIL]`), and `MRN-`/`MRN:` tokens (`[REDACTED_MRN]`) while preserving clinical lab values (e.g., `eGFR 68.5`, `ECOG 1`) intact.
  * **Implementation & Guardrails (planned):**
    * **Cannot be bypassed.** Introduce a reasoner Protocol at this point, and wrap the LLM reasoner in a `ScrubbingReasoner` applied in `app/core/dependencies.py`, with a guardrail test asserting the dependency factory never returns an unwrapped reasoner.

* **US-5.2a: Point-of-Care Streamlit Workbench (`Patient -> Trials`)**
  * **As a** Clinical Trial Coordinator,
  * **I want** a two-pane web UI with cited trial verdicts, nearest recruiting sites, a multi-turn Co-Pilot chat pane, and a 21 CFR Part 11 sign-off form,
  * **So that** I can evaluate patients, ask clarifying questions, and commit audited referral approvals in one screen.
  * **Acceptance Criteria:**
    * Sidebar triggers CT.gov ingestion and loads editable synthetic patient presets; Left Pane renders cited criteria and HITL sign-off; Right Pane runs persistent multi-turn chat backed by `thread_id`.

* **US-5.2b: Recruiter Cohort Screening Tab (`Trial -> Patient Cohort`)**
  * **As a** Clinical Trial Recruiter,
  * **I want** a dedicated cohort screening tab where I can enter any ingested `NCT ID` and view ranked patient candidates,
  * **So that** I can build outreach shortlists visually without calling raw REST APIs.
  * **Acceptance Criteria:**
    * Tab 2 invokes `POST /api/v1/matches/screen-cohort` and displays ranked candidates with verdicts, missing lab flags, and nearest recruiting site distances.

* **US-5.3a: Automated Clinical Evals & GitHub Actions CI**
  * **As an** AI Engineering Lead,
  * **I want** automated `pytest` clinical accuracy/citation evals, Ruff linting, Pyright type checks, and Docker build verification running on every push,
  * **So that** regressions are caught automatically before deployment.
  * **Acceptance Criteria:**
    * `.github/workflows/ci.yml` runs `ruff`, `pyright`, `pytest evals/ -v`, and `docker build` cleanly on every push and pull request.

* **US-5.3b: Full-Stack Dockerization, AWS Deployment & 90-Second Demo**
  * **As a** Hiring Manager or Stakeholder,
  * **I want** a single-command Docker Compose stack, a live AWS ECS/Fargate deployment, and a 90-second video walkthrough linked in `README.md`,
  * **So that** I can evaluate the architecture and live product in minutes.
  * **Acceptance Criteria:**
    * Multi-stage `Dockerfile` and `docker-compose.yml` launch `db`, `api` (auto-migrating via Alembic), and `ui` cleanly, and `README.md` features the Mermaid diagram, CI badge, and 90-second demo video (`docs/demo_script.md`).