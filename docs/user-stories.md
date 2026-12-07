## Overview
The **Bi-Directional Clinical Trial Eligibility & Site Matching Agent** automates clinical trial pre-screening and hospital site matching using 100% public **ClinicalTrials.gov v2 REST API** data and **synthetic FHIR-aligned patient profiles**. It holds no patient PHI or PII; the only personal data is the public professional contact details (name, email) that the registry publishes for trial sites.

It supports two core healthcare workflows:
1. **Point-of-Care Matching (`Patient → Top K Trials`):** Helps clinicians and coordinators find the trials most relevant to one patient, evaluate the top candidates, and see the nearest recruiting sites (US-3.4).
2. **Sponsor Cohort Screening (`Trial NCT ID → Ranked Patient Cohort`):** Helps clinical trial recruiters screen a synthetic EHR patient registry to fill study enrollment targets (US-3.3).

All AI recommendations produce clause-level protocol citations, flag missing pre-screen labs, pause at a mandatory **Human-in-the-Loop (HITL)** approval gate, and record every action in an append-only **21 CFR Part 11-inspired SHA-256 audit ledger**.

## How to Read These Stories

In clinical AI, *how* a rule is enforced is part of the requirement, so every story keeps its implementation detail attached:

* **Status** and **Depends on**.
* **As a / I want / So that**, written from a real user's point of view (see Personas). Platform work with no direct user is labelled an **Enabler**.
* **Acceptance Criteria**: observable behaviour, written from clinical and regulatory need rather than from what the code happens to do, in Given/When/Then where it helps. They are UI- and API-agnostic: endpoints, HTTP status codes, enum values and error codes belong in Implementation & Guardrails. Criteria tagged **[Safety]**, **[Compliance]**, **[Privacy]** or **[Security]** are non-negotiable domain constraints. A criterion marked **(Not yet met)** is a requirement the current code does not satisfy.
* **Implementation & Guardrails**: traceability only. For each tagged criterion: the enforcing mechanism and its module, the test that proves it (*Verified by*), accepted limitations, and the design decisions a future change must not undo. Private helpers, call order and field lists live in the code and its docstrings, not here. `evals/test_user_stories.py` fails if a *Verified by* test no longer exists, or if an implemented story names an `app/`, `evals/` or `alembic/` path that does not exist.
* **Open Decisions**: places where the current behaviour and the clinical or regulatory view disagree, each with a proposal. They are resolved by changing the code or by promoting the behaviour to an acceptance criterion, never by leaving them open indefinitely. Once resolved, each becomes a dated line under **Decisions** recording what changed and why.
* **Cross-story decisions** live in [decisions.md](decisions.md): rules that bind two or more stories, open questions shared between stories, and deferred work with the trigger to revisit it. A story's **Decisions** keep the detail; the log keeps one line of rule and reason, and points back here. A new story must comply with every accepted entry there or supersede it explicitly.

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
    * **Correlation.** `RequestContextMiddleware` (`app/core/middleware.py`, pure ASGI) accepts an inbound `X-Request-ID` only in a safe format (`[A-Za-z0-9._-]`, at most 128 characters), otherwise generates one, and echoes it on every response and log line, the `500` path included. *Verified by* `test_health_returns_status_and_request_id`, `test_valid_inbound_request_id_is_propagated`, `test_unsafe_inbound_request_id_is_replaced`.
    * **Access log.** One `request.completed` event per request (method, path, status, duration; `ERROR` for `5xx`; never the query string). No test asserts its fields.
    * **Structured JSON.** `StructuredJsonFormatter` (`app/core/logging.py`) writes single-line JSON and never lets `extra` fields override the envelope. `configure_logging()` also routes uvicorn through it (not covered by a test). *Verified by* `test_formatter_emits_single_line_json_with_extras`.
    * **Log key and event naming.** An AST scan fails the build when an `extra` key shadows a `LogRecord` attribute (which raises `KeyError`, but only when that level is enabled), is a generic unprefixed name or a `**` splat, or when an event name is not `noun.past_verb`. *Verified by* `test_log_extra_keys_do_not_shadow_log_record_attributes`, `test_log_extra_keys_are_domain_prefixed`, `test_log_event_names_are_noun_past_verb`, `test_app_error_log_events_are_noun_past_verb`, with negative controls `test_log_extra_guardrail_flags_reserved_keys`, `test_log_extra_prefix_guardrail_flags_generic_keys_and_splats`, `test_log_event_guardrail_flags_misnamed_events`.
    * **Per-feature privacy checks.** Each feature that logs clinical context proves its own log lines are clean, e.g. `test_success_log_carries_telemetry_but_no_clinical_values` and `test_evaluation_log_carries_ids_and_verdict_only`.
    * **Exception messages never reach the logs.** Database and driver errors embed the values that caused them, so `StructuredJsonFormatter`, the one place every log line passes through, logs an exception as its type, cause chain and stack frames only. Full messages are logged only when `ENVIRONMENT=local`. *Verified by* `test_exception_log_keeps_types_and_frames_but_no_messages`, with negative control `test_exception_messages_are_logged_only_when_enabled`, and end to end by `test_database_error_reaches_no_log_line_or_response` (seen to fail with messages enabled).
    * **Library payload dumps are capped.** `configure_logging()` puts a level floor on third-party loggers whatever `DEBUG` says, because at `DEBUG` the OpenAI SDK logs each request body, i.e. the patient chart. *Verified by* `test_debug_logging_never_dumps_llm_request_payloads` (seen to fail with the floor removed), with negative control `test_payload_check_detects_sdk_debug_logging`.
    * **Bound parameters hidden at the source.** The engine keeps bound parameters out of database errors. A driver message can still quote a value, so the formatter redaction above remains the real guarantee. *Verified by* `test_engine_hides_bound_parameters_in_errors`.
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
    * **Contract.** RFC 7807 `ProblemDetails` (`application/problem+json`, with `error_code` and `request_id`), registered by `register_exception_handlers()` (`app/core/error_handlers.py`) from one table of `AppError` subclasses: not found → `404`, business rule → `400`, upstream → `502`. Validation failures are `422 REQUEST_VALIDATION_ERROR`, other HTTP errors `HTTP_<status>`, anything else `500 INTERNAL_SERVER_ERROR`. *Verified by* `test_errors_render_as_problem_details`.
    * **Caller vs upstream.** `DomainError` and `ExternalIntegrationError` are siblings, so `except DomainError` never swallows an outage. *Verified by* `test_upstream_failures_are_not_business_rule_failures`.
    * **No echo, no internals.** A validation `detail` names the field and the problem only. `AppError.message` is returned verbatim, so it never carries upstream bodies or PHI; the cause is chained instead. *Verified by* `test_seed_rejects_stray_pii_field_without_echoing_it`, `test_unhandled_error_does_not_leak_internals`, `test_upstream_failures_map_to_external_integration_error`.
    * **Debug mode.** `DEBUG` is never forwarded to FastAPI, because Starlette's debug mode replaces the `500` handler with an HTML traceback page. *Verified by* `test_debug_mode_still_hides_internals`.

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
    * **Local database.** `docker-compose.yml` runs PostgreSQL with `pgvector` and a readiness healthcheck, published on loopback only because it uses a well-known password. *Verified by* `test_local_database_is_published_on_loopback_only`, with negative control `test_port_guardrail_flags_a_network_exposed_mapping`.
    * **Explicit configuration.** `ENVIRONMENT` and `DATABASE_URL` have no defaults in `Settings` (`app/core/config.py`), so a forgotten value fails at startup instead of silently running as `local` (full exception messages, US-0.1a) or with the development password. *Verified by* `test_settings_refuse_to_load_without_required_value`, with negative control `test_settings_load_when_required_values_are_given`.
    * **Migrations.** Async Alembic migrations, the first enabling the `vector` extension. The tests derive the expected state rather than hard-coding it: one Alembic head, equal to the stored version, and every mapped table present. Downgrades are not exercised by any test. *Verified by* `test_migration_chain_has_a_single_head`, `test_schema_is_migrated_to_head`, `test_tables_exist_at_head`, `test_criteria_embedding_is_a_pgvector_column`.
    * **No drift.** `alembic check` is a verification gate (`CLAUDE.md` §6), and the suite runs the same model-versus-schema comparison, server defaults included. *Verified by* `test_models_match_the_migrated_schema`, with negative control `test_drift_check_detects_a_column_missing_from_migrations`. A model module missing from `app/models/__init__.py` would be invisible to autogenerate. *Verified by* `test_every_model_module_is_registered_in_models_package`, with negative control `test_model_registry_guardrail_flags_unimported_module`.
    * **Deterministic names.** A naming convention on `Base.metadata` (`app/core/database.py`). *Verified by* `test_base_metadata_uses_project_naming_convention`, `test_naming_convention_renders_deterministic_constraint_names`.
    * **Test isolation.** `evals/conftest.py` pins `ENVIRONMENT=test` and a `<db>_test` database, refuses any other name because it drops and recreates the database, and rolls every test back inside an outer transaction. *Verified by* `test_process_is_pinned_to_disposable_test_database`, `test_non_disposable_database_names_are_refused`, `test_disposable_test_database_names_are_accepted`, `test_each_test_starts_clean_even_after_commit`, `test_job_style_session_reaches_test_database`.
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
    * **Request unit of work.** `get_db_session()` (`app/core/database.py`) gives each request one session that commits on success and rolls back on any failure; repositories never commit.
      * Proven over HTTP with a real write followed by each kind of failure (`400`, `502`, `500`). *Verified by* `test_request_unit_of_work_commits_on_success`, `test_request_unit_of_work_rolls_back_on_any_failure`.
      * The production dependency itself, against a recording session. *Verified by* `test_get_db_session_commits_once_on_success`, `test_get_db_session_rolls_back_and_reraises_on_any_failure`.
    * **Single Session Rule.** Sessions are injected only through `DbSessionDep`; a plain `Depends(get_db_session)` would open a second session whose commit runs after the response is sent. *Verified by* `test_application_routes_use_function_scoped_db_session`, with negative control `test_session_guardrail_flags_plain_depends_and_accepts_db_session_dep`.
    * **Other entry points** open an explicit transaction (`CLAUDE.md` §1). The first, the MCP server (US-4.3), does not exist yet, so only their database targeting is verified so far (`test_job_style_session_reaches_test_database`).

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
    * **Client.** `ClinicalTrialsClient.fetch_studies()` (`app/clients/clinical_trials.py`) queries the v2 `/studies` endpoint by condition, intervention and status (default `RECRUITING`). It fetches one page of at most 50 studies and never follows the next-page token. *Verified by* `test_default_query_params_map_to_ctgov_v2`, `test_explicit_filters_map_to_ctgov_v2_query_params`, `test_out_of_bounds_page_size_is_rejected_before_any_request`.
    * **Normalization at the boundary.** The registry's wire format is converted inside the client into `NormalizedStudy` / `NormalizedFacilityLocation` (`app/schemas/ingestion.py`), so nothing else sees it. Sites without a facility name are dropped, because a canonical facility needs a name. *Verified by* `test_parses_and_normalizes_realistic_study`, `test_minimal_study_with_missing_optional_modules_uses_safe_defaults`.
    * **Age and sex.** `normalize_age_years()` floors every limit to whole years (unparseable or `N/A` means no limit). Flooring both bounds is what guarantees no false exclusion, since patient ages are whole years. The code comment calls this "conservative"; it is deliberately permissive, and the LLM and clinician judge the boundary. `normalize_sex()` maps anything other than `FEMALE`/`MALE`/`ALL` to `ALL`. *Verified by* `test_normalize_age_years`, `test_normalize_sex`.
    * **Retries.** Bounded exponential backoff (3 retries, injected sleep) on `429`, `502`–`504`, timeouts and transport errors; `Retry-After` is not honoured. *Verified by* `test_recovers_from_429_then_503`, `test_recovers_from_timeout_then_transport_error`.
    * **Failure codes.** `502 ProblemDetails` with `CTGOV_UNAVAILABLE` (retries exhausted), `CTGOV_REQUEST_REJECTED` (any other non-success status, no retry) or `CTGOV_INVALID_RESPONSE` (body fails parsing). Messages never include the upstream body. *Verified by* `test_exhausted_retries_raise_external_integration_error`, `test_non_retryable_status_fails_fast`, `test_malformed_payload_raises_invalid_response`, `test_exhausted_retries_render_as_502_problem_details`.
    * **Accepted limitation: status filters are not validated locally.** They are free strings, so a typo such as `RECRUITNG` reaches the registry, which answers `400`; the caller gets `502 CTGOV_REQUEST_REJECTED` instead of `422`. `condition` and `intervention` have no length bound either.
  * **Decisions** (2026-12-04):
    * Status-filter validation is accepted as a low-priority limitation. Only an operator runs ingestion, the failure is loud, and nothing is written. If ingestion is ever exposed more widely, revisit with an enum of the v2 overall-status values.
    * The misleading "conservative" comment on age flooring is left as is; this story documents the real rule (deliberately permissive).

* **US-1.2: Keep the Local Trial Catalog in Step With the Registry**
  * **Status:** Implemented · 3 open decisions · **Depends on:** US-1.1, US-1.3, US-1.5
  * **As a** Clinical Data Operations Engineer,
  * **I want to** trigger an ingestion that creates new trials and refreshes existing ones in place,
  * **So that** re-running it updates statuses and eligibility criteria without ever duplicating a trial.
  * **Acceptance Criteria:**
    * **Given** I run an ingestion, **then** each fetched trial is created if new or updated in place if known, and I am told how many were fetched, created and updated, and which trials they were.
    * **Given** the same trials are ingested again, **then** no trial is duplicated, and every field the registry controls (titles, status, phase, conditions, interventions, eligibility criteria, sex, age limits, healthy-volunteer flag) reflects the latest fetch, along with when it was synced.
    * **[Compliance]** **Given** the registry fails during an ingestion, **then** nothing from that ingestion is saved.
    * **[Compliance]** Every ingested trial is recorded in the audit trail, attributed to whoever ran the ingestion, together with exactly what was received (US-1.5).
  * **Implementation & Guardrails:**
    * **Endpoint:** `POST /api/v1/studies/ingest` → `StudyIngestResponse` (counts fetched, created and updated, plus the trial IDs). Out-of-range input is `422`; registry failures are `502`. Callers who do not identify themselves are audited as `system` / `INGESTION_SERVICE`. *Verified by* `test_ingest_returns_summary_and_audits_as_default_actor`, `test_ingest_forwards_body_filters_to_ctgov`, `test_reingest_reports_updates`, `test_ingest_rejects_out_of_range_page_size`.
    * **Fetch before write.** `StudyService.ingest_studies()` fetches the whole page before writing anything, in the request's one transaction, so an outage leaves the database untouched. *Verified by* `test_upstream_outage_writes_nothing`, `test_upstream_outage_returns_502_problem_details_and_writes_nothing`.
    * **Idempotent upsert.** `StudyRepository.upsert_study()` keys on `nct_id` and overwrites every registry field. `last_synced_at` comes from the application clock, so trials synced in one batch keep distinct times. *Verified by* `test_upsert_inserts_new_study_with_site_links`, `test_reupsert_updates_in_place_without_duplicating`, `test_reingestion_counts_created_versus_updated`.
    * **Logs.** `studies.ingested` carries counts and latency only. *Verified by* `test_ingest_emits_structured_summary_log`.
    * **Where:** `Study` (`app/models/study.py`), `StudyRepository`, `StudyService`, `app/routers/studies.py`. Ingestion also refreshes each trial's searchable representation (US-3.1).
  * **Open Decisions:**
    1. **Nothing keeps the catalog in sync with the registry.** Every decision runs on the local copy (hard rules, AI evaluation, ranking, nearest sites), but a trial is only updated when a manual ingestion happens to fetch it again. Ingestion is search-driven: it fetches one page (at most 50) and filters on `RECRUITING` by default. So:
       * A trial that stops recruiting is never fetched again. It stays `RECRUITING` locally, keeps passing the hard rules and appearing as a candidate, and its matches never turn stale.
       * A trial that is still recruiting but falls outside the searches run (past the first page, or a condition nobody searches any more) keeps outdated eligibility criteria. New evaluations judge patients against the old text, and ranking uses an embedding of it.
       * Site recruitment status, contacts, and added or removed sites go stale the same way. A navigator could be pointed at a site that stopped enrolling, or never see a new one nearby (US-3.2).

       *Proposed:*
       * A scheduled sync, nightly to match how often the registry updates, that re-fetches every catalog trial by NCT ID with no status filter, so status, criteria, age/sex limits and sites all go through the existing audited upsert. Fetching only trials updated since the last sync needs confirming against the v2 API first, including whether site-level changes move a trial's last-update date.
       * A just-in-time re-fetch, by NCT ID, of the trials about to be decided on, both before AI evaluation (US-2.4, US-3.4) and before nearest sites are shown (US-3.2).
       * A freshness warning when a trial's `last_synced_at` is older than a threshold.
       * Accepted even then: the registry itself can lag a site that has stopped enrolling, which is one reason every result awaits clinician sign-off (US-4.2).
    2. **Registry corrections to hospital master data are never applied.** Facility records only fill missing fields (US-1.3), so a corrected address or coordinates upstream never replaces the stored value, and distances use the old one. *Proposed:* decide which fields an upstream correction may overwrite, and audit when it does.
    3. **Automatic sync would mark every match stale every night.** Any re-sync moves `last_synced_at`, which is all staleness looks at (the open item in US-2.4), even when only a site changed, which does not affect eligibility. *Proposed:* before turning on scheduled sync, base staleness on the trial facts and the criteria fingerprint the match recorded, not on the sync time.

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
    * **Natural key.** `facility_canonical_key()` (`app/core/hashing.py`) is a SHA-256 of name, city, state and country, ignoring case and spacing, with a separator so that shifted words cannot collide. Punctuation variants (`St. Jude` vs `St Jude`) still produce two sites, a known limitation. *Verified by* `test_canonical_key_matches_documented_normalized_form`, `test_canonical_key_ignores_case_and_whitespace`, `test_canonical_key_treats_none_as_empty`, `test_canonical_key_distinguishes_different_sites`.
    * **Batched upsert.** `FacilityRepository.upsert_many()` resolves every location on the page before any trial links to it. Known race: two concurrent ingestions inserting the same new hospital can collide on its unique key (follow-up: `INSERT … ON CONFLICT`). *Verified by* `test_upsert_many_collapses_duplicates_and_merges_missing_geo`, `test_upsert_many_reuses_canonical_facility_across_studies`, `test_ingest_dedupes_facilities_shared_across_studies`, `test_upsert_many_with_no_locations_is_a_no_op`.
    * **Fill only what is missing.** One rule, `missing_field_updates()` (`app/schemas/ingestion.py`), serves both the merge of duplicate listings and the backfill of stored sites; coordinates are only ever taken as a pair. *Verified by* `test_missing_field_updates_fills_only_fields_the_current_record_lacks`, `test_upsert_many_backfills_only_missing_values`, `test_upsert_many_never_overwrites_existing_values`, `test_upsert_many_ignores_half_coordinate_pairs`.
    * **Trial–site links.** Each trial's links are synced to match the latest payload exactly, one link per trial and hospital, and each link's recruitment status and contact mirror the registry. *Verified by* `test_duplicate_hospital_in_one_study_becomes_one_merged_link`, `test_reupsert_removes_stale_links_but_keeps_canonical_facility`, `test_upsert_rejects_locations_without_canonical_facility`.
    * **Site contacts are personal data.** Site contact names and emails are real staff details from the public registry. They are stored, returned by the trial detail API, and written into the immutable `STUDY_INGESTED` snapshot, where they can never be erased. They are not patient data, are never sent to the LLM, and are never logged.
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
      * `GET /api/v1/studies` → `Page[StudySummaryRead]`, most recently synced first, ties broken by trial ID. Summaries never load sites.
      * `GET /api/v1/studies/{nct_id}` → `StudyDetailRead` with every site; an unknown ID is `404`, and the criteria embedding is never exposed.
      * `GET /api/v1/facilities` → `Page[FacilityRead]` by name, then ID, with optional `state` / `city` filters.
      * Every list follows the shared pagination contract (`CLAUDE.md` §1), with totals counted after filtering.
      * *Verified by* `test_list_studies_paginates_most_recently_synced_first`, `test_list_studies_breaks_sync_time_ties_by_nct_id`, `test_list_studies_does_not_load_sites`, `test_get_by_nct_id_eagerly_loads_sites_and_facilities`, `test_get_study_returns_nested_facilities`, `test_get_unknown_study_returns_404_problem_details`, `test_list_facilities_paginates_in_name_order`, `test_list_facilities_breaks_name_ties_by_id`, `test_list_facilities_filters_case_insensitively_and_trimmed`, `test_list_facilities_blank_filter_means_no_filter`, `test_list_facilities_page_past_end_keeps_filtered_total`, `test_list_studies_rejects_out_of_range_pagination`, `test_list_facilities_rejects_out_of_range_pagination`.
    * **Trial ID bounds.** `{nct_id}` uses the shared `NctIdPath` alias (`app/routers/params.py`): the same pattern and length limit as the eligibility request, so malformed or oversized IDs are `422`. *Verified by* `test_get_study_rejects_malformed_nct_id_as_invalid_input` (seen to fail without the bounds).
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
    * **Insert-only surface.** `AuditLogRepository` (`app/repositories/audit_log_repository.py`) exposes only `log_event()` and reads, and never commits, so each entry shares the caller's transaction. *Verified by* `test_repository_exposes_only_append_and_read`, `test_log_event_flushes_row_with_generated_id_and_utc_timestamp`, `test_uncommitted_event_is_discarded_on_rollback`, `test_reason_for_change_is_optional`.
    * **Database-level immutability.** Triggers reject `UPDATE`, `DELETE` and `TRUNCATE` on the ledger. A superuser or the table owner can still disable them (which is how the tests simulate an attacker), so the digests remain the tamper-evidence mechanism. *Verified by* `test_database_rejects_changing_written_entries` (seen to fail with the trigger neutralised).
    * **Digest.** `payload_sha256` is a canonical-JSON SHA-256 (`app/core/hashing.py`), and `verify_entry()` is the one implementation, used by writer and reader alike. The snapshot is stored in exactly the form that was hashed.
      * **Version 2** (current) covers entity, action, actor and role, reason, recorded time and snapshot.
      * **Version 1** (entries before migration `0006`) covers the snapshot only and keeps verifying under it. An unknown version fails verification instead of being trusted.
      * *Verified by* `test_altering_any_attribution_field_fails_verification` (seen to fail with a snapshot-only digest), `test_legacy_entries_still_verify_by_their_snapshot`, `test_unknown_digest_version_fails_closed`, `test_digest_is_independent_of_key_order_including_nested_uuid_and_datetime`, `test_digest_is_lowercase_64_char_hex_of_the_documented_canonical_form`, `test_any_change_produces_a_distinct_digest`, `test_snapshot_is_stored_as_verifiable_jsonb`.
    * **Time and order.** `recorded_at_utc` comes from an injected application clock (naive times are rejected), not the transaction-start time, and an insertion sequence keeps the order entries were written in. *Verified by* `test_entries_in_one_transaction_get_their_own_time_in_written_order` (seen to fail with a fixed time), `test_naive_clock_is_rejected`.
    * **Producers.** `STUDY_INGESTED` (US-1.2), `PATIENT_SEEDED` (US-2.1a/b) and `MATCH_EVALUATED` (US-2.4), each attributed from the actor headers. *Verified by* `test_ingest_writes_verifiable_study_ingested_audit_per_study`, `test_ingest_records_actor_headers_in_audit_log`, `test_ingest_rejects_oversized_actor_header`.
    * **Remaining limits.**
      * Deleting an entry with the trigger disabled is not detectable, because entries are not hash-chained.
      * Attribution changes to version-1 entries are not detectable (their digest never covered those fields).
      * A downgrade past migration `0006` leaves version-2 entries unverifiable under the old code.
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
    * **Endpoint:** `GET /api/v1/audit-logs` → `Page[AuditLogRead]` (including `digest_version`), newest first with write order breaking ties, and exact `entity_type` / `entity_id` / `action` filters bounded by column size. *Verified by* `test_lists_newest_first_with_full_shape`, `test_filters`, `test_paginates`, `test_rejects_invalid_query_with_problem_details`, `test_list_events_returns_newest_first`, `test_list_events_breaks_timestamp_ties_newest_written_first` (seen to fail when ordered by `id`), `test_list_events_filters_exactly`, `test_list_events_paginates`, `test_list_events_echoes_pagination`.
    * **Live verification.** `AuditLogService` re-verifies every row as it is read (`integrity_verified`), from what the database holds now rather than copies cached in the session, so an out-of-band SQL change is caught even by the session that wrote the row. Any failing row logs `audit_logs.listed` at `ERROR`. *Verified by* `test_untampered_entries_verify`, `test_tampered_snapshot_fails_verification_even_in_the_writing_session`, `test_tampered_row_reports_integrity_failure`.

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
    * **Endpoints:** `POST /api/v1/patients/seed` → `SyntheticPatientSeedResult` (created and updated counts, and the patients), `GET /api/v1/patients` (paged summaries) and `GET /api/v1/patients/{patient_id}` (`404` when unknown). A rejected batch is `422`; the audit action is `PATIENT_SEEDED`. *Verified by* `test_seed_creates_patients_and_audits_as_default_actor`, `test_list_patients_paginates_with_lightweight_summaries`, `test_get_patient_returns_full_profile`, `test_get_unknown_patient_returns_404_problem_details`.
    * **The schema is the PII gate.** `SyntheticPatientSeedRequest` forbids unknown fields at every level, nested clinical lists included, and requires the `^SYNTH-PT-[A-Za-z0-9_-]+$` ID pattern. *Verified by* `test_rejects_stray_pii_fields_on_the_patient`, `test_rejects_stray_fields_inside_clinical_lists`, `test_rejects_non_synthetic_patient_ids`, `test_seed_rejects_stray_pii_field_without_echoing_it`.
    * **Atomic audit.** `SyntheticPatientService.seed()` upserts and audits in the request's one transaction. Callers who do not identify themselves are audited as `system` / `SEED_SERVICE` (an unattended data load, not a clinical action). *Verified by* `test_seeding_twice_is_idempotent_and_audits_every_upsert`, `test_seeded_events_are_visible_and_verified_in_audit_api`.
    * **Deterministic ordering.** `updated_at` comes from an injected application clock, so patients seeded in one batch keep distinct times; `patient_id` breaks ties. *Verified by* `test_list_patients_newest_first`.
    * **Where:** `SyntheticPatient` (`app/models/synthetic_patient.py`), `SyntheticPatientRepository`, `SyntheticPatientService`, `app/routers/patients.py`.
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
    * **Endpoint:** `POST /api/v1/patients/generate` (scenario, count, optional seed, missing-workup and comorbidity rates) → `SyntheticPatientGenerateResult`, which always includes the seed. Deliberately not idempotent. Audited as `PATIENT_SEEDED`, with the parameters in `reason_for_change`.
    * **No ID collisions.** New IDs continue from the highest stored `SYNTH-PT-<n>` under a transaction-scoped database lock, so concurrent calls cannot claim the same IDs. *Verified by* `test_generate_continues_numbering_after_existing_patients` (sequential numbering only; no test runs concurrent requests).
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
    * **One implementation of the hard rules.** `evaluate_prefilter()` (`app/domain/eligibility_prefilter.py`) is the only place these rules live. It takes plain records, and the domain layer may not import the ORM, the database, the network or an LLM SDK, so the rules provably run without I/O. *Verified by* `test_layers_import_only_downward`, with negative control `test_layer_guardrail_flags_upward_and_sideways_imports`. Single-pair evaluation (US-2.4), cohort screening (US-3.3) and the SQL stage of hybrid retrieval (US-3.1) must call it, or be proven equivalent to it by a shared test table; they must never re-implement it.
    * **Pure and fast.** *Verified by* `test_result_identifies_the_pair_and_touches_no_database`.
    * **Reason codes** (`PreFilterExclusionReason`): `STUDY_NOT_RECRUITING`, `AGE_BELOW_MINIMUM`, `AGE_ABOVE_MAXIMUM`, `SEX_MISMATCH`. *Verified by* `test_non_recruiting_study_is_excluded`, `test_age_below_minimum_is_excluded`, `test_age_above_maximum_is_excluded`, `test_sex_mismatch_is_excluded`.
    * **Missing data is a separate finding.** `PreFilterResult` reports missing demographics (`MissingDemographic`: `AGE`, `SEX`) apart from exclusions: the pair passes only with neither, and is excluded only for a recorded fact. Each missing field becomes a flag naming what to record, such as "Age not recorded in chart" (US-2.4). *Verified by* `test_missing_age_with_any_age_bound_is_reported_missing_not_excluded`, `test_missing_sex_in_sex_restricted_study_is_reported_missing_not_excluded`, `test_missing_demographic_flags_name_the_field_to_record`, `test_exclusions_and_missing_demographics_are_reported_separately`.
    * **Normalisation.** Status is compared case-insensitively, `M`/`F` are read as `MALE`/`FEMALE`, and study sex `ALL` or unset means no restriction. *Verified by* `test_recruiting_status_is_normalized`, `test_sex_aliases_are_normalized_on_both_sides`, `test_unset_or_all_study_sex_imposes_no_restriction`.
    * **Self-consistent result.** `PreFilterResult` (`app/schemas/eligibility.py`) is immutable and rejects a pass with findings, a fail without findings, duplicates, and the retired `MISSING_DEMOGRAPHICS` code. *Verified by* `test_result_rejects_inconsistent_verdicts`.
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
    * **[Safety]** Whether a criterion includes or excludes a patient is applied by the system, never by the AI: the AI only says whether the chart shows the patient has what the criterion describes (yes, no, or cannot tell). **Given** the chart records that a patient does not have a condition an exclusion criterion names, **then** that criterion can never rule the patient out.
    * **[Safety]** Any confidence figure shown is labelled as the model's own estimate, not a probability, and is absent when no model produced the verdict.
    * **[Privacy]** Only the clinical facts needed to judge eligibility are sent to the AI provider. Location (city, ZIP, coordinates) and any identifier other than the synthetic patient ID are never sent.
    * **Given** the AI provider fails, **then** no verdict is produced and the failure says which of three things happened: the provider is temporarily unavailable (try again later), the provider rejected the request (fix the configuration or account), or the provider's answer was unusable.
  * **Implementation & Guardrails:**
    * **Verdict and clause values:** `EligibilityStatus` (`ELIGIBLE`, `POTENTIALLY_ELIGIBLE`, `INELIGIBLE`), `ClauseType` (`INCLUSION`, `EXCLUSION`), `ClauseStatus` (`SATISFIED`, `VIOLATED`, `UNKNOWN_NEEDS_LABS`).
    * **Upstream failure codes.** Every failure is a `502 ProblemDetails` with one of:
      * `OPENAI_UNAVAILABLE`: timeouts, connection errors, `5xx` and transient `429` rate limits, after the SDK's own bounded retries.
      * `OPENAI_REQUEST_REJECTED`: non-retryable statuses (`400`/`401`/`403`, …) and `429` for exhausted quota, which persists until the account is funded.
      * `OPENAI_INVALID_RESPONSE`: refusals, truncated output, content-filter stops, or output that fails the assessment schema.
      * The message agrees with the code and never includes the upstream body. *Verified by* `test_upstream_failures_map_to_external_integration_error`.
    * **The verdict cap is code, not prompt.** `TrialClinicalAssessment` (`app/schemas/eligibility.py`) applies the cap in its validator whenever an assessment is constructed, so no unchecked LLM verdict leaves the client. The system prompt states the same rules only to improve clause quality; the validator is the guarantee. *Verified by* `test_violated_clause_forces_ineligible`, `test_unknown_needs_labs_clause_caps_eligible_to_potentially_eligible`, `test_missing_information_flag_caps_eligible_to_potentially_eligible`, `test_violation_outranks_missing_information`, `test_all_satisfied_without_flags_preserves_eligible`.
    * **The model reports facts; code applies direction.** The model's output contract is `ClinicalAssessmentResponse`: per clause it answers only `patient_meets_condition` (`YES`, `NO`, `UNKNOWN`: does the chart show what the criterion describes?) and is never asked for a status. `ClinicalAssessmentResponse.to_assessment()` (`app/schemas/eligibility.py`) derives the status from the clause type (`clause_status()`), taking the type of a numbered criterion from our `I`/`E` numbering rather than the model's copy, and builds the `TrialClinicalAssessment` whose validator then applies the evidence rule and the cap. Each stored clause keeps the model's answer beside the derived status, and each match records `reasoning_version` (migration `0012`; null when no model ran). *Verified by* `test_exclusion_the_patient_does_not_have_is_satisfied_not_violated` (the live EGFR case, written as a literal model reply; seen to fail with exclusions read like inclusions), `test_exclusion_the_patient_has_is_violated`, `test_inclusion_the_patient_does_not_meet_is_violated`, `test_unknown_answer_needs_labs_for_either_clause_type`, `test_unevidenced_yes_or_no_stays_unknown`, `test_clause_type_comes_from_the_numbered_criterion_not_the_model` (seen to fail with the model's type trusted), `test_free_text_criteria_keep_the_models_clause_type`, `test_model_is_asked_for_a_fact_never_a_status`, `test_stored_clause_keeps_the_models_answer_beside_the_derived_status`, `test_hard_rule_only_evaluation_records_no_reasoning_version`, `test_matches_stored_before_the_change_read_back_unchanged`; live, opt-in: `test_an_egfr_negative_patient_is_never_excluded_for_egfr_mutations` (`pytest -m live`, the NCT06568939 case on synthetic data).
    * **Evidence consistency.** Before the cap, the same validator turns any satisfied or violated clause whose evidence is "Not documented in chart" into `UNKNOWN_NEEDS_LABS`. The rule sits on the LLM output contract rather than on the stored clause, so audited matches read back exactly as evaluated; the system prompt uses the same marker. *Verified by* `test_violated_clause_without_evidence_becomes_unknown_not_ineligible`, `test_satisfied_clause_without_evidence_cannot_support_eligible`, `test_evidenced_violation_still_forces_ineligible_alongside_an_unevidenced_one`, `test_unevidenced_violation_from_the_model_is_corrected_end_to_end` (all seen to fail with the rule removed), `test_evidence_that_merely_mentions_the_marker_is_left_alone`, `test_stored_clause_reads_are_never_rewritten`, `test_system_prompt_states_the_evidence_rule_with_the_exact_marker`.
    * **Criteria coverage.** `split_eligibility_criteria()` (`app/domain/eligibility_criteria.py`) numbers the top-level bullets `I1..In` / `E1..En`, or returns nothing when the text cannot be split reliably. The reasoner sends the numbered items, asks once more about only the items the model skipped, and merges just those answers; a failed follow-up keeps the first answer. Items still unanswered, and text that could not be numbered, become missing-information flags, so the validator caps the verdict. *Verified by* `evals/test_eligibility_criteria.py`, `test_skipped_criteria_are_asked_again_and_merged`, `test_a_violation_found_by_the_follow_up_decides_the_verdict` (both seen to fail with the follow-up disabled), `test_criteria_still_skipped_after_the_follow_up_are_flagged` (seen to fail with the flag disabled), `test_failed_follow_up_keeps_the_first_answer_and_flags_the_gap`, `test_follow_up_answers_to_items_not_asked_are_ignored`, `test_criterion_ids_are_matched_case_insensitively`, `test_unnumbered_criteria_fall_back_to_free_text_and_are_flagged`, `test_stored_criteria_are_numbered_for_the_reasoner`.
    * **Clause coverage.** The validator also caps an `ELIGIBLE` that evaluated no inclusion or no exclusion clause, and says which kind is missing. It only ever lowers `ELIGIBLE`, so a trial that truly lists no exclusion criteria tops out at Potentially Eligible: a deliberate, conservative trade-off. *Verified by* `test_eligible_without_inclusion_and_exclusion_coverage_is_capped` (seen to fail with the cap removed), `test_coverage_check_never_lifts_an_ineligible_verdict`.
    * **Confidence.** `model_reported_confidence` is nullable and described in the schema as uncalibrated, not a probability. *Verified by* `test_model_reported_confidence_may_be_null`.
    * **Strict structured output.** OpenAI structured output in strict mode at temperature 0, against a schema that forbids extra fields. *Verified by* `test_assessment_contract_rejects_malformed_output`; the opt-in `pytest -m live` test (`evals/test_llm_clinical_reasoner_live.py`) confirms OpenAI accepts the schema.
    * **Minimal payload by construction.** `LLMClinicalReasoner` (`app/clients/llm_clinical_reasoner.py`) takes schema records, not ORM rows, and the patient record has no location fields, so location cannot be sent. *Verified by* `test_clear_match_is_eligible_and_request_is_deterministic_and_minimal`.
    * **Free text and PII.** The payload is currently structured synthetic fields only. If free-text clinical notes are ever added to the chart, the PII scrubber (US-5.1) must ship first.
    * **Logs carry no clinical values**, only IDs, model, verdict, counts and latency. *Verified by* `test_success_log_carries_telemetry_but_no_clinical_values`, `test_failure_log_carries_error_code_but_no_clinical_values`, with negative control `test_privacy_check_detects_a_leaky_log_record`.
    * **No live calls in the default suite:** an injected fake OpenAI transport (`evals/openai_fakes.py`).
  * **Decisions** (2026-12-04):
    * The confidence field was renamed from `confidence_score` to `model_reported_confidence` (migration `0005`). It is null for hard-rule-only verdicts, which previously stored a synthetic `1.0`.
    * Clauses decided without chart evidence become `UNKNOWN_NEEDS_LABS`. In the first live run, `gpt-4o-mini` marked a HER2-positive patient INELIGIBLE through a `VIOLATED` clause citing "Not documented in chart", while the chart recorded HER2 IHC 3+. Consequence: with sparse charts, exclusion clauses the chart is silent on now yield Potentially Eligible rather than Eligible, which sends them to human review. Matches stored before this rule are not rewritten.
    * Every published requirement must be answered: skipped ones are retried once, then named as not evaluated and the verdict capped. Chosen over rejecting the whole answer (too many long trials would fail to evaluate) and over flagging without a retry (the skipped requirement can be the decisive one). Motivating case from the first live run: `gpt-4o-mini` answered 3 of 34 items for NCT06259929 and never evaluated "Confirmed HER2- disease" (I6) for a HER2-positive patient, returning Potentially Eligible. With the check, the follow-up answered all 31 skipped items and the verdict became Ineligible on I6, I5 (ER+ required) and I8 (no prior chemotherapy).
    * Unsplittable criteria text is now flagged and capped at Potentially Eligible, where it could previously come back Eligible.
    * `OPENAI_TIMEOUT_SECONDS` raised from 30 to 120 (per attempt). At 30 s, a 31-item follow-up with `gpt-4o-mini` timed out three times (about 90 s) and fell back to flagging all 31 items; at 120 s the same evaluation completed in 44 s end to end. Trade-off: during a real OpenAI outage a request can take up to 120 s × (1 + `OPENAI_MAX_RETRIES`) = 6 min to fail. Asking about skipped items in batches of about 10, which would allow a short timeout again, is the follow-up if long trials become common.
    * Checking that quoted evidence exists in the chart is deferred to a citation-fidelity eval in Phase 5 (US-5.3a). Until then, a hallucinated citation would not be detected.
  * **Decisions** (2026-12-07):
    * The model now answers whether the chart shows each criterion's condition, and code decides what that means for eligibility (decision D-14). Previously the model returned `SATISFIED` / `VIOLATED` itself, and for exclusions that meant reasoning through a double negative. In live cohort screening (US-3.3, NCT06568939) `gpt-4o-mini` marked the exclusion "EGFR activating mutations" `VIOLATED` for SYNTH-PT-003 and SYNTH-PT-014, whose charts read "EGFR NEGATIVE": two false Ineligible verdicts. No guardrail could catch them, since every one lowers an over-confident positive and none questions a confident negative.
    * A clause answering a numbered criterion takes its type from our numbering, not from the model's copy, which the prompt previously only asked it to echo. Free-text criteria keep the model's type; they are already flagged and capped at Potentially Eligible, but a mis-typed clause there can still produce a wrong violation (accepted).
    * Stored matches are not rewritten. Matches from before migration `0012` keep their stored statuses, have no model answer per clause and a null `reasoning_version`, and are re-evaluated rather than reused by cohort screening.
    * A chart that records something incompatible with a criterion is answered `NO`; a test that was never recorded stays `UNKNOWN`. After D-14, `gpt-4o-mini` answered "must have documented NSCLC" `UNKNOWN` ("not documented") for SYNTH-PT-005, whose chart records metastatic colon cancer, so a colon patient was shortlisted as Potentially Eligible for an NSCLC trial. The prompt now gives both examples side by side (colon primary vs required NSCLC → `NO`; no EGFR result vs required EGFR mutation → `UNKNOWN`), so the fix cannot turn missing data into exclusions (D-2). This is prompt guidance, not a guarantee: no code can tell an incompatible fact from an absent one. *Verified by* `test_system_prompt_separates_an_incompatible_record_from_a_missing_one`; live, opt-in: `test_known_hard_case` cases `colon-primary-vs-required-nsclc` and `untested-egfr-stays-unknown`.
    * Live misreadings are kept as a known-hard set: `KNOWN_HARD_CASES` in `evals/test_llm_clinical_reasoner_live.py`, run by `test_known_hard_case` (`pytest -m live`). Each case is one criterion on a synthetic chart, the source run it came from, and the answers a correct model may give; it checks the model's answer, not the verdict. Cases still failing are `xfail(strict=False)`, so the set records known errors and reports `XPASS` when one is fixed. Result on 2026-12-07, four runs:
      * Fixed: the EGFR exclusion read backwards (D-14), the colon primary (prompt rule above), and its guard, an untested EGFR.
      * Still failing: "must have a known EGFR status" answered `NO` for a chart recording EGFR NEGATIVE (4 of 4 runs); one platinum doublet read as more than one line of chemotherapy (1 of 4).
    * A criterion asking for a *known* or *documented* status asks only that the test was done, so any recorded result meets it, a negative included. The prompt states this as a contrast to the D-14 example: the exclusion "EGFR activating mutations" with "EGFR NEGATIVE" is `NO`, while "must have a known EGFR mutation status" with the same chart is `YES`. Tried against the known-status case, four runs per model per prompt (2026-12-07):

      | Model | Before the rule | With the rule |
      |---|---|---|
      | `gpt-4o-mini` (configured until D-15) | `NO` 4/4: false Ineligible | `NO` 4/4, in both wordings tried (rule before or beside the D-14 example) |
      | `gpt-4o` | `UNKNOWN` 4/4: Potentially Eligible, flagged | `YES` 4/4: correct |

      With the rule, the whole known-hard set passed on `gpt-4o` in two runs, and the guard cases (an untested EGFR stays `UNKNOWN`, a colon primary is `NO`) still passed on both models. No prompt wording fixed `gpt-4o-mini`; the model was switched instead (next bullets).
    * Whole-trial comparison, NCT06568939 cohort screening, same 7 similarity-ranked candidates (2026-12-07):

      | Patient | `gpt-4o-mini`, earlier prompt | `gpt-4o`, current prompt | Correct? |
      |---|---|---|---|
      | SYNTH-PT-005 (colon cancer) | Potentially Eligible | Ineligible: no NSCLC (I2, I3, I9), other malignancy (E6) | `gpt-4o` |
      | SYNTH-PT-013 | Ineligible: known EGFR status (I4), lines of therapy (I8) | Potentially Eligible | `gpt-4o`: both were misreadings |
      | SYNTH-PT-010, 012 | Ineligible: ECOG (I7) and known EGFR status (I4) | Ineligible: ECOG (I7) only | Same verdict; `gpt-4o` drops the wrong reason |
      | SYNTH-PT-015 | Ineligible: ECOG (I7) | Ineligible: ECOG (I7) | Both |
      | SYNTH-PT-003, 014 | Potentially Eligible | Potentially Eligible | Both |

      `gpt-4o` answered I4 (`YES`) correctly for every EGFR-tested patient, and every Ineligible verdict it gave rests on a recorded fact (ECOG 2 or 4 against 0–1, a colon primary against required NSCLC). Seven evaluations took 29 s. The `gpt-4o-mini` column predates the colon and known-status prompt rules, so the comparison mixes a model change with a prompt change; the known-hard cases separate the two, and the known-status rule did not change `gpt-4o-mini`'s answer. *Verified by* `test_system_prompt_counts_a_negative_result_as_a_known_status`; live, opt-in: `test_known_hard_case` case `egfr-negative-is-a-known-status` (`OPENAI_ELIGIBILITY_MODEL=gpt-4o-mini pytest -m live` to compare).
    * The default model is now `gpt-4o` (decision D-15), at roughly 15–20× the cost per call. The known-hard set records no known failure for it; the cases `gpt-4o-mini` gets wrong keep its results in their source notes. Re-checked in whole trials on `gpt-4o` (2026-12-07):
      * Life expectancy (NCT06568939, SYNTH-PT-013): fixed. Answered `UNKNOWN`, "not documented", where `gpt-4o-mini` judged it from a haemoglobin value.
      * Trastuzumab as an antibody–drug conjugate (NCT05950945, same two candidates as before): still present. Exclusion E1 "prior treatment with an ADC" was answered `YES` from "medications: trastuzumab" for SYNTH-PT-001 (it was correctly `NO` for SYNTH-PT-002). Trastuzumab is an unconjugated antibody; the ADCs are trastuzumab deruxtecan and emtansine. It decided nothing here: both patients are correctly Ineligible on I3, which requires HER2-low or HER2-0 disease never previously HER2-positive, against a recorded HER2 IHC 3+. On this trial it is unlikely ever to decide a verdict, since trastuzumab is given for HER2-positive disease, which I3 already excludes; on a trial without such a rule it would be a false exclusion. The single-criterion case cannot reproduce it, so it is now a whole-trial case.
    * Whole-trial known-hard cases replay a live screening exactly: `evals/data/whole_trial_*.json` holds the registry record as ingested, the synthetic charts and the answer each case checks, located by criterion text so a splitter change cannot silently retarget it. `test_whole_trial_known_hard_case` builds the trial as `MatchEvaluationService.decide()` does. First fixture, NCT05950945 E1 "prior treatment with an ADC" on `gpt-4o`, four runs: SYNTH-PT-001 answered `YES` from "trastuzumab" 4 of 4, SYNTH-PT-002 2 of 4; both marked known failures. Cause found: the trial's title, "Trastuzumab Deruxtecan (T-DXd)…", which the criteria text never mentions. With a neutral title the same chart was answered `UNKNOWN` 4 of 4. *Verified by* live, opt-in: `test_whole_trial_known_hard_case` (`pytest -m live`).
    * Fix, partial (2026-12-07): the trial's title is no longer sent to the model, and the prompt states that only the chart is evidence about the patient and that a recorded medication is judged as the drug it names (plain trastuzumab is not trastuzumab deruxtecan or emtansine). The title states no criterion, so nothing the model must judge is lost; it remains on every stored and displayed record. Result on `gpt-4o`, E1 answered wrongly:

      | Patient | Before | Prompt rule only | Prompt rule + no title |
      |---|---|---|---|
      | SYNTH-PT-001 | 4 of 4 | 7 of 18 | 6 of 18 |
      | SYNTH-PT-002 | 2 of 4 | 0 of 4 | 0 of 12 |

      Two further failing runs did not record which patient failed and are left out of the counts. SYNTH-PT-002 is now a regression case; SYNTH-PT-001 stays a known failure. Leaving out the title made no measurable difference beyond the prompt rule, so the remaining error has another cause, still unknown (the criteria never name the study drug). It decides no verdict on this trial, where I3 already excludes HER2-positive disease. Further prompt tuning was stopped; a deterministic check or a stronger reasoning model would be the next options. *Verified by* `test_trial_title_is_never_sent_to_the_model` (seen to fail with the title sent), `test_system_prompt_keeps_the_trial_out_of_the_patients_evidence`.
      * Correct when asked alone, wrong only among a full trial's criteria: trastuzumab taken for an antibody–drug conjugate, and life expectancy judged from a haemoglobin value. One-criterion cases therefore under-report errors; the US-5.3a evals must also run whole trials. A stronger model remains the open option for the cases still failing.
    * Still open: the model's own overall verdict is only ever lowered, so an `INELIGIBLE` claim with no violated clause stands. It is a confident negative without a stated reason, the same class of error as above; lifting it to Potentially Eligible would need the hard-rule hold (US-2.4) to stay outside re-validation. Not yet observed live.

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
    * **Out of scope:** matching one patient across many trials (US-3.4) and one trial across many patients (US-3.3).
  * **Implementation & Guardrails:**
    * **Endpoints:** `POST /api/v1/eligibility/evaluate` (`patient_id`, `nct_id`, `force_llm`) → `TrialMatchRead`, and `GET /api/v1/eligibility/matches` → paged summaries filtered by patient, trial and verdict. Unknown patient or trial → `404`; malformed ID (request or filter) or missing `X-Actor-ID` → `422`; AI provider failure or no API key → `502` with the US-2.3 codes. Audited as `MATCH_EVALUATED`. *Verified by* `test_evaluate_returns_match_and_audits_actor_with_default_coordinator_role`, `test_list_filters_matches`, `test_list_pages_deterministically_and_omits_clause_detail`, `test_unknown_patient_or_study_is_404`, `test_malformed_request_is_422`, `test_list_rejects_invalid_filters`.
    * **Attribution.** `ClinicalActorContextDep` requires `X-Actor-ID` (no `system` fallback) and defaults the role to `COORDINATOR`. Ingestion and seeding keep their unattended defaults. Real authentication will replace the headers. *Verified by* `test_evaluate_without_actor_id_is_422_and_writes_nothing`, `test_evaluate_records_actor_headers`.
    * **One decision path.** `EligibilityService` (`app/services/eligibility_service.py`) decides the verdict without writing anything, then saves the match and its audit entry. The hard rules and verdict policy it applies live in `app/domain/`, so any future caller (cohort screening, sign-off, MCP) reuses them instead of re-implementing them.
    * **Evaluation paths.** The LLM runs only when the pre-filter passed (or `force_llm`) **and** criteria text exists. Otherwise the hard rules alone decide (`app/domain/eligibility_verdict.py`), and the audit reason says why no model ran: hard-rule exclusion, missing demographics or no criteria text. Without an AI provider configured, only evaluations that need the model fail. *Verified by* `test_prefilter_failure_skips_llm_and_audits_deterministic_ineligible`, `test_missing_demographics_skip_llm_and_store_potentially_eligible_with_flag`, `test_trial_without_criteria_text_skips_llm_and_is_never_eligible`, `test_prefilter_only_evaluation_needs_no_openai_configuration`, `test_llm_evaluation_without_openai_configuration_is_unavailable`.
    * **Hard rules win, and the order matters.** `finalize_llm_assessment()` (`app/domain/eligibility_verdict.py`) first adds the missing-demographics flags, so the US-2.3 cap applies, then forces `INELIGIBLE` for any recorded-fact exclusion. The hold must come last, and the stored assessment is never re-validated, because re-applying the cap would lift an `INELIGIBLE` that has no violated clause to Potentially Eligible. *Verified by* `test_force_llm_runs_reasoning_but_holds_the_prefilter_exclusion`, `test_failed_prefilter_holds_ineligible_and_keeps_clause_analysis`, `test_force_llm_with_missing_demographics_caps_an_llm_eligible`, `test_force_llm_with_exclusion_and_missing_data_stays_ineligible`, `test_finalize_caps_missing_data_before_holding_the_exclusion` (both seen to fail with the two steps swapped; the first also fails when the assessment is re-validated).
    * **Nothing written on upstream failure.** The LLM call completes before any write, and the match and its audit entry share the request's one transaction. *Verified by* `test_upstream_failure_writes_no_match_and_no_audit_entry`, `test_upstream_failure_is_502_and_writes_nothing`, `test_failed_reevaluation_keeps_the_previous_match`.
    * **Provenance.** The match stores the model (if any), the reasoning contract it answered under (`reasoning_version`, US-2.3), its self-reported confidence, `force_llm`, the pre-filter reasons and the evaluation time; the audit snapshot is the full `TrialMatchRead`. *Verified by* `test_reevaluation_updates_the_pair_and_appends_a_second_audit_entry`.
    * **Inputs referenced, not copied.** The match references the `PATIENT_SEEDED` and `STUDY_INGESTED` audit entries holding the chart and trial versions it used, each with a fingerprint (`app/domain/input_fingerprint.py`). A reference is kept only if the record rebuilt from that entry reproduces the fingerprint; otherwise (no audited version, or a write in between) it stays empty and `eligibility.input_version_unreferenced` is logged. Recorded for every evaluation, hard-rule-only included, and part of `TrialMatchRead`, so the audit snapshot binds the verdict to both versions without copying them. *Verified by* `test_llm_evaluation_references_the_audited_chart_version`, `test_evaluation_references_the_audited_trial_version` (both seen to fail with the reference not saved), `test_hard_rule_only_evaluation_still_references_its_inputs` (seen to fail with references recorded only when the model ran), `test_unaudited_chart_is_fingerprinted_but_left_unreferenced`, `test_unaudited_trial_is_fingerprinted_but_left_unreferenced`.
    * **Review detail.** `GET /api/v1/eligibility/matches/{match_id}` → `TrialMatchDetailRead`: the chart (never its location) and trial facts as evaluated, rebuilt from the referenced entries; whether each entry passes its integrity check and reproduces its fingerprint; and whether the criteria, trial facts or chart have changed since. These change flags are informational; `is_stale` is unchanged. *Verified by* `test_detail_shows_the_chart_as_evaluated_after_a_reseed`, `test_detail_shows_the_trial_as_evaluated_after_a_reingest`, `test_detail_marks_a_tampered_chart_entry_as_unverified` (seen to fail with verification bypassed), `test_detail_marks_a_tampered_trial_entry_as_unverified`, `test_match_detail_returns_the_chart_as_evaluated_without_location`, `test_unknown_match_detail_is_404`, `test_malformed_match_id_is_422`, `test_unknown_match_is_not_found`.
    * **Every chart and trial change must be audited**, or there is no version to reference: only `SyntheticPatientService` may write charts and only `StudyService` may write trials (guardrail 7). *Verified by* `test_only_the_audited_services_write_charts_and_studies`, with negative control `test_audited_write_guardrail_flags_bypasses`.
    * **Evaluated criteria are frozen with the match.** When the model ran, the match stores the numbered criteria exactly as sent (or the raw text if they could not be numbered) and a digest of the trial's criteria text at the time. They are part of `TrialMatchRead` and the audit snapshot, and list pages never load them. Clause IDs and "not evaluated" flags refer to this list, not to the trial's current text. *Verified by* `test_llm_evaluation_freezes_the_numbered_criteria_and_text_digest`, `test_unnumbered_criteria_are_frozen_as_the_raw_text_sent`, `test_reingested_criteria_leave_the_stored_record_intact` (all seen to fail with the record not saved), `test_prefilter_only_evaluation_records_no_evaluated_criteria`, `test_list_never_loads_bulky_columns_or_parent_collections` (seen to fail with the deferral removed).
    * **Staleness and review state are computed on read**, not stored. A match is stale when the trial was re-synced or the chart updated after evaluation; every match is `PENDING_REVIEW` until US-4.2 adds sign-off. A re-sync marks a match stale even when the criteria did not change, which is conservative by design. *Verified by* `test_fresh_match_is_current_and_pending_review`, `test_match_turns_stale_when_its_inputs_change_after_evaluation`.
    * **OpenAI is optional.** The OpenAI client is opened at startup only when `OPENAI_API_KEY` is set (`app/core/upstream_clients.py`); otherwise only evaluations that need the model fail. *Verified by* `test_without_api_key_openai_is_absent_and_http_closes_with_the_stack`, `test_with_api_key_both_clients_open_and_close_with_the_stack`, `test_prefilter_only_evaluation_needs_no_openai_configuration`, `test_prefilter_exclusion_works_without_openai_configured`, `test_llm_evaluation_without_openai_configured_is_502`.
    * **Data model.** `TrialMatch` (`app/models/trial_match.py`) holds one current row per patient–trial pair; `patient_id` in the API always means the natural `SYNTH-PT-*` key. The migration that retired `MISSING_DEMOGRAPHICS` refuses to run while any stored match carries it, because rewriting a clinical verdict in a migration would bypass the audit trail.
    * **Logs** carry IDs, verdict, whether the LLM ran, and latency only. *Verified by* `test_evaluation_log_carries_ids_and_verdict_only`.
    * **Where:** `TrialMatchRepository`, `EligibilityService`, `MatchEvaluationService` (the decide-then-record path, shared with US-3.3), `app/domain/eligibility_verdict.py`, `app/routers/eligibility.py`.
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

## Phase 3 (Week 3): Hybrid Trial Retrieval, Site Distance & Cohort Screening *(Planned)*
*Focus: Find the trials most relevant to a patient and the patients most relevant to a trial, without ever letting a ranking, a filter or a missing value silently exclude anyone the hard rules would admit.*

* **US-3.1: Rank a Patient's Candidate Trials by Clinical Relevance**
  * **Status:** Implemented · 1 open decision · **Depends on:** US-1.2, US-2.2 · **Enabler**
  * **As a** Platform Engineer,
  * **I want** each trial's eligibility criteria turned into a searchable representation that stays current with the registry, and a two-step search that first applies the hard rules and then ranks what remains by similarity to the patient's chart,
  * **So that** point-of-care matching (US-3.4) spends AI reasoning on the most relevant trials first, without the speed-up ever deciding who is eligible.
  * **Acceptance Criteria:**
    * **Given** a trial is ingested, or re-ingested with changed criteria text, **then** its searchable representation is created or refreshed; **given** the text is unchanged, **then** it is not recomputed.
    * **Given** the representation cannot be created (provider unavailable or not configured), **then** ingestion still succeeds and the trial is left unranked until a later refresh.
    * **[Safety]** The first step only removes trials that the hard rules (US-2.2) exclude on recorded facts. It never removes a trial the hard rules would admit, including when the patient's age or sex is not recorded.
    * **[Safety]** Ranking orders candidates and never excludes or judges them: every response reports how many trials passed the hard rules, so a trial beyond the requested number is visibly "not yet evaluated", never implied ineligible.
    * **[Safety]** Trials without a searchable representation are still returned, after the ranked ones and flagged as unranked, so they are never silently pushed out of view.
    * **[Privacy]** Only the clinical facts already allowed for AI reasoning (US-2.3) are used to represent the patient; location and identifiers other than the synthetic patient ID are never sent to the provider.
  * **Implementation & Guardrails:**
    * **Endpoints:** `GET /api/v1/patients/{patient_id}/candidate-trials` returns a page of candidates with `total` (trials that passed the hard rules), `ranked_total` and `ranking_applied`; an unknown patient is `404`. `POST /api/v1/studies/embeddings/refresh` embeds up to `limit` missing or out-of-date trials, and a provider failure there is `502` with the US-2.3 codes. Ingestion reports `embedded` / `embedding_pending`. *Verified by* `test_candidate_trials_lists_hard_rule_candidates_with_the_total`, `test_candidate_trials_for_unknown_patient_is_404`, `test_refresh_embeds_trials_left_pending_by_ingestion`, `test_refresh_without_openai_is_502_and_writes_nothing`.
    * **The SQL step is only a speed-up.** `StudyRepository.find_retrieval_candidates()` applies looser conditions than the rules: a status substring match, age bounds only when the age is recorded, and no sex filter. `select_candidate_trials()` (`app/domain/candidate_trials.py`) then runs `evaluate_prefilter()` on every row and drops only trials with a recorded exclusion. *Verified by* `test_sql_prefilter_never_excludes_a_pair_the_domain_rules_pass` (parity over the core scenarios plus a missing-age and a missing-sex patient, against messy status and sex spellings; seen to fail with a missing age treated as 0 and with an exact status match), `test_missing_age_or_sex_keeps_restricted_trials_and_reports_the_gap`, `test_only_recorded_hard_rule_exclusions_remove_a_trial`.
    * **Ranking orders, never hides.** Ranked trials come first, nearest first. Unranked trials follow, most recently synced first, and are flagged. *Verified by* `test_unembedded_trials_are_returned_unranked_after_ranked_ones`, `test_candidate_total_counts_every_trial_that_passed_the_hard_rules`, `test_ranked_trials_come_first_nearest_first_then_unranked_newest_first`.
    * **Ranking is optional; the list is not.** When the patient query cannot be embedded, every candidate is listed unranked with `ranking_applied=false`. *Verified by* `test_query_embedding_failure_returns_every_candidate_unranked`, `test_without_openai_configured_candidates_are_listed_unranked`.
    * **Kept current.** `StudyCriteriaEmbedding` (`app/models/study_criteria_embedding.py`) stores each vector with the SHA-256 of the exact text embedded and the model, so a trial is re-embedded only when its text or the configured model changes. When a refresh fails during ingestion, the trial's out-of-date vector is deleted and ingestion still succeeds. *Verified by* `test_ingest_embeds_new_trials`, `test_unchanged_criteria_are_not_re_embedded`, `test_embedding_outage_still_ingests_and_leaves_trial_unranked`, `test_changed_criteria_with_failed_refresh_drops_the_stale_vector` (seen to fail with the delete removed), `test_refresh_re_embeds_when_the_configured_model_changes`.
    * **Privacy.** `patient_query_text()` is built from `PatientClinicalContext`, which has no location fields, and omits the patient ID. *Verified by* `test_patient_query_text_carries_no_location_or_identifier`, `test_query_sent_to_the_provider_has_no_location_or_identifier`.
    * **Upstream failures** use the shared OpenAI taxonomy (`app/clients/openai_errors.py`). `EmbeddingClient` (`app/clients/embedding_client.py`) also treats vectors that do not match the request in count or dimension as `OPENAI_INVALID_RESPONSE`. *Verified by* `test_upstream_failures_map_to_external_integration_error`.
    * **Accepted limitations.**
      * Similarity reflects wording, not eligibility, so a relevant trial with unusual phrasing can rank low; the candidate total and paging are the mitigation.
      * Trial text beyond 24,000 characters is not embedded. This can lower a trial's rank but never removes it.
      * There is no vector index, and paging happens in Python over the full candidate set. Both are fine at catalog scale; add an HNSW index and SQL paging when the catalog grows.
  * **Open Decisions:**
    1. **Who calls the refresh?** Today nobody does automatically: an operator must notice `embedding_pending` in an ingest response, or remember to refresh after setting `OPENAI_API_KEY` or changing `OPENAI_EMBEDDING_MODEL`. Until then, the affected trials are listed but unranked. That is safe, but ranking quietly degrades, and a trial that is only ever ingested during outages is never retried. Re-ingesting re-embeds only the trials on the page fetched. *Proposed:* run the refresh on a schedule, since it is idempotent and makes no OpenAI call when nothing is pending, and log a warning when `pending` stays above zero across consecutive runs.
  * **Decisions** (2026-12-06):
    * Embeddings are computed during ingestion, after the upsert and in the same request, in one batched call. An outage leaves the trial unranked, and `POST /studies/embeddings/refresh` covers existing and failed trials. This was the proposal in Open Decision 1.
    * Vectors live in their own table, `study_criteria_embeddings` (migration `0010`), which replaces the never-populated `studies.criteria_embedding` column. Writing a vector therefore never touches the audited trial row or its `last_synced_at`, so it cannot mark matches stale. *Verified by* `test_embedding_write_does_not_change_last_synced_at`.
    * Vector writes are not audited, a deliberate exception to "every write is audited". A vector is derived, rebuildable retrieval state, records no clinical decision, and is never shown as evidence.
    * Nothing about a search is stored: the candidate list, the query vector and the similarity scores exist only for the request. The decisions made from the list are stored and audited by US-2.4 and US-3.4.
    * The represented text is the title, the conditions and the criteria text, not the criteria alone, so trials without criteria text can still be ranked.

* **US-3.2: Nearest Recruiting Sites Within a Chosen Distance**
  * **Status:** Implemented · **Depends on:** US-1.3
  * **As a** Patient Navigator,
  * **I want** each matched trial's recruiting sites ordered by distance from the patient, limited to a radius I choose,
  * **So that** I refer patients to sites they can realistically reach, without losing sight of sites whose distance is unknown.
  * **Acceptance Criteria:**
    * **Given** a radius (or the default), **when** sites are listed for a trial, **then** sites within it are ordered nearest first and sites beyond it are left out, with a count of how many were left out.
    * Distances are straight-line ("as the crow flies") in miles and are labelled as such, never presented as driving distance.
    * **[Safety]** **Given** a site has no recorded location, **then** it is still listed, after the measured sites and flagged "distance unknown", never dropped.
    * **[Safety]** **Given** a site's recorded location is incomplete or invalid, **then** it is treated as "distance unknown", never as zero.
    * **[Safety]** **Given** the patient has no recorded location or zip code, **then** every site is listed, unordered by distance and flagged "patient location unknown", never an empty list.
    * Each distance says how precise it is: measured from a zip code's centre or from a city's centre.
    * **[Safety]** **Given** a site's zip code disagrees with its recorded city, **then** the city's centre is used, so a mistyped zip code never moves a site out of the radius.
    * Only sites marked as recruiting for that trial are listed by default; sites whose recruitment status is unknown are included and flagged. Every response says how many sites the recruitment filter left out.
    * **[Privacy]** The patient's location is used only to compute distances; it is never sent to an AI provider or written to logs.
  * **Implementation & Guardrails:**
    * **Endpoint.** `GET /api/v1/studies/{nct_id}/sites?patient_id=…` with `radius_miles`, `recruiting_only` and paging; the response carries `distance_basis` (`STRAIGHT_LINE_MILES`), `patient_location_known`, `beyond_radius_count` and `not_recruiting_count`, and each site a `distance_status`. An unknown trial or patient is `404`; a radius outside the bounds is `422`. *Verified by* `test_study_sites_report_straight_line_distance_from_the_patient`, `test_study_sites_for_unknown_study_or_patient_is_404`, `test_study_sites_reject_invalid_radius_or_patient`.
    * **Pure rule.** `select_nearby_sites()` (`app/domain/site_distance.py`) applies haversine over a sphere of radius 3,958.8 mi. The radius test is inclusive and uses the exact distance, rounding to 0.1 mi only for display. *Verified by* `test_haversine_matches_known_city_pair_distances`, `test_sites_are_ordered_nearest_first_within_the_radius`, `test_sites_beyond_the_radius_are_counted_not_listed`, `test_radius_uses_the_exact_distance_and_includes_its_boundary`.
    * **Unknown is never dropped.** A point is used only when both coordinates are recorded, finite and in range. Sites without one follow the measured sites in name order; a patient without one sees every site in name order. *Verified by* `test_sites_without_coordinates_are_kept_last_and_flagged`, `test_partial_or_out_of_range_coordinates_are_unknown_not_zero`, `test_patient_without_coordinates_gets_every_site_flagged`, `test_patient_without_a_location_still_gets_every_recruiting_site` (all seen to fail with the corresponding branch removed).
    * **Recruitment filter.** Statuses are compared trimmed and case-insensitively against `RECRUITING`; a blank status counts as unknown. *Verified by* `test_unknown_recruitment_status_is_kept_and_flagged`, `test_recruiting_only_counts_the_sites_it_leaves_out`.
    * **Read path.** `StudyRepository.list_sites()` projects site columns rather than loading the study aggregate, and returns `None` only for an unknown study. *Verified by* `test_list_sites_projects_each_site_with_its_location_and_status`, `test_list_sites_distinguishes_an_unknown_study_from_one_without_sites`, `test_stored_sites_are_listed_nearest_first_then_unknown_distance`, `test_pages_follow_the_distance_order`.
    * **Zip-code centres.** The registry places each site at its city's centre. A US site whose zip code is in `zip_centroids` is measured from that zip code's Census centre instead, but only when it lies within 25 mi of the registry's point; a site with no registry point stays "unknown" rather than be placed by its zip code alone. A patient without coordinates is measured from their zip code's centre. Each site reports `location_precision` and the response `patient_location_precision`. *Verified by* `test_us_site_is_measured_from_its_zip_centre`, `test_zip_centre_far_from_the_city_point_is_ignored` (seen to fail with the 25-mi guard removed), `test_non_us_or_unknown_zip_site_keeps_the_registry_point`, `test_site_without_a_registry_point_is_not_placed_by_zip_alone`, `test_zip_plus_four_is_matched_on_its_first_five_digits`, `test_patient_with_only_a_zip_code_is_measured_from_its_centre`, `test_recorded_patient_coordinates_win_over_the_zip_centre`, `test_sites_with_a_known_zip_code_are_measured_from_its_centre`, `test_patient_with_only_a_zip_code_is_measured_after_the_refresh`.
    * **Zip-code refresh.** `POST /api/v1/reference-data/zip-centroids/refresh` downloads the US Census ZCTA Gazetteer (the latest year, found by probing back from the current year, or a pinned `year`) through `CensusGazetteerClient` (`app/clients/census_gazetteer_client.py`), and `ZipCentroidRepository` (`app/repositories/zip_centroid_repository.py`) writes only what differs. The whole file is validated first: a bad archive, header or row, or fewer than 30,000 rows, is `502 CENSUS_INVALID_RESPONSE` and changes nothing; an outage is `502 CENSUS_UNAVAILABLE` and keeps the loaded data. *Verified by* `test_latest_year_is_found_by_probing_downward`, `test_pinned_year_is_fetched_directly`, `test_gazetteer_rows_parse_to_zip_centres`, `test_malformed_or_truncated_gazetteer_is_rejected_whole`, `test_a_file_below_the_row_floor_is_rejected` (seen to fail with the floor removed), `test_upstream_failures_map_to_census_error_codes`, `test_replace_all_reports_inserted_updated_and_removed`, `test_replace_all_twice_changes_nothing`, `test_refresh_loads_the_latest_gazetteer_and_is_idempotent`, `test_census_outage_is_502_and_keeps_the_loaded_data`.
    * **Privacy.** `StudySiteService` (`app/services/study_site_service.py`) logs counts only, and the response never echoes the patient's location. Zip-code centres are read from our own table, so no location leaves the system; the Census download carries no data of ours. No AI provider is called. *Verified by* `test_site_listing_logs_no_patient_location` (seen to fail with the patient's zip code added to the log).
    * **Accepted limitations.**
      * Distances are computed in Python over all of a trial's sites. That is fine at hundreds of sites per trial; US-3.3 will need a batched read across trials.
      * ClinicalTrials.gov publishes no street address, so a site is at best at its zip code's centre (~1–2 mi in cities). In a live test, Dana-Farber measured 0.7 mi from a patient in its neighbourhood, down from 2.7 mi from Boston's centre.
      * Non-US sites, sites whose zip code is not a Census ZCTA (e.g. PO-box-only zip codes such as 01805), and every site before the first refresh are measured from their city's centre, accurate to a few miles. Their `location_precision` says so.
  * **Decisions** (2026-12-07):
    * The radius is 100 miles by default and at most 500 (Open Decision 1).
    * "Recruiting" means `RECRUITING` only. Sites not yet recruiting or enrolling by invitation are counted in `not_recruiting_count` and listed with `recruiting_only=false`.
    * The route lives under the trial (`/studies/{nct_id}/sites`), with the patient as the reference point; US-3.3 and US-3.4 call the service directly.
    * Nothing is stored or audited: the listing is a read, and the decisions made from it are audited by US-3.3 and US-3.4.
    * Zip-code centres come from the US Census ZCTA Gazetteer (public domain), stored in our own table (migration `0011`) rather than looked up online, so no location is ever sent out. Zip-code centres are reference data and are not audited.
    * The refresh is run by hand: once after setup, then about once a year after Census publishes. There is no scheduled job: ZCTA boundaries are fixed for a decade (2020 boundaries through 2029), and a missing zip code only falls back to the city's centre. Refresh after the 2030 census, when boundaries change.

* **US-3.3: Screen the Patient Registry for One Trial**
  * **Status:** Implemented · **Depends on:** US-2.4, US-3.2
  * **As a** Clinical Trial Recruiter,
  * **I want to** screen the synthetic patient registry against one trial and get a ranked shortlist with each candidate's verdict, missing workup and nearest site,
  * **So that** I can build an outreach list that meets the trial's enrollment target.
  * **Acceptance Criteria:**
    * **Given** a trial, **when** I run a screening, **then** every registry patient is checked against the hard rules, and patients who are not excluded are evaluated in full, up to a per-run limit.
    * **[Safety]** Only the hard rules (US-2.2) may exclude a patient before full evaluation; similarity of conditions may only order candidates, never remove them.
    * **[Safety]** Each candidate's verdict is decided exactly as a single patient–trial evaluation would decide it (US-2.4), so a screening can never produce a different verdict for the same inputs.
    * **Given** a candidate's previous result is still current (same trial and chart, not stale), **then** it is reused instead of being re-evaluated.
    * **Given** more candidates than the per-run limit, **then** the run says how many were not evaluated, so the recruiter can run again; **given** one candidate's evaluation fails, **then** that candidate is reported as failed and the rest of the run completes.
    * The shortlist is ordered by verdict (Eligible, then Potentially Eligible), then fewest missing-workup items, then nearest recruiting site. It is never ordered by the model's self-reported confidence. Ineligible patients are counted but not shortlisted.
    * **[Safety]** Every shortlisted candidate is presented as an unreviewed recommendation; no outreach happens without clinician sign-off (US-4.2).
    * **[Compliance]** A screening is attributable to an identified person, and is audited once for the run (trial, limits, counts, who ran it and when) and once per stored evaluation; results and audit entries are saved together or not at all.
  * **Implementation & Guardrails:**
    * **Endpoint.** `POST /api/v1/eligibility/cohort-screenings` (`nct_id`, `max_candidates` 1–50, default 20; `radius_miles`, default 100, at most 500) → `CohortScreeningRead`: the run's counts (registry total, excluded by reason, reused, evaluated, failed with error code, not evaluated beyond the cap, ineligible) and the shortlist (match ID, patient ID, verdict, missing-workup flags, `is_stale`, `review_status`, `source`, nearest site and `nearest_site_status`). The identified actor comes from `ClinicalActorContextDep`. A missing `X-Actor-ID` or an out-of-range limit is `422` and writes nothing; an unknown trial is `404`. *Verified by* `test_screening_returns_the_shortlist_and_audits_the_recruiter`, `test_screening_without_actor_is_422_and_writes_nothing`, `test_screening_unknown_trial_is_404`, `test_screening_rejects_invalid_requests`.
    * **One decision path.** `MatchEvaluationService` (`app/services/match_evaluation_service.py`) holds the decide and record steps that `EligibilityService` used to hold. `decide()` takes `StudyEvaluationRecord` and `PatientClinicalContext` and does no database I/O; `record()` upserts the match, references the input versions and appends `MATCH_EVALUATED`. Single-pair evaluation and `CohortScreeningService` (`app/services/cohort_screening_service.py`) both call it, so a screened match and its audit entry match a single-pair one field for field. *Verified by* `test_cohort_verdict_equals_single_pair_verdict_for_the_same_inputs` (all six candidates plus a missing-age patient, compared on the audit snapshot less timestamps and on the audit reason).
    * **Only the hard rules exclude.** `plan_screening()` (`app/domain/cohort_screening.py`, pure) runs `evaluate_prefilter()` on every patient and excludes only on a recorded fact; a missing age or sex keeps the patient in, decided without a model call. Excluded patients are counted, not stored. *Verified by* `test_only_hard_rules_exclude_before_evaluation`, `test_plan_excludes_on_recorded_facts_only_and_keeps_missing_demographics`, `test_plan_counts_every_reason_a_patient_fails`, `test_a_now_excluded_patient_is_excluded_even_with_a_stored_match`.
    * **Reuse is exact.** `is_reusable()` reuses a stored match only when it is not stale **and** its chart and trial fingerprints equal today's **and**, if a model ran, it answered under the current reasoning contract (decision D-14) and was produced by the configured model; a match stored before fingerprints existed is never reused. Reused matches make no model call, write nothing and do not count against the cap. *Verified by* `test_fresh_matches_are_reused_without_an_llm_call`, `test_match_with_a_changed_chart_fingerprint_is_re_evaluated` (an out-of-band chart change that `is_stale` cannot see; seen to fail with the fingerprint check removed), `test_reuse_requires_a_fresh_match_that_judged_todays_chart_and_trial`, `test_match_without_recorded_fingerprints_is_never_reused`, `test_ai_verdict_from_an_earlier_reasoning_version_is_never_reused`, `test_screening_re_evaluates_matches_from_an_earlier_reasoning_version` (seen to fail with the version check removed). With no model configured, a current AI verdict is still reused, since re-evaluating it could only fail (D-9). *Verified by* `test_ai_verdict_from_another_model_is_never_reused`, `test_with_no_model_configured_a_current_ai_verdict_is_still_reused`, `test_screening_re_evaluates_ai_verdicts_from_another_model` (seen to fail with the model check removed).
    * **Capped, ordered, resumable.** The cap counts new stored evaluations, whether the model runs or not. When there are more pending candidates than the cap, the charts (`patient_query_text()`: clinical facts only, no ID or location) are embedded in one call and the most similar go first. Ranking is skipped, and candidates go in `patient_id` order, when every candidate fits the cap, when the trial has no vector or one from another model, or when the embedding call fails. Because reused results do not count, running again continues with the next candidates. *Verified by* `test_run_reports_candidates_beyond_the_cap`, `test_a_second_run_continues_where_the_first_stopped`, `test_candidates_beyond_the_cap_are_chosen_by_chart_similarity`, `test_candidates_are_evaluated_in_patient_id_order_without_a_trial_vector`, `test_ranking_is_skipped_when_every_candidate_fits_the_cap`, `test_embedding_outage_falls_back_to_patient_id_order`, `test_ranking_takes_the_most_similar_first_and_never_drops_an_unranked_candidate`.
    * **Decide, then write.** Reads come first, sequentially on the request's one session: the trial, every patient's chart and location (`SyntheticPatientRepository.list_for_screening()` returns them as separate records), and the trial's stored matches. Model calls then run concurrently outside the session, at most 5 at a time. Matches and audit entries are written last, sequentially. A candidate whose evaluation fails upstream is reported with its error code and writes nothing. Without an AI provider, only candidates that need the model fail. *Verified by* `test_one_failed_candidate_does_not_abort_the_run`, `test_model_calls_never_exceed_the_concurrency_bound` (seen to fail with the semaphore unbounded), `test_screening_without_openai_still_records_hard_rule_decisions`, `test_list_for_screening_keeps_the_location_out_of_the_chart`.
    * **No concurrent runs per trial.** `TrialMatchRepository.lock_study_for_screening()` takes a transaction-scoped advisory lock keyed on the trial, so two screenings of one trial cannot race on the pair's unique match row. *Verified by* `test_screening_takes_the_per_trial_lock` (seen to fail with the lock removed), `test_lock_study_for_screening_holds_a_transaction_scoped_lock`.
    * **Shortlist order.** `shortlist_order()`: verdict (Eligible, then Potentially Eligible), then fewest missing-workup flags, then nearest site, then `patient_id`. The model's confidence is not in the response and never orders it. The nearest site is the first measured site from `select_nearby_sites()` (`app/domain/site_distance.py`, US-3.2, recruiting sites plus those of unknown status). Sites and zip-code centres are read once per run. Distance only orders: a candidate with no site in the radius, or no known location, is shortlisted after the others at the same verdict and flags, never dropped. *Verified by* `test_shortlist_order_ignores_model_confidence`, `test_candidate_without_a_site_in_radius_is_shortlisted_last_not_dropped` (seen to fail with such a candidate dropped), `test_shortlist_orders_by_verdict_then_missing_workup_then_distance_then_id`, `test_no_measured_site_or_no_patient_location_is_reported_never_dropped`.
    * **Audit.** One `COHORT_SCREENING` entry per run holds the actor, the request, the counts and the patient IDs in each group and on the shortlist (`CohortScreeningAuditSnapshot`), plus one `MATCH_EVALUATED` per stored evaluation. All are written in the request's one transaction. *Verified by* `test_run_is_audited_once_with_counts_and_each_stored_match_once`, `test_screening_returns_the_shortlist_and_audits_the_recruiter`.
    * **Privacy.** The response, the run's audit entry, the model requests and the logs carry no patient location; logs carry IDs, counts and latency only. *Verified by* `test_screening_log_and_response_carry_no_patient_location`, `test_candidates_beyond_the_cap_are_chosen_by_chart_similarity` (embedding inputs carry no ID or location).
    * **Accepted limitations.**
      * One synchronous request holds one transaction for the whole run: at the cap of 50, five model calls at a time and about 45 s for a long trial, about 7 minutes. A background job is the follow-up if that, or the cap, proves too small.
      * Large registries need several runs.
      * The shortlist is not paged. It holds every current non-Ineligible result for the trial, which grows with each run; page it if registries grow large.
      * Patient vectors are not stored: every pending chart is embedded again on each capped run, in batches of 16 sent at most 5 at a time (`EmbeddingClient`, `app/clients/embedding_client.py`), and compared in Python with the trial's one stored vector. *Verified by* `test_batches_run_concurrently_within_the_bound_and_keep_input_order` (seen to fail both unbounded and one batch at a time), `test_one_failed_batch_fails_the_whole_call`. Storing patient vectors is deferred (see the decision log).
  * **Decisions** (2026-12-07):
    * Limits: 20 new evaluations per run by default, 50 at most, 5 concurrent model calls (decision D-13). The cap counts stored evaluations rather than model calls, so it bounds writes as well as cost.
    * Patients excluded by the hard rules are counted, by reason and with their IDs, in the `COHORT_SCREENING` entry, not stored as matches. Storing them would add a match and an audit entry for most of the registry on every run, while the run entry already records the decision and who made it.
    * The run itself is recorded only in the audit ledger: no screening table and no migration.
    * The criteria list stays copied on every match. At most 50 copies per run is acceptable; the shared, content-addressed criteria table is deferred until a trial holds thousands of matches or screening moves to a background job.
    * The decide-then-record path was moved out of `EligibilityService` into `MatchEvaluationService`, as decision D-11 scheduled. The OpenAPI document was diffed identical after the move, and the US-2.4 tests pass unchanged apart from the logger name in two log assertions, since the version-reference warning moved with the code.
    * Patient vectors are recomputed for each run rather than stored, and embedding batches are now sent concurrently. Storing them would remove the call from screening and keep ranking working through an OpenAI outage, but it adds a second, unaudited copy of clinical data (partly invertible back toward the chart), a table, a refresh path and a provider dependency on seeding. At synthetic-registry scale, recomputing costs well under a cent and a few seconds per run.
    * Candidates are embedded for ranking only when they outnumber the cap. When all of them are evaluated, the order would change nothing, and charts are not sent to the embedding provider for no benefit.
    * Reuse also requires the configured model. Without that check, switching `OPENAI_ELIGIBILITY_MODEL` would have kept every earlier model's verdict until the chart or trial changed, so the switch would silently not apply. Found when re-running NCT06568939 on `gpt-4o`. A prompt change alone still does not invalidate stored verdicts; only `REASONING_CONTRACT_VERSION` does.

* **US-3.4: Find a Patient's Best-Matching Trials**
  * **Status:** Planned · **Depends on:** US-2.4, US-3.1, US-3.2
  * **As a** Clinical Coordinator,
  * **I want to** search the trial catalog for one patient and get the most relevant recruiting trials evaluated, each with its verdict, missing workup and nearest sites,
  * **So that** I can discuss realistic trial options with the patient's physician at the point of care.
  * **Acceptance Criteria:**
    * **Given** a patient, **when** I search, **then** the most relevant trials (US-3.1), up to the number I ask for, are evaluated in full (US-2.4), and each result shows its verdict, missing workup and nearest recruiting sites within my chosen radius (US-3.2).
    * **[Safety]** The response says how many trials passed the hard rules in total, and that trials beyond the requested number have not been evaluated, never that they are ineligible.
    * **[Safety]** Each verdict is decided exactly as a single patient–trial evaluation would decide it, and results still current for that patient are reused instead of re-evaluated.
    * **[Safety]** Results are ordered by verdict, then fewest missing-workup items, then relevance, never by the model's self-reported confidence, and are presented as unreviewed recommendations pending clinician sign-off (US-4.2).
    * **[Compliance]** A search is attributable to an identified person and audited once for the search and once per stored evaluation, together or not at all.
    * **Given** one trial's evaluation fails, **then** that trial is reported as failed and the others are still returned.
  * **Implementation & Guardrails (planned):**
    * **Endpoint.** `POST /api/v1/eligibility/patient-searches` (`patient_id`, `top_k`, `radius_miles`) → the search summary and evaluated trials; identified actor via `ClinicalActorContextDep`; audited as a search event plus `MATCH_EVALUATED` per stored evaluation. The route name is confirmed at implementation.
    * **Reuse, not re-implementation.** Retrieval from US-3.1, the decide-then-record path from US-2.4 (shared with US-3.3), and site distance from `app/domain/site_distance.py`. Planned tests: `test_search_verdicts_equal_single_pair_verdicts`, `test_search_reports_total_candidates_beyond_top_k`, `test_search_reuses_current_matches`.
  * **Open Decisions:**
    1. **Limits.** *Proposed:* 10 trials by default, 50 at most. The concurrency bound, the cap rule and reuse follow decision D-13.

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
    * LangGraph suspends execution at `human_review_gate` (`interrupt()`) until `POST /api/v1/eligibility/matches/{match_id}/review` resumes the thread (`Command(resume=...)`) with `reviewer_id`, `approved`, and `reason_for_change`, writing a `HUMAN_IN_THE_LOOP_SIGNOFF` audit entry.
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
    * Tab 2 invokes `POST /api/v1/eligibility/cohort-screenings` (US-3.3) and displays ranked candidates with verdicts, missing lab flags, and nearest recruiting site distances.

* **US-5.3a: Automated Clinical Evals & GitHub Actions CI**
  * **As an** AI Engineering Lead,
  * **I want** automated `pytest` clinical accuracy/citation evals, Ruff linting, Pyright type checks, and Docker build verification running on every push,
  * **So that** regressions are caught automatically before deployment.
  * **Acceptance Criteria:**
    * `.github/workflows/ci.yml` runs `ruff`, `pyright`, `pytest evals/ -v`, and `docker build` cleanly on every push and pull request.
  * **Notes:** The clinical accuracy evals start from the known-hard set in US-2.3 (Decisions, 2026-12-07; `KNOWN_HARD_CASES`). Whole-trial cases replay a live screening from a fixture (`evals/data/whole_trial_*.json`, `test_whole_trial_known_hard_case`), because some misreadings appear only when the model sees a trial's full criteria and title. Live model calls stay out of the per-push run unless a key and budget are provided for CI.

* **US-5.3b: Full-Stack Dockerization, AWS Deployment & 90-Second Demo**
  * **As a** Hiring Manager or Stakeholder,
  * **I want** a single-command Docker Compose stack, a live AWS ECS/Fargate deployment, and a 90-second video walkthrough linked in `README.md`,
  * **So that** I can evaluate the architecture and live product in minutes.
  * **Acceptance Criteria:**
    * Multi-stage `Dockerfile` and `docker-compose.yml` launch `db`, `api` (auto-migrating via Alembic), and `ui` cleanly, and `README.md` features the Mermaid diagram, CI badge, and 90-second demo video (`docs/demo_script.md`).