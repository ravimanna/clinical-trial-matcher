# Clinical Trial Eligibility & Site Matching Agent

[![CI](https://github.com/ravimanna/clinical-trial-matcher/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ravimanna/clinical-trial-matcher/actions/workflows/ci.yml)

Matches patients to recruiting clinical trials and nearby hospital sites, and matches trials back to a ranked patient cohort. Every AI recommendation cites the protocol clause it relies on, flags missing pre-screen labs, waits for a human sign-off, and is written to a tamper-evident audit ledger.

The system runs only on public **ClinicalTrials.gov v2** data and **synthetic FHIR-aligned patient profiles**. It contains no real patient data (PHI or PII).

> **Status:** Phases 0–4 are complete: trial ingestion and the audit ledger, the synthetic patient registry, clause-level AI eligibility reasoning, ranked retrieval, site distance, cohort screening and patient search. CI runs every gate on each push and pull request, and `main` merges only when it passes. Every AI recommendation needs a clinician's accept or reject, with a reason, and a PII scrubber removes direct identifiers from everything sent to the AI provider. Phase 5, the reviewer UI deployed to production, is in progress: the workbench patient search page runs locally (US-5.2a); production deployment is still to come. See [Roadmap](#roadmap).

---

## Two workflows

| Workflow | Direction | Who uses it |
|---|---|---|
| **Point-of-care matching** | Patient → top K trials + nearest recruiting sites | Clinical coordinators, treating physicians, patient navigators |
| **Sponsor cohort screening** | NCT ID → ranked patient cohort | Clinical trial recruiters filling enrollment targets |

Both workflows go through the same steps:

1. **Hard filters:** recruiting status, age bounds and biological sex, evaluated in SQL and pure Python before any LLM call.
2. **Ranking:** pgvector similarity ranks the trials that pass the filters.
3. **Clause-level reasoning:** structured Pydantic v2 LLM output with citations.
4. **Human sign-off:** a mandatory human-in-the-loop (HITL) step.
5. **Audit:** an append-only audit entry is written in the same transaction.

---

## Architecture

![High-level architecture](architecture.svg)

A higher-resolution raster version is in [architecture.png](architecture.png).

### Why this architecture?

- **A deterministic pre-filter before the LLM, not LLM-only screening.** Sending every (patient, trial) pair to an LLM is slow and expensive, and the model can get simple facts wrong, such as an age bound. Deterministic SQL and Python rules for recruiting status, age and sex remove these mismatches in milliseconds at zero token cost. pgvector then ranks the trials that remain, and the LLM reads only those trials' free-text criteria. Trial data stays current because it's re-ingested from ClinicalTrials.gov, not built into a model.
- **`POTENTIALLY_ELIGIBLE` coercion in code, not in the prompt.** A missing baseline result, such as LVEF or PD-L1, is not evidence of eligibility. The model only reports whether the chart shows each criterion; code decides what that means for an inclusion or an exclusion ([D-14](cross-story-decisions.md#d-14-the-ai-reports-facts-code-decides-each-criterions-direction)) and sets the final verdict: any `VIOLATED` clause makes it `INELIGIBLE`; otherwise any unknown clause, missing-data flag or unevaluated inclusion or exclusion section caps it at `POTENTIALLY_ELIGIBLE`. A patient is therefore never referred as `ELIGIBLE` on incomplete workup, and the assessment lists the tests to order. Clause citations and the human reviewer are there to catch clauses the model marks satisfied by mistake.
- **SHA-256 audit entries in the same transaction.** Each audited change writes an append-only entry in the same database transaction as the change itself. A committed change therefore always has its audit entry, and a rolled-back change never leaves one behind. A database trigger rejects `UPDATE`, `DELETE` and `TRUNCATE` on `audit_logs`, and each entry's digest covers who, what, when, why and the snapshot. Every read recomputes it, so an entry altered behind the trigger shows up as `integrity_verified: false`. The limits: the table owner can disable the trigger and rewrite an entry together with its digest, and a deleted entry leaves no trace. Closing both needs hash-chaining or a signing key kept outside the database ([Deferred Work](user-stories.md#deferred-work)).

The codebase follows Clean Architecture. Imports only point downward, and a test enforces this:

```
routers → services → {repositories, clients, domain} → {models, schemas, core}
```

| Layer | Path | Responsibility |
|---|---|---|
| Composition root | `app/main.py` | `create_app()`, lifespan, middleware, error handlers and router wiring. No business logic. |
| Core | `app/core/` | Settings, async engine and session, DI factories, exception hierarchy, JSON logging, ASGI middleware, RFC 7807 handlers |
| Routers | `app/routers/` | Thin HTTP controllers that validate input, call one service and return a DTO |
| Services | `app/services/` | Business workflows: they orchestrate repositories, clients and domain rules |
| Domain | `app/domain/` | Pure business rules with no I/O: eligibility pre-filter, verdict rules, criteria numbering, site distance, synthetic profiles. A test proves they never touch the database, network or AI provider. |
| Repositories | `app/repositories/` | Domain queries and upserts. They call `flush()` only and never commit. |
| Clients | `app/clients/` | Typed async integrations that normalize upstream payloads immediately |
| Models / Schemas | `app/models/`, `app/schemas/` | SQLAlchemy 2.0 entities and Pydantic v2 DTOs and transfer records |
| Agents | `app/agents/` | LangGraph graph and checkpointer for the multi-turn Co-Pilot (US-4.1) |
| Evals | `evals/` | Unit, integration, architecture-guardrail and AI evaluation tests |

New to the codebase? The [code tour](code-tour.md) follows one eligibility evaluation through every layer. Engineering rules for contributors are in [CLAUDE.md](../CLAUDE.md).

### Inspired by NIH TrialGPT

The design builds on [TrialGPT](https://www.nature.com/articles/s41467-024-53081-z) (Jin et al., NIH/NLM, *Nature Communications* 2024), which showed that an LLM can judge eligibility criterion by criterion with explanations, close to expert accuracy. TrialGPT is a research framework that leaves the eligibility decisions and trial scoring to the LLM. This project keeps the criterion-level idea and moves the decisions an LLM can get wrong into code:

| Stage | TrialGPT | This project |
|---|---|---|
| Find candidate trials | LLM-generated keywords and hybrid retrieval | Deterministic SQL and Python hard filters (status, age, sex), then pgvector ranking |
| Judge each criterion | LLM labels each criterion (for example, included, not included or not enough information) with an explanation | LLM reports only whether the chart shows the criterion, citing the chart; code applies inclusion or exclusion direction |
| Trial-level verdict | Criterion labels combined into a ranking score, by simple aggregation and LLM scoring | Code caps the verdict (`VIOLATED` → `INELIGIBLE`, unknown → at most `POTENTIALLY_ELIGIBLE`), then a clinician signs off |
| Beyond matching | — | Nearest recruiting sites, trial → patient cohort screening, PII scrubbing and an append-only audit ledger |

---

## Tech stack

- **Python 3.11+**, **FastAPI**, **Pydantic v2**, **pydantic-settings**
- **PostgreSQL 16 + pgvector**, **SQLAlchemy 2.0 (async, asyncpg)**, **Alembic**
- **httpx** for upstream calls, with bounded exponential-backoff retries
- **OpenAI**: `gpt-4o` structured outputs for clause-level reasoning, `text-embedding-3-small` for ranking
- **LangGraph** with `AsyncPostgresSaver` for the multi-turn Co-Pilot (planned)
- **FastMCP** to expose trial search as MCP tools (planned)
- **Streamlit** reviewer UI
- **pytest**, **ruff**, **pyright**

---

## Getting started

### Prerequisites

- Python 3.11+
- Docker, for the PostgreSQL + pgvector container

### 1. Install

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev,ui]"
```

Or, with [uv](https://docs.astral.sh/uv/) and the committed lock file: `uv sync --extra dev --extra ui`. The `ui` extra is the Streamlit reviewer UI; the API runs without it.

### 2. Configure

```bash
cp .env.example .env
```

| Variable | Default | Purpose |
|---|---|---|
| `APP_NAME` | `clinical-trial-matcher` | Service name in logs and OpenAPI |
| `ENVIRONMENT` | *required* | `local`, `test`, `development`, `staging` or `production`. Under `test` the engine uses `NullPool`; only `local` logs full exception messages. The app refuses to start without it. |
| `DEBUG` | `false` | Sets log verbosity. It never enables HTML tracebacks. |
| `DATABASE_URL` | *required* | Async database URL. `.env.example` has the local Docker value; the app refuses to start without it. |
| `HTTP_TIMEOUT_SECONDS` | `10.0` | Timeout for outbound HTTP calls |
| `CTGOV_BASE_URL` | `https://clinicaltrials.gov/api/v2` | ClinicalTrials.gov API base URL |
| `CENSUS_GAZETTEER_BASE_URL` | Census Gazetteer files URL | Source of the zip-code centres |
| `OPENAI_API_KEY` | *empty* | Needed only by evaluation, cohort screening, patient search and embeddings; everything else runs without it |
| `OPENAI_ELIGIBILITY_MODEL` | `gpt-4o` | Clause-level reasoning model ([D-15](cross-story-decisions.md#d-15-eligibility-reasoning-uses-gpt-4o)). Changing it re-judges stored AI verdicts on the next screening. |
| `OPENAI_EMBEDDING_MODEL` | `text-embedding-3-small` | Ranking model; changing it re-embeds every trial on the next refresh |
| `OPENAI_TIMEOUT_SECONDS` | `120.0` | Per attempt |
| `OPENAI_MAX_RETRIES` | `2` | SDK retries with backoff before a call is reported as failed |

`.env` is git-ignored. Never commit it.

### 3. Start the database and run migrations

```bash
docker compose up -d          # pgvector/pgvector:pg16, waits for pg_isready
alembic upgrade head          # enables the vector extension and creates all tables
```

### 4. Run the API

```bash
uvicorn app.main:app --reload
```

- Health check: <http://localhost:8000/health>
- Interactive docs: <http://localhost:8000/docs>

### 5. Load data

Ingest recruiting trials from ClinicalTrials.gov:

```bash
curl -X POST localhost:8000/api/v1/studies/ingest \
  -H 'Content-Type: application/json' \
  -d '{"condition": "non-small cell lung cancer", "page_size": 20}'
```

Seed the hand-written core scenarios (`SYNTH-PT-001..010`). This is safe to repeat:

```bash
curl -X POST localhost:8000/api/v1/patients/seed \
  -H 'Content-Type: application/json' \
  --data @app/data/synthetic_core_scenarios.json
```

Generate more synthetic patients. This is **not idempotent**: each call creates new IDs. Pass `seed` to reproduce a batch.

```bash
curl -X POST localhost:8000/api/v1/patients/generate \
  -H 'Content-Type: application/json' \
  -d '{"scenario": "nsclc", "count": 25, "seed": 42, "missing_workup_rate": 0.2, "comorbidity_rate": 0.1}'
```

The `scenario` value can be `nsclc`, `breast`, `prostate`, `colorectal`, `ovarian`, `aml` or `mixed`.

Load US zip-code centres from the Census, so site distances are measured from zip codes rather than city centres. Run it once after migrating, then about once a year after Census publishes a new file. It is safe to repeat:

```bash
curl -X POST localhost:8000/api/v1/reference-data/zip-centroids/refresh \
  -H 'Content-Type: application/json' -d '{}'
```

### 6. Run the workbench

With the API running, start the Streamlit reviewer UI (installed by the `ui` extra):

```bash
streamlit run ui/workbench.py
```

It calls the API at `API_BASE_URL` (default `http://localhost:8000`). Pick a registry patient and run a trial search to see the ranked results. Patient search needs `OPENAI_API_KEY` set in the API's `.env` (step 2).

---

## API reference

All resource endpoints are under `/api/v1`. `/health` is not versioned.

### Available now

| Method | Path | Description |
|---|---|---|
| `GET` | `/health` | Liveness check |
| `POST` | `/api/v1/studies/ingest` | Search by condition, intervention or status, then normalize and upsert by NCT ID and embed. Returns `fetched`, `created`, `updated`, `nct_ids`, `embedded` and `embedding_pending`. |
| `POST` | `/api/v1/studies/embeddings/refresh` | Embed trials whose searchable representation is missing or out of date (US-3.1) |
| `GET` | `/api/v1/studies` | Paginated study catalog |
| `GET` | `/api/v1/studies/{nct_id}` | Study detail with its canonical facilities |
| `GET` | `/api/v1/facilities` | Paginated facility directory, with optional `state` and `city` filters |
| `GET` | `/api/v1/studies/{nct_id}/sites` | A trial's sites nearest first from `patient_id`, within `radius_miles`, by straight-line distance |
| `POST` | `/api/v1/reference-data/zip-centroids/refresh` | Load the latest Census zip-code centres used for site distances |
| `POST` | `/api/v1/patients/seed` | Idempotent upsert of 1–100 synthetic patients |
| `POST` | `/api/v1/patients/generate` | Build and seed patients from a scenario template |
| `GET` | `/api/v1/patients` | Paginated synthetic patient directory |
| `GET` | `/api/v1/patients/{patient_id}` | Full synthetic patient profile |
| `GET` | `/api/v1/patients/{patient_id}/candidate-trials` | Recruiting trials the hard rules admit for the patient, most relevant first; never evaluated or stored (US-3.1) |
| `POST` | `/api/v1/eligibility/evaluate` | Hard rules, then AI clause reasoning, for one (patient, trial) pair; stored and audited. Requires `X-Actor-ID` (US-2.4). |
| `POST` | `/api/v1/eligibility/cohort-screenings` | Screen every registry patient against one trial: a shortlist ordered by verdict, missing workup and nearest site (US-3.3) |
| `POST` | `/api/v1/eligibility/patient-searches` | Evaluate one patient's most relevant trials: results ordered by verdict, missing workup and relevance, each with its nearest sites (US-3.4) |
| `GET` | `/api/v1/eligibility/matches` | Paginated match assessments, filterable by patient, trial and verdict |
| `GET` | `/api/v1/eligibility/matches/{match_id}` | One assessment for review: criteria, chart and trial facts as evaluated, with integrity and change checks |
| `POST` | `/api/v1/eligibility/matches/{match_id}/reviews` | A physician or coordinator accepts or rejects the recommendation they saw, with a reason (`X-Actor-ID` required). Refused if re-evaluated since, or when accepting a stale result. Audited as `MATCH_REVIEWED`. |
| `GET` | `/api/v1/eligibility/matches/{match_id}/reviews` | A match's review history, newest first |
| `GET` | `/api/v1/audit-logs` | Paginated audit trail, filterable by `entity_type`, `entity_id` and `action`. Each row includes `integrity_verified`. |

### Conventions

- **Pagination:** use `limit` (1–100, default 20) and `offset` (≥ 0). Responses have the shape `{items, total, limit, offset}`, ordered deterministically with a unique tie-breaker.
- **Errors:** every 4xx and 5xx response is an RFC 7807 `ProblemDetails` object with `type`, `title`, `status`, `error_code`, `detail` and `request_id`. Validation errors never echo submitted values.
- **Correlation:** send `X-Request-ID` (`^[A-Za-z0-9._-]{1,128}$`) or let the server generate one. It is returned in the response and included in every log line.
- **Actor attribution:** send `X-Actor-ID` and `X-Actor-Role` on write endpoints. Eligibility evaluations require `X-Actor-ID` (`422` without it; the role defaults to `COORDINATOR`). For ingestion and seeding you can leave them out, and the defaults are `system` with `INGESTION_SERVICE` or `SEED_SERVICE`.

---

## Compliance and safety design

| Control | How it works |
|---|---|
| **Zero PHI** | Patients must match `SYNTH-PT-*`, and the seed schema uses `extra="forbid"`, so stray identifier fields are rejected. |
| **PII scrubbing** | SSNs, phone numbers, email addresses and MRNs are replaced with labelled placeholders in everything sent to the AI provider, in any chart field and not only free text: evaluation requests and the patient and trial text embedded for search, screening and ingestion. Clinical values (labs and units such as `eGFR 68.5`, ECOG scores, dates, trial and criterion IDs) pass through unchanged (US-5.1). |
| **No false-positive eligibility** | The verdict cap is code, not prompt: a validator forces any `VIOLATED` clause to `INELIGIBLE`, and any unknown clause or missing item to at most `POTENTIALLY_ELIGIBLE`. The model only says whether the chart shows each criterion; code decides what that means for eligibility. A clause decided without chart evidence becomes unknown, and recorded-fact hard rules always win (US-2.3, US-2.4). |
| **Mandatory human sign-off** | Every verdict is `PENDING_REVIEW` until a physician or coordinator accepts or rejects it with a reason, wherever results appear. The review is an append-only record that never edits the AI's verdict, applies only to the evaluation the reviewer saw, and is audited as `MATCH_REVIEWED`; re-evaluation returns the match to pending. |
| **Append-only audit ledger** | `audit_logs` stores actor, role, reason, UTC timestamp, a canonical JSON snapshot and a SHA-256 digest over all of them. The repository has no update or delete methods (a guardrail test checks this), and a database trigger rejects `UPDATE`, `DELETE` and `TRUNCATE`. |
| **Integrity check** | Read endpoints reload each row from the database and recompute its digest, so a row altered without updating its digest is flagged, and a row with an unrecognised digest scheme fails rather than passes. A row whose content and digest were both rewritten still passes. See [Why this architecture?](#why-this-architecture) for what full tamper-evidence would need. |
| **Privacy-safe logging** | Logs are single-line JSON with IDs, verdicts and latency only. No payload values are logged. Exceptions are logged by type and stack frames without their messages outside `ENVIRONMENT=local`, and third-party loggers are capped so `DEBUG` never writes the chart sent to OpenAI ([D-8](cross-story-decisions.md#d-8-patient-data-never-leaves-through-logs-errors-or-the-ai-payload)). |

Audit events: `STUDY_INGESTED`, `PATIENT_SEEDED`, `MATCH_EVALUATED`, `MATCH_REVIEWED`, `COHORT_SCREENING` and `PATIENT_SEARCH`.

The ledger is *inspired by* 21 CFR Part 11 to show the design pattern. This project is a portfolio and reference implementation. It is not a validated system and must not be used for real clinical decisions.

---

## Data model

| Table | Purpose |
|---|---|
| `studies` | One row per NCT ID: normalized eligibility (sex, age in years) and raw criteria text |
| `study_criteria_embeddings` | One `Vector(1536)` per study for similarity ranking, with the digest of the text embedded and the model, so it is recomputed only when either changes. Rebuildable, so not audited. |
| `facilities` | Canonical hospitals, deduplicated by a SHA-256 key over normalized name, city, state and country. Missing coordinates are backfilled. |
| `study_facilities` | Many-to-many link with per-study recruitment status and local contact |
| `synthetic_patients` | Synthetic FHIR-aligned profiles with JSONB conditions, biomarkers, labs and medications |
| `zip_centroids` | Census zip-code centres (ZCTA Gazetteer), used to measure site distance locally so no patient location is sent out |
| `audit_logs` | Append-only ledger with `payload_sha256` |
| `trial_matches` | The current assessment per (patient, study): verdict, clause-by-clause reasoning, missing-workup flags, the model and reasoning contract version, and the criteria as evaluated. It references the audited chart and trial versions it judged, with their fingerprints, rather than copying them. |

Migrations are in `alembic/versions/` (`0001_enable_pgvector` to `0012_reasoning_version`).

---

## Testing and quality gates

```bash
ruff check . && ruff format --check .
pyright
pytest
alembic check                 # confirms there is no drift between models and migrations
```

- **Isolated database:** tests run against a disposable `<db>_test` database, which is recreated and migrated once per session. Set `TEST_DATABASE_URL` to override it; names that don't end in `_test` are refused.
- **Per-test rollback:** each test runs inside an outer transaction that is rolled back afterward.
- **No live network by default:** ClinicalTrials.gov, the Census and OpenAI are faked at the transport layer with `httpx.MockTransport`, and retry delays are set to zero. Live-model tests are opt-in with `pytest -m live` and need `OPENAI_API_KEY`; their findings are recorded in [model-evaluations.md](model-evaluations.md).
- **CI:** every push and pull request runs these same gates on a clean machine, migrating an empty database before `alembic check` (`.github/workflows/ci.yml`). `main` accepts only pull requests that pass.
- **How work flows:** roles (tester, developer, reviewer), the branch-to-production flow, environments and the full map of test suites are in [development-process.md](development-process.md).
- **Architecture guardrails:** `evals/test_architecture_guardrails.py` checks that imports only point downward (with an AST scan), that every route uses a single DB session, that every model module is registered, that constraint names are deterministic, and that log `extra` keys don't collide with `LogRecord` attributes. Each guardrail has a negative control that proves it can fail. `evals/test_audit_log_repository.py` checks that the audit repository stays append-only.

---

## Roadmap

| Phase | Scope | Status |
|---|---|---|
| 0 | Clean Architecture scaffold, RFC 7807 errors, JSON logging, Postgres + pgvector, Alembic | ✅ Done |
| 1 | ClinicalTrials.gov v2 client, idempotent ingest, facility MDM, catalog APIs, audit ledger and integrity API | ✅ Done |
| 2 | Synthetic patient registry, deterministic pre-filter, structured LLM reasoning, eligibility API | ✅ Done |
| 3 | Two-stage hybrid retrieval (SQL + pgvector), Haversine site ranking, reverse cohort screening, point-of-care trial search | ✅ Done |
| 4 | GitHub Actions CI, clinician sign-off, PII scrubber | ✅ Done |
| 5 | Reviewer UI in production: patient search, result detail, sign-off, cohort screening, audit-trail viewer, AWS ECS/Fargate deployment (staging → production), demo data controls | 🚧 In progress (patient search runs locally, US-5.2a; not yet deployed) |
| 6 | Automated clinical evals in CI | Planned |
| 7 | Multi-turn Co-Pilot (LangGraph), MCP tool server | Planned |

Deferred: a one-command local stack (Docker Compose) and a 90-second video walkthrough (US-5.4).

The user stories and acceptance criteria are in [user-stories.md](user-stories.md). Decisions that span several stories and the open questions between them are in [cross-story-decisions.md](cross-story-decisions.md); deferred work closes the user stories. Evidence from live runs of the eligibility model is in [model-evaluations.md](model-evaluations.md).

---

## Project layout

```text
clinical-trial-matcher/
├── alembic/                  # Async migrations
├── app/
│   ├── main.py               # Composition root
│   ├── core/                 # Config, DB, DI, exceptions, logging, middleware, error handlers
│   ├── models/               # SQLAlchemy 2.0 entities
│   ├── schemas/              # Pydantic v2 DTOs and transfer records
│   ├── repositories/         # Domain persistence
│   ├── clients/              # External API clients
│   ├── services/             # Workflows
│   ├── domain/               # Pure business rules (no I/O)
│   ├── agents/               # LangGraph (Phase 7)
│   ├── routers/              # Thin APIRouters
│   └── data/                 # Synthetic scenario fixtures
├── docs/                     # README, architecture diagram, user stories, cross-story decisions, code tour, development process
├── evals/                    # Test suite
├── ui/                       # Streamlit reviewer UI (Phase 5)
├── docker-compose.yml
└── pyproject.toml
```
