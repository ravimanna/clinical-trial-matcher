## Overview
The **Bi-Directional Clinical Trial Eligibility & Site Matching Agent** automates clinical trial pre-screening and hospital site matching using 100% public **ClinicalTrials.gov v2 REST API** data and **synthetic FHIR-aligned patient profiles** (zero PHI/PII). 

It supports two core healthcare workflows:
1. **Point-of-Care Matching (`Patient → Top K Trials`):** Helps clinicians and coordinators match an individual patient to eligible trials and nearby treatment centers.
2. **Sponsor Cohort Screening (`Trial NCT ID → Ranked Patient Cohort`):** Helps clinical trial recruiters screen a synthetic EHR patient registry to fill study enrollment targets.

All AI recommendations produce clause-level protocol citations, flag missing pre-screen labs, pause at a mandatory **Human-in-the-Loop (HITL)** approval gate, and record every action in an append-only **21 CFR Part 11-inspired SHA-256 audit ledger**.

## Phase 0: Foundation Boilerplate, Observability & Database Infrastructure *(Completed)*
*Focus: Clean Architecture scaffolding, RFC 7807 error contracts, privacy-safe structured logging, and PostgreSQL + `pgvector` setup.*

* **US-0.1: Privacy-Safe Structured Observability & Request Correlation**
  * **As a** Platform & Security Engineer,
  * **I want** every HTTP request tagged with a sanitized `X-Request-ID` and logged as single-line JSON without echoing sensitive payload values,
  * **So that** engineers can trace latency and failures across async services without leaking patient identifiers into logs or `422` validation errors.
  * **Acceptance Criteria:**
    * ASGI middleware validates incoming `X-Request-ID` headers (`^[A-Za-z0-9._-]{1,128}$`), propagates `request_id` to `ContextVar` and `request.state`, and logs `method`, `path`, `status_code`, and `duration_ms`.
    * Global exception handlers format `400`, `404`, `422`, `500`, and `502` responses as RFC 7807 `ProblemDetails` JSON without leaking stack traces or submitted field values.

* **US-0.2: Async PostgreSQL + `pgvector` & Alembic Baseline**
  * **As a** Backend Architect,
  * **I want** a containerized PostgreSQL 16 + `pgvector` database with async SQLAlchemy 2.0 session management and baseline Alembic migrations,
  * **So that** all future relational and vector schema changes are version-controlled and atomic per request.
  * **Acceptance Criteria:**
    * `docker compose up -d` starts `pgvector/pgvector:pg16` with a passing `pg_isready` healthcheck, and `alembic upgrade head` enables the `vector` extension automatically.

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

## Phase 2 (Week 2): Structured Clinical Eligibility Reasoning & Synthetic Patient Cohort
*Focus: Hallucination-resistant Pydantic v2 clinical assessments, missing-lab detection, and zero-PHI synthetic testing.*

* **US-2.1: Synthetic FHIR-Aligned Patient Registry & Idempotent Seeding**
  * **As a** Clinical Informatics Lead,
  * **I want to** idempotently seed and browse synthetic FHIR-aligned patient profiles (`SYNTH-PT-*`) in PostgreSQL,
  * **So that** clinicians and automated test suites can run point-of-care and cohort screening against realistic oncology/clinical charts with zero PHI/PII.
  * **Acceptance Criteria:**
    * `POST /api/v1/patients/seed` accepts a batch of synthetic patient records (`patient_id` matching `^SYNTH-PT-[A-Za-z0-9_-]+$`, `age_years`, `sex`, `conditions`, `biomarkers`, `lab_results`, `medications`, `ecog_performance_status`, `city`, `state`, `zip_code`, `latitude`, `longitude`, with `extra="forbid"` to reject stray PII fields; batches of `1..100` with unique `patient_id`s) and idempotently creates or updates rows in `synthetic_patients`, returning `SyntheticPatientSeedResult` (`seeded_count`, `created_count`, `updated_count`, `patients` summaries).
    * Each seeded or updated patient records a `PATIENT_SEEDED` event in `audit_logs` within the same transaction (`actor_id` / `actor_role` resolved via `SeedActorContextDep` from `X-Actor-ID` / `X-Actor-Role` headers, defaulting to `"system"` / `"SEED_SERVICE"`; the header contract is shared with study ingestion, which defaults to `"INGESTION_SERVICE"`).
    * `GET /api/v1/patients` returns a paginated patient directory (`Page[SyntheticPatientSummaryRead]`, `LimitQuery`/`OffsetQuery`) ordered deterministically by `updated_at DESC, patient_id ASC`, and `GET /api/v1/patients/{patient_id}` returns full profile details or `HTTP 404 ProblemDetails` (`ResourceNotFoundError`) when absent.
  * **Technical Notes:**
    * Alembic migration `0003_synthetic_patients.py`; model `SyntheticPatient` in `app/models/synthetic_patient.py` (`JSONB` clinical fields, `updated_at` set via `datetime.now(UTC)`); implement `SyntheticPatientRepository`, `SyntheticPatientService`, shared actor-context dependency (`SeedActorContextDep`), and thin router `app/routers/patients.py` mounted at `/api/v1/patients`.
    * Hand-written fixture `app/data/synthetic_core_scenarios.json` (`SYNTH-PT-001..010`: clear eligibility, missing LVEF/PD-L1, age boundaries, sex filters, ECOG 3, disqualifying comorbidities) is already a `POST /seed` body: `curl -X POST localhost:8000/api/v1/patients/seed -H 'Content-Type: application/json' --data @app/data/synthetic_core_scenarios.json` (safe to repeat).
    * `POST /api/v1/patients/generate` (`{"scenario": "nsclc|breast|prostate|colorectal|ovarian|aml|mixed", "count": 1..100, "seed": int?, "missing_workup_rate": 0..1, "comorbidity_rate": 0..1}`) builds and seeds new profiles in one transaction via `SyntheticPatientService.generate()` (profile content in `app/services/synthetic_patient_profiles/`). IDs continue from the highest stored `SYNTH-PT-<n>` under a transaction-scoped advisory lock; each audit entry's `reason_for_change` records the scenario, count, seed and rates, and the response returns `seed` so any batch can be reproduced. Not idempotent: each call creates additional patients.

* **US-2.2: Deterministic Protocol Eligibility Pre-Filter**
  * **As a** Clinical Trial Matching Architect,
  * **I want** a fast, deterministic rule engine to filter studies and patients on hard demographic and status criteria before invoking LLM reasoning,
  * **So that** obvious mismatches (wrong age bracket, biological sex mismatch, or non-recruiting trials) are eliminated in milliseconds without wasting LLM tokens.
  * **Acceptance Criteria:**
    * Evaluates `Study` against `SyntheticPatient` using deterministic rules: study `overall_status == "RECRUITING"`, `patient.age_years >= study.min_age_years` (when `min_age_years` is set), `patient.age_years <= study.max_age_years` (when `max_age_years` is set), and normalized `study.sex == "ALL"` or `study.sex == patient.sex`.
    * Returns a structured `PreFilterResult` indicating pass/fail and explicit deterministic exclusion reasons (`"STUDY_NOT_RECRUITING"`, `"AGE_BELOW_MINIMUM"`, `"AGE_ABOVE_MAXIMUM"`, `"SEX_MISMATCH"`, `"MISSING_DEMOGRAPHICS"`).
  * **Technical Notes:**
    * Implement pure, stateless domain evaluation helpers in `app/services/eligibility_prefilter.py` so single-patient matching, cohort screening, and `force_llm` overrides share one single source of truth.
    * `evaluate_prefilter(study: Study, patient: SyntheticPatient) -> PreFilterResult` (`app/schemas/eligibility.py`) reads already-loaded models with no I/O. Age bounds are inclusive; sex is compared after normalization (`M`/`F` → `MALE`/`FEMALE`, study `ALL` or unset means no restriction); reasons are collected without short-circuiting in fixed order (status, age, sex), with `MISSING_DEMOGRAPHICS` reported once. `PreFilterResult` is frozen and rejects a pass with reasons, a fail without reasons, and duplicate reasons.

* **US-2.3: Structured Clause-by-Clause Clinical Eligibility Reasoning & Missing-Lab Guardrail**
  * **As an** Oncology Clinical Coordinator & Treating Physician,
  * **I want** an LLM clinical reasoning client to evaluate a patient's chart against free-text inclusion/exclusion criteria into strict clause-level citations while preventing false-positive eligibility when required labs or scans are missing,
  * **So that** I can verify every inclusion/exclusion decision with chart evidence and immediately see what pre-screen workup to order.
  * **Acceptance Criteria:**
    * LLM client returns a validated Pydantic v2 `TrialClinicalAssessment` containing `overall_status` (`ELIGIBLE`, `POTENTIALLY_ELIGIBLE`, `INELIGIBLE`), `confidence_score` (`0.0..1.0`), `summary_rationale`, `clause_evaluations` (each with `clause_type`: `INCLUSION`/`EXCLUSION`, `criterion_text`, `status`: `SATISFIED`/`VIOLATED`/`UNKNOWN_NEEDS_LABS`, `patient_evidence`), and `missing_information_flags: list[str]`.
    * **Safety Guardrail:** Enforced via `@model_validator(mode="after")` on `TrialClinicalAssessment`—if any clause is `VIOLATED`, `overall_status` is `INELIGIBLE`; otherwise, if any clause is `UNKNOWN_NEEDS_LABS` or `missing_information_flags` is non-empty, `overall_status` is deterministically coerced to `POTENTIALLY_ELIGIBLE` (never a false-positive `ELIGIBLE`).
    * Upstream LLM timeouts, rate limits (`429`), or schema validation failures map cleanly to `ExternalIntegrationError` (`HTTP 502 ProblemDetails`) using the standard 3 upstream error codes (`unavailable`, `rejected`, `invalid_response`).
  * **Technical Notes:**
    * Define `TrialClinicalAssessment` and `ClauseEvaluation` in `app/schemas/eligibility.py`; implement async LLM client in `app/clients/llm_clinical_reasoner.py` with injectable transport/runner so `evals/` run deterministically with zero live LLM calls.

* **US-2.4: Single-Pair & Bi-Directional Eligibility Evaluation API (With Audit Trail)**
  * **As a** Clinical Coordinator,
  * **I want** REST endpoints to run clinical eligibility evaluations for a `(patient_id, nct_id)` pair—or screen a patient across recruiting trials—and record each evaluation in the 21 CFR Part 11 audit ledger,
  * **So that** structured clinical assessments and missing-lab flags are persisted, inspectable, and tamper-evident ahead of Phase 3 HITL clinician sign-off.
  * **Acceptance Criteria:**
    * `POST /api/v1/eligibility/evaluate` accepts `{"patient_id": "...", "nct_id": "...", "force_llm": false}`, runs deterministic pre-filtering (`US-2.2`) followed by LLM clause evaluation (`US-2.3`, skipped when deterministic pre-filter fails unless `force_llm=True`), idempotently upserts `TrialMatch` in `trial_matches`, logs a `MATCH_EVALUATED` event to `audit_logs` within the same transaction, and returns `TrialMatchRead`.
    * `GET /api/v1/eligibility/matches` returns paginated match assessments (`Page[TrialMatchSummaryRead]`) filterable by `patient_id`, `nct_id`, and `overall_status`.
    * Unknown `patient_id` or `nct_id` returns `HTTP 404 ProblemDetails` (`ResourceNotFoundError`).
  * **Technical Notes:**
    * Alembic migration `0004_trial_matches.py`; model `TrialMatch` in `app/models/trial_match.py` (`UniqueConstraint("patient_id", "study_id")` auto-named by `Base`), implement `TrialMatchRepository`, `EligibilityService`, and router `app/routers/eligibility.py`.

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