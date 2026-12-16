## Overview
The **Bi-Directional Clinical Trial Eligibility & Site Matching Agent** automates clinical trial pre-screening and hospital site matching using 100% public **ClinicalTrials.gov v2 REST API** data and **synthetic FHIR-aligned patient profiles**. It holds no patient PHI or PII; the only personal data is the public professional contact details (name, email) that the registry publishes for trial sites.

It supports two core healthcare workflows:
1. **Point-of-Care Matching (`Patient → Top K Trials`):** Helps clinicians and coordinators find the trials most relevant to one patient, evaluate the top candidates, and see the nearest recruiting sites (US-3.4).
2. **Sponsor Cohort Screening (`Trial NCT ID → Ranked Patient Cohort`):** Helps clinical trial recruiters screen a synthetic EHR patient registry to fill study enrollment targets (US-3.3).

All AI recommendations produce clause-level protocol citations, flag missing pre-screen labs, pause at a mandatory **Human-in-the-Loop (HITL)** approval gate, and record every action in an append-only **21 CFR Part 11-inspired SHA-256 audit ledger**.

## How to Read These Stories

In clinical AI, *how* a rule is enforced is part of the requirement, so every story keeps its implementation detail attached:

* **Status** and **Depends on**. Status is `Planned`, then `Refined` once the story is ready for the tester (the PO session sets it), then `Implemented` (the developer session sets it, in the pull request the human reviewer merges as acceptance).
* **Who writes what.** The PO session writes the story, criteria, Contract, Decisions, phase order, Deferred Work and this introduction. The tester session writes the **Acceptance tests** block. The developer session writes Implementation & Guardrails and sets Status `Implemented`. The process is in [development-process.md](development-process.md).
* **As a / I want / So that**, written from a real user's point of view (see Personas). Platform work with no direct user is labelled an **Enabler**.
* **Acceptance Criteria**: observable behaviour, written from clinical and regulatory need rather than from what the code happens to do, in Given/When/Then where it helps. Each criterion starts with a stable ID (`**AC1**`, `**AC2**`, …) that is never renumbered, so tests can trace to it. They are UI- and API-agnostic: endpoints, HTTP status codes, enum values and error codes belong in Implementation & Guardrails. Criteria tagged **[Safety]**, **[Compliance]**, **[Privacy]** or **[Security]** are non-negotiable domain constraints. A criterion marked **(Not yet met)** is a requirement the current code does not satisfy.
* **Contract**: the observable interface the tester tests against before any code exists: endpoints, request and response fields, status and error codes, and log events. The PO session writes it from the documented API, not from the code.
* **Definition of Ready**: a `Refined` story gives every criterion an ID, has a Contract, and has no Open Decisions. `evals/test_user_stories.py` checks this, so the tester never starts on an unfinished story.
* **Acceptance tests**: the tester's traceability block, under the criteria. It names the story's module in `evals/acceptance/`, lists the tests for each criterion (for example ``AC1: `test_…` ``), and records any *Reading* of a point the story left open. A reading that would change a criterion goes back to the PO session.
  * Every acceptance test traces to exactly one criterion, and every tagged criterion has at least one test. A test with no criterion means a criterion is missing.
  * Each new test must fail before the code that satisfies it exists. A test that passes first proves nothing about that code, so if it only guards behaviour that already exists, the reading says so.
  * A tagged criterion that cannot be observed through the API, such as a code property, is listed with the reason instead of tests (`AC7: not observable through the API; …`). The developer's guardrail test then verifies it.
  * `evals/test_user_stories.py` checks the block against the module.
* **Implementation & Guardrails**: traceability only, one bullet per safeguard: what enforces it and where (a public module or service), why in one clause or a decision reference (D-n), and *Verified by* its decisive tests: the one that fails when the safeguard is removed (noted "seen to fail") and any negative control, usually one to three. Edge-case tests stay in the test files. **Accepted limitations** close the section. *Verified by* cites the developer's decisive unit and integration tests; acceptance tests are traced in the tester's block. Private helpers, call order (unless the order is the rule), field lists and history live in the code, under **Decisions**, or nowhere. `evals/test_user_stories.py` fails if a *Verified by* test no longer exists, or if an implemented story names an `app/`, `evals/` or `alembic/` path that does not exist.
* **Open Decisions**: places where the current behaviour and the clinical or regulatory view disagree, each with a proposal. They are resolved by changing the code or by promoting the behaviour to an acceptance criterion, never by leaving them open indefinitely. Once resolved, each becomes a dated line under **Decisions** recording what changed and why, linking to [model-evaluations.md](model-evaluations.md) when live-model evidence drove it.
* **Decisions**: dated one-liners recording why the story is the way it is, for anything someone could plausibly undo without knowing the reason: an incident or reversal, a rejected alternative, a deliberate exception to a D-n rule, or a deferral with its revisit trigger. Constants, the contract and refactor history are not decisions; they live in the code, Implementation & Guardrails or git.
* **Cross-story decisions** live in [cross-story-decisions.md](cross-story-decisions.md): rules that bind two or more stories, and open questions shared between stories. Postponed work, with the trigger to revisit each item, is under [Deferred Work](#deferred-work) at the end of this file. A story's **Decisions** keep the detail; the log keeps one line of rule and reason, and points back here. A new story must comply with every accepted entry there or supersede it explicitly.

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
    * **Correlation.** `RequestContextMiddleware` (`app/core/middleware.py`, pure ASGI) accepts an inbound `X-Request-ID` only in a safe format, otherwise generates one, and echoes it on every response and log line, the `500` path included. *Verified by* `test_valid_inbound_request_id_is_propagated`, `test_unsafe_inbound_request_id_is_replaced`.
    * **Access log.** One `request.completed` event per request (`ERROR` for `5xx`, never the query string). No test asserts its fields.
    * **Structured JSON.** `StructuredJsonFormatter` (`app/core/logging.py`) writes single-line JSON and never lets `extra` fields override the envelope. *Verified by* `test_formatter_emits_single_line_json_with_extras`.
    * **Log key and event naming** (CLAUDE.md §2). An AST scan fails the build on an `extra` key that shadows a `LogRecord` attribute (a `KeyError` only when that level is enabled), a generic key or splat, or an event not named `noun.past_verb`. *Verified by* `test_log_extra_keys_do_not_shadow_log_record_attributes`, `test_log_event_names_are_noun_past_verb`, with negative controls `test_log_extra_guardrail_flags_reserved_keys`, `test_log_event_guardrail_flags_misnamed_events`.
    * **Exception messages never reach the logs** (D-8). Database and driver errors embed the values that caused them, so the formatter logs an exception as its type, cause chain and stack frames only, except when `ENVIRONMENT=local`. *Verified by* `test_exception_log_keeps_types_and_frames_but_no_messages`, with negative control `test_exception_messages_are_logged_only_when_enabled`, and end to end `test_database_error_reaches_no_log_line_or_response` (seen to fail with messages enabled).
    * **Library payload dumps are capped.** Third-party loggers have a level floor whatever `DEBUG` says, because at `DEBUG` the OpenAI SDK logs each request body, i.e. the patient chart. *Verified by* `test_debug_logging_never_dumps_llm_request_payloads` (seen to fail with the floor removed), with negative control `test_payload_check_detects_sdk_debug_logging`.
    * **Bound parameters hidden at the source.** The engine keeps bound parameters out of database errors; a driver message can still quote a value, so the formatter remains the guarantee. *Verified by* `test_engine_hides_bound_parameters_in_errors`.
    * **Accepted limitation.** Each feature that logs clinical context proves its own lines are clean (e.g. US-2.3, US-2.4); nothing checks a new feature's logs automatically.
  * **Decisions** (2026-12-04):
    * Third-party loggers are capped regardless of `DEBUG`: in the first live run, `DEBUG=true` wrote every patient chart sent to OpenAI to stdout through the SDK's logger.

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
    * **Local database.** `docker-compose.yml` runs PostgreSQL with `pgvector`, published on loopback only because it uses a well-known password. *Verified by* `test_local_database_is_published_on_loopback_only`, with negative control `test_port_guardrail_flags_a_network_exposed_mapping`.
    * **Explicit configuration.** `ENVIRONMENT` and `DATABASE_URL` have no defaults in `Settings` (`app/core/config.py`), so a forgotten value fails at startup rather than running as `local` or with the development password. *Verified by* `test_settings_refuse_to_load_without_required_value`, with negative control `test_settings_load_when_required_values_are_given`.
    * **Migrations.** Async Alembic; tests derive the expected state (one head, equal to the stored version) rather than hard-coding it. *Verified by* `test_migration_chain_has_a_single_head`, `test_schema_is_migrated_to_head`.
    * **No drift.** `alembic check` is a verification gate (`CLAUDE.md` §6), and the suite runs the same comparison; a model module missing from `app/models/__init__.py` would be invisible to it. *Verified by* `test_models_match_the_migrated_schema`, `test_every_model_module_is_registered_in_models_package`, with negative controls `test_drift_check_detects_a_column_missing_from_migrations`, `test_model_registry_guardrail_flags_unimported_module`.
    * **Deterministic names.** A naming convention on `Base.metadata` (`app/core/database.py`). *Verified by* `test_naming_convention_renders_deterministic_constraint_names`.
    * **Test isolation.** `evals/conftest.py` pins `ENVIRONMENT=test` and a `<db>_test` database, refuses any other name because it drops and recreates it, and rolls every test back. *Verified by* `test_process_is_pinned_to_disposable_test_database`, `test_non_disposable_database_names_are_refused`, `test_each_test_starts_clean_even_after_commit`.
    * **Accepted limitation.** Migration downgrades are not exercised by any test.
  * **Decisions** (2026-12-04):
    * `ENVIRONMENT` and `DATABASE_URL` are required in every environment, local included: a forgotten `ENVIRONMENT` is exactly the case nothing else can detect.
  * **Open Decisions:**
    1. **Readiness probe.** `/health` is liveness only and never touches the database. A deployment (US-5.3b) also needs a readiness check for database connectivity and migration head. *Proposed:* add it in US-5.3b.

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
    * **Client.** `ClinicalTrialsClient` (`app/clients/clinical_trials.py`) queries the v2 `/studies` endpoint by condition, intervention and status (default `RECRUITING`), one page of at most 50 studies. *Verified by* `test_explicit_filters_map_to_ctgov_v2_query_params`, `test_out_of_bounds_page_size_is_rejected_before_any_request`.
    * **Normalization at the boundary.** The wire format becomes `NormalizedStudy` / `NormalizedFacilityLocation` (`app/schemas/ingestion.py`) inside the client; sites without a facility name are dropped, since a canonical facility needs one. *Verified by* `test_parses_and_normalizes_realistic_study`, `test_minimal_study_with_missing_optional_modules_uses_safe_defaults`.
    * **Age and sex never exclude by conversion** (D-2). Age limits are floored to whole years, which can only admit (patient ages are whole years); an unparseable limit means none, and an unrecognised sex means `ALL`. *Verified by* `test_normalize_age_years`, `test_normalize_sex`.
    * **Retries and failure codes** follow the CLAUDE.md taxonomy: bounded backoff with an injected sleep, then `502` with `CTGOV_UNAVAILABLE`, `CTGOV_REQUEST_REJECTED` or `CTGOV_INVALID_RESPONSE`, never the upstream body. *Verified by* `test_recovers_from_429_then_503`, `test_non_retryable_status_fails_fast`, `test_malformed_payload_raises_invalid_response`.
    * **Accepted limitations.**
      * Only one page is fetched; the next-page token is never followed. `Retry-After` is not honoured.
      * Status filters are free strings, so a typo reaches the registry and returns `502 CTGOV_REQUEST_REJECTED` rather than `422`; `condition` and `intervention` are unbounded.
  * **Decisions** (2026-12-04):
    * Status-filter validation is a low-priority limitation: only an operator runs ingestion, the failure is loud, and nothing is written. Revisit with an enum of v2 statuses if ingestion is exposed more widely.
    * The code comment calling age flooring "conservative" is left as is; this story states the real rule (deliberately permissive).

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
    * **Contract.** `POST /api/v1/studies/ingest` → `StudyIngestResponse`. Out-of-range input is `422`; registry failures are `502`. Unidentified callers are audited as `system` / `INGESTION_SERVICE`. *Verified by* `test_ingest_returns_summary_and_audits_as_default_actor`, `test_ingest_rejects_out_of_range_page_size`.
    * **Fetch before write.** `StudyService` (`app/services/study_service.py`) fetches the whole page before writing, in the request's one transaction, so an outage leaves the database untouched. *Verified by* `test_upstream_outage_writes_nothing`.
    * **Idempotent upsert.** `StudyRepository` keys on `nct_id` and overwrites every registry field; `last_synced_at` comes from the application clock. *Verified by* `test_reupsert_updates_in_place_without_duplicating`, `test_reingestion_counts_created_versus_updated`.
    * **Logs** carry counts and latency only. *Verified by* `test_ingest_emits_structured_summary_log`.
    * **Accepted limitation.** Nothing keeps the catalog in sync with the registry (O-1): a trial is updated only when an ingestion fetches it again, so a trial that stops recruiting stays `RECRUITING` locally. Scheduled sync is blocked on timestamp-only staleness (O-2).
  * **Open Decisions:**
    1. **Registry corrections to hospital master data are never applied.** Facilities only fill missing fields (US-1.3), so a corrected address or coordinates upstream never replaces the stored value. *Proposed:* decide which fields an upstream correction may overwrite, and audit when it does.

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
    * **Natural key.** `facility_canonical_key()` (`app/core/hashing.py`) is a SHA-256 of name, city, state and country, ignoring case and spacing. *Verified by* `test_canonical_key_ignores_case_and_whitespace`, `test_canonical_key_distinguishes_different_sites`.
    * **Batched upsert.** `FacilityRepository` (`app/repositories/facility_repository.py`) resolves every location on the page before any trial links to it, so a shared hospital becomes one record. *Verified by* `test_ingest_dedupes_facilities_shared_across_studies`, `test_upsert_many_collapses_duplicates_and_merges_missing_geo`.
    * **Fill only what is missing** (CLAUDE.md "One Implementation per Rule"). `missing_field_updates()` (`app/schemas/ingestion.py`) serves both the merge and the backfill; coordinates are only taken as a pair. *Verified by* `test_upsert_many_never_overwrites_existing_values`, `test_upsert_many_ignores_half_coordinate_pairs`.
    * **Trial–site links** match the latest payload exactly, one per trial and hospital, each with its own recruitment status and contact. *Verified by* `test_duplicate_hospital_in_one_study_becomes_one_merged_link`, `test_reupsert_removes_stale_links_but_keeps_canonical_facility`.
    * **Accepted limitations.**
      * Punctuation variants (`St. Jude` vs `St Jude`) produce two sites.
      * Two concurrent ingestions inserting the same new hospital can collide on its unique key (follow-up: `INSERT … ON CONFLICT`).
      * Site contacts are real staff names and emails from the public registry, kept in the immutable `STUDY_INGESTED` snapshot and never erasable; they are never sent to the model or logged.
  * **Decisions** (2026-12-04):
    * Facility backfills write no audit entry of their own: the source payload is in the `STUDY_INGESTED` snapshot (D-6). Revisit if facilities become editable.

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
    * **Contract.** `GET /api/v1/studies` (paged `StudySummaryRead`, most recently synced first), `GET /api/v1/studies/{nct_id}` (`StudyDetailRead` with every site; unknown → `404`) and `GET /api/v1/facilities` (paged `FacilityRead`, optional `state` / `city`). Lists follow the shared pagination contract (CLAUDE.md §1) and summaries never load sites. *Verified by* `test_list_studies_paginates_most_recently_synced_first`, `test_list_studies_does_not_load_sites`, `test_get_study_returns_nested_facilities`, `test_list_facilities_filters_case_insensitively_and_trimmed`.
    * **Trial ID bounds.** `{nct_id}` uses the shared `NctIdPath` alias (`app/routers/params.py`), so a malformed or oversized ID is `422`, as in eligibility. *Verified by* `test_get_study_rejects_malformed_nct_id_as_invalid_input` (seen to fail without the bounds).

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
    * **Insert-only surface.** `AuditLogRepository` (`app/repositories/audit_log_repository.py`) exposes only `log_event()` and reads, and never commits, so each entry shares the caller's transaction. *Verified by* `test_repository_exposes_only_append_and_read`, `test_uncommitted_event_is_discarded_on_rollback`.
    * **Database-level immutability.** Triggers reject `UPDATE`, `DELETE` and `TRUNCATE` on the ledger; an owner can still disable them, so the digests remain the tamper evidence. *Verified by* `test_database_rejects_changing_written_entries` (seen to fail with the trigger neutralised).
    * **Digest.** A canonical-JSON SHA-256 (`app/core/hashing.py`), written and checked by one `verify_entry()`; the snapshot is stored exactly as hashed. Version 2 covers entity, action, actor, role, reason, time and snapshot; version-1 entries (before migration `0006`) keep verifying by snapshot; an unknown version fails. *Verified by* `test_altering_any_attribution_field_fails_verification` (seen to fail with a snapshot-only digest), `test_legacy_entries_still_verify_by_their_snapshot`, `test_unknown_digest_version_fails_closed`.
    * **Time and order.** An injected application clock (naive times rejected) and an insertion sequence. *Verified by* `test_entries_in_one_transaction_get_their_own_time_in_written_order` (seen to fail with a fixed time).
    * **Producers.** `STUDY_INGESTED` (US-1.2), `PATIENT_SEEDED` (US-2.1a/b), `MATCH_EVALUATED` (US-2.4) and `COHORT_SCREENING` (US-3.3), each attributed from the actor headers. *Verified by* `test_ingest_writes_verifiable_study_ingested_audit_per_study`, `test_ingest_records_actor_headers_in_audit_log`.
    * **Accepted limitations.**
      * Entries are not hash-chained, so deleting one with the trigger disabled is not detectable.
      * Attribution changes to version-1 entries are not detectable.
      * A downgrade past migration `0006` leaves version-2 entries unverifiable.
  * **Decisions** (2026-12-04):
    * A hash chain is deferred because it needs serialized writes across all producers ([Deferred Work](#deferred-work)).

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
    * **Contract.** `GET /api/v1/audit-logs` → paged `AuditLogRead` (with `digest_version`), newest first with write order breaking ties, exact filters bounded by column size. *Verified by* `test_lists_newest_first_with_full_shape`, `test_list_events_breaks_timestamp_ties_newest_written_first` (seen to fail when ordered by `id`), `test_rejects_invalid_query_with_problem_details`.
    * **Live verification.** `AuditLogService` re-verifies every row from what the database holds now, not session copies, so an out-of-band change is caught even by the session that wrote it; any failure logs at `ERROR`. *Verified by* `test_tampered_snapshot_fails_verification_even_in_the_writing_session`, `test_tampered_row_reports_integrity_failure`.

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
    * **Contract.** `POST /api/v1/patients/seed` → `SyntheticPatientSeedResult`, `GET /api/v1/patients` (paged summaries) and `GET /api/v1/patients/{patient_id}` (`404` when unknown). A rejected batch is `422`; audited as `PATIENT_SEEDED`. *Verified by* `test_seed_creates_patients_and_audits_as_default_actor`, `test_get_unknown_patient_returns_404_problem_details`.
    * **The schema is the PII gate** (D-8). `SyntheticPatientSeedRequest` forbids unknown fields at every level, nested lists included, and requires the `SYNTH-PT-*` ID pattern. *Verified by* `test_rejects_stray_fields_inside_clinical_lists`, `test_rejects_non_synthetic_patient_ids`, `test_seed_rejects_stray_pii_field_without_echoing_it`.
    * **Atomic audit** (D-5). `SyntheticPatientService` (`app/services/synthetic_patient_service.py`) upserts and audits in the request's one transaction; unidentified callers are audited as `system` / `SEED_SERVICE`, an unattended data load rather than a clinical action. *Verified by* `test_seeding_twice_is_idempotent_and_audits_every_upsert`.
    * **Deterministic ordering.** `updated_at` comes from an injected clock, with `patient_id` breaking ties. *Verified by* `test_list_patients_newest_first`.
    * **Reference fixture.** `app/data/synthetic_core_scenarios.json` (`SYNTH-PT-001..010`) is a ready, repeatable seed body covering the planned clinical scenarios. *Verified by* `test_seed_fixture_covers_the_planned_clinical_scenarios`.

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
    * **Contract.** `POST /api/v1/patients/generate` → `SyntheticPatientGenerateResult`, which always returns the seed; deliberately not idempotent. Audited as `PATIENT_SEEDED`, with the generation parameters as the reason.
    * **No ID collisions.** New IDs continue from the highest stored `SYNTH-PT-<n>` under a transaction-scoped lock. *Verified by* `test_generate_continues_numbering_after_existing_patients` (sequential only; no test runs concurrent requests).
    * **Reproducibility.** Profiles come from `app/domain/synthetic_patient_profiles/`. *Verified by* `test_same_seed_reproduces_the_batch_apart_from_ids`, `test_generate_without_seed_returns_a_seed_that_reproduces_it`.
    * **Audit.** *Verified by* `test_generate_records_parameters_on_every_verified_audit_entry`.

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
    * **One implementation of the hard rules** (D-1). `evaluate_prefilter()` (`app/domain/eligibility_prefilter.py`) is the only place they live; the domain layer may not import the ORM, database, network or an LLM SDK, so the rules provably run without I/O. *Verified by* `test_result_identifies_the_pair_and_touches_no_database`, `test_layers_import_only_downward`, with negative control `test_layer_guardrail_flags_upward_and_sideways_imports`.
    * **Missing data is a separate finding** (D-2). Missing demographics are reported apart from exclusions, each as a flag naming what to record; only a recorded fact excludes. *Verified by* `test_missing_age_with_any_age_bound_is_reported_missing_not_excluded`, `test_exclusions_and_missing_demographics_are_reported_separately`.
    * **Exclusion rules and boundaries.** Recruiting status, inclusive age limits and sex, normalised for case and `M`/`F`; every applicable reason is reported in a fixed order. *Verified by* `test_sex_mismatch_is_excluded`, `test_minimum_age_is_inclusive`, `test_every_applicable_reason_is_reported_in_fixed_order`.
    * **Self-consistent result.** `PreFilterResult` (`app/schemas/eligibility.py`) rejects a pass with findings, a fail without findings, duplicates, and the retired `MISSING_DEMOGRAPHICS` code. *Verified by* `test_result_rejects_inconsistent_verdicts`.
  * **Decisions** (2026-12-04):
    * Missing demographics are a data gap, not an exclusion; they previously produced a confident Ineligible.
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
    * **Upstream failures** follow the CLAUDE.md three-code taxonomy (`OPENAI_UNAVAILABLE`, `OPENAI_REQUEST_REJECTED`, `OPENAI_INVALID_RESPONSE`, all `502`), and messages never include the upstream body. *Verified by* `test_upstream_failures_map_to_external_integration_error`.
    * **The verdict cap is code, not prompt** (D-3). The validator on `TrialClinicalAssessment` (`app/schemas/eligibility.py`) applies it whenever an assessment is built, so no unchecked model verdict leaves the client; the prompt only repeats it. *Verified by* `test_violated_clause_forces_ineligible`, `test_unknown_needs_labs_clause_caps_eligible_to_potentially_eligible`.
    * **The model reports facts; code applies direction** (D-14). The model only answers whether the chart shows each criterion's condition (`ClinicalAssessmentResponse`); code derives satisfied or violated from the clause type, taken from our numbering, never the model's copy. Each match records the `reasoning_version` it was judged under. *Verified by* `test_exclusion_the_patient_does_not_have_is_satisfied_not_violated` (seen to fail with exclusions read like inclusions), `test_clause_type_comes_from_the_numbered_criterion_not_the_model` (seen to fail with the model's type trusted), `test_model_is_asked_for_a_fact_never_a_status`.
    * **No evidence, no decision** (D-2). A satisfied or violated clause whose evidence is "Not documented in chart" becomes unknown before the cap; stored clauses are never rewritten. *Verified by* `test_violated_clause_without_evidence_becomes_unknown_not_ineligible`, `test_satisfied_clause_without_evidence_cannot_support_eligible`, `test_evidenced_violation_still_forces_ineligible_alongside_an_unevidenced_one`, `test_unevidenced_violation_from_the_model_is_corrected_end_to_end` (all seen to fail with the rule removed).
    * **Every listed requirement is answered.** `app/domain/eligibility_criteria.py` numbers the criteria; skipped items are asked once more, and anything still unanswered, or text that cannot be numbered, is flagged so the cap applies. *Verified by* `test_skipped_criteria_are_asked_again_and_merged`, `test_a_violation_found_by_the_follow_up_decides_the_verdict` (both seen to fail with the follow-up disabled), `test_criteria_still_skipped_after_the_follow_up_are_flagged` (seen to fail with the flag disabled), `test_unnumbered_criteria_fall_back_to_free_text_and_are_flagged`. A bullet that only says a section is empty ("None", "N/A") is not a criterion; the section then counts as unevaluated, so the coverage cap applies with its flag. *Verified by* `test_a_none_exclusion_section_is_never_sent_and_caps_with_a_reason` (seen to fail with placeholders numbered), with negative control `test_a_criterion_that_starts_with_none_is_kept`.
    * **Clause coverage.** An Eligible that evaluated no inclusion or no exclusion clause is capped; the cap only ever lowers Eligible. *Verified by* `test_eligible_without_inclusion_and_exclusion_coverage_is_capped` (seen to fail with the cap removed), `test_coverage_check_never_lifts_an_ineligible_verdict`.
    * **Only the chart is evidence about the patient.** The trial's title is never sent to the model ([E-10](model-evaluations.md#e-10-trastuzumab-read-as-an-adc-nct05950945-whole-trial-case)). *Verified by* `test_trial_title_is_never_sent_to_the_model` (seen to fail with the title sent).
    * **Confidence** is nullable and described as uncalibrated, not a probability. *Verified by* `test_model_reported_confidence_may_be_null`.
    * **Strict structured output** at temperature 0, against a schema that forbids extra fields. *Verified by* `test_assessment_contract_rejects_malformed_output`; live, opt-in: `evals/test_llm_clinical_reasoner_live.py`.
    * **Minimal payload and clean logs** (D-8). `LLMClinicalReasoner` (`app/clients/llm_clinical_reasoner.py`) takes schema records with no location fields; logs carry IDs, model, verdict, counts and latency only. *Verified by* `test_clear_match_is_eligible_and_request_is_deterministic_and_minimal`, `test_success_log_carries_telemetry_but_no_clinical_values`, with negative control `test_privacy_check_detects_a_leaky_log_record`.
    * **Accepted limitations.**
      * Free text and PII: the payload is structured synthetic fields only; free-text notes need the PII scrubber (US-5.1) first.
      * Quoted evidence is not checked against the chart until the citation-fidelity eval (US-5.3a).
      * Telling an incompatible fact from an absent one is prompt guidance, not a guarantee ([E-5](model-evaluations.md#e-5-an-incompatible-record-vs-a-missing-one-colon-primary)).
      * Known model misreadings are tracked in the live known-hard set ([E-6](model-evaluations.md#e-6-the-known-hard-set)); one-criterion cases under-report errors, so the US-5.3a evals must also run whole trials.
  * **Decisions** (2026-12-04):
    * Confidence renamed `model_reported_confidence` (migration `0005`) and left null when no model ran.
    * Clauses decided without chart evidence become unknown ([E-1](model-evaluations.md#e-1-a-violation-with-no-evidence-her2-first-live-run)); matches stored earlier are not rewritten.
    * Every listed requirement must be answered: retried once, then flagged and capped ([E-2](model-evaluations.md#e-2-skipped-criteria-nct06259929)); unsplittable text is flagged and capped too.
    * `OPENAI_TIMEOUT_SECONDS` raised from 30 to 120 per attempt ([E-3](model-evaluations.md#e-3-timeouts-on-long-follow-ups)); worst case for an outage is 6 minutes.
  * **Decisions** (2026-12-07):
    * The model answers facts and code applies direction (D-14, [E-4](model-evaluations.md#e-4-exclusions-read-backwards-egfr-nct06568939)); matches from before migration `0012` keep their statuses and are re-evaluated rather than reused.
    * The prompt separates an incompatible record from a missing one ([E-5](model-evaluations.md#e-5-an-incompatible-record-vs-a-missing-one-colon-primary)) and counts a negative result as a known status ([E-7](model-evaluations.md#e-7-a-known-status-is-met-by-a-negative-result)).
    * The default model is now `gpt-4o` (D-15, [E-8](model-evaluations.md#e-8-whole-trial-gpt-4o-mini-vs-gpt-4o-nct06568939), [E-9](model-evaluations.md#e-9-re-checks-after-switching-to-gpt-4o)).
    * The trial's title is no longer sent to the model, a partial fix for trastuzumab read as an ADC ([E-10](model-evaluations.md#e-10-trastuzumab-read-as-an-adc-nct05950945-whole-trial-case)).
    * A worked prompt example completes that fix; a restructure of the whole prompt shifted other answers and was reverted, so the prompt is edited only with the known-hard set run before and after ([E-11](model-evaluations.md#e-11-a-worked-example-fixes-trastuzumab-a-prompt-restructure-shifts-answers)).
    * Placeholder bullets ("None", "N/A") are no longer numbered: NCT06603597's "* None" exclusion section became a criterion the model could only answer as unknown, giving a Potentially Eligible with no flag ([E-12](model-evaluations.md#e-12-live-patient-search-a-reused-misreading-and-a-placeholder-criterion-synth-pt-001)). The coverage cap still holds such trials below Eligible, now flagged; letting a trial that publishes no exclusions be Eligible was considered and not adopted.
    * `REASONING_CONTRACT_VERSION` is now `3`, so batches re-judge verdicts made before the trastuzumab example. It reverses E-11's choice not to bump: no verdict changed, but a reused match still showed reviewers trastuzumab read as an ADC (seen live in a US-3.4 search, [E-12](model-evaluations.md#e-12-live-patient-search-a-reused-misreading-and-a-placeholder-criterion-synth-pt-001)).
  * **Open Decisions:**
    1. **Unsupported Ineligible.** The model's own overall verdict is only ever lowered, so an Ineligible claim with no violated clause stands. Not yet observed live. *Proposed:* track it in the known-hard set ([E-6](model-evaluations.md#e-6-the-known-hard-set)) and derive Ineligible only from a violated clause if it appears.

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
    * **Contract.** `POST /api/v1/eligibility/evaluate` (`EligibilityEvaluateRequest` → `TrialMatchRead`), `GET /api/v1/eligibility/matches` (paged `TrialMatchSummaryRead`) and `GET /api/v1/eligibility/matches/{match_id}` (`TrialMatchDetailRead`). Unknown patient, trial or match → `404`; malformed ID or filter, or missing `X-Actor-ID` → `422`; AI provider failure or no API key → `502` with the US-2.3 codes. Audited as `MATCH_EVALUATED`. *Verified by* `test_evaluate_returns_match_and_audits_actor_with_default_coordinator_role`, `test_malformed_request_is_422`, `test_list_filters_matches`, `test_list_rejects_invalid_filters`.
    * **Attribution** (D-5). `ClinicalActorContextDep` requires `X-Actor-ID`, with no `system` fallback, until real authentication replaces the headers. *Verified by* `test_evaluate_without_actor_id_is_422_and_writes_nothing`.
    * **One decision path** (D-1, D-11). `MatchEvaluationService` (`app/services/match_evaluation_service.py`) decides without writing, then records the match and its audit entry; the verdict rules live in `app/domain/eligibility_verdict.py`. The model runs only when the hard rules pass (or `force_llm`) and criteria text exists, and the audit reason says why it did not. *Verified by* `test_prefilter_failure_skips_llm_and_audits_deterministic_ineligible`, `test_trial_without_criteria_text_skips_llm_and_is_never_eligible`.
    * **Hard rules win, and the order is the rule** (D-3). Missing-demographic flags are applied first, so the US-2.3 cap holds; a recorded-fact exclusion then forces Ineligible; the result is never re-validated, which would lift that Ineligible. *Verified by* `test_force_llm_with_exclusion_and_missing_data_stays_ineligible`, `test_finalize_caps_missing_data_before_holding_the_exclusion` (both seen to fail with the steps swapped).
    * **Nothing written on upstream failure.** The model call finishes before any write; the match and its audit entry share one transaction. *Verified by* `test_upstream_failure_writes_no_match_and_no_audit_entry`, `test_failed_reevaluation_keeps_the_previous_match`.
    * **Inputs referenced, not copied** (D-7). Each match references the audited chart and trial versions it used, with fingerprints (`app/domain/input_fingerprint.py`), for every evaluation, hard-rule-only included; an unverifiable reference is left empty and logged. *Verified by* `test_llm_evaluation_references_the_audited_chart_version`, `test_evaluation_references_the_audited_trial_version` (both seen to fail with the reference not saved), `test_hard_rule_only_evaluation_still_references_its_inputs` (seen to fail when only model runs record it).
    * **Only audited services write charts and trials**, or there would be no version to reference. *Verified by* `test_only_the_audited_services_write_charts_studies_and_reviews`, with negative control `test_audited_write_guardrail_flags_bypasses`.
    * **Review detail** shows the chart (never its location) and trial facts as evaluated, each entry's integrity check, and what has changed since. *Verified by* `test_detail_shows_the_chart_as_evaluated_after_a_reseed`, `test_detail_marks_a_tampered_chart_entry_as_unverified` (seen to fail with verification bypassed).
    * **Evaluated criteria are frozen with the match**, with a digest of the criteria text, so clause IDs and gaps refer to what was judged; list pages never load them. *Verified by* `test_llm_evaluation_freezes_the_numbered_criteria_and_text_digest`, `test_unnumbered_criteria_are_frozen_as_the_raw_text_sent`, `test_reingested_criteria_leave_the_stored_record_intact` (all seen to fail with the record not saved), `test_list_never_loads_bulky_columns_or_parent_collections` (seen to fail with the deferral removed).
    * **Staleness and review state are computed on read** (D-10). Every match is `PENDING_REVIEW` until US-4.2. *Verified by* `test_fresh_match_is_current_and_pending_review`, `test_match_turns_stale_when_its_inputs_change_after_evaluation`.
    * **OpenAI is optional** (D-9). Without `OPENAI_API_KEY`, only evaluations that need the model fail (`app/core/upstream_clients.py`). *Verified by* `test_prefilter_only_evaluation_needs_no_openai_configuration`, `test_llm_evaluation_without_openai_configured_is_502`.
    * **Logs** carry IDs, verdict, whether the model ran, and latency only (D-8). *Verified by* `test_evaluation_log_carries_ids_and_verdict_only`.
    * **Accepted limitations.** Staleness is timestamp-based, so any re-sync marks a match stale even with unchanged criteria (O-2). The criteria list is copied on every match.
  * **Decisions** (2026-12-04):
    * Clinical evaluations require an identified actor; previously they were audited as `system`.
    * `is_stale` and `review_status` were added early, so sign-off (US-4.2) needs no contract change.
    * Matches stored before migrations `0007`–`0009` are not backfilled: they have an empty criteria list and no input references (D-7).
    * The pure verdict rules moved to `app/domain/`; a fuller split was reverted as premature until a second caller existed (D-11), which US-3.3 later provided.

---

## Phase 3 (Week 3): Hybrid Trial Retrieval, Site Distance & Cohort Screening *(Implemented)*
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
    * **Contract.** `GET /api/v1/patients/{patient_id}/candidate-trials` → `PaginatedCandidateTrialsResponse` with the total that passed the hard rules and whether ranking applied; an unknown patient is `404`. `POST /api/v1/studies/embeddings/refresh` embeds missing or out-of-date trials; a provider failure is `502` with the US-2.3 codes. *Verified by* `test_candidate_trials_lists_hard_rule_candidates_with_the_total`, `test_refresh_without_openai_is_502_and_writes_nothing`.
    * **The SQL step is only a speed-up** (D-1). `StudyRepository` pre-selects with conditions looser than the rules; `app/domain/candidate_trials.py` then applies `evaluate_prefilter()` and drops only recorded-fact exclusions. *Verified by* `test_sql_prefilter_never_excludes_a_pair_the_domain_rules_pass` (parity over the core scenarios plus missing-age and missing-sex patients; seen to fail with a missing age treated as 0 and with an exact status match), `test_missing_age_or_sex_keeps_restricted_trials_and_reports_the_gap`.
    * **Ranking orders, never hides** (D-4). Ranked trials come first; unranked ones follow, flagged; the total always counts every candidate. When the patient query cannot be embedded, every candidate is listed unranked. *Verified by* `test_unembedded_trials_are_returned_unranked_after_ranked_ones`, `test_candidate_total_counts_every_trial_that_passed_the_hard_rules`, `test_query_embedding_failure_returns_every_candidate_unranked`.
    * **Kept current.** `StudyCriteriaEmbedding` (`app/models/study_criteria_embedding.py`) stores each vector with the digest of the text embedded and the model, so a trial is re-embedded only when either changes. A failed refresh drops the out-of-date vector and ingestion still succeeds. Vectors live in their own table, so writing one never marks matches stale. *Verified by* `test_unchanged_criteria_are_not_re_embedded`, `test_changed_criteria_with_failed_refresh_drops_the_stale_vector` (seen to fail with the delete removed), `test_embedding_write_does_not_change_last_synced_at`.
    * **Privacy** (D-8). The patient query is built from `PatientClinicalContext`, with no location fields, and omits the patient ID. *Verified by* `test_query_sent_to_the_provider_has_no_location_or_identifier`.
    * **Upstream failures** use the shared OpenAI taxonomy (`app/clients/openai_errors.py`); `EmbeddingClient` (`app/clients/embedding_client.py`) also rejects vectors of the wrong count or dimension. *Verified by* `test_upstream_failures_map_to_external_integration_error`.
    * **Accepted limitations.**
      * Similarity reflects wording, not eligibility; the candidate total and paging are the mitigation.
      * Text beyond 24,000 characters is not embedded, which can lower a rank but never removes a trial.
      * No vector index; paging happens in Python. Add an HNSW index and SQL paging when the catalog grows.
      * Nothing triggers the refresh automatically (O-1): affected trials stay listed but unranked until an operator runs it.
  * **Decisions** (2026-12-06):
    * Embeddings are computed at ingestion rather than at search time, so a search never waits on the provider; an outage leaves the trial unranked until the refresh.
    * Neither vectors nor searches are audited (D-6): a vector is rebuildable retrieval state, never evidence, and decisions made from the list are audited by US-2.4 and US-3.4.
    * The embedded text is the title, conditions and criteria, so trials without criteria text can still be ranked.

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
    * **Contract.** `GET /api/v1/studies/{nct_id}/sites?patient_id=…` (`radius_miles`, `recruiting_only`, paging) → `PaginatedStudySitesResponse`, labelled straight-line miles, with counts of sites beyond the radius and not recruiting. Unknown trial or patient → `404`; a radius out of bounds → `422`. *Verified by* `test_study_sites_report_straight_line_distance_from_the_patient`, `test_study_sites_for_unknown_study_or_patient_is_404`.
    * **Pure rule** (D-4). `app/domain/site_distance.py` computes haversine distance, filters by radius (inclusive, on the exact distance) and orders nearest first. *Verified by* `test_haversine_matches_known_city_pair_distances`, `test_sites_are_ordered_nearest_first_within_the_radius`.
    * **Unknown is never dropped** (D-2). A location is used only when both coordinates are recorded and valid; sites without one follow the measured sites, and a patient without one sees every site, flagged. *Verified by* `test_sites_without_coordinates_are_kept_last_and_flagged`, `test_partial_or_out_of_range_coordinates_are_unknown_not_zero`, `test_patient_without_coordinates_gets_every_site_flagged`, `test_patient_without_a_location_still_gets_every_recruiting_site` (all seen to fail with the corresponding branch removed).
    * **Recruitment filter.** Only `RECRUITING` sites by default; an unknown status is kept and flagged. *Verified by* `test_unknown_recruitment_status_is_kept_and_flagged`, `test_recruiting_only_counts_the_sites_it_leaves_out`.
    * **Zip-code centres.** A US site is measured from its zip code's Census centre only when that lies within 25 mi of the registry's point, and never placed by zip code alone; a patient without coordinates is measured from their zip code's centre. Precision is reported per site and for the patient. *Verified by* `test_us_site_is_measured_from_its_zip_centre`, `test_zip_centre_far_from_the_city_point_is_ignored` (seen to fail with the 25-mi guard removed), `test_site_without_a_registry_point_is_not_placed_by_zip_alone`.
    * **Zip-code refresh.** `POST /api/v1/reference-data/zip-centroids/refresh` loads the Census ZCTA Gazetteer through `CensusGazetteerClient` (`app/clients/census_gazetteer_client.py`) into `ZipCentroidRepository` (`app/repositories/zip_centroid_repository.py`), writing only what differs. The whole file is validated first; an invalid or truncated file is `502 CENSUS_INVALID_RESPONSE` and an outage `502 CENSUS_UNAVAILABLE`, both changing nothing. *Verified by* `test_malformed_or_truncated_gazetteer_is_rejected_whole`, `test_a_file_below_the_row_floor_is_rejected` (seen to fail with the floor removed), `test_census_outage_is_502_and_keeps_the_loaded_data`.
    * **Privacy** (D-8). `StudySiteService` (`app/services/study_site_service.py`) logs counts only, and the response never echoes the patient's location. Zip-code centres are read from our own table, and no AI provider is called. *Verified by* `test_site_listing_logs_no_patient_location` (seen to fail with the patient's zip code logged).
    * **Accepted limitations.**
      * Distances are computed in Python over all of a trial's sites; fine at hundreds of sites per trial.
      * The registry publishes no street address, so a site is at best at its zip code's centre (~1–2 mi in cities).
      * Non-US sites, zip codes that are not Census ZCTAs, and every site before the first refresh are measured from their city's centre.
  * **Decisions** (2026-12-07):
    * "Recruiting" means `RECRUITING` only; other sites are counted and listed with `recruiting_only=false`.
    * Zip-code centres come from the public-domain Census Gazetteer, stored locally (migration `0011`) so no location is sent out; they are reference data and not audited.
    * The zip-code refresh is run by hand, about yearly; ZCTA boundaries are fixed until the 2030 census.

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
    * **Contract.** `POST /api/v1/eligibility/cohort-screenings` (`CohortScreeningRequest` → `CohortScreeningRead`: run counts plus the shortlist, every entry `PENDING_REVIEW`). `X-Actor-ID` is required via `ClinicalActorContextDep`; a missing actor or an out-of-range limit is `422` and writes nothing; an unknown trial is `404`. *Verified by* `test_screening_returns_the_shortlist_and_audits_the_recruiter`, `test_screening_without_actor_is_422_and_writes_nothing`.
    * **One decision path** (D-1, D-11). Single-pair evaluation and `CohortScreeningService` (`app/services/cohort_screening_service.py`) both decide and record through `MatchEvaluationService` (`app/services/match_evaluation_service.py`), so a screened match and its audit entry equal a single-pair one. *Verified by* `test_cohort_verdict_equals_single_pair_verdict_for_the_same_inputs`.
    * **Only the hard rules exclude** (D-1, D-2). `app/domain/cohort_screening.py` (pure) excludes only on a recorded fact; a missing age or sex keeps the patient in. *Verified by* `test_only_hard_rules_exclude_before_evaluation`.
    * **Reuse is exact.** A stored match is reused only when it is not stale, its chart and trial fingerprints equal today's, and any AI verdict came from the current reasoning contract (D-14) and the configured model. With no model configured, a current AI verdict is still reused (D-9). *Verified by* `test_match_with_a_changed_chart_fingerprint_is_re_evaluated`, `test_screening_re_evaluates_matches_from_an_earlier_reasoning_version`, `test_screening_re_evaluates_ai_verdicts_from_another_model` (each seen to fail with its check removed).
    * **Capped, bounded, resumable** (D-13). The cap counts new stored evaluations; reused results don't count, so running again continues. Beyond the cap, candidates are taken by chart similarity, never dropped (D-4). At most 5 model calls run at once, outside the session, and a candidate that fails upstream is reported and writes nothing. *Verified by* `test_run_reports_candidates_beyond_the_cap`, `test_a_second_run_continues_where_the_first_stopped`, `test_model_calls_never_exceed_the_concurrency_bound` (seen to fail unbounded).
    * **No concurrent runs per trial.** A transaction-scoped advisory lock on the trial (`TrialMatchRepository`) stops two screenings racing on the same match rows. *Verified by* `test_screening_takes_the_per_trial_lock` (seen to fail without the lock).
    * **Shortlist order** (D-4). Verdict, then fewest missing-workup flags, then nearest site (`app/domain/site_distance.py`, US-3.2), then patient ID; never the model's confidence. A candidate with no site in range, or no known location, is listed last within its group, never dropped. *Verified by* `test_shortlist_order_ignores_model_confidence`, `test_candidate_without_a_site_in_radius_is_shortlisted_last_not_dropped` (seen to fail with it dropped).
    * **Audit** (D-5). One `COHORT_SCREENING` entry per run (actor, request, counts, patient IDs per group) plus one `MATCH_EVALUATED` per stored evaluation, in the request's one transaction. *Verified by* `test_run_is_audited_once_with_counts_and_each_stored_match_once`.
    * **Privacy** (D-8). No patient location in the response, the run's audit entry, model or embedding requests, or logs. *Verified by* `test_screening_log_and_response_carry_no_patient_location`.
    * **Accepted limitations.**
      * One synchronous request and transaction per run: about 7 minutes at the cap of 50. A background job is the follow-up.
      * Large registries need several runs, and the shortlist is not paged.
      * Patient vectors are recomputed on every capped run, in bounded concurrent batches (`app/clients/embedding_client.py`). *Verified by* `test_batches_run_concurrently_within_the_bound_and_keep_input_order` (seen to fail both unbounded and sequential).
  * **Decisions** (2026-12-07):
    * The cap counts stored evaluations, not model calls, so it bounds writes as well as cost (D-13).
    * Excluded patients are counted, with their IDs, in the run's audit entry rather than stored as matches; the run itself lives only in the audit ledger (no table, no migration).
    * Patient vectors are recomputed rather than stored: storing them would add an unaudited, partly invertible copy of clinical data for a saving of under a cent per run. Candidates are embedded only when they outnumber the cap.
    * Reuse requires the configured model ([D-15](cross-story-decisions.md#d-15-eligibility-reasoning-uses-gpt-4o)); a prompt change alone does not re-judge ([Deferred Work](#deferred-work)).

* **US-3.4: Find a Patient's Best-Matching Trials**
  * **Status:** Implemented · **Depends on:** US-2.4, US-3.1, US-3.2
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
  * **Implementation & Guardrails:**
    * **Contract.** `POST /api/v1/eligibility/patient-searches` (`PatientSearchRequest` → `PatientSearchRead`: run counts plus results, every entry `PENDING_REVIEW`). `X-Actor-ID` required (`ClinicalActorContextDep`); a missing actor or out-of-range limit is `422` and writes nothing; an unknown patient `404`. *Verified by* `test_patient_search_returns_results_and_audits_the_coordinator`, `test_patient_search_without_actor_is_422_and_writes_nothing`.
    * **One retrieval path** (D-1, D-4). `PatientSearchService` (`app/services/patient_search_service.py`) takes candidates from `CandidateTrialService.select_candidate_trials()`, shared with the US-3.1 endpoint, so only the hard rules exclude. *Verified by* `test_only_hard_rules_exclude_trials` (seen to fail with a missing sex excluding).
    * **One decision path** (D-1, D-14). Pairs are decided and recorded through `MatchEvaluationService` (`app/services/match_evaluation_service.py`), whose `decide_many()` holds the concurrency bound both batches share (D-13). *Verified by* `test_search_verdicts_equal_single_pair_verdicts` (seen to fail with the search recording a different `force_llm`), `test_model_calls_never_exceed_the_concurrency_bound` (seen to fail unbounded).
    * **Reuse** (D-13, D-14, D-15). `app/domain/patient_search.py` (pure) applies the batch rule shared with US-3.3, `is_reusable()`. *Verified by* `test_search_reuses_current_matches` (seen to fail with reuse off), `test_search_re_evaluates_a_trial_whose_facts_changed`, `test_search_re_evaluates_ai_verdicts_from_another_model` (both seen to fail with their check removed).
    * **Relevance orders, never excludes** (D-4). Pending trials are evaluated most relevant first, the rest counted as not evaluated; results sort by verdict, missing-workup flags, relevance, NCT ID. Confidence is not in the result. *Verified by* `test_search_reports_candidates_beyond_the_cap` (seen to fail with relevance order ignored), `test_results_order_ignores_model_confidence` (seen to fail without the relevance tie-break).
    * **Sites** (D-2, US-3.2). Up to 3 nearest recruiting sites per result; a trial with none in range, or a patient without a location, is listed and flagged; unmeasured sites are counted. *Verified by* `test_trial_without_a_site_in_radius_is_listed_not_dropped` (seen to fail with it dropped), `test_patient_without_a_location_still_gets_every_result` (seen to fail with the results dropped and with the flag removed).
    * **Per-patient lock** (`TrialMatchRepository`), so two searches for one patient cannot race on the same match rows. *Verified by* `test_search_takes_the_per_patient_lock` (seen to fail without it).
    * **Audit and privacy** (D-5, D-8). One `PATIENT_SEARCH` entry plus `MATCH_EVALUATED` per stored evaluation, in one transaction; location never reaches the response, ledger, provider requests or logs. *Verified by* `test_search_is_audited_once_and_each_stored_match_once`, `test_search_log_and_response_carry_no_patient_location`.
    * **Failures** (D-9). A failed trial is reported and writes nothing. *Verified by* `test_one_failed_trial_does_not_abort_the_search`, `test_search_without_openai_still_records_hard_rule_decisions`.
    * **Accepted limitations.**
      * One synchronous request: about 1.5 minutes at the default 10, 7 at the cap of 50.
      * A search and a screening storing the same pair at once hold different locks; the later fails on the unique pair and writes nothing.
      * The audit entry does not name hard-rule-excluded trials; they follow from the audited chart and trial versions.
  * **Decisions** (2026-12-07):
    * The field is `max_trials`, not `top_k`: like `max_candidates` it caps new evaluations, and reused results are listed beyond it.
    * Ineligible verdicts are counted, not listed, as in US-3.3; `GET /eligibility/matches` lists them.
    * A per-patient lock, not per-trial locks: waiting minutes behind a screening is worse at the point of care than a rare failed request.
    * The search lives only in the audit ledger, like a screening run: no table.

---

## Phase 4 (Week 4): CI Gate, Human Sign-Off & PII Scrubber *(Implemented)*
*Focus: Every change checked before it merges, mandatory human sign-off on every AI recommendation, and everything sent to a model scrubbed of identifiers.*
*Order (2026-12-08): US-4.0 → US-4.2 → US-5.1. Story IDs are identifiers, not positions: they are never renumbered, so existing references keep pointing at the right story. US-4.0 was split out of US-5.3a and US-5.1 moved up from Phase 5. The co-pilot (US-4.1) and MCP server (US-4.3), first planned here, moved to Phase 7 on 2026-12-11.*

**Order of the remaining work (2026-12-11, demo-first):** US-5.2a → US-5.2c → US-5.2d → US-5.2b → US-5.2e → US-5.3b → US-5.2f (Phase 5), then US-5.3a (Phase 6), then US-4.1 → US-4.3 (Phase 7); US-5.4 is deferred. Every workflow a demo needs (patient search, cohort screening, sign-off, the audit trail) already works through the API; the UI, deployed to production, puts it in front of people before the evals, co-pilot and MCP work. To make that possible, the co-pilot chat pane moved from US-5.2a to US-4.1, the local stack and demo video were split out of US-5.3b into US-5.4 and deferred, and US-5.3b now builds the Docker image itself. The two UI stories were split into thin slices, one user action each over an API that already exists, and an audit-trail viewer (US-5.2e) was added; every slice except the demo data controls (US-5.2f) ships before production.

**Order of the remaining work (2026-12-16, evals split):** US-5.2c → US-5.2d → US-5.2b → US-5.2e → US-5.3a → US-5.3b → US-5.2f (Phase 5), then US-6.1 → US-6.2 (Phase 6), then US-4.1 → US-4.3 (Phase 7); US-5.4 stays deferred. US-5.3a (Automated Clinical Evals) was split into three measurable stories: citation fidelity keeps the ID US-5.3a and moves into Phase 5, after the UI slices and before production (US-5.3b), because it is a safety rule that needs no model call or dataset; the verdict accuracy benchmark (US-6.1) and retrieval recall (US-6.2) stay in Phase 6. US-5.2a was already implemented.

* **US-4.0: Every Change Is Checked on a Clean Machine Before It Merges**
  * **Status:** Implemented · **Enabler** · split out of US-5.3a (2026-12-08)
  * **As a** Platform Engineer,
  * **I want** every pushed change checked automatically on a clean machine, and `main` to accept only changes that pass,
  * **So that** a story is done when its tests pass anywhere, not only on the machine of whoever ran them last, and a tester's acceptance tests act as a gate rather than advice.
  * **Acceptance Criteria:**
    * **Given** a push to any branch or an update to a pull request, **then** linting, formatting, type checks, the full test suite and the migration drift check run against a freshly created database with vector support, using exactly the locked dependency versions.
    * **Given** a pull request whose checks fail, **then** it cannot be merged into `main`; a story branch may stay failing while its acceptance tests are still being made to pass.
    * **[Safety]** The checks build the database from migrations alone, so a model change without a migration, or a test that only passes against leftover local data, fails.
    * Tests that call real external APIs never run on a push; they stay opt-in.
  * **Implementation & Guardrails:**
    * **Workflow.** `.github/workflows/ci.yml` runs on every push (unfiltered) and pull request: `uv sync --locked`, `ruff check`, `ruff format --check`, `pyright`, then `alembic upgrade head` on an empty `pgvector/pgvector:pg16` service database followed by `alembic check`, then the full `pytest` suite against its own `_test` database. Live tests stay excluded by the pytest `addopts`, and the workflow holds no secrets. *Verified by* `test_ci_runs_on_every_push_and_pull_request`, `test_ci_runs_every_verification_gate`, `test_ci_never_opts_into_live_tests`, `test_ci_database_image_matches_local_compose` (all seen to fail before the workflow existed), with negative controls `test_ci_trigger_guardrail_flags_filtered_or_missing_events`, `test_ci_gate_guardrail_flags_a_missing_gate`, `test_ci_live_guardrail_flags_opting_in`, `test_ci_image_guardrail_flags_a_mismatch` (`evals/test_deployment_guardrails.py`).
    * **The gate.** Branch protection on `main` requires the `checks` job, requires a pull request (no approvals: GitHub does not let an author approve their own), applies to administrators, and forbids force-pushes and deletion. Shown on 2026-12-08 with a throwaway pull request (#6): a deliberately failing test turned CI red (1 failed, 779 passed) and GitHub reported the merge as blocked.
    * **Accepted limitations.**
      * Branch protection is repository configuration, not code: no test in the suite can see it. It was verified once by the throwaway pull request above.
      * Pushes to a branch with an open pull request run CI twice, once per event; free minutes on a public repository make this cheaper than the complexity of de-duplicating.
  * **Decisions** (2026-12-08):
    * The repository was made public so the free plan can enforce branch protection. The history was scanned first: no committed `.env`, keys or tokens, and no emails in tracked files. Commit author emails are visible; history is not rewritten.
    * CI runs Python 3.11, the `requires-python` floor and pyright's target; local development runs 3.12, so between them both versions are exercised.
    * The workflow is checked as plain text, like `docker-compose.yml`, so no YAML parser is added as a dependency.
    * Actions are pinned to release tags; `astral-sh/setup-uv` publishes no moving major tag, so it is pinned to an exact version.

* **US-4.2: Clinician Sign-Off on Every AI Recommendation**
  * **Status:** Implemented · **Depends on:** US-2.4, US-4.0
  * **As a** Treating Physician,
  * **I want to** accept or reject each AI eligibility recommendation, with my reason,
  * **So that** no patient is referred on an AI verdict that no clinician has checked.
  * **Acceptance Criteria:**
    * **AC1** **[Safety]** Every recommendation without a review is shown as pending review wherever results appear: a single result, the result list, a cohort shortlist and a patient search. **Given** a recommendation has been reviewed, **then** every one of those places shows the review's decision instead.
    * **AC2** **Given** a pending result, **when** an identified reviewer accepts or rejects it with a reason, **then** the decision is recorded, and the result shows it with who decided and when.
    * **AC3** **[Compliance]** A review without an identified reviewer or without a reason is refused, and nothing is saved.
    * **AC4** **[Security]** Only clinical roles (physician or coordinator) may review; a review from any other role is refused, and nothing is saved.
    * **AC5** **[Safety]** A rejection records that the reviewer disagrees, with their reason; it never creates or substitutes a verdict, and a rejected result is never presented as eligible for referral.
    * **AC6** **[Safety]** A review never changes the AI's verdict, clauses or missing-workup flags: the record always shows both what the AI said and what the human decided.
    * **AC7** **[Safety]** A review applies only to the evaluation the reviewer saw. **Given** the result was re-evaluated after the reviewer opened it, **then** the review is refused.
    * **AC8** **[Safety]** **Given** a result is stale (its chart or trial changed since it was evaluated), **then** it cannot be accepted until it is re-evaluated.
    * **AC9** **Given** a reviewed result is re-evaluated, **then** it returns to pending review, and its earlier reviews stay in its history.
    * **AC10** **[Compliance]** Reviews are only ever added, never edited or deleted. A later review supersedes an earlier one, and the full history is visible. Each review is audited together with the review itself, or neither is saved.
    * **AC11** A review of a result that does not exist is reported as not found.
  * **Acceptance tests** (`evals/acceptance/test_us_4_2_sign_off.py`):
    * AC1: `test_unreviewed_match_is_pending_review_on_every_surface`, `test_reviewed_match_shows_its_decision_on_every_surface`
    * AC2: `test_reviewer_can_accept_or_reject_with_a_reason`
    * AC3: `test_review_without_actor_or_reason_is_422_and_writes_nothing`
    * AC4: `test_review_by_a_non_clinical_role_is_403_and_writes_nothing`
    * AC5: `test_rejection_keeps_the_ai_verdict_and_is_never_shown_as_eligible`
    * AC6: `test_review_never_changes_the_ai_verdict`
    * AC7: `test_review_of_a_superseded_evaluation_is_refused`
    * AC8: `test_stale_match_cannot_be_accepted`
    * AC9: `test_re_evaluation_returns_the_match_to_pending_review`
    * AC10: `test_every_review_is_audited_and_history_is_kept`
    * AC11: `test_review_of_unknown_match_is_404`
    * Reading: `test_unreviewed_match_is_pending_review_on_every_surface` is a regression guard, green before US-4.2 was built, because every surface already reported pending (D-10). Every other test was red until then.
    * Reading: "nothing is saved" means the match stays `PENDING_REVIEW`, its review history is empty and no `MATCH_REVIEWED` audit entry exists.
    * Reading: a rejection is signalled by `review_status` `REJECTED` alone; the AI's `overall_status` is never changed. Both clinical roles may review, so AC2 is tested as a physician and as a coordinator.
    * Reading: each review is audited as `MATCH_REVIEWED`, with the reviewer's id and role. "Never edited or deleted" means no PUT, PATCH or DELETE on a review or the history exists (`404` or `405`). "Or neither is saved" cannot be provoked through the API; the developer's integration test covers it.
    * Reading: a result is made stale by re-seeding its patient with one lab value changed.
  * **Contract:**
    * `POST /api/v1/eligibility/matches/{match_id}/reviews` (`decision` `ACCEPTED` or `REJECTED`, `reason`, and the `evaluated_at` the reviewer saw) → `201` with the review (`id`, `match_id`, `decision`, `reason`, `reviewer_id`, `reviewer_role`, `reviewed_at`, `evaluated_at`); `X-Actor-ID` required via `ClinicalActorContextDep`. `GET .../reviews` returns the history as the standard page envelope, newest first, earlier evaluations included. Every match surface reports `review_status` (`PENDING_REVIEW`, `ACCEPTED`, `REJECTED`); the match detail also carries `latest_review`, or null while pending. Errors: unknown match `404`; missing actor or a missing or blank reason `422`; another role `403 REVIEWER_ROLE_NOT_PERMITTED` (`PermissionDeniedError`, a new sibling of `DomainError` in the error table); a superseded evaluation `400 MATCH_RE_EVALUATED_SINCE_REVIEW`; accepting a stale result `400 MATCH_STALE`. *Verified by* the acceptance suite `evals/acceptance/test_us_4_2_sign_off.py` (written by the tester before the code; all twelve planned tests): `test_unreviewed_match_is_pending_review_on_every_surface` (a guard, green before the code), `test_reviewed_match_shows_its_decision_on_every_surface`, `test_reviewer_can_accept_or_reject_with_a_reason`, `test_review_without_actor_or_reason_is_422_and_writes_nothing`, `test_review_by_a_non_clinical_role_is_403_and_writes_nothing`, `test_rejection_keeps_the_ai_verdict_and_is_never_shown_as_eligible`, `test_review_never_changes_the_ai_verdict`, `test_review_of_a_superseded_evaluation_is_refused`, `test_stale_match_cannot_be_accepted`, `test_re_evaluation_returns_the_match_to_pending_review`, `test_every_review_is_audited_and_history_is_kept`, `test_review_of_unknown_match_is_404`.
  * **Implementation & Guardrails:**
    * **The rules are pure.** Who may review (exactly `PHYSICIAN` or `COORDINATOR`), that a review applies only to the evaluation seen, and that a stale result may be rejected but not accepted live in `app/domain/review_policy.py`, so the guardrail proves they touch no database or model. The role is checked before the match is looked up, so a refused caller learns nothing about it. *Verified by* `test_any_other_role_is_refused`, `test_a_review_of_another_evaluation_is_refused`, `test_a_stale_evaluation_cannot_be_accepted`, `test_a_stale_evaluation_can_still_be_rejected`, `test_the_role_is_refused_before_the_match_is_looked_up`.
    * **Review status is derived on read (D-10).** A match's status is its latest review's decision only when that review signed the current `evaluated_at`; otherwise it is pending, so re-evaluation needs no write to reset it. The rule is `review_status_of` in `app/schemas/match_review.py`, used by every match DTO. The latest review is a read-only, window-ranked relationship on `TrialMatch`, eager-loaded by every match query. *Verified by* `test_a_review_of_an_earlier_evaluation_leaves_the_match_pending`, `test_every_match_read_loads_its_latest_review` (fails without the eager load).
    * **Append-only, and never an edit of the verdict.** `match_reviews` (migration 0013) has a trigger rejecting UPDATE, DELETE and TRUNCATE, and `MatchReviewRepository` exposes only `add_review` and `list_reviews`. A review records the `evaluated_at` and `MATCH_EVALUATED` audit entry it signed; the match row is never written. Adding a review also refreshes the match's latest review in the session's identity map, since eager loads never overwrite a loaded attribute. *Verified by* `test_repository_exposes_only_append_and_read`, `test_database_rejects_changing_written_reviews`, `test_add_review_makes_it_the_matchs_latest_review` (fails without the refresh), `test_a_review_references_the_evaluation_it_signed_and_audits_both_sides`.
    * **Review and audit together, or neither.** `MatchReviewService` locks the match row (`SELECT ... FOR UPDATE`, so a concurrent re-evaluation waits), checks the rules, then writes the review and its `MATCH_REVIEWED` entry in the caller's transaction; the entry carries the decision beside the AI's verdict. Only that service may call `add_review`. *Verified by* `test_get_for_review_locks_the_match_row`, `test_a_review_whose_audit_fails_is_not_saved` (fails if the review is committed before its audit), `test_only_the_audited_services_write_charts_studies_and_reviews`.
    * **No LangGraph.** As decided below, sign-off is a plain record; nothing pauses.
  * **Decisions** (2026-12-08):
    * **A plain append-only review record, not a LangGraph `interrupt()` gate.** Nothing in sign-off needs a paused process: a review is a record that arrives later. LangGraph would add a checkpointer with its own tables and connection, drift-check and test-rollback exceptions, and a graph run for every match, batch results included. It is kept for US-4.1, where conversation state needs it (D-11).
    * **Only clinical roles may review: `PHYSICIAN` and `COORDINATOR`.** Any other role is refused. The role is still a header until real authentication replaces it, but the rule is now explicit and tested. Whether a coordinator's acceptance needs a physician co-signature is deferred ([Deferred Work](#deferred-work)).
    * **A rejection disagrees; it does not override.** The AI verdict stands, labelled rejected, with the reviewer's reason. A clinician setting their own verdict would be a second decision path beside the hard rules and the verdict cap (D-1, D-3), so it is a separate story if ever needed ([Deferred Work](#deferred-work)).

* **US-5.1: Automated PII Redaction Guardrail**
  * **Status:** Implemented · **Depends on:** US-2.3, US-3.1 · moved from Phase 5 (2026-12-08): built before US-4.1, its first free-text caller
  * **As a** Quality & Regulatory Compliance Officer,
  * **I want** direct identifiers (SSNs, phone numbers, email addresses, MRNs) removed from everything the system sends to the AI provider,
  * **So that** no patient identifier ever leaves the system, whichever feature sends the text and however a chart field was filled in.
  * **Acceptance Criteria:**
    * **AC1** **[Privacy]** **Given** a chart contains an SSN, phone number, email address or MRN in any field, **when** the patient is evaluated against a trial, **then** every request sent to the AI provider for that evaluation, including the follow-up that asks again about skipped criteria, carries a labelled placeholder in its place, and the identifier itself appears nowhere in it.
    * **AC2** **[Privacy]** The same holds for every other request to the provider: the patient text embedded for a trial search or a candidate-trial listing, the patient text embedded to order a cohort screening, and the trial text embedded at ingestion or by the embedding refresh.
    * **AC3** **[Safety]** Clinical values reach the provider unchanged: lab values and units, scores (ECOG), dates, trial IDs and criterion IDs. Redaction must never alter the clinical facts the AI judges.
    * **AC4** Redaction never blocks: **given** a chart with identifiers, **then** the evaluation completes and is stored as usual.
    * **AC5** **[Compliance]** What is stored is not redacted: the chart, the evaluated chart rebuilt from the audit ledger, and its integrity check are unchanged. Only what leaves the system is scrubbed. The AI's answer is stored as it was returned, so evidence it quotes may contain a placeholder.
    * **AC6** **[Privacy]** Each redaction is logged with how many items of each kind were removed and which kind of request it was, never the values themselves.
    * **AC7** **[Security]** No code path reaches the AI provider without scrubbing, including features added later.
  * **Acceptance tests** (`evals/acceptance/test_us_5_1_pii_redaction.py`):
    * AC1: `test_each_identifier_form_is_replaced_in_the_evaluation_request`, `test_identifiers_in_any_chart_field_are_replaced`, `test_follow_up_for_skipped_criteria_is_scrubbed`, `test_cohort_screening_evaluates_only_scrubbed_text`
    * AC2: `test_patient_text_embedded_for_candidate_listing_is_scrubbed`, `test_patient_search_embeds_and_evaluates_only_scrubbed_text`, `test_patient_text_embedded_for_cohort_screening_is_scrubbed`, `test_trial_text_embedded_at_ingestion_is_scrubbed`, `test_trial_text_embedded_by_the_refresh_is_scrubbed`
    * AC3: `test_clinical_values_reach_the_provider_unchanged`
    * AC4: `test_evaluation_with_identifiers_completes_and_is_stored`, `test_cohort_screening_with_identifiers_completes`
    * AC5: `test_stored_chart_and_ai_answer_are_kept_as_written`
    * AC6: `test_redactions_are_logged_as_counts_by_request_kind`, `test_nothing_is_logged_when_nothing_was_found`
    * AC7: `test_no_request_from_any_endpoint_carries_an_identifier`
    * Reading: regression guards, green before US-5.1 because nothing refused or altered such charts: both AC4 tests, the AC5 test (it fails if redaction is applied to what is stored) and `test_nothing_is_logged_when_nothing_was_found`. Every other test is red until the scrubber exists.
    * Reading: identifiers are written into free-text chart fields (condition, biomarker and lab names, medications), and in a trial's eligibility text. Every recognised form in the Contract is tested once. For an MRN only the number or code counts as the identifier; the label may stay beside its placeholder.
    * Reading: "in its place" is checked as: every request carries the placeholder of each kind present, and no fragment of the identifier (for a phone number, the last seven digits) appears in it.
    * Reading: AC3 is tested with clinical values interleaved with identifiers, so the values must survive while their neighbours are redacted. The synthetic patient ID is checked in the evaluation request only: the embedded query never carries it (US-3.1).
    * Reading: AC6 is observed in the app's single-line JSON logs on stdout. The four counts and `pii_request_kind` are on every `pii.redacted` line; counts are summed per request kind, so one line per request or per field both satisfy it.
    * Reading: AC7 is tested black-box by driving every endpoint that reaches the provider with patient text over one chart carrying all four kinds; trial text is driven by the AC2 ingestion and refresh tests. "Including features added later" cannot be observed through the API; it needs the developer's structural guardrail.
    * Reading: a cohort screening embeds patient charts only to order its candidates, so only when the trial has a vector and more candidates are pending than `max_candidates` (US-3.3: "beyond the cap, candidates are taken by chart similarity"). `test_patient_text_embedded_for_cohort_screening_is_scrubbed` therefore runs the embedding refresh first and screens with a cap of 2, below the six core patients the female-only study admits, and checks that `ranking_applied` is true. The other screening tests keep a cap of 10, so SYNTH-PT-001 is always shortlisted.
    * Reading (resolved 2026-12-10): three tests first failed for the wrong reason, because of gaps in the test infrastructure, not the story. `fake_ctgov_provider` was added to `evals/ctgov_fakes.py` (PR #12), and the refresh's `500` under `fake_openai_provider` came from test apps having no HTTP client, since the lifespan does not run; `evals/conftest.py` now provides one.
  * **Contract:**
    * No new endpoints. Redaction is observed at the AI provider: the fake provider (`fake_openai_provider`) records the text of every chat and embedding request it receives.
    * Placeholders: `[REDACTED_SSN]`, `[REDACTED_PHONE]`, `[REDACTED_EMAIL]`, `[REDACTED_MRN]`.
    * Recognised forms: an SSN as `123-45-6789` or `123 45 6789`; a US phone number as `(555) 123-4567`, `555-123-4567`, `555.123.4567` or `+1 555 123 4567`; any email address; an MRN as the label `MRN` or `Medical Record Number`, in any letter case, followed by `:`, `-`, `#` or a space and a number or code (`MRN: 778899`, `mrn-00123`, `Medical record number # A55120`).
    * Not redacted, so must pass through unchanged: values such as `eGFR 68.5 mL/min`, `ECOG 1`, `ANC >= 1500/uL`, `2026-01-15`, `NCT09990001`, `I3`, `SYNTH-PT-001`, and bare digit runs without separators (`123456789`, `5551234567`).
    * Log event `pii.redacted`, with one count per kind (`pii_redacted_ssn`, `pii_redacted_phone`, `pii_redacted_email`, `pii_redacted_mrn`) and `pii_request_kind` (`clinical_reasoning` or `embedding`); nothing is logged when nothing was found.
  * **Implementation & Guardrails:**
    * **One door to the provider.** `RedactingOpenAIClient` (`app/clients/redacting_openai_client.py`) wraps the SDK client and exposes only the two calls the app makes, `parse_chat_completion` over `(role, text)` messages and `create_embeddings` over texts, scrubbing every text before it is sent. `LLMClinicalReasoner` and `EmbeddingClient` take the gateway, not `AsyncOpenAI`, so pyright refuses the raw client; DI builds both on `_get_redacting_openai_client`. Every chat request (the follow-up included) and every embedding path inherits it. *Verified by* `test_every_chat_message_is_scrubbed_before_it_is_sent`, `test_every_embedding_input_is_scrubbed_before_it_is_sent` (`evals/test_redacting_openai_client.py`).
    * **No other way out (AC7).** `test_only_the_redacting_gateway_reaches_the_ai_provider` scans `app/`: only the gateway may touch the SDK's sending attributes (`chat`, `completions`, `embeddings`, `responses`, `beta`), only it and the composition root may import the SDK client, and no module may import another provider SDK (`langchain_openai`, `anthropic`). It failed on the reasoner and the embedding client before they were moved behind the gateway; negative control `test_unredacted_ai_guardrail_flags_bypasses` (`evals/test_architecture_guardrails.py`).
    * **The rule is pure, and in `core/`.** `redact_pii` (`app/core/pii_redaction.py`) applies MRN, email, SSN, then phone patterns, so an MRN's or email's digits are never read as a phone number. Clients may not import `domain/`, so the rule sits in `core/` beside `hashing.py`, and does no I/O. Only `+1` counts as a country code, so a score before a number (`ECOG 1 555-123-4567`) keeps its value; an MRN code must hold a digit (`MRN pending` stays). It works on the serialized request, and the JSON stays valid. *Verified by* `test_each_recognised_form_is_replaced_by_its_placeholder`, `test_clinical_values_pass_through_unchanged`, `test_score_beside_a_phone_number_keeps_its_value`, `test_serialized_json_stays_valid_and_keeps_its_clinical_values` (`evals/test_pii_redaction.py`).
    * **Counts, logged per request.** The gateway logs one `pii.redacted` line per outgoing request that had findings, with the four counts summed over its texts and `pii_request_kind`; never a value. *Verified by* `test_counts_are_per_kind_and_summed_over_every_text`, `test_each_request_logs_counts_by_kind_and_never_the_values`, `test_nothing_is_logged_when_nothing_was_found`.
    * **Only what leaves is scrubbed.** Charts, the audit ledger, trial text and embedding source digests are untouched; the AI's answer is stored as returned (AC5).
    * **Test infrastructure.** `app_client` gives every test app the lifespan's HTTP client as one that refuses any request, so a service that only builds a ClinicalTrials.gov client resolves without a fake (the refresh no longer returns `500` under `fake_openai_provider`), and an unfaked request fails loudly. Ingestion is faked with `fake_ctgov_provider` from `main` (PR #12); this branch's copy was dropped in the merge. *Verified by* `test_refresh_needs_no_clinical_trials_fake` (`evals/test_studies_router.py`).
    * **Accepted limitations.**
      * Patterns only: names, street addresses, dates of birth and bare digit runs still reach the provider ([Deferred Work](#deferred-work)).
      * An identifier split across two chart fields (area code in one, number in another) is not recognised, because each field is serialized separately.
      * The guardrail is a static scan: an SDK reached through `getattr` or a dynamic import would pass it. The gateway's type on the two client constructors is the second line.
      * Trial vectors stored before this change were embedded from unscrubbed text and stay until their text changes or they are re-embedded; until now only synthetic and public registry data has been embedded.
  * **Decisions** (2026-12-08):
    * **Everything sent to the provider is scrubbed, not only free text.** Chart fields are free-form strings too, and two paths already send chart content out (evaluation and search). Scrubbing at the client boundary covers both, and US-4.1 inherits it.
    * **Four identifiers by pattern.** Names, street addresses and dates of birth need a named-entity model, not patterns, and a date pattern would also catch clinical dates. They are deferred ([Deferred Work](#deferred-work)).
    * **Redact and continue, never refuse.** One stray number must not fail a whole cohort screening; the count is logged instead.
  * **Decisions** (2026-12-10):
    * **The persona is the Quality & Regulatory Compliance Officer**, not a new "Healthcare Security Architect": keeping identifiers from a third party is a privacy and compliance duty, and the persona list stays as it is.
    * **Bare digit runs are not redacted.** A 9- or 10-digit number without separators cannot be told apart from registry or lab numbers, and redacting it could change a clinical fact (AC3). Deferred ([Deferred Work](#deferred-work)).
    * **MRN labels: `MRN` and `Medical Record Number`, in any letter case.** `MR#` was rejected: "MR" also means mitral regurgitation in clinical text.
    * **Redactions are logged with the request kind, not audited.** The kind shows where identifiers are coming in. Outbound text is neither a decision nor source data, so an audit entry would add ledger volume without traceability (D-6).

---

## Phase 5: Demo: Reviewer UI in Production
*Focus: Put the matching, screening, sign-off and audit workflows that already work through the API in front of a viewer: a reviewer UI built in thin slices, one user action each, deployed live through staging to production. Moved ahead of the evals, co-pilot and MCP server on 2026-12-11 (demo-first). The citation-fidelity check (US-5.3a) joined this phase on 2026-12-16, after the UI slices and before production.*

* **US-5.2a: Point-of-Care Streamlit Workbench: Patient Search (`Patient -> Trials`)**
  * **Status:** Implemented · **Depends on:** US-3.4, US-2.1a
  * **As a** Clinical Coordinator,
  * **I want** a web UI where I pick a synthetic patient, run a trial search, and see the ranked results,
  * **So that** I can see a patient's realistic trial options at a glance, without calling the API.
  * **Acceptance Criteria:**
    * **AC1** **Given** the registry holds patients, **when** I choose a patient, the number of trials to evaluate and a radius, and search, **then** each result shows its trial, verdict, missing-workup items, nearest recruiting sites and review status (US-3.4).
    * **AC2** **[Compliance]** Every search the page runs is attributed to the demo user I chose from a fixed list, with that user's role, and is audited under that identity. There is no way to search without choosing one, or to type in a different name.
    * **AC3** **[Safety]** The page shows how many trials passed the hard rules, how many were evaluated, how many were not yet evaluated, how many were ineligible and how many failed. Trials beyond the requested number are described as not yet evaluated, never as ineligible or as having no match.
    * **AC4** **[Safety]** Results appear in the order the search returned them (verdict, then fewest missing-workup items, then relevance). The page offers no way to re-sort them, and never shows the model's self-reported confidence.
    * **AC5** **[Safety]** Every result shows its review status. A result no clinician has reviewed reads as pending clinician review, and no result is presented as approved for referral unless it has been accepted.
    * **AC6** **[Safety]** Distances are labelled as straight-line miles. A site whose distance is unknown is shown and flagged. **Given** the patient has no recorded location, **then** every result is still shown and the page says the patient's location is unknown (US-3.2, D-2).
    * **AC7** **Given** one trial's evaluation fails, **then** that trial is shown as failed and the other results are still shown.
    * **AC8** **Given** the search is refused or the service fails or cannot be reached, **then** the page shows a plain message, with the request ID when there is one, and never the raw response body or a stack trace.
    * **AC9** **Given** a search is running, **then** the page shows that it is running and waits for it up to the longest search the API allows, without timing out; pressing search again does not start a second search.
    * **AC10** **[Privacy]** The page never shows the patient's location.
    * **AC11** **[Security]** The UI reaches the system only through the HTTP API: it has no database or AI provider access and uses no application code directly.
    * **AC12** Every page carries a notice that the data are synthetic and not for clinical use, and that demo identities are not authenticated.
    * **AC13** **Given** the registry holds no patients, **then** the page says so and offers no search.
  * **Acceptance tests** (`evals/acceptance/test_us_5_2a_patient_search.py`):
    * AC1: `test_each_result_shows_trial_verdict_missing_workup_sites_and_review_status`, `test_patient_picker_lists_every_registry_patient`, `test_chosen_number_of_trials_and_radius_are_searched_with`, `test_search_settings_start_at_the_contract_defaults`
    * AC2: `test_search_is_audited_under_the_chosen_demo_user`, `test_search_runs_as_the_demo_coordinator_by_default`, `test_identity_comes_only_from_the_fixed_demo_user_list`
    * AC3: `test_page_shows_each_count_of_the_search`, `test_unevaluated_trials_never_read_as_ineligible_or_no_match`
    * AC4: `test_results_keep_the_order_the_search_returned`, `test_results_cannot_be_re_sorted`, `test_model_confidence_is_never_shown`
    * AC5: `test_unreviewed_results_read_as_pending_clinician_review`, `test_reviewed_results_show_the_clinicians_decision`
    * AC6: `test_site_distances_are_straight_line_and_unknown_ones_are_flagged`, `test_patient_without_a_location_gets_every_result_and_a_warning`, `test_patient_with_a_location_gets_no_location_warning`
    * AC7: `test_failed_trial_is_marked_and_the_others_are_still_shown`
    * AC8: `test_failed_search_shows_a_plain_message_with_the_request_id`, `test_unreachable_api_shows_a_plain_message`
    * AC9: not observable headlessly: an `AppTest` run shows only the finished page, so the running state, the second press and the 10-minute request timeout are left to the developer's tests.
    * AC10: `test_page_never_shows_the_patient_location`
    * AC11: not observable through the API: it is a property of the UI's code (no imports of `app`, a database driver or the AI provider SDK), verified by the developer's guardrail test.
    * AC12: `test_notice_is_shown_before_and_after_a_search`, `test_notice_is_shown_on_error_and_empty_pages`
    * AC13: `test_empty_registry_says_so_and_offers_no_search`
    * Reading: "no way to re-sort" (AC4) means the results are a static `st.table`; a `st.dataframe` lets the user sort by clicking a column header, which a headless test cannot see.
    * Reading: the API lists only measured sites and counts the unmeasured ones per trial, so "distance unknown" (AC6) is accepted anywhere in that trial's sites cell.
    * Reading: the page's inputs are valid by construction, so a refusal cannot be provoked through it; AC8's error path is tested with a real `500` ProblemDetails (the AI provider factory overridden to raise), which reaches the page the same way a refusal does. "Cannot be reached" is tested at page load with `AppTest.from_file` and `API_BASE_URL` set to a closed local port, because the fixture always reaches the in-process app.
    * Reading: "Evaluated" counts stored evaluations as the API does, so a failed trial counts under "Failed" only.
    * Reading: `workbench(overrides)` returns an `AppTest` not yet run; tests run it with `await asyncio.to_thread(at.run, timeout=…)` so the test's event loop stays free to serve the in-process app and its database session.
    * Reading: relevance comes from the keyword embedding fake (`evals/openai_fakes.py`); trials with extra unrelated conditions rank lower, which decides which trial is "not yet evaluated".
  * **Contract:**
    * **Page.** `ui/workbench.py`, started with `streamlit run ui/workbench.py`. It reads the API's address from `API_BASE_URL` (default `http://localhost:8000`).
    * **API calls.** `GET /api/v1/patients` (every page, newest first) fills the patient picker. `POST /api/v1/eligibility/patient-searches` (US-3.4) runs the search with the chosen patient, number of trials and radius, sending `X-Actor-ID` and `X-Actor-Role` of the chosen demo user. Its request timeout is at least 10 minutes, above the longest search at the cap of 50 (about 7 minutes).
    * **Demo users.** `demo-coordinator` (`COORDINATOR`, shown as "Demo Coordinator") and `demo-physician` (`PHYSICIAN`, shown as "Demo Physician"); the coordinator is selected first.
    * **Widgets** (Streamlit keys): `actor` (select box of the demo users), `patient` (select box of patient IDs), `max_trials` (number input, default 10, 1–50), `radius_miles` (number input, default the API's default radius), `search` (button, disabled while a search runs and when the registry is empty).
    * **Counts.** Metrics labelled "Passed hard rules", "Evaluated", "Not yet evaluated", "Ineligible (not listed)" and "Failed". The page never uses the word "ineligible" except for the count of ineligible verdicts.
    * **Results.** One table, rows in the API's order, columns: "NCT ID", "Title", "Verdict", "Missing workup", "Nearest recruiting sites (straight-line miles)", "Review status". A site without a distance reads "distance unknown". Review status reads "Pending clinician review", "Accepted by clinician" or "Rejected by clinician". Failed trials are listed below the table by NCT ID, each marked "evaluation failed".
    * **Messages.** Patient without a location: a warning containing "Patient location unknown". Errors: an error message carrying the ProblemDetails `title` and `detail` and "Request ID: <request_id>"; an unreachable API: "The matching service could not be reached." Empty registry: "No patients in the registry." Notice on every page: "Synthetic data only, not for clinical use. Demo identities are not authenticated."
    * **Test seam.** A `workbench` fixture factory in `evals/conftest.py`, provided by the developer in this story, returns a Streamlit `AppTest` of `ui/workbench.py` whose API calls reach the in-process app on the test database. It takes the same overrides as `api_client`, so `fake_openai_provider(...)` works unchanged.
  * **Implementation & Guardrails:**
    * **A page script over three tested modules.** `ui/workbench.py` holds only layout and Streamlit calls. Its wording lives in `ui/views/patient_search.py` (pure): verdict and review-status labels, the sites cell, rows in the API's order without confidence, the five counts, the failed-trial and not-yet-evaluated messages. An unknown review status reads "Review status unknown", never accepted. "Evaluated" is `evaluated_count`, the tester's reading. Changing any choice clears the shown result, so a result is never shown under another patient or user. *Verified by* `evals/test_views_patient_search.py`, e.g. `test_counts_follow_the_api_with_evaluated_as_new_evaluations_only`, `test_rows_never_carry_the_model_confidence`, `test_an_unknown_review_status_is_never_presented_as_accepted`.
    * **One way in: the HTTP API (AC11).** `ui/api/matching_api.py` (`MatchingApi`, sync httpx) makes the two calls, sends the chosen `DemoUser`'s actor headers (`ui/demo_user.py`), and maps every failure to one sentence (`ui/api/matching_api_errors.py`): a ProblemDetails error shows its title, detail and request ID, any other body is never shown, and a transport error reads "could not be reached". The page's limits are constants mirrored from the API and checked against its OpenAPI document. `test_ui_reaches_the_system_only_through_the_http_api` scans `ui/` for imports of `app`, database drivers and AI SDKs; negative control `test_ui_boundary_guardrail_flags_app_database_and_ai_imports` (`evals/test_architecture_guardrails.py`). *Verified by* `evals/test_matching_api.py`, e.g. `test_search_sends_the_choices_as_the_chosen_demo_user`, `test_an_unexpected_error_body_is_never_shown`, `test_search_limits_mirror_the_api`.
    * **One search at a time, waited for (AC9).** The search button's callback records a `PendingSearch` (`ui/pending_search.py`) unless one is already running. The page disables every input while it runs, shows a spinner, runs it with a 10-minute read timeout (`SEARCH_TIMEOUT_SECONDS`), then clears it in `finally` and reruns. *Verified by* `test_pressing_search_again_while_one_runs_starts_nothing`, `test_search_waits_for_the_longest_search_the_api_allows`, `test_a_search_that_outlasts_the_timeout_says_so`.
    * **Two folders, imported from `ui/` as Streamlit runs them.** The API client is in `ui/api/` and the screen's wording in `ui/views/`; the page and its helpers (`demo_user.py`, `pending_search.py`) stay at the top. Modules import from `ui/` as the root (`from api.matching_api import MatchingApi`), because the script's folder is on `sys.path`; `pyproject.toml` adds `ui` to pytest's `pythonpath`, pyright's `extraPaths` and ruff's `src`, so tests patch the very module the page uses. The shared client comes from `api.matching_api.connect()` (`@st.cache_resource`, one per API address).
    * **Test infrastructure.** The `workbench` fixture builds one in-process app on `db_session` (app construction now shared with `app_client`), replaces `api.matching_api.connect` for the page's own address only, and bridges the page's sync calls onto the test's event loop (`_EventLoopBridge`). A page pointed elsewhere gets the real client, which `test_unreachable_api_shows_a_plain_message` relies on.
    * **Accepted limitations.**
      * The disabled button and spinner are wired in the page script and checked only by review: `AppTest` shows the finished page, so tests cover the in-flight rule, not its rendering.
      * Reloading the browser during a search opens a new page session that does not see that search's answer. The request still completes and stores its evaluations, so searching again reuses them.
      * "Patient location unknown" is read from the results' `nearest_site_status`, so a search that lists no results cannot show it.
      * Table cells render Markdown (`st.table`), so a registry title containing Markdown characters may display formatted.
      * Streamlit and its agent skills come from the `ui` extra; the skills are links into each worktree's `.venv`, installed by `scripts/setup-role-worktree.sh`.
  * **Decisions** (2026-12-11):
    * **No co-pilot chat pane in this story.** It needs the co-pilot (US-4.1), which now comes after the demo; US-4.1 adds the pane to this workbench.
    * **Split into thin slices.** Result detail (US-5.2c), sign-off (US-5.2d) and the demo data controls (US-5.2f, which take over ingestion and editable patient presets) were split out; this story keeps the shell and the search.
    * **The UI acts as one of a fixed list of synthetic demo users**, with the limitation stated on screen. Free-text names were rejected because anyone could write a real person's name into the audit ledger; a single hard-coded coordinator, because sign-off (US-5.2d) needs a physician. Real authentication is deferred ([Deferred Work](#deferred-work)).
    * **Acceptance tests drive the page headlessly against the real API in-process**, with the fake AI provider. A faked API was rejected because it can drift from the real responses unnoticed; a real browser, because it is slow and heavy in CI. The developer provides the `workbench` fixture, so the tester's tests fail on the missing page or fixture until this story is built.
    * **Only the number of trials and the radius are exposed.** The recruiting-only filter and paging stay out of this thin slice.
    * **The UI waits for the longest search the API allows** rather than setting a lower cap of its own: the cap is the API's to set (D-13).

* **US-5.2c: Result Detail With Cited Reasoning**
  * **Status:** Planned · **Depends on:** US-5.2a, US-2.4 · split out of US-5.2a (2026-12-11). Its criteria are rewritten when it is picked up.
  * **As a** Treating Physician,
  * **I want to** open a result and see each criterion's status with the chart evidence quoted, the missing workup, and the chart and trial facts as they were evaluated,
  * **So that** I can check the evidence behind every verdict before I sign off.
  * **Acceptance Criteria:**
    * The detail shows every criterion as inclusion or exclusion with its status and quoted evidence, the missing workup, and the chart and trial facts as evaluated (US-2.4).
    * A stale result, a record that fails its integrity check, and inputs that have changed since evaluation are visibly marked.

* **US-5.2d: Sign-Off From the Workbench**
  * **Status:** Planned · **Depends on:** US-5.2c, US-4.2 · split out of US-5.2a (2026-12-11). Its criteria are rewritten when it is picked up.
  * **As a** Treating Physician,
  * **I want to** accept or reject a result with my reason from its detail, and see its review history,
  * **So that** no patient is referred on an AI verdict that no clinician has checked, and I can do the check where I read the evidence.
  * **Acceptance Criteria:**
    * I can accept or reject with a reason; the result then shows the decision, who made it and when, and the full review history (US-4.2).
    * A refused review (stale result, re-evaluated since I opened it, role not permitted) is shown with its reason, and nothing changes.

* **US-5.2b: Recruiter Cohort Screening Tab (`Trial -> Patient Cohort`)**
  * **Status:** Planned · **Depends on:** US-3.3, US-5.2a, US-5.2d. Its criteria are rewritten when it is picked up.
  * **As a** Clinical Trial Recruiter,
  * **I want** a dedicated cohort screening tab where I can enter any ingested `NCT ID` and view ranked patient candidates,
  * **So that** I can build outreach shortlists visually without calling raw REST APIs.
  * **Acceptance Criteria:**
    * Tab 2 invokes `POST /api/v1/eligibility/cohort-screenings` (US-3.3) and displays ranked candidates with verdicts, missing lab flags, and nearest recruiting site distances, plus the run counts (not evaluated, failed, ineligible).
    * I can open a shortlisted candidate in the result detail (US-5.2c) and sign-off (US-5.2d) views.
  * **Decisions** (2026-12-11):
    * **The cohort tab reuses the workbench's detail and sign-off views** rather than building its own, so there is one way to read and sign a result.

* **US-5.2e: Audit Trail Viewer With Live Integrity Checks**
  * **Status:** Planned · **Depends on:** US-1.6, US-5.2a · added (2026-12-11). Its criteria are rewritten when it is picked up.
  * **As a** Quality & Regulatory Compliance Officer,
  * **I want to** page through audit entries in the UI, newest first, filtered by entity or action, each showing whether it still passes its integrity check,
  * **So that** I can show an inspector, or a demo audience, the tamper-evident trail behind every trial, patient, match and review.
  * **Acceptance Criteria:**
    * Entries are listed newest first with paging and exact filters, and each shows its live integrity result and which fields its fingerprint covers (US-1.6).
  * **Decisions** (2026-12-11):
    * **Added for the demo.** The tamper-evident ledger is much of what sets the product apart, and neither UI story showed it.

* **US-5.3a: Every Quoted Chart Evidence Is Found in the Chart (Citation Fidelity)**
  * **Status:** Planned · **Depends on:** US-2.3, US-4.0, US-5.2c (to show the reason in the result detail) · split out of the original US-5.3a, Automated Clinical Evals, which kept this ID (2026-12-16). Its criteria are rewritten when it is picked up.
  * **As a** Treating Physician,
  * **I want** every piece of chart evidence quoted in a criterion's reasoning to be checked against the chart that was evaluated,
  * **So that** no verdict rests on a quote the chart does not contain.
  * **Acceptance Criteria:**
    * **[Safety]** **Given** a criterion's quoted chart evidence that does not appear in the chart exactly as it was evaluated, **then** the criterion is treated as unable to be judged, so the verdict cap applies, and the result names the criterion whose quote was not found. The statement that nothing relevant is documented is not a quote and is exempt.
    * The check needs no AI call, so it runs on every change in CI.
  * **Decisions** (2026-12-16):
    * **An unfound quote makes the criterion unknown, not only flagged.** It is treated the same way as a criterion with no chart evidence ([E-1](model-evaluations.md#e-1-a-violation-with-no-evidence-her2-first-live-run), D-2): an unsupported quote can neither clear a criterion nor rule a patient out. Flagging only was rejected because a made-up quote could still support an Eligible or Ineligible verdict.
    * **Split out of Automated Clinical Evals; this story keeps the ID.** References to the "citation-fidelity eval (US-5.3a)" (US-2.3, [Deferred Work](#deferred-work)) still point here. Earlier notes that "the US-5.3a evals must also run whole trials" (US-2.3, [E-6](model-evaluations.md#e-6-the-known-hard-set)) now mean the verdict accuracy benchmark (US-6.1).
    * **Ordered after the UI slices (US-5.2e) and before production (US-5.3b).** The UI reaches the demo sooner, and the rule is still in place before anyone outside the team sees a verdict. Ordering it first was considered, so the result detail (US-5.2c) could be built showing it; as it lands after US-5.2c, showing the reason a quote was not found in the result detail is part of this story if US-5.2c does not already show a result's flags.

* **US-5.3b: AWS Deployment, Staging and Production**
  * **Status:** Planned · **Depends on:** US-5.2a, US-5.2c, US-5.2d, US-5.2b, US-5.2e · the local stack and demo video split out into US-5.4 (2026-12-11). Its criteria are rewritten when it is picked up.
  * **As a** Hiring Manager or Stakeholder,
  * **I want** the product, reviewer UI included, running live on AWS ECS/Fargate, deployed through staging to production from the same image,
  * **So that** I can evaluate the live product in minutes, and every release is proven in staging before it serves anyone.
  * **Acceptance Criteria:**
    * A multi-stage `Dockerfile` builds the `api` (auto-migrating via Alembic) and `ui` images; each image is deployed to staging with synthetic data, migrated and smoke-tested, then promoted unchanged to production (development-process.md, steps 6–7); a readiness check covers database connectivity and migration head (US-0.2a).
  * **Decisions** (2026-12-11):
    * **Production comes before the clinical evals (US-5.3a), which follow immediately.** Production serves synthetic data only, every verdict still needs clinician sign-off (US-4.2), and the CI gates (US-4.0) still guard every merge, so the evals arriving one story later is a small risk.
    * **This story builds the Docker image**, which US-5.4, now deferred, was going to provide.
    * **Staging and production data are loaded through the API**, so this story does not wait for the demo data controls (US-5.2f).
  * **Decisions** (2026-12-16):
    * **The citation-fidelity check (US-5.3a) now ships before production;** the verdict accuracy benchmark (US-6.1) and retrieval recall (US-6.2) follow it. The CI check that the Docker image builds moved to US-6.1, the first of them to reach CI after this story.

* **US-5.2f: Demo Data Controls**
  * **Status:** Planned · **Depends on:** US-1.2, US-2.1a, US-2.1b, US-5.2a · split out of US-5.2a (2026-12-11). Its criteria are rewritten when it is picked up.
  * **As a** Clinical Informatics Lead,
  * **I want to** ingest trials, seed or generate synthetic patients, and edit a patient's chart from the UI,
  * **So that** I can prepare a demo, and show a result going stale when a chart changes, without calling the API.
  * **Acceptance Criteria:**
    * Sidebar triggers CT.gov ingestion and loads editable synthetic patient presets; an edited chart is saved as a re-seed of that patient (US-2.1a), so its earlier results turn stale.
  * **Decisions** (2026-12-11):
    * **After production, not before.** The deployment loads its data through the API, so the demo needs these controls only for live editing; they follow US-5.3b.

---

## Phase 6: Automated Clinical Evals
*Focus: Measure the clinical accuracy of the verdicts and the recall of the retrieval against an annotated set, with thresholds in CI, guarding the deployed product. CI moved to US-4.0 and the PII scrubber (US-5.1) to Phase 4 (2026-12-08); the deployment moved to Phase 5 (2026-12-11). Automated Clinical Evals (US-5.3a) was split on 2026-12-16: citation fidelity kept US-5.3a and moved to Phase 5; the benchmark and retrieval recall became US-6.1 and US-6.2.*

* **US-6.1: Verdict Accuracy Benchmark**
  * **Status:** Planned · **Enabler** · **Depends on:** US-2.3, US-4.0, US-5.3b (the `Dockerfile`) · split out of US-5.3a (2026-12-16). Its criteria are rewritten when it is picked up.
  * **As a** Platform Engineer,
  * **I want** the per-criterion answers and the trial-level verdicts scored against an annotated set, with a threshold that fails the build, plus a check that the Docker image from US-5.3b builds,
  * **So that** regressions in the model's clinical reasoning are caught before they are deployed, and our accuracy can be compared with published results.
  * **Acceptance Criteria:**
    * The benchmark reports criterion accuracy, a table of our verdicts against the correct verdicts (a confusion matrix), and the share of Potentially Eligible verdicts; it fails below the agreed threshold.
    * The benchmark includes whole trials, not only single criteria, because some misreadings appear only among a full trial's criteria ([E-6](model-evaluations.md#e-6-the-known-hard-set)).
    * The known-hard set ([E-6](model-evaluations.md#e-6-the-known-hard-set)) keeps running as a regression list beside the benchmark.
    * Live model calls run only when CI has an API key and a budget; otherwise the benchmark is skipped and says so.
    * CI verifies the `docker build` of the `Dockerfile` from US-5.3b.
  * **Open Decisions:**
    1. **Dataset and licence.** *Proposed:* TrialGPT's public patient cohorts and criterion-level annotations ([README](README.md#inspired-by-nih-trialgpt)), so our numbers can be compared with theirs, if their licence allows use and redistribution of derived fixtures.
    2. **Label mapping.** How TrialGPT's criterion labels map to our YES / NO / UNKNOWN answers, and its trial-level labels to our verdicts. *Proposed:* settle a written mapping table before scoring.
    3. **Free-text patients vs structured charts.** The cohorts describe patients in free text, while the reasoner reads structured synthetic charts and sends no free text to the AI provider (D-8, US-5.1). *Proposed:* decide between converting each case to a structured chart (reviewed, stored as a fixture) and adding a free-text path behind the PII scrubber.
    4. **Threshold and budget.** The accuracy threshold that fails the build, and the CI budget per run.
  * **Decisions** (2026-12-16):
    * **Split out of US-5.3a** to make the accuracy eval measurable on its own. It also inherits the Docker build check, as the first eval story to reach CI after US-5.3b.
    * **The known-hard set stays a regression list, not the benchmark.** It was built from our own misreadings, so it says whether a known error is back, not how accurate the model is.
  * **Notes:** The whole-trial known-hard cases already replay a live screening from a fixture (`evals/data/whole_trial_*.json`, `test_whole_trial_known_hard_case`), carried over from the original US-5.3a.

* **US-6.2: Retrieval Recall**
  * **Status:** Planned · **Enabler** · **Depends on:** US-3.1, US-6.1 (the cohorts and their labels) · split out of US-5.3a (2026-12-16). Its criteria are rewritten when it is picked up.
  * **As a** Platform Engineer,
  * **I want** to measure what share of a patient's relevant trials appear in the top K results of the trial ranking (recall@K), with a threshold,
  * **So that** a change to retrieval cannot quietly drop the trials a patient should see.
  * **Acceptance Criteria:**
    * The eval reports recall@K over the same cohorts' relevant-trial labels as US-6.1, and fails below the agreed threshold.
    * Embedding calls run only when CI has an API key and a budget; otherwise the eval is skipped and says so.
  * **Open Decisions:**
    1. **K and threshold.** *Proposed:* report several values of K and gate on one.
    2. **Which trials are searched.** The labelled trials must be in the local catalog, but ClinicalTrials.gov serves their current versions, not the ones that were labelled, and many are no longer recruiting. *Proposed:* ingest the labelled trials and the cohort's candidate pool into the eval's own catalog, and measure ranking with the recruiting filter off.
    3. **Free-text patients vs structured charts**, as in US-6.1.
  * **Decisions** (2026-12-16):
    * **Split out of US-5.3a.** Retrieval is measured apart from the verdicts, so a drop can be traced to the ranking or to the reasoning.

---

## Phase 7: Coordinator Co-Pilot & MCP Server
*Focus: Multi-turn coordinator chat on top of the workbench, and MCP tool interoperability. Moved from Phase 4 on 2026-12-11, after the demo.*

* **US-4.1: Multi-Turn Coordinator Co-Pilot Q&A**
  * **Status:** Planned · **Depends on:** US-5.1 (the coordinator's questions are free text), US-4.2 (so the co-pilot can explain a result's review state), US-5.2a (the co-pilot's chat pane is added to the workbench). Its criteria are rewritten when it is picked up.
  * **As a** Clinical Trial Coordinator,
  * **I want to** ask follow-up questions about why a patient met or failed specific protocol rules within the same session,
  * **So that** I can clarify borderline clinical edge cases before consulting the principal investigator.
  * **Acceptance Criteria:**
    * LangGraph persists thread state and message history in PostgreSQL via `AsyncPostgresSaver` keyed by `thread_id`.
    * The workbench (US-5.2a) gains a chat pane backed by the conversation's `thread_id`.
  * **Decisions** (2026-12-11):
    * **This story adds the chat pane to the workbench**, moved here from US-5.2a so that the demo does not wait for the co-pilot.

* **US-4.3: Model Context Protocol (MCP) Tool Server**
  * **As an** Enterprise AI Platform Architect,
  * **I want** local trial search and live ClinicalTrials.gov lookups exposed as standardized MCP tools,
  * **So that** external AI assistants (such as Claude Desktop or hospital co-pilots) can query recruiting trials directly.
  * **Acceptance Criteria:**
    * `app/mcp_server.py` exposes `search_local_trials` and `fetch_live_ctgov_study` via `FastMCP`, delegating strictly through Application Services within explicit `AsyncSessionLocal` transaction blocks.

---

## Deferred Stories
*Stories postponed on purpose (2026-12-11). Each keeps its ID; its trigger is in [Deferred Work](#deferred-work).*

* **US-5.4: One-Command Demo Stack and 90-Second Walkthrough**
  * **Status:** Planned · Deferred (2026-12-11) · **Depends on:** US-5.3b (its Docker image) · split out of US-5.3b (2026-12-11). Its criteria are rewritten when it is picked up.
  * **As a** Hiring Manager or Stakeholder,
  * **I want** the whole product (database, API and UI) started on my machine with one command, loaded with synthetic demo data, and a 90-second video walkthrough linked from `README.md`,
  * **So that** I can see the product work end to end in minutes, without cloud access.
  * **Acceptance Criteria:**
    * `docker-compose.yml` launches `db`, `api` (auto-migrating via Alembic) and `ui` from the US-5.3b image; one documented step loads the synthetic patients and a set of ingested trials; `README.md` features the Mermaid diagram, CI badge, and 90-second demo video (`docs/demo_script.md`).
  * **Decisions** (2026-12-11):
    * **Deferred in favour of a production deployment (US-5.3b).** The live product is the demo; a local stack and recorded walkthrough wait until someone needs them.

---

## Deferred Work

Work postponed on purpose, each item with the trigger to revisit it and the stories it affects.

| Deferred | Revisit when | Recorded in |
|---|---|---|
| Hash-chaining ledger entries, so deletions are detectable | Before any real regulated use | US-1.5 |
| Checking that quoted evidence exists in the chart | Citation fidelity (US-5.3a), before production (2026-12-16) | US-2.3 |
| PII scrubber in front of the AI provider | Before free-text notes enter the chart (US-5.1) | US-2.3 |
| Redacting names, street addresses and dates of birth (needs a named-entity model, not patterns) | Before real charts or free-text notes are used | US-5.1 |
| Redacting SSNs and phone numbers written as bare digit runs (`123456789`) | A named-entity model is adopted, or such a number is seen in a chart | US-5.1 |
| Content-addressed criteria table instead of a copy per match | A trial holds thousands of matches, or screening moves to a background job (re-deferred 2026-12-07: at most 50 copies per run) | US-2.4, US-3.3 |
| Vector index and SQL-side paging | The catalog outgrows in-Python ranking | US-3.1 |
| Stored patient vectors, refreshed when the chart changes (own table, not audited, as D-6 allows) | The registry reaches a few thousand screening candidates, or US-3.4 shows per-search patient embedding is a bottleneck | US-3.3 |
| A digest of the prompt on each match, required for batch reuse (today only `REASONING_CONTRACT_VERSION` invalidates stored AI verdicts, so a prompt change alone does not) | A prompt change that alters answers, or prompts changing more than occasionally | US-2.3, US-3.3 |
| Geocoding patients who have a zip code but no coordinates | Never by an outside service: it would send patient location | US-3.2 |
| `INSERT … ON CONFLICT` for concurrent facility upserts | Ingestion runs concurrently (O-1) | US-1.3 |
| Readiness probe (database connectivity and migration head) | Deployment (US-5.3b) | US-0.2a |
| One-command local demo stack, demo-data step and 90-second video (US-5.4) | Someone needs to run the product without cloud access, or a recorded walkthrough is wanted | US-5.4, US-5.3b |
| Physician co-signature of a coordinator's acceptance | Real authentication replaces the actor headers, or a clinical reviewer asks for it | US-4.2 |
| A clinician overriding the AI verdict, as its own story with its own safety rules | Reviewers need to record a different verdict, not only disagree | US-4.2 |
| Real authentication in place of the UI's fixed demo users and the actor headers | Before any non-synthetic data, or before the production UI is opened beyond invited viewers | US-5.2a, US-4.2 |
