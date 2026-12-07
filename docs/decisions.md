# Decision Log

This log records decisions that bind **more than one story**. Each entry is one rule, the reason for it, and the stories that apply it. The full detail stays with the stories in [user-stories.md](user-stories.md): enforcing modules, *Verified by* tests, and dated history.

**How to use this log**
* Add an entry only when a decision constrains two or more stories, or a story that has not been built yet. A decision that touches one story stays under that story's **Decisions**.
* Do not rewrite an entry once accepted. To change one, add a new entry and mark the old one *Superseded by D-n*, so the reason for the original rule is never lost.
* A new story must comply with every **Accepted** entry or supersede it explicitly.

---

## Accepted

### D-1. Hard eligibility rules have exactly one implementation
*2026-12-04 · US-2.2, US-2.4, US-3.1, US-3.3, US-3.4*

The recorded-fact rules (recruiting status, age, sex) live only in `app/domain/eligibility_prefilter.py`. Every caller either calls the function or is proven equivalent to it by a shared parity test. A faster pre-step, such as US-3.1's SQL step, may only be *looser* than the rules, never stricter.

**Why:** If two copies of a safety rule disagree, the same patient can be excluded by one path and admitted by another. The domain layer's import guardrail also proves these rules do no I/O.

### D-2. Missing data never decides anything
*2026-12-04, extended 2026-12-07 · US-1.1, US-2.2, US-2.3, US-3.1, US-3.2, US-3.3, US-3.4*

An absent value can neither exclude a patient nor clear a criterion. It is surfaced as a named gap instead:

| Missing | Treated as | Story |
|---|---|---|
| Registry age or sex limit | No limit / open to all; ages floored to whole years | US-1.1 |
| Patient age or sex | Potentially Eligible, with a flag naming the field to record | US-2.2 |
| Chart evidence for a clause | `UNKNOWN_NEEDS_LABS`, never satisfied or violated | US-2.3 |
| A trial's searchable representation | Listed after the ranked trials, flagged unranked | US-3.1 |
| Site or patient coordinates | Listed and flagged "distance unknown", never zero or dropped | US-3.2 |
| A screening candidate's nearest site | Shortlisted after those with one, flagged; never dropped | US-3.3 |
| A searched trial's nearest sites | Listed with the status flagged and unmeasured sites counted; never dropped | US-3.4 |

**Why:** A charting gap or an incomplete registry record must never cost a patient a trial. A real gap goes to a human with a request for the missing workup.

### D-3. The AI never has the last word on the verdict
*2026-12-04 · US-2.3, US-2.4, US-3.3, US-3.4*

The verdict cap (any violation means Ineligible; any unknown or missing item means at most Potentially Eligible) is enforced in code by the `TrialClinicalAssessment` validator, not by the prompt. Hard-rule exclusions are applied *after* the cap and always win. The prompt restates the rules only to improve answer quality.

**Why:** Prompt instructions are advice to the model. A validator is a guarantee, and a guardrail test can prove it holds.

### D-4. Ranking orders results; it never excludes or judges
*2026-12-06 · US-3.1, US-3.3, US-3.4*

Similarity ranking only decides which candidates are evaluated first. Every response reports how many candidates passed the hard rules, so anything beyond the requested number reads as "not yet evaluated", never as ineligible. Result lists are ordered by verdict, then missing workup, then relevance or distance, and never by the model's self-reported confidence.

**Why:** Similarity reflects wording, not eligibility. Model confidence is uncalibrated (US-2.3).

### D-5. Every clinical decision is attributable and audited in the same transaction
*2026-12-04 · US-0.2b, US-1.5, US-2.4, US-3.3, US-3.4, US-4.2*

A write that records a clinical decision commits together with its audit entry, or neither is saved. Clinical actions require an identified actor (`ClinicalActorContextDep`). Only unattended data loads (ingestion, seeding) may fall back to a `system` actor.

**Why:** 21 CFR Part 11-style traceability. Before this decision, the ledger recorded a coordinator acting when nobody had been identified.

### D-6. Audit decisions and source data, not derived state or reads
*2026-12-04, extended 2026-12-07 · US-1.3, US-3.1, US-3.2, US-3.3, US-3.4*

The following are deliberately **not** audited:
* Facility location backfills. The source payload is already in the `STUDY_INGESTED` snapshot.
* Criteria embeddings. They are rebuildable retrieval state and are never shown as evidence.
* Search results and site listings. These are reads, and the decisions made from them are audited when they are made.

**Why:** These records can all be rebuilt from audited data, so auditing them adds ledger volume without adding traceability. Revisit if facilities become editable.

### D-7. Evaluations reference their inputs instead of copying them
*2026-12-04 · US-2.4, US-3.3, US-3.4*

Each match points to the `PATIENT_SEEDED` and `STUDY_INGESTED` audit entries for the chart and trial versions it used, with fingerprints proving each reference. This depends on every chart and trial write going through its audited service (guardrail 7). The numbered criteria list is the exception: it is copied onto the match because it comes from our splitter, which may change.

**Why:** It keeps one copy of the clinical data per chart version instead of one per evaluation, which matters once real patient data is involved. A reviewer still sees exactly what the verdict was judged against.

### D-8. Patient data never leaves through logs, errors or the AI payload
*2026-12-04, extended 2026-12-07 · US-0.1a, US-0.1b, US-2.3, US-3.1, US-3.2, US-3.3, US-3.4*

* Logs carry identifiers, verdicts, counts and latency only.
* Exceptions are logged by type and stack frames, without messages, outside `local`.
* Third-party loggers are capped at a fixed level, whatever `DEBUG` says.
* Payloads sent to the AI provider (reasoning and embeddings) are built from `PatientClinicalContext`, which has no location fields, so location cannot be sent.
* Errors never echo submitted values or upstream bodies.

**Why:** Found in the first live run: the OpenAI SDK's debug logger wrote full patient charts to stdout. Privacy has to hold by construction, not by care at each call site.

### D-9. The AI provider is optional at runtime
*2026-12-04 · US-2.4, US-3.1*

Without `OPENAI_API_KEY`, anything that needs no model keeps working: hard-rule evaluations, browsing, and unranked candidate lists. Only operations that need the model fail, with `OPENAI_UNAVAILABLE`. `ENVIRONMENT` and `DATABASE_URL`, by contrast, are always required (US-0.2a).

**Why:** A provider outage or missing key should reduce what the system can do, not stop it. A missing database or environment setting means the deployment itself is wrong.

### D-10. Verdict state that depends on time is computed on read
*2026-12-04 · US-2.4, US-3.3, US-3.4, US-4.2*

`is_stale` and `review_status` are derived when a match is read, never stored. Every match is `PENDING_REVIEW` until US-4.2. Sign-off will be recorded as a separate append-only determination, and the AI's verdict is never edited.

**Why:** The record must always show both what the AI said and what a human decided. Computed state cannot drift from the facts it is derived from.

### D-11. Add abstractions when a second caller needs them
*2026-12-04 · US-2.4, US-3.3, US-4.2, US-5.1*

A split of `EligibilityService` into a separate decision engine, an input-provenance component and a reasoner Protocol was tried and reverted. Each split is scheduled for the story that first needs it:
* The decide-without-persisting path: US-3.3 (done 2026-12-07: `MatchEvaluationService`; its batch fan-out joined it with US-3.4).
* `TrialMatchService` for review reads: US-4.2.
* The reasoner Protocol and the PII-scrubbing wrapper: US-5.1.

**Why:** Splitting for a caller that does not exist yet guesses at its needs. The domain guardrail already isolates the rules that matter.

### D-12. Implementation detail stays attached to each story
*2026-12-04 · all stories*

There is no separate design document. Each story's *Implementation & Guardrails* section holds only traceability: the mechanism, its module, the contract, the *Verified by* tests and accepted limitations. This log records only decisions that span stories.

**Why:** In clinical AI, how a rule is enforced is itself a requirement, and detail kept in a separate file goes stale and gets ignored. `evals/test_user_stories.py` keeps the story citations honest.

### D-13. Batch evaluation is capped, bounded and resumable
*2026-12-07 · US-3.3, US-3.4 · resolves O-3 · reuse rule amended by D-14*

Batch evaluations run at most 5 model calls at once. Each run is capped on the evaluations it newly stores, whether or not the model runs. Results that are still current (not stale, with the same chart and trial fingerprints) are reused, and they don't count against the cap, so running again continues where the last run stopped. Every response counts the candidates beyond the cap as not evaluated (D-4). Cohort screening: 20 per run by default, 50 at most. Patient search keeps its own default (US-3.4: 10 by default, 50 at most, settled 2026-12-07).

**Why:** Capping writes, not only model calls, bounds cost and ledger growth even when no model runs (for example, a trial without criteria text). Reusing only results that match on content means a resumed run never trusts a verdict judged against a different chart or trial.


### D-14. The AI reports facts; code decides each criterion's direction
*2026-12-07 · US-2.3, US-2.4, US-3.3, US-3.4 · extends D-3 · amends D-13*

The model answers only whether the chart shows what each criterion describes: yes, no, or cannot tell. Code turns that into satisfied or violated from the criterion's type, and the type of a numbered criterion comes from our numbering, not from the model. Each match records the reasoning contract it was judged under, and batch evaluation reuses an AI verdict only if it was judged under the current one (this amends D-13's reuse rule).

**Why:** Asked for satisfied or violated, the model had to reason through a double negative on exclusions, and reversed it in live screening: two false Ineligible verdicts for patients recorded as EGFR negative. Every guardrail lowered over-confident positives; none caught a confident negative. Applying direction in code removes this class of error by construction, as D-3 does for the verdict cap. Evidence: [model-evaluations.md, E-4](model-evaluations.md#e-4-exclusions-read-backwards-egfr-nct06568939).

### D-15. Eligibility reasoning uses `gpt-4o`
*2026-12-07 · US-2.3, US-2.4, US-3.3, US-3.4*

The default `OPENAI_ELIGIBILITY_MODEL` is `gpt-4o`, replacing `gpt-4o-mini`. Any model change is judged on the known-hard cases (US-2.3) and a whole-trial screening, not on cost alone. Batch reuse requires the configured model, so a switch re-judges stored AI verdicts on the next screening instead of keeping the old model's.

**Why:** `gpt-4o-mini` read a recorded EGFR NEGATIVE as "no known EGFR status" in 4 of 4 runs, even with a prompt example stating the exact case. That false negative cost a patient a trial (SYNTH-PT-013, NCT06568939). On the same seven candidates, `gpt-4o` corrected both wrong verdicts, and every Ineligible verdict it gave rested on a recorded fact. A wrong exclusion is the costliest error this product can make, and the run limits of D-13 keep the higher cost (roughly 15–20× per call) bounded. Evidence: [model-evaluations.md, E-7 to E-9](model-evaluations.md#e-7-a-known-status-is-met-by-a-negative-result).

---

## Open

These decisions span stories and need a single answer. Detail and proposals are in the stories listed against each one.

### O-1. Keep the local catalog, sites and embeddings current
*US-1.2, US-3.1, US-3.2*

Nothing refreshes trials, sites or embeddings automatically. A trial that stops recruiting stays `RECRUITING` locally, outdated criteria keep being evaluated, and embeddings left pending after an outage are never retried.
*Proposed:* one nightly job that re-fetches every catalog trial by NCT ID and then runs the idempotent embedding refresh; a just-in-time re-fetch before evaluation and before listing sites; a freshness warning.
**Blocked by O-2.**

### O-2. Base staleness on what changed, not on when it was synced
*US-2.4, US-1.2*

`is_stale` compares timestamps only, so any re-sync marks a match stale, even one where only a site changed. Once O-1 runs nightly, every match would turn stale every night.
*Proposed:* compare the trial facts and `evaluated_criteria_sha256` recorded on the match with the current trial.

---

## Deferred, with a revisit trigger

| Deferred | Revisit when | Recorded in |
|---|---|---|
| Hash-chaining ledger entries, so deletions are detectable | Before any real regulated use | US-1.5 |
| Checking that quoted evidence exists in the chart | Citation-fidelity eval in US-5.3a | US-2.3 |
| PII scrubber in front of the AI provider | Before free-text notes enter the chart (US-5.1) | US-2.3 |
| Content-addressed criteria table instead of a copy per match | A trial holds thousands of matches, or screening moves to a background job (re-deferred 2026-12-07: at most 50 copies per run) | US-2.4, US-3.3 |
| Vector index and SQL-side paging | The catalog outgrows in-Python ranking | US-3.1 |
| Stored patient vectors, refreshed when the chart changes (own table, not audited, as D-6 allows) | The registry reaches a few thousand screening candidates, or US-3.4 shows per-search patient embedding is a bottleneck | US-3.3 |
| A digest of the prompt on each match, required for batch reuse (today only `REASONING_CONTRACT_VERSION` invalidates stored AI verdicts, so a prompt change alone does not) | A prompt change that alters answers, or prompts changing more than occasionally | US-2.3, US-3.3 |
| Geocoding patients who have a zip code but no coordinates | Never by an outside service: it would send patient location | US-3.2 |
| `INSERT … ON CONFLICT` for concurrent facility upserts | Ingestion runs concurrently (O-1) | US-1.3 |
| Readiness probe (database connectivity and migration head) | Deployment (US-5.3b) | US-0.2a |
