# Model Evaluations

Evidence from live runs of the eligibility model: what was observed, how it was measured, and what changed because of it. Each entry is dated and never rewritten; a later finding gets a new entry. The rules these findings led to are stated once, in the stories' Implementation & Guardrails ([user-stories.md](user-stories.md)) or the [decision log](cross-story-decisions.md); this file keeps the evidence behind them.

All runs use synthetic patients and public ClinicalTrials.gov records. Live checks run only on request (`pytest -m live`); the default suite never calls a model.

---

## E-1. A violation with no evidence (HER2, first live run)
*2026-12-04 · US-2.3 · rule: unevidenced clauses become unknown*

Clauses decided without chart evidence become `UNKNOWN_NEEDS_LABS`. In the first live run, `gpt-4o-mini` marked a HER2-positive patient INELIGIBLE through a `VIOLATED` clause citing "Not documented in chart", while the chart recorded HER2 IHC 3+. Consequence: with sparse charts, exclusion clauses the chart is silent on now yield Potentially Eligible rather than Eligible, which sends them to human review. Matches stored before this rule are not rewritten.

## E-2. Skipped criteria (NCT06259929)
*2026-12-04 · US-2.3 · rule: every listed requirement is answered*

Every published requirement must be answered: skipped ones are retried once, then named as not evaluated and the verdict capped. Chosen over rejecting the whole answer (too many long trials would fail to evaluate) and over flagging without a retry (the skipped requirement can be the decisive one). Motivating case from the first live run: `gpt-4o-mini` answered 3 of 34 items for NCT06259929 and never evaluated "Confirmed HER2- disease" (I6) for a HER2-positive patient, returning Potentially Eligible. With the check, the follow-up answered all 31 skipped items and the verdict became Ineligible on I6, I5 (ER+ required) and I8 (no prior chemotherapy).

## E-3. Timeouts on long follow-ups
*2026-12-04 · US-2.3 · `OPENAI_TIMEOUT_SECONDS` 30 → 120*

`OPENAI_TIMEOUT_SECONDS` raised from 30 to 120 (per attempt). At 30 s, a 31-item follow-up with `gpt-4o-mini` timed out three times (about 90 s) and fell back to flagging all 31 items; at 120 s the same evaluation completed in 44 s end to end. Trade-off: during a real OpenAI outage a request can take up to 120 s × (1 + `OPENAI_MAX_RETRIES`) = 6 min to fail. Asking about skipped items in batches of about 10, which would allow a short timeout again, is the follow-up if long trials become common.

## E-4. Exclusions read backwards (EGFR, NCT06568939)
*2026-12-07 · US-2.3, US-3.3 · decision D-14*

The model now answers whether the chart shows each criterion's condition, and code decides what that means for eligibility (decision D-14). Previously the model returned `SATISFIED` / `VIOLATED` itself, and for exclusions that meant reasoning through a double negative. In live cohort screening (US-3.3, NCT06568939) `gpt-4o-mini` marked the exclusion "EGFR activating mutations" `VIOLATED` for SYNTH-PT-003 and SYNTH-PT-014, whose charts read "EGFR NEGATIVE": two false Ineligible verdicts. No guardrail could catch them, since every one lowers an over-confident positive and none questions a confident negative.

## E-5. An incompatible record vs a missing one (colon primary)
*2026-12-07 · US-2.3 · prompt rule*

A chart that records something incompatible with a criterion is answered `NO`; a test that was never recorded stays `UNKNOWN`. After D-14, `gpt-4o-mini` answered "must have documented NSCLC" `UNKNOWN` ("not documented") for SYNTH-PT-005, whose chart records metastatic colon cancer, so a colon patient was shortlisted as Potentially Eligible for an NSCLC trial. The prompt now gives both examples side by side (colon primary vs required NSCLC → `NO`; no EGFR result vs required EGFR mutation → `UNKNOWN`), so the fix cannot turn missing data into exclusions (D-2). This is prompt guidance, not a guarantee: no code can tell an incompatible fact from an absent one. *Verified by* `test_system_prompt_separates_an_incompatible_record_from_a_missing_one`; live, opt-in: `test_known_hard_case` cases `colon-primary-vs-required-nsclc` and `untested-egfr-stays-unknown`.

## E-6. The known-hard set
*2026-12-07 · US-2.3, US-5.3a*

Live misreadings are kept as a known-hard set: `KNOWN_HARD_CASES` in `evals/test_llm_clinical_reasoner_live.py`, run by `test_known_hard_case` (`pytest -m live`). Each case is one criterion on a synthetic chart, the source run it came from, and the answers a correct model may give; it checks the model's answer, not the verdict. Cases still failing are `xfail(strict=False)`, so the set records known errors and reports `XPASS` when one is fixed. Result on 2026-12-07, four runs:

* Fixed: the EGFR exclusion read backwards (D-14), the colon primary (prompt rule above), and its guard, an untested EGFR.
* Still failing: "must have a known EGFR status" answered `NO` for a chart recording EGFR NEGATIVE (4 of 4 runs); one platinum doublet read as more than one line of chemotherapy (1 of 4).
* Correct when asked alone, wrong only among a full trial's criteria: trastuzumab taken for an antibody–drug conjugate, and life expectancy judged from a haemoglobin value. One-criterion cases therefore under-report errors; the US-5.3a evals must also run whole trials. A stronger model remains the open option for the cases still failing.

## E-7. A known status is met by a negative result
*2026-12-07 · US-2.3 · prompt rule; led to D-15*

A criterion asking for a *known* or *documented* status asks only that the test was done, so any recorded result meets it, a negative included. The prompt states this as a contrast to the D-14 example: the exclusion "EGFR activating mutations" with "EGFR NEGATIVE" is `NO`, while "must have a known EGFR mutation status" with the same chart is `YES`. Tried against the known-status case, four runs per model per prompt (2026-12-07):

| Model | Before the rule | With the rule |
|---|---|---|
| `gpt-4o-mini` (configured until D-15) | `NO` 4/4: false Ineligible | `NO` 4/4, in both wordings tried (rule before or beside the D-14 example) |
| `gpt-4o` | `UNKNOWN` 4/4: Potentially Eligible, flagged | `YES` 4/4: correct |

With the rule, the whole known-hard set passed on `gpt-4o` in two runs, and the guard cases (an untested EGFR stays `UNKNOWN`, a colon primary is `NO`) still passed on both models. No prompt wording fixed `gpt-4o-mini`; the model was switched instead (next bullets).

## E-8. Whole trial: `gpt-4o-mini` vs `gpt-4o` (NCT06568939)
*2026-12-07 · US-2.3, US-3.3 · decision D-15*

Whole-trial comparison, NCT06568939 cohort screening, same 7 similarity-ranked candidates (2026-12-07):

| Patient | `gpt-4o-mini`, earlier prompt | `gpt-4o`, current prompt | Correct? |
|---|---|---|---|
| SYNTH-PT-005 (colon cancer) | Potentially Eligible | Ineligible: no NSCLC (I2, I3, I9), other malignancy (E6) | `gpt-4o` |
| SYNTH-PT-013 | Ineligible: known EGFR status (I4), lines of therapy (I8) | Potentially Eligible | `gpt-4o`: both were misreadings |
| SYNTH-PT-010, 012 | Ineligible: ECOG (I7) and known EGFR status (I4) | Ineligible: ECOG (I7) only | Same verdict; `gpt-4o` drops the wrong reason |
| SYNTH-PT-015 | Ineligible: ECOG (I7) | Ineligible: ECOG (I7) | Both |
| SYNTH-PT-003, 014 | Potentially Eligible | Potentially Eligible | Both |

`gpt-4o` answered I4 (`YES`) correctly for every EGFR-tested patient, and every Ineligible verdict it gave rests on a recorded fact (ECOG 2 or 4 against 0–1, a colon primary against required NSCLC). Seven evaluations took 29 s. The `gpt-4o-mini` column predates the colon and known-status prompt rules, so the comparison mixes a model change with a prompt change; the known-hard cases separate the two, and the known-status rule did not change `gpt-4o-mini`'s answer. *Verified by* `test_system_prompt_counts_a_negative_result_as_a_known_status`; live, opt-in: `test_known_hard_case` case `egfr-negative-is-a-known-status` (`OPENAI_ELIGIBILITY_MODEL=gpt-4o-mini pytest -m live` to compare).

## E-9. Re-checks after switching to `gpt-4o`
*2026-12-07 · US-2.3 · decision D-15*

The default model is now `gpt-4o` (decision D-15), at roughly 15–20× the cost per call. The known-hard set records no known failure for it; the cases `gpt-4o-mini` gets wrong keep its results in their source notes. Re-checked in whole trials on `gpt-4o` (2026-12-07):

* Life expectancy (NCT06568939, SYNTH-PT-013): fixed. Answered `UNKNOWN`, "not documented", where `gpt-4o-mini` judged it from a haemoglobin value.
* Trastuzumab as an antibody–drug conjugate (NCT05950945, same two candidates as before): still present. Exclusion E1 "prior treatment with an ADC" was answered `YES` from "medications: trastuzumab" for SYNTH-PT-001 (it was correctly `NO` for SYNTH-PT-002). Trastuzumab is an unconjugated antibody; the ADCs are trastuzumab deruxtecan and emtansine. It decided nothing here: both patients are correctly Ineligible on I3, which requires HER2-low or HER2-0 disease never previously HER2-positive, against a recorded HER2 IHC 3+. On this trial it is unlikely ever to decide a verdict, since trastuzumab is given for HER2-positive disease, which I3 already excludes; on a trial without such a rule it would be a false exclusion. The single-criterion case cannot reproduce it, so it is now a whole-trial case.

## E-10. Trastuzumab read as an ADC (NCT05950945, whole-trial case)
*2026-12-07 · US-2.3 · trial title no longer sent; partial fix*

Whole-trial known-hard cases replay a live screening exactly: the whole-trial fixtures in `evals/data/` hold the registry record as ingested, the synthetic charts and the answer each case checks, located by criterion text so a splitter change cannot silently retarget it. `test_whole_trial_known_hard_case` builds the trial as `MatchEvaluationService.decide()` does. First fixture, NCT05950945 E1 "prior treatment with an ADC" on `gpt-4o`, four runs: SYNTH-PT-001 answered `YES` from "trastuzumab" 4 of 4, SYNTH-PT-002 2 of 4; both marked known failures. Cause found: the trial's title, "Trastuzumab Deruxtecan (T-DXd)…", which the criteria text never mentions. With a neutral title the same chart was answered `UNKNOWN` 4 of 4. *Verified by* live, opt-in: `test_whole_trial_known_hard_case` (`pytest -m live`).

Fix, partial (2026-12-07): the trial's title is no longer sent to the model, and the prompt states that only the chart is evidence about the patient and that a recorded medication is judged as the drug it names (plain trastuzumab is not trastuzumab deruxtecan or emtansine). The title states no criterion, so nothing the model must judge is lost; it remains on every stored and displayed record. Result on `gpt-4o`, E1 answered wrongly:

| Patient | Before | Prompt rule only | Prompt rule + no title |
|---|---|---|---|
| SYNTH-PT-001 | 4 of 4 | 7 of 18 | 6 of 18 |
| SYNTH-PT-002 | 2 of 4 | 0 of 4 | 0 of 12 |

Two further failing runs did not record which patient failed and are left out of the counts. SYNTH-PT-002 is now a regression case; SYNTH-PT-001 stays a known failure. Leaving out the title made no measurable difference beyond the prompt rule, so the remaining error has another cause, still unknown (the criteria never name the study drug). It decides no verdict on this trial, where I3 already excludes HER2-positive disease. Further prompt tuning was stopped; a deterministic check or a stronger reasoning model would be the next options. *Verified by* `test_trial_title_is_never_sent_to_the_model` (seen to fail with the title sent), `test_system_prompt_keeps_the_trial_out_of_the_patients_evidence`.

## E-11. A worked example fixes trastuzumab; a prompt restructure shifts answers
*2026-12-07 · US-2.3 · prompt example; restructure reverted*

The rule stated in E-10 ("judge a recorded medication as the drug it names") left SYNTH-PT-001 wrong about half the time. Adding it as a worked example beside the EGFR exclusion example (for "Prior treatment with an antibody-drug conjugate" and "medications: trastuzumab", the answer is `NO`) fixed it. Live on `gpt-4o`, same prompt otherwise:

| Check | Before | With the example |
|---|---|---|
| NCT05950945 E1 wrong, SYNTH-PT-001 | 3 of 6 | 0 of 12 |
| NCT05950945 E1 wrong, SYNTH-PT-002 | 0 of 6 | 0 of 12 |
| Single-criterion known-hard set | all pass, 3 runs | all pass, 3 runs |
| "No more than 1 line" alone | `UNKNOWN` 8 of 8 | `UNKNOWN` 10 of 10 |

SYNTH-PT-001 is now a regression case. `REASONING_CONTRACT_VERSION` was not bumped: the only answer changed is this criterion, which decides no stored verdict (I3 excludes both patients).

Before this, a restructure of the whole prompt was tried and reverted. It kept every rule and example, reordered into sections, and fixed SYNTH-PT-001 too (0 of 12), but made "no more than 1 line of prior chemotherapy" a false `NO` in 1 of 8 runs where the committed prompt answers `UNKNOWN` 8 of 8; restoring "never guess" as its own step made it 4 of 10. Layout alone changes answers, so the prompt is edited only with the known-hard set run before and after. *Verified by* `test_system_prompt_keeps_the_trial_out_of_the_patients_evidence`; live, opt-in: `test_whole_trial_known_hard_case`.


## E-12. Live patient search: a reused misreading and a placeholder criterion (SYNTH-PT-001)
*2026-12-07 · US-2.3, US-3.4 · `REASONING_CONTRACT_VERSION` 2 → 3; placeholder bullets dropped*

The first live patient search (US-3.4) on the dev database, `gpt-4o`, SYNTH-PT-001 against 46 recruiting trials (45 passed the hard rules). Run twice, before and after two fixes:

| | Run 1 (contract 2) | Run 2 (contract 3, splitter fixed) |
|---|---|---|
| Trials evaluated / reused | 10 / 1 | 11 / 0 |
| Ineligible / Potentially Eligible | 7 / 4 | 7 / 4, the same trials |
| NCT05950945 E1 "prior ADC" | `VIOLATED` on trastuzumab (reused) | `SATISFIED` |
| NCT06603597 flags | none | "No exclusion criteria were evaluated" |
| Latency | 25 s | 26 s |

* **A reused verdict still showed the E-10 misreading.** Run 1 reused the NCT05950945 match judged at 19:31, before E-11's worked example, so its E1 clause still read trastuzumab as an antibody-drug conjugate. No verdict changed (I3 excludes HER2-positive disease), but a reviewer would see the wrong reasoning, and batch reuse notices only a new reasoning contract, not a prompt change. E-11 chose not to bump the contract for that reason; this run reversed it, and every earlier AI verdict is now re-judged when a batch reaches it. Re-evaluated alone, E1 came back `SATISFIED`.
* **A "None" bullet was asked as a criterion.** NCT06603597 publishes its exclusion section as `* None`. The splitter numbered it E1, the model could only answer it as unknown, and the verdict was Potentially Eligible with no missing-workup flag and a rationale calling the patient eligible. Placeholder bullets are no longer numbered; the clause-coverage cap still keeps such a trial below Eligible, now with its flag.
* **Verdicts were stable; workup lists were not.** All 7 Ineligible verdicts rest on recorded facts in both runs (HER2-negative or ER-positive trials, early-stage trials against stage IIIA, treatment-naive trials against prior trastuzumab). NCT07057427 kept its verdict, but its missing-workup list went from 8 items to 1 at temperature 0: the checklist a coordinator sees varies between runs even when the verdict does not.
* No result had a recruiting site within 100 miles of the patient (Boston); every result trial's sites were over 500 miles away or not recruiting. A data fact, not a model one: each result was listed and flagged, as US-3.2 requires.
