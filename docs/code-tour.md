# Code Tour

This tour follows one request through every layer of the codebase: evaluating a synthetic patient against one trial. After reading it you should know where each kind of code lives, why it lives there, and which tests protect it. Allow about 30 minutes, with the files open beside you.

Before you start, get the API running and load some data ([README: Getting started](README.md#getting-started)).

## The map

Imports only point downward. `evals/test_architecture_guardrails.py` fails the build if one points the other way.

```
routers ──► services ──► repositories ──► models
                    ├──► clients              │
                    └──► domain ──────────────┴──► schemas, core
```

| Layer | Folder | Holds | Never does |
|---|---|---|---|
| Composition root | `app/main.py`, `app/core/dependencies.py` | App creation and wiring | Business logic |
| Routers | `app/routers/` | HTTP in, DTO out | Touch the database, models or clients |
| Services | `app/services/` | One workflow per method: read, decide, write, audit | Commit; parse HTTP |
| Domain | `app/domain/` | Pure clinical rules over plain records | Any I/O, ORM, network or LLM call |
| Clients | `app/clients/` | Calls to ClinicalTrials.gov and OpenAI, normalised at the boundary | Import repositories |
| Repositories | `app/repositories/` | Queries and upserts; `flush()` only | Commit; import clients |
| Models / Schemas | `app/models/`, `app/schemas/` | ORM tables / Pydantic DTOs, transfer records, LLM output contracts | Import upward |
| Core | `app/core/` | Config, database, logging, errors, hashing, clock | Feature logic |

## The request

```bash
curl -X POST localhost:8000/api/v1/eligibility/evaluate \
  -H 'Content-Type: application/json' \
  -H 'X-Actor-ID: dev-coordinator' \
  -d '{"patient_id": "SYNTH-PT-001", "nct_id": "<an NCT ID you ingested>"}'
```

Without `OPENAI_API_KEY` this still works whenever a hard rule decides the result. It fails with `502 OPENAI_UNAVAILABLE` only when AI reasoning is needed.

## The stops

### 1. Middleware assigns the correlation ID
**[app/core/middleware.py](../app/core/middleware.py)** · `RequestContextMiddleware`

Every request gets an `X-Request-ID`: the caller's, if it is in a safe format, or a fresh one. It is stored in a context variable, so every log line for this request carries it. When the request finishes, one `request.completed` line is logged.

*Why also on `request.state`:* the `500` handler runs outside this middleware, after the context variable has been reset. Keeping the ID on the request lets even an unexpected failure report it.

### 2. The router validates and delegates
**[app/routers/eligibility.py](../app/routers/eligibility.py)** · `evaluate_pair`

The router function is one line. FastAPI has already validated the body against `EligibilityEvaluateRequest` (`app/schemas/eligibility.py`), which enforces the `SYNTH-PT-*` and NCT ID patterns. Invalid input never reaches the service: it becomes a `422` that names the field without echoing the value.

*Why so thin:* routers handle HTTP only. They may not import repositories, models or clients, and the guardrail test enforces it.

### 3. Dependency injection assembles the service
**[app/core/dependencies.py](../app/core/dependencies.py)** · `EligibilityServiceDep`, `ClinicalActorContextDep`

`get_eligibility_service()` builds the service from four repositories and the LLM reasoner. Every repository receives the same session through `DbSessionDep`, so the whole request is **one transaction**. `ClinicalActorContextDep` reads `X-Actor-ID` and `X-Actor-Role`. A clinical action with no identified actor is a `422`, because every evaluation must be attributable to a person (cross-story-decisions.md D-5).

*Why private factories:* routers see only `*ServiceDep` aliases, so they cannot reach a repository or client directly. Tests swap the private `_get_*_client` factories for fakes.

### 4. The session is the unit of work
**[app/core/database.py](../app/core/database.py)** · `get_db_session`

The session commits once after the endpoint returns and rolls back on any exception. Repositories never commit. This is what guarantees that a match and its audit entry are saved together or not at all.

### 5. The service runs the workflow: decide, then record
**[app/services/eligibility_service.py](../app/services/eligibility_service.py)** · `EligibilityService.evaluate_pair`

Read this file's module docstring first. The method:
1. Loads the patient and trial (`404` if either is unknown).
2. **Decides** the verdict in `_decide()`, which reads and writes nothing.
3. **Records** the result in `_record()`: upserts the match and appends the audit entry.
4. Logs `eligibility.evaluated` with identifiers, the verdict and latency. No clinical values are logged.

*Why decide before writing:* the LLM call, the only slow and fallible step, completes before the first write. If OpenAI fails, nothing has been written and any previous result for the pair is left intact.

### 6. The hard rules run first
**[app/domain/eligibility_prefilter.py](../app/domain/eligibility_prefilter.py)** · `evaluate_prefilter`

The rules check recruiting status, age and sex against plain records (`PatientClinicalContext`, `StudyEvaluationRecord`), never ORM rows. A missing age or sex is reported as a *gap*, not an exclusion (cross-story-decisions.md D-2).

*Why in `domain/`:* the import guardrail proves this code can never touch the database, the network or an LLM, and it is the **only** implementation of these rules (D-1). Retrieval (`app/domain/candidate_trials.py`) reuses it rather than repeating it.

### 7. AI reasoning, when the rules allow it
**[app/domain/eligibility_criteria.py](../app/domain/eligibility_criteria.py)** · `split_eligibility_criteria`
**[app/clients/llm_clinical_reasoner.py](../app/clients/llm_clinical_reasoner.py)** · `LLMClinicalReasoner.assess`

The model runs only if the hard rules passed (or `force_llm` is set) **and** the trial has criteria text. Otherwise `deterministic_assessment()` decides alone. The criteria are numbered `I1..In` / `E1..En` and sent with the patient's clinical facts, which have no location fields, so location cannot be sent. Any numbered item the model skips is asked about once more.

OpenAI failures are mapped to three codes in [app/clients/openai_errors.py](../app/clients/openai_errors.py): unavailable, rejected, or invalid response.

### 8. The output contract caps the verdict
**[app/schemas/eligibility.py](../app/schemas/eligibility.py)** · `TrialClinicalAssessment._apply_clinical_safety_guardrail`

This is the most important validator in the codebase. When the model's answer is parsed:
- a clause decided without chart evidence becomes `UNKNOWN_NEEDS_LABS`;
- any violated clause forces `INELIGIBLE`;
- any unknown clause or missing item caps the verdict at `POTENTIALLY_ELIGIBLE`;
- an `ELIGIBLE` that checked no inclusion or no exclusion criterion is also capped.

*Why a validator and not the prompt:* the prompt asks; the validator guarantees (D-3).

### 9. Hard rules get the last word
**[app/domain/eligibility_verdict.py](../app/domain/eligibility_verdict.py)** · `finalize_llm_assessment`

Missing-demographic flags are added first, then any hard-rule exclusion is held as `INELIGIBLE`. The order matters, and the docstring explains why. Tests fail if the two steps are swapped.

### 10. Record the match, the input versions and the audit entry
**[app/repositories/trial_match_repository.py](../app/repositories/trial_match_repository.py)** · `upsert_match`
**[app/repositories/audit_log_repository.py](../app/repositories/audit_log_repository.py)** · `log_event`
**[app/domain/input_fingerprint.py](../app/domain/input_fingerprint.py)**

- The match is upserted: one current row per patient–trial pair.
- Instead of copying the chart and trial, the match references their `PATIENT_SEEDED` and `STUDY_INGESTED` audit entries, with fingerprints (D-7).
- `MATCH_EVALUATED` is appended to the ledger with the actor, the reason, a UTC timestamp from the application clock, and a SHA-256 over the entry. The ledger is insert-only, and database triggers reject updates and deletes.

Both writes share the request's session. The commit in stop 4 saves them together.

### 11. Errors become ProblemDetails
**[app/core/error_handlers.py](../app/core/error_handlers.py)** · `register_exception_handlers`
**[app/core/exceptions.py](../app/core/exceptions.py)**

Services raise semantic errors: `ResourceNotFoundError` (404), `DomainError` (400) and `ExternalIntegrationError` (502). One table maps them to RFC 7807 responses carrying `error_code` and `request_id`. Unexpected errors become a generic `500` that never leaks internals.

## See what you created

```bash
curl 'localhost:8000/api/v1/eligibility/matches?patient_id=SYNTH-PT-001'
curl 'localhost:8000/api/v1/eligibility/matches/<match_id>'          # chart and trial as evaluated, verified
curl 'localhost:8000/api/v1/audit-logs?action=MATCH_EVALUATED'        # each row re-verified: integrity_verified
```

## The other flows follow the same shape

| Flow | Router | Service | Rules or client worth reading |
|---|---|---|---|
| Ingest trials | `app/routers/studies.py` | `StudyService.ingest_studies` | `app/clients/clinical_trials.py`, `FacilityRepository.upsert_many` |
| Seed or generate patients | `app/routers/patients.py` | `SyntheticPatientService` | `app/domain/synthetic_patient_profiles/` |
| Rank a patient's candidate trials | `app/routers/patients.py` | `CandidateTrialService.list_candidate_trials` | `app/domain/candidate_trials.py`, `app/clients/embedding_client.py` |
| Nearest sites for a trial | `app/routers/studies.py` | `StudySiteService.list_study_sites` | `app/domain/site_distance.py` |
| Read the audit trail | `app/routers/audit_logs.py` | `AuditLogService` | `verify_entry` in `app/repositories/audit_log_repository.py` |

## Check your understanding with the tests

Each app module has one test module named after it. For this tour:

```bash
pytest evals/test_eligibility_prefilter.py evals/test_llm_clinical_reasoner.py \
       evals/test_eligibility_verdict.py evals/test_eligibility_service.py \
       evals/test_eligibility_router.py -v
```

The validator in stop 8 is tested in `evals/test_llm_clinical_reasoner.py`, beside the client that produces its input. A good first exercise: delete the `VIOLATED → INELIGIBLE` branch in `TrialClinicalAssessment`, run the command above, watch which tests fail, then restore it. Every safety rule in this codebase has a test that fails when the rule is removed.

## Where to go next

- **[cross-story-decisions.md](cross-story-decisions.md):** the rules that span stories, and why.
- **[user-stories.md](user-stories.md):** for any feature, the acceptance criteria, the enforcing module and the tests that prove it.
- **[CLAUDE.md](../CLAUDE.md):** coding conventions. Several are enforced by `evals/test_architecture_guardrails.py`, so read it before your first change.
