## Overview
The **Bi-Directional Clinical Trial Eligibility & Site Matching Agent** automates clinical trial pre-screening and hospital site matching using 100% public **ClinicalTrials.gov v2 REST API** data and **synthetic FHIR-aligned patient profiles** (zero PHI/PII). 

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
  * **Implementation & Guardrails:**
    * **Correlation.** `RequestContextMiddleware` (`app/core/middleware.py`) is pure ASGI. It accepts `X-Request-ID` matching `^[A-Za-z0-9._-]{1,128}$` and otherwise generates a UUID hex. The ID is stored in the `request_id_ctx` ContextVar and in `scope["state"]` (the 500 handler runs after the ContextVar is reset), and echoed on every response. *Verified by* `test_health_returns_status_and_request_id`, `test_valid_inbound_request_id_is_propagated`, `test_unsafe_inbound_request_id_is_replaced`.
    * **Access log.** One `request.completed` event on the shared `app.http` logger, with `method`, `path`, `status_code` and `duration_ms`, at `ERROR` for `5xx`. The query string is not logged. No test asserts the event's fields.
    * **Structured JSON.** `StructuredJsonFormatter` (`app/core/logging.py`) writes single-line JSON to stdout and merges `extra` fields without letting them override the envelope. `configure_logging()` routes uvicorn through it and silences `uvicorn.access` as a duplicate (not covered by a test). *Verified by* `test_formatter_emits_single_line_json_with_extras`.
    * **Reserved `extra` keys.** A key that shadows a `LogRecord` attribute raises `KeyError`, but only when that level is enabled, so an AST scan fails the build instead. *Verified by* `test_log_extra_keys_do_not_shadow_log_record_attributes`, with negative control `test_log_extra_guardrail_flags_reserved_keys`.
    * **Per-feature privacy checks.** Each feature that logs clinical context proves its own log lines are clean, e.g. `test_success_log_carries_telemetry_but_no_clinical_values` and `test_evaluation_log_carries_ids_and_verdict_only`.
    * **Exception messages never reach the logs.** Messages routinely carry data: SQLAlchemy errors embed bound parameters, and the asyncpg driver quotes the offending value. The redaction therefore lives in `StructuredJsonFormatter`, the one place every log line passes through. That covers the middleware's `request.unhandled_exception` and the copy that Starlette re-raises for the server to log. Each exception is logged as `exception_type`, `exception_chain` (types of its causes) and `exception_stack` (frames, which show source lines but never values). Full messages are logged only when `ENVIRONMENT=local` (`create_app()` → `configure_logging(include_exception_messages=…)`). *Verified by* `test_exception_log_keeps_types_and_frames_but_no_messages`, with negative control `test_exception_messages_are_logged_only_when_enabled`, and end to end by `test_database_error_reaches_no_log_line_or_response` (seen to fail with messages enabled).
    * **Bound parameters hidden at the source.** The engine is created with `hide_parameters=True`, so database errors no longer embed parameter values, even in local logs. The driver's own message can still quote a value, which is why the formatter redaction above is the real guarantee. *Verified by* `test_engine_hides_bound_parameters_in_errors`.
  * **Decisions** (2026-12-04):
    * Unexpected failures are logged by type and stack frames, without messages, except on a developer's own machine. Previously a database failure while saving a chart would have written the chart's values to stdout.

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
    * **Migrations.** Alembic, async; `0001_enable_pgvector.py` runs `CREATE EXTENSION IF NOT EXISTS vector`. *Verified by* `test_schema_is_migrated_to_head`, `test_tables_exist_at_head`, `test_criteria_embedding_is_a_pgvector_column`. Downgrades are not exercised by any test.
    * **No drift.** `alembic check` is a verification gate (`CLAUDE.md` §6), not a pytest test. Every model module must be imported in `app/models/__init__.py`, or autogenerate silently omits its table. *Verified by* `test_every_model_module_is_registered_in_models_package`, with negative control `test_model_registry_guardrail_flags_unimported_module`.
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
## Phase 1 (Week 1): ClinicalTrials.gov v2 Ingestion, Facility MDM & 21 CFR Part 11 Ledger
*Focus: Resilient external API integration, idempotent trial persistence, canonical hospital deduplication, directory read APIs, and immutable audit logging.*

* **US-1.1: ClinicalTrials.gov v2 API Client & Eligibility Normalization**
  * **As a** Clinical Data Operations Engineer,
  * **I want** a resilient integration client that fetches studies from ClinicalTrials.gov v2 and normalizes age and sex eligibility fields,
  * **So that** downstream services receive clean, strongly typed protocol data even when the upstream API experiences transient rate limits or missing fields.
  * **Acceptance Criteria:**
    * Queries ClinicalTrials.gov v2 `/studies` supporting optional filters (`condition`, `intervention`, `overall_status` defaulting to `["RECRUITING"]`, and `page_size` bounded `1..50`).
    * Retries transient upstream failures (`HTTP 429`, `502`, `503`, `504`, and request timeouts) up to **3 times** with exponential backoff (`1s, 2s, 4s`).
    * Raises a domain integration error after exhausting retries, returning an `HTTP 502` RFC 7807 `ProblemDetails` response containing `request_id`.
    * Normalizes age strings deterministically into integer years (`"18 Years"` → `18`, `"18 Months"` → `1`, `"6 Months"` → `0`, `"2 Weeks"` → `0`, `"N/A"` or missing → `None`) and defaults missing `sex` values to `"ALL"`.
  * **Technical Notes:**
    * Implement `ClinicalTrialsClient` in `app/clients/clinical_trials.py` using `httpx.AsyncClient` and Pydantic v2 DTOs (`ConfigDict(extra="ignore")`); raise `ExternalIntegrationError("ClinicalTrials.gov v2", ...)`.

* **US-1.2: Idempotent Protocol Ingestion & Upsert**
  * **As a** Clinical Data Operations Engineer,
  * **I want to** trigger protocol ingestion via an API endpoint that idempotently creates or updates studies by `NCT ID`,
  * **So that** re-running ingestion refreshes trial statuses and eligibility criteria without creating duplicate study records.
  * **Acceptance Criteria:**
    * `POST /api/v1/studies/ingest` validates request parameters (`page_size` `1..50`, returning `HTTP 422 ProblemDetails` on invalid bounds) and persists normalized studies into `studies`.
    * Re-ingesting an existing `NCT ID` updates mutable fields (`brief_title`, `official_title`, `overall_status`, `phase`, `conditions`, `interventions`, `eligibility_criteria_raw`, `sex`, `min_age_years`, `max_age_years`, `healthy_volunteers`, `last_synced_at`) without duplicating rows.
    * Returns an ingestion summary containing counts of studies fetched, created, and updated.
  * **Technical Notes:**
    * Model `Study` in `app/models/study.py` (including nullable `criteria_embedding` `Vector(1536)` for Phase 2); implement persistence in `StudyRepository` (`flush()` only) orchestrated by `StudyService`.

* **US-1.3: Canonical Research Facility Deduplication (MDM)**
  * **As a** Clinical Operations Manager,
  * **I want** physical hospitals shared across multiple studies—or listed multiple times within the same study—to resolve to a single canonical facility record,
  * **So that** our health-system site directory remains clean, free of duplicate hospital entries, and enriched with accurate coordinates.
  * **Acceptance Criteria:**
    * Computes a deterministic `SHA-256` natural key over whitespace-normalized, lowercase location attributes (`name`, `city`, `state`, `country`) so matching hospitals resolve to one record in `facilities`.
    * Links trials to canonical facilities Many-to-Many via `study_facilities`, preserving study-specific `recruitment_status`, `local_contact_name`, and `local_contact_email`.
    * Deduplicates repeated facility entries within the **same** study payload in memory prior to database flush (retaining non-null contact details) without violating uniqueness constraints.
    * Replaces stale `study_facilities` associations if a re-ingested study drops a previously linked site.
    * Backfills missing `latitude`, `longitude`, or `zip_code` on an existing canonical `Facility` when a newly ingested study provides them, without overwriting existing non-null values.
  * **Technical Notes:**
    * Model `Facility` in `app/models/facility.py` and `StudyFacility` (`UniqueConstraint("study_id", "facility_id")`) in `app/models/study_facility.py`; normalize key components with `" ".join(val.strip().lower().split())`.

* **US-1.4: Study Catalog & Facility Directory Read APIs**
  * **As a** Clinical Coordinator,
  * **I want** paginated REST endpoints to browse ingested trials, inspect a single study's sites, and search canonical facilities by state or city,
  * **So that** I can verify ingested protocols and explore participating hospital locations.
  * **Acceptance Criteria:**
    * `GET /api/v1/studies` returns a paginated catalog (`limit` `1..100`, default `20`; `offset >= 0`, default `0`; `total` count) ordered deterministically by `last_synced_at DESC, nct_id ASC`.
    * `GET /api/v1/studies/{nct_id}` returns full study details with hydrated `study_facilities` and canonical facility details, or `HTTP 404 ProblemDetails` (`ResourceNotFoundError`) when not found.
    * `GET /api/v1/facilities` returns a paginated facility directory (`limit` `1..100`, default `20`; `offset >= 0`, default `0`; `total` count) ordered by `facility_name ASC, id ASC`, supporting optional case-insensitive `state` and `city` query filters.
  * **Technical Notes:**
    * Expose thin `APIRouter` endpoints in `app/routers/studies.py` and `app/routers/facilities.py` delegating exclusively to `StudyService`.

* **US-1.5: Append-Only 21 CFR Part 11 Audit Ledger**
  * **As a** Quality & Regulatory Compliance Officer,
  * **I want** every protocol ingestion and system state change recorded in an immutable audit ledger with a cryptographic payload digest,
  * **So that** our data pipeline maintains tamper-evident traceability for regulatory inspections.
  * **Acceptance Criteria:**
    * Every ingested or updated study writes a `STUDY_INGESTED` audit record to `audit_logs` within the same database transaction as the study upsert.
    * Each record captures `entity_type`, `entity_id`, `action`, `actor_id`, `actor_role`, `reason_for_change`, timezone-aware UTC `recorded_at_utc`, `payload_snapshot`, and a deterministic `SHA-256` hex digest (`payload_sha256`) of the canonical JSON snapshot.
    * `actor_id` and `actor_role` are extracted from optional `X-Actor-ID` and `X-Actor-Role` request headers, defaulting to `"system"` and `"INGESTION_SERVICE"`.
    * The audit persistence layer exposes **only** an append operation (`log_event()`) with no update or delete methods.
  * **Technical Notes:**
    * Model `AuditLog` in `app/models/audit_log.py`; compute `payload_sha256` over `json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)` inside `AuditLogRepository.log_event()`.

* **US-1.6: Read-Only 21 CFR Part 11 Audit Trail & Integrity Verification API**
  * **As a** Quality & Regulatory Compliance Officer,
  * **I want** a paginated, read-only endpoint to inspect historical audit entries filtered by entity or action—with live cryptographic hash verification on every returned record,
  * **So that** auditors and clinical reviewers can trace system activity across studies, patients, and matches and immediately detect any post-hoc tampering.
  * **Acceptance Criteria:**
    * `GET /api/v1/audit-logs` returns a paginated list (`limit` `1..100`, default `20`; `offset >= 0`, default `0`; `total` count) ordered newest-first (`recorded_at_utc DESC, id DESC`).
    * Supports optional case-sensitive exact query filters for `entity_type` (e.g., `"Study"`), `entity_id` (e.g., `"NCT04812345"`), and `action` (e.g., `"STUDY_INGESTED"`).
    * Recomputes the canonical `SHA-256` digest of each entry's stored `payload_snapshot` on read and returns `integrity_verified: bool` (`true` when matching `payload_sha256`, `false` if altered).
    * Invalid pagination bounds (`limit < 1`, `limit > 100`, `offset < 0`) return an `HTTP 422` RFC 7807 `ProblemDetails` response.
    * The audit persistence layer remains strictly append-only (exposing only write/append and read/list operations, with zero update or delete methods).
  * **Technical Notes:**
    * Add `list_events(...)` to `AuditLogRepository` (`app/repositories/audit_log_repository.py`), implement `AuditLogService` (`app/services/audit_log_service.py`) computing `integrity_verified = compute_payload_sha256(entry.payload_snapshot) == entry.payload_sha256`, and expose a thin `APIRouter` in `app/routers/audit_logs.py`.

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
    * **Deterministic ordering.** `updated_at` comes from the application clock (`datetime.now(UTC)`), not Postgres `now()`, which would give every row in one transaction the same timestamp; `patient_id ASC` breaks ties. *Verified by* `test_list_patients_newest_first`.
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
    * **Where:** `SyntheticPatientService.generate()`; profile content in `app/services/synthetic_patient_profiles/`.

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
    * **One implementation of the hard rules.** `evaluate_prefilter(study, patient)` in `app/services/eligibility_prefilter.py` is the only place these rules live. Single-pair evaluation (US-2.4), cohort screening (US-3.3) and the SQL stage of hybrid retrieval (US-3.1) must call it, or be proven equivalent to it by a shared test table. They must never re-implement it.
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
    * **[Safety]** **Given** the analysis evaluated no inclusion criterion or no exclusion criterion, **then** the verdict is never Eligible, and the result says which kind was not checked. An Eligible verdict with nothing checked is an unsupported positive.
    * **[Safety]** Any confidence figure shown is labelled as the model's own estimate, not a probability, and is absent when no model produced the verdict.
    * **[Privacy]** Only the clinical facts needed to judge eligibility are sent to the AI provider. Location (city, ZIP, coordinates) and any identifier other than the synthetic patient ID are never sent.
    * **Given** the AI provider fails, **then** no verdict is produced and the failure says which of three things happened: the provider is temporarily unavailable (try again later), the provider rejected the request (fix the configuration or account), or the provider's answer was unusable.
  * **Implementation & Guardrails:**
    * **Verdict and clause values:** `EligibilityStatus` (`ELIGIBLE`, `POTENTIALLY_ELIGIBLE`, `INELIGIBLE`), `ClauseType` (`INCLUSION`, `EXCLUSION`), `ClauseStatus` (`SATISFIED`, `VIOLATED`, `UNKNOWN_NEEDS_LABS`).
    * **Upstream failure codes.** Every failure is an `ExternalIntegrationError` (`502 ProblemDetails`) with one of:
      * `OPENAI_UNAVAILABLE`: timeouts, connection errors, `5xx`, and transient `429` rate limits (`rate_limit_exceeded`), after the SDK's own retries.
      * `OPENAI_REQUEST_REJECTED`: non-retryable statuses (`400`/`401`/`403`, …) and `429` with `insufficient_quota`, which persists until the account is funded.
      * `OPENAI_INVALID_RESPONSE`: refusals, truncated output (`finish_reason="length"`), content-filter stops, or output that fails the assessment schema.
    * **The verdict cap is code, not prompt.** `TrialClinicalAssessment._apply_clinical_safety_guardrail` (`@model_validator(mode="after")`, `app/schemas/eligibility.py`) runs whenever an assessment is constructed, so no unchecked LLM verdict leaves the client. The system prompt states the same rules only to improve clause quality; the validator is the guarantee. *Verified by* `test_violated_clause_forces_ineligible`, `test_unknown_needs_labs_clause_caps_eligible_to_potentially_eligible`, `test_missing_information_flag_caps_eligible_to_potentially_eligible`, `test_violation_outranks_missing_information`, `test_all_satisfied_without_flags_preserves_eligible`.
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
    * **[Safety]** Every result is presented as an unreviewed recommendation pending clinician sign-off.
    * **[Safety]** **Given** the trial was re-synced or the patient's chart changed after the evaluation, **then** the result is marked stale so it is re-evaluated before anyone acts on it.
    * **[Safety]** **Given** the AI provider fails, **then** the evaluation fails, nothing is saved, and any previous result for the pair is left intact.
    * **Given** the AI provider is not configured, **then** I can still browse results and run evaluations that need no AI reasoning; evaluations that do need it fail clearly as provider unavailable.
    * A patient or trial that does not exist is reported as not found; a malformed ID is rejected as invalid input.
    * **Given** saved results, **when** I list them, **then** I can filter by patient, trial and verdict, page through them, and see the verdict, missing-workup flags, staleness, review state and evaluation time without the full clause detail.
    * **Out of scope:** matching one patient across many trials (Phase 3, US-3.1/US-3.2) and one trial across many patients (US-3.3).
  * **Implementation & Guardrails:**
    * **Endpoints:** `POST /api/v1/eligibility/evaluate` (`{"patient_id", "nct_id", "force_llm": false}` → `TrialMatchRead`) and `GET /api/v1/eligibility/matches` (`Page[TrialMatchSummaryRead]`, `LimitQuery`/`OffsetQuery`, filters `patient_id`, `nct_id`, `overall_status`). Unknown patient or trial → `404`, malformed ID or missing `X-Actor-ID` → `422`, AI provider failure or missing `OPENAI_API_KEY` → `502` with the US-2.3 codes (`OPENAI_UNAVAILABLE` when unconfigured). The audit action is `MATCH_EVALUATED`. *Verified by* `test_evaluate_returns_match_and_audits_actor_with_default_coordinator_role`, `test_list_filters_matches`, `test_list_pages_deterministically_and_omits_clause_detail`, `test_unknown_patient_or_study_is_404`, `test_malformed_request_is_422`.
    * **Attribution.** `ClinicalActorContextDep` requires `X-Actor-ID` (no `system` fallback) and defaults `X-Actor-Role` to `COORDINATOR`. Ingestion and seeding keep their unattended defaults. Real authentication will replace the headers. *Verified by* `test_evaluate_without_actor_id_is_422_and_writes_nothing`, `test_evaluate_records_actor_headers`.
    * **Evaluation paths** (`app/services/eligibility_service.py`). The LLM runs only when the pre-filter passed (or `force_llm`) **and** criteria text exists. Otherwise `_deterministic_assessment()` produces the verdict and its `reason_for_change`: `PREFILTER_ONLY_REASON`, `MISSING_DEMOGRAPHICS_REASON` or `CRITERIA_UNAVAILABLE_REASON`. *Verified by* `test_prefilter_failure_skips_llm_and_audits_deterministic_ineligible`, `test_missing_demographics_skip_llm_and_store_potentially_eligible_with_flag`, `test_trial_without_criteria_text_skips_llm_and_is_never_eligible`.
    * **Hard rules win, and the order matters.** On the LLM path, `flag_missing_demographics()` adds the "not recorded" flags and re-validates, so the US-2.3 guardrail caps the verdict (the rule lives in one place). `hold_prefilter_exclusion()` then forces `INELIGIBLE` for any recorded-fact exclusion. It must run last because re-validation can lift an `INELIGIBLE` that has no violated clause. *Verified by* `test_force_llm_runs_reasoning_but_holds_the_prefilter_exclusion`, `test_failed_prefilter_holds_ineligible_and_keeps_clause_analysis`, `test_force_llm_with_missing_demographics_caps_an_llm_eligible`, `test_force_llm_with_exclusion_and_missing_data_stays_ineligible` (seen to fail with the two steps swapped).
    * **Nothing written on upstream failure.** The LLM call completes before any write, and the upsert and audit entry share the request's single `DbSessionDep` session. *Verified by* `test_upstream_failure_writes_no_match_and_no_audit_entry`, `test_upstream_failure_is_502_and_writes_nothing`, `test_failed_reevaluation_keeps_the_previous_match`.
    * **Provenance.** `llm_model` and `model_reported_confidence` (both `NULL` when no model ran), `force_llm`, pre-filter reasons and `evaluated_at` (application clock) are stored on the match; the audit payload is the full `TrialMatchRead` snapshot. *Verified by* `test_reevaluation_updates_the_pair_and_appends_a_second_audit_entry`.
    * **Staleness and review state are computed on read** (no columns). `is_stale` compares `evaluated_at` with study `last_synced_at` and patient `updated_at`, which the repository loads via `load_only`. The inputs are `exclude=True` fields, kept out of responses and audit snapshots. `review_status` is always `PENDING_REVIEW` until US-4.2 adds sign-off. A re-sync marks a match stale even when the criteria did not change, which is conservative by design. *Verified by* `test_fresh_match_is_current_and_pending_review`, `test_match_turns_stale_when_its_inputs_change_after_evaluation`.
    * **OpenAI is optional.** `app.main.lifespan` owns the `AsyncOpenAI` client and creates it only when `OPENAI_API_KEY` is set; otherwise the reasoner is `None`. *Verified by* `test_prefilter_only_evaluation_needs_no_openai_configuration`, `test_prefilter_exclusion_works_without_openai_configured`, `test_llm_evaluation_without_openai_configured_is_502`.
    * **Data model.** Migrations `0004_trial_matches.py` and `0005_model_reported_confidence.py`. `0005` refuses to run while any stored match carries the retired `MISSING_DEMOGRAPHICS` code, because rewriting a clinical verdict in a migration would bypass the audit trail. `TrialMatch` (`app/models/trial_match.py`) has `UniqueConstraint("synthetic_patient_id", "study_id")` named by `Base`. The foreign key is `synthetic_patient_id` (UUID) so that `patient_id` always means the natural `SYNTH-PT-*` key the API exposes. Relationships are `lazy="raise"`, so every query must name its loads.
    * **Logs** carry IDs, verdict, whether the LLM ran, and latency only. *Verified by* `test_evaluation_log_carries_ids_and_verdict_only`.
    * **Where:** `TrialMatchRepository`, `EligibilityService`, `app/routers/eligibility.py`.
  * **Decisions** (2026-12-04):
    * Clinical evaluations require an identified actor. Previously they were audited as `system` / `COORDINATOR`, so the ledger claimed a coordinator acted when nobody was identified.
    * `is_stale` and `review_status` were added now, so clinician sign-off (US-4.2) needs no contract change.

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