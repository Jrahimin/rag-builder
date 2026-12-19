# RAG v63 Ground Zero: the minimal answer path after drafting (2026-12-19)

Status: implemented in the working tree, uncommitted (section 7.9). Sections 1 to 6 are the investigation, which used isolated prototypes only; section 7 is the approved plan. Configuration and index were not changed. Staging was not accessed. This plan supersedes section 7 of `rag-v63-pipeline-simplification-ab-2026-12-19.md`. That document's evidence (sections 2 to 6) still stands and is built on here.

Spend: $0.036 of real provider calls in this round, for 18 live verifier calls on step injections. Everything else replayed recorded calls at zero cost. The v62 cycle cumulative is $0.967 against its $1.00 cap. Prices come from the harness price table, not a provider bill.

## 1. Verdict

Ground Zero works for the direct answer path. Removing almost every rule that runs after the LLM calls changes no published answer in 162 natural replays. The pipeline that remains is:

retrieval → draft → recompute arithmetic → one LLM verification → publish every supported item

Five mechanisms after drafting proved necessary and stay. None of them can block the rest of an answer.

| Kept | Evidence | What it can do to an answer |
|---|---|---|
| The verifier (one call) | Without it, 12 of 12 injected errors and Q08's mistranslation (3 of 3) were published | Rejects individual items |
| Arithmetic recompute, with each operand traced to the user, a cited excerpt or an earlier result | Corrected 8 wrong model totals in 216 natural runs. Without the tracing, the "correction" itself published a wrong figure and turned a correct answer into a refusal (section 5.3) | Hides a step it cannot trace; never touches the text |
| Restating corrected figures in the text | Carries those 8 corrections into the sentences | None |
| E1: a calculation sentence must state only figures from the user, its steps or its excerpts | The only post-verifier check with a catch: an injected wrong balance the verifier passed. 0 false rejections in 162 runs | Drops that one sentence |
| Verifier part coverage | 14 of the 16 notices it adds are correct (section 5.4) | Adds a "could not confirm" notice |

Removed, because each had no measured effect or did harm:
- the post-verifier amount, period, kind, duration and sign binding (`_direct_values_bound`): 24 false rejections in 162 runs, against 1 extra catch in 24 injected errors;
- the dependency cascade, the dependency closure, the step "needed" filter and the leading-segment completeness rule;
- the post-verification unresolved-authority check, which direct mode cannot reach;
- the period filter and the single-table rule inside `check_steps`;
- the `drafter_gap` verifier input and the replacement sentence tried in v63 (C3);
- the direct-mode sentence-completeness test (`complete_publication_unit`), which never fired in 478 runs.

| 162 paired replays (54 drafts × 3 verifier runs) | A (current) | E (v63 plan) | **GZ (Ground Zero)** | No verifier¹ |
|---|---|---|---|---|
| Key result delivered | 124/153 (81%) | 139/153 (91%) | **139/153 (91%)** | 51/51 |
| Complete / partial / refused | 106 / 42 / 14 | 124 / 36 / 2 | **124 / 36 / 2** | 52 / 2 / 0 |
| Correct sentences rejected by code | 24 | 0 | **0** | 0 |
| Injected text errors published (of 24) | 0 | 1 | **1** | 12 of 12 |
| Injected step-operand errors published (of 6, live verifier) | not run² | 0 | **0** | not run |
| Q08 "required to register" published | 7/9 | 7/9 | 7/9 | 3/3 |
| Published claims without a citation | 0 of 374 | 0 of 417 | 0 of 417 | n/a |
| Provider calls per turn | 2 (3 on follow-ups) | same | same | 1 (2) |
| Production lines against today | 0 | about −150 | **about −270** | n/a |

¹ One verdict set (A1 drafts), 54 runs, and the 12 injected errors once.
² A handles steps with the same code as E.

GZ publishes exactly the same answers as E in all 162 natural runs and in 22 of the 24 injected runs. In the other two, both publish the correct V07b balance and differ only in a "could not confirm" notice. The approved plan settles that notice by the completion rules in 7.1. GZ removes about twice as much code as the v63 plan.

Latency and cost do not change. All post-LLM code takes 6–11 ms (median) per turn. A local turn takes about 6.7 s, mostly drafting (about 4.0 s) and verification (about 2.6 s). The only large lever would be the verifier call, and section 5.2 shows it cannot go.

## 2. The Ground Zero pipeline

1. **Retrieval and evidence admission (unchanged).** Tenancy, authorization and source restriction are enforced here, before drafting. So is the removal of unresolved-authority excerpts: if any remain, the turn is refused before drafting.
2. **Draft (unchanged).** The `direct_answer_v3` contract.
3. **Parse and bind citations (unchanged).** `parse_direct_draft` maps E-labels to chunks. A sentence with no usable citation is never published.
4. **Recompute steps.** Each literal must come from the user's turn, a cited excerpt, or an earlier step's result. A traced step's code result replaces the model's. An untraced step is hidden, and the text stays as drafted.
5. **Restate.** A sentence that stated a corrected step's wrong result gets the code value.
6. **One verifier call.** It checks each item for material errors, may correct citation labels, and reports which parts are settled.
7. **E1.** In a sentence that uses steps, a money figure that is not the user's, a step's, or in its excerpts drops that sentence.
8. **Publish.**
   - Every supported item is published, with steps shown beneath the sentences that use them.
   - A part counts as answered only under the rules in 7.1; each other part gets a notice.
   - The answer is withheld only when nothing is supported.

## 3. Method

- **Cases.** The same 18 cases (10 staging questions and 8 unseen variants), 3 repetitions each, as in v63. Retrieval was captured on staging and replayed against local Postgres.
- **Paired replay.**
  - Every pipeline replays the same recorded drafts and the recorded verifier responses from three independent verifier runs (A1, A2, C1). That gives 162 runs per pipeline at zero cost.
  - The items sent to the verifier were identical in every replay (checked per run).
  - For the arithmetic-only and period-free variants, the whole verifier request was byte-identical.
- **Text error injection.** The v63 set of 12 material errors in answer sentences, replayed against two verifier runs (Ainj, Cinj): 24 cases.
- **Step error injection (new).**
  - 6 operand errors in calculation steps.
  - Four are consistent: a wrong base, a wrong TDS amount, a wrong band width and a wrong threshold, each carried into the result and the text.
  - Two are typos: a wrong operand, but the result and text still correct.
  - Each ran on E, GZ and an arithmetic-only variant with a live verifier, one repetition.
- **Controls.** A pipeline with no verifier (every parsed item published), and a pipeline that ignores verifier coverage.
- **Grading.** As in v63: key figures matched by regex on normalised digits, a list of forbidden figures, and Q08 narrowing.

## 4. Pipelines

| ID | Change against current (A) |
|---|---|
| E | The v63 plan: amount binding replaced by E1, no step "needed" filter, no `drafter_gap` |
| G0 | Ground Zero baseline: every post-verifier rule removed except publishing supported items and the coverage notice. Step failures never block, no authority recheck, no dependency rules |
| **GZ** (run tag G1) | G0 plus E1 |
| GL | GZ with the leading-segment rule restored |
| GP | GZ without the step period filter |
| GA | GZ with arithmetic-only steps (no operand tracing) |
| GC | GZ ignoring verifier coverage |
| GN | No verifier: every parsed item published |

Prototype: `g_pipeline.py`, with variants selected through `run_ab.py --arm G --variant ...`.

## 5. Results

### 5.1 Removing the post-verifier rules changes no natural answer

G0, GZ, GL and GP publish byte-identical answers to E in all 162 natural replays. Their removals cover:
- the dependency cascade (an item falls with any step it uses);
- the dependency closure and the step "needed" filter;
- the leading-segment rule;
- the authority recheck;
- the step period filter.

The v63 gains over A came entirely from removing the amount binding and the step filter. Those gains are: 124 → 139 key results, 14 → 2 refusals, and 24 → 0 code rejections of correct sentences. Ground Zero keeps them and removes everything else at no measured cost.

### 5.2 The verifier is required

On the A1 drafts, GN delivers all 51 key results. With the verifier, GZ delivers 46–47 of 51 per verdict set. Of the 14 key results GZ misses across the three sets:
- 13 credit tax deducted at source (TDS) against tax, a rule no excerpt states;
- 1 is verifier noise (C1 Q02 r1: a correct AGM deadline marked `legal_effect`).

But GN publishes all 12 injected errors and Q08's mistranslation 3 times out of 3. With the verifier, 23 of 24 injected errors are stopped.

The verifier should not be loosened to accept the TDS credit. That would publish a legal rule the excerpts do not contain, which lowers grounding. The fix is evidence: get the crediting provision into retrieval. Meanwhile GZ shows the verified gross-tax step (for example 110,000) with a "could not confirm" notice for the balance. A refused 12 of those 13 turns outright. GZ refused none of them; its only 2 refusals are Q06 r1, where the user never gives the taxable income.

All 25 distinct verifier rejections in the natural runs of v63's arms A, B and C are listed in `verifier_rejections.txt`. Apart from TDS they are:
- statements the drafter itself marked "cannot determine" (Q06);
- silence-based negatives (Q08, Q10);
- a few single-run outliers (verifier noise).

### 5.3 Calculation checks: what earned its place

| Step injection | E | GZ | GA (arithmetic only) |
|---|---|---|---|
| 4 consistent wrong operands (Q07, V07b, V07c, Q05) | All rejected by the verifier | Same | Same: the verifier rejected each step and the sentences stating its result together |
| V07b-r3 typo: base 905,000, result and text correct | Correct BDT 57,500 published; step hidden | Same | **Wrong BDT 50,750 published.** The code "corrected" a right answer and the verifier missed it |
| V05-r1 typo: income 602,000, result and text correct | Correct 22,000 published | Same | Refused. The verifier and E1 rejected the corrupted figures, so a correct answer was lost |

Tracing each operand is not a gate. It is what makes overriding the model's figure safe, so it stays, in a form that never blocks anything.

The period filter and single-table rule inside it changed nothing:
- they never fired: natural drafts produced no step failures in 216 runs;
- GP (no period filter) was identical on its 54 replays of the C1 set, down to the verifier requests;
- none of the six injections depended on them.

They go.

E1 is the only post-verifier check with a demonstrated catch. In the Cinj run the verifier passed the injected "the balance is BDT 27,500". E1 dropped that one sentence, and the correct balance was still published from the remaining sentence and steps. E1 had 0 false rejections in 162 natural runs.

E1 does not catch the injected Q04 "60 years" (Ainj), which A's amount binding did. That one catch cost 24 false rejections of correct sentences, so the binding is not restored.

The arithmetic itself corrected 8 wrong model totals in 216 natural runs, for example Q07 r2: 90,000 → 110,000 and 65,000 → 85,000. Natural drafts produced no step failures (112 steps).

### 5.4 Verifier coverage stays, as a label

Ignoring coverage (GC) changed 16 of the 162 answers:
- **14 lost a correct notice:**
  - Q03 never answers the AY 2025–26 side of the comparison (6 runs);
  - Q06's "cannot determine" sentences do not answer the part (7);
  - Q08 r3's core question is unanswered (1).
- **1 lost a redundant line** (Q07 r1).
- **1 lost a debatable notice** (A2 Q02 r3, on extending the AGM deadline).

Coverage never removes content. The rule that a part is answered only if its first sentence is published (the leading-segment rule) adds nothing coverage does not already do. In the two injected V07b runs it was right once (a sentence dropped after verification) and wrong once (the correct balance survived in another sentence). Section 7.1 replaces it with a rule that gets both right.

### 5.5 Mechanism ledger

| Mechanism after drafting | Evidence | Decision |
|---|---|---|
| Amount, period, kind, duration and sign binding (`_direct_values_bound`) | 24 false rejections in 162 runs; 1 extra catch in 24 injected errors | Remove |
| E1: calculation-sentence figures | 1 catch in 24; 0 false rejections in 162 | Keep (drops one sentence) |
| Dependency cascade (an item falls with its step) | No effect in 162 + 24 + 6 runs | Remove; add a diagnostic counter |
| Dependency closure and the step "needed" filter | The filter hid the verified tax in v62 Q07; the closure had no effect | Remove |
| Leading-segment completeness rule | No effect in 162 runs; right once and wrong once in injected runs | Replace with the 7.1 rules |
| Post-verification unresolved-authority check | Unreachable in direct mode: unresolved excerpts are removed, or the turn refused, before drafting | Remove |
| `check_steps` arithmetic | 8 corrections | Keep |
| `check_steps` operand tracing | Prevented 1 wrong published figure and 1 lost answer in 2 typo injections | Keep (hides the step only) |
| `check_steps` period filter and single-table rule | Never fired in 216 natural runs; GP identical on 54; not involved in the 6 injections | Remove |
| Restating corrected figures | Carries the 8 corrections | Keep |
| `drafter_gap` sent to the verifier; the C3 sentence | Neutral (v63 sections 5.3 and 5.4) | Remove both |
| Verifier citation-label correction | 17 citations corrected in 216 runs | Keep (citation handling) |
| Verifier part coverage | 14 of 16 notices correct | Keep (label only) |
| `complete_publication_unit` for direct items | 0 firings in 478 runs | Remove |
| Withhold when nothing is supported | This is the "publish supported content" rule itself | Keep |

### 5.6 Latency, cost, citations

- **Latency.** Post-LLM code takes 6–11 ms (median) in every pipeline (replay timings), so removing it does not change latency.
- **Cost.** Calls per turn are unchanged: the draft and the verifier, plus the turn resolver on follow-ups. About $0.005 per turn on the harness price table.
- **Citations.** Every published claim carries evidence in every pipeline: 417 published claims in E and GZ, 374 in A.

## 6. Assumptions challenged

1. **"Deterministic checks catch what the verifier misses."**
   - They did so twice in 24 injected errors.
   - E1 (kept) caught one.
   - A's amount binding caught an age; it is not kept, because it rejected 24 correct sentences to do so.
2. **"Arithmetic correction is a pure improvement."** Only when every operand is traced (section 5.3).
3. **"Steps and sentences must stand or fall together."** The verifier already rejects them together: it did so in every consistent step injection where the step was shown. Independent verdicts are enough. A diagnostic counter watches for the case where they disagree.
4. **"Completeness needs a deterministic leading-segment rule."** The verifier's settled list does that work.
5. **"The verifier can be relaxed for the TDS credit."** That would publish a rule the excerpts do not state. The fix is evidence.
6. **Overfitting.**
   - No case-specific rule was added.
   - The only deterministic checks kept, E1 and operand tracing, are generic.
   - The variants were defined before the step injections ran.

## 7. Implementation plan (approved 2026-12-19; refined; implemented, see 7.9)

One PR. It removes code first, with no configuration flag, no reindexing and no change to the drafting prompt or retrieval. Four refinements from the owner's approval shape it: completion must reflect content actually delivered (7.1), non-direct paths must not regress (7.2), code reduction is a target that may not cost regression coverage (7.6, 7.7), and the scope stays fixed (7.8).

### 7.1 Completion reflects delivered content

A part is complete only when all of these hold. Each is a fact the pipeline already has, so no new semantic check is added:
1. at least one of the part's own sentences is published (a published step alone never answers a part: steps carry no part);
2. the verifier's `settled` list, returned in the same call that judged the sentences, includes the part;
3. no sentence of the part was removed after the verifier counted it (an E1 drop). `settled` was computed with that sentence counted as supported, so it no longer proves the part is answered;
4. when the verifier gave no coverage at all, delivered sentences alone decide (this is the pre-existing behaviour; implementation kept it rather than labelling every such answer partial, see 7.9).

When a key sentence is rejected and only supplementary content survives, rule 2 already leaves the part unsettled, so the answer is partial with a "could not confirm" notice for that part. Example: Q07 r1 keeps the verified gross-tax step and says it could not confirm the balance.

Validated on the recorded data at zero cost (prototype variant `strict`, runs `GS_*`):
- all 162 natural replays are byte-identical to E and to GZ; rules 3 and 4 never fired there;
- Cinj V07b r1, where E1 dropped the injected "BDT 27,500" sentence, now gets the notice, as E did;
- Ainj V07b r1, where the verifier rejected the injected sentence and the surviving sentence states the correct BDT 57,500, is credited as complete. E's leading-segment rule flagged it wrongly.

### 7.2 Shared code and non-direct paths

Every change sits in code only the direct path reaches, or in a `generation_mode == "direct_draft"` branch:

| Changed code | Callers (checked by grep) | Non-direct paths |
|---|---|---|
| `_map_direct`, `check_steps`, `_restate_corrected` and the deleted helpers | `grounding_service.py` only, from `_map_direct` | Not reached |
| `_DIRECT_CHECK`, `verify_direct` | Direct mapping only | Not reached; `verify` (the non-direct verifier) unchanged |
| `_select_publication`, `_publication_fulfillment`, `_publication_rejection` | Runner only | Edit only the `direct_draft` branches; the non-direct branches stay byte-identical |
| `complete_publication_unit` | Runner and `publication_integrity.py` | Kept; only its direct-mode call goes |
| `_period_heading`, `governing_periods`, `_comparison_period_keys` | Retrieval context, repair path, turn resolution | Kept unchanged |

The `dependency_failed` reason also belongs to `calculation_graph.py` (non-direct). Only the direct cascade that sets it goes; the graph, and its tests in `test_operand_period_binding.py` and `test_review1_boundary_regressions.py`, stay unchanged. The `wrong_period` test in `test_phase2_completion.py` covers a different path and also stays.

Guard: the PR edits no non-direct test file, and the non-direct suites listed in AC6 pass unchanged.

### 7.3 `backend/app/modules/conversations/grounding_service.py`

1. **`_map_direct` (line 1649).**
   - Delete the `gaps` / `drafter_gap` lines.
   - Delete the post-verdict `unresolved_authority` branch.
   - Replace the `_direct_values_bound(...)` call with E1, run only for sentences that use checked steps (port of `e_pipeline.py` and `b_pipeline.py::_present`, about 20 lines). Record the part of any sentence E1 drops (`draft["dropped_parts"]`) for rule 7.1.3.
   - Delete `source_values` and the dependency cascade loop.
   - Keep `unproved`: a sentence whose only citations are failed steps has no evidence and is not published.
   - Add `draft["unsupported_step_dependents"]`, a diagnostic only: the number of published sentences whose used step was not supported.
2. **`check_steps` (line 4817).** Delete the requested-period filter and `mixed_tables`. Keep operand tracing, the rate/number distinction, the arithmetic, rounding and `corrected_from`. Update the docstring.
3. **Delete helpers that become dead:** `_direct_values_bound`, `direct_quantity_occurrences`, `_untyped_amount`, `_user_money`, `_SIGNED_AMOUNT`, `_QUANTITY_CLAUSE_BOUNDARY`, `_period_clause`, `source_quantity_periods`, `_source_period_text`, `_table_key`.

### 7.4 `backend/app/modules/conversations/services/claim_entailment_service.py`

Delete the `drafter_gap` sentence in `_DIRECT_CHECK` (line 119) and the `drafter_gap` item field. Add nothing in their place.

### 7.5 `backend/app/modules/conversations/services/message_execution_runner_service.py` (direct branches only)

1. **`_select_publication` (line 4214).** Publish every approved, supported item. Delete the dependency closure and the "needed" filter.
2. **`_publication_fulfillment` (line 4280).** Replace the leading-segment rule with the four conditions of 7.1.
3. **`_publication_rejection` (line 4512).** Delete the `complete_publication_unit` test. Keep the approval binding and scope check.

### 7.6 Tests

Removed behaviour loses its tests; every kept or new behaviour gets one. Coverage moves, it does not shrink.

| File | Change |
|---|---|
| `test_direct_answer_contract.py` | Delete `_direct_values_bound` and `mixed_tables` cases; convert calculation-consistency cases to E1 |
| `test_post_qa_contract.py` | Delete `_direct_values_bound`, `wrong_period` (step filter) and `drafter_gap` cases; update `_publication_fulfillment` cases to the 7.1 rules |
| `test_direct_draft_replay.py` | Keep; extend as below |
| Non-direct test files (7.2) | No edits |

New unit tests, in generic shapes rather than case text:
1. E1 drops only the sentence whose figure matches no user value, step value or excerpt; the rest is published.
2. An untraceable operand hides its step and leaves the drafted figure unchanged (the typo regression from 5.3).
3. A traced operand with a wrong model result is corrected and restated.
4. A supported step under a rejected sentence is published.
5. Completion: a part answered only by its second sentence is complete; a part whose key sentence was rejected and only supplementary content survives is partial with a notice; a part with an E1-dropped sentence is partial; missing coverage gives partial.
6. An omitted request adds the generic line.

Replay regression: the zero-cost replays in AC1 and AC2 become a script in the run folder, so the same recorded drafts and verdicts can be replayed against the production build.

### 7.7 Acceptance criteria (consolidated)

All must pass before the PR is ready. AC1–AC7 are local and free; AC8 needs a budget decision; AC9 follows merge.

| ID | Criterion | How measured | Pass |
|---|---|---|---|
| AC1 | Natural answers unchanged from the validated prototype | Production build replays the recorded A1, A2 and C1 verdict sets (162 runs) | Byte-identical to `GS_*`: 139/153 key results, 2 refusals, 0 code rejections |
| AC2 | Injected errors held | Replay Ainj and Cinj (24) and the recorded `G1step` step responses (6) | At most 1 of 24 text errors published; no consistent step error published; both typo cases publish the drafted correct figure |
| AC3 | Completion honesty | Unit tests 7.6 item 5, plus AC1/AC2 labels | All pass; complete/partial labels equal `GS_*` |
| AC4 | Citations | AC1 and AC2 replays | Every published claim has evidence |
| AC5 | Code reduction target | `git diff --stat` on production files | Net at most −250 lines (estimate −270); a shortfall is reported, not padded out |
| AC6 | No non-direct regression | Unit suite from the repo root, including `test_evidence_repair_service.py`, `test_operand_period_binding.py`, `test_review1_boundary_regressions.py`, `test_phase2_completion.py`, `test_answer_delivery.py`; `make eval-smoke` | Pass with no edits to those files |
| AC7 | Repository gate | `make quality`, or `scripts/check_windows.py` per AGENTS.md | Green, except the integration failure that predates this work (`test_tax_journey_subset_uses_production_diagnostics_and_cleans_up`, red since `400a4ef`), reported separately |
| AC8 | Final verifier prompt (paid; needs authorization, proposed cap $0.20) | One live verifier pass over the 54 recorded drafts and the 12 injected drafts | At least 45/51 key results, at most 2 refusals, at most 1/12 injected published, Q08 no worse than 2 of 3 |
| AC9 | Staging | v63 section 7 gates S1–S3, after deploy, on the owner's request | As defined there |

### 7.8 Scope

Inside: the direct path's post-drafting code in the three files above, their tests, and `docs/features/conversation_module.md` plus any `verification_reason` list under `docs/api/`.

Outside, unchanged by this PR:
- retrieval, evidence admission and the corpus (including the TDS credit provision);
- Q08's cross-language interpretation;
- the repair path and other non-direct modes, beyond keeping them unregressed;
- the drafting prompt and the `gap` field.

### 7.9 Implementation outcome (one PR, working tree, not committed)

One iteration was enough for the free criteria; no refinement round was needed.

| AC | Result |
|---|---|
| AC1 | Production build replays A1, A2, C1 (162 runs): answers and complete/partial labels byte-identical to the prototype `GS_*`. 0 errors, 0 cost, verifier items identical in all runs |
| AC2 | Ainj and Cinj (24): identical to `GS_*`, so at most 1 of 24 text errors published. The 6 step injections replayed from recorded verifier responses: identical to `G1step`, no consistent error published, both typo cases publish the drafted correct figure |
| AC3 | New unit tests cover the completion rules; labels equal `GS_*` |
| AC4 | Every published claim in every replay carries evidence (replays identical to prototype) |
| AC5 | Production code: +84 −349, net −265 (target at most −250) |
| AC6 | Unit suite 3,781 passed, 2 skipped (optional OCR extra); no non-direct test file edited |
| AC7 | `ruff format --check`, `ruff check`, `mypy` (523 files), architecture tests and evaluation smoke pass. Integration tests were not run: they need the explicitly configured disposable database; the pre-existing journey failure is unchanged and untested here |
| AC8 | Run live with the final verifier prompt (authorized). Natural, 54 recorded drafts: 47/51 key results, 0 refusals, 0 forbidden claims, Q08 2 of 3, complete/partial 38/16, $0.116. Injected, 12 drafts: 1/12 error published (Q04-r2, also the single leak in the replays), 0 run errors, $0.024. All thresholds met; total live spend $0.140 (harness formula), campaign total about $1.107 |
| AC9 | Staging not touched |

Deviations from the plan:
1. Missing verifier coverage keeps the old fallback instead of "partial" (7.1.4). The test harness and any malformed `settled` field would otherwise label every answer partial although all sentences are delivered and verified.
2. A segment left with no evidence is rejected with the existing `missing_citation` reason, replacing `dependency_failed` (review fix: an earlier draft added a duplicate `no_citation` code).
3. Tests removed: 11 in `test_post_qa_contract.py`, 3 cases in `test_direct_answer_contract.py` (one-table brackets became a "no single table needed" test, the years test was deleted, one parametrised case was merged); `test_direct_rejects_unsafe_claim_only` keeps its two semantic cases, and the damaged-text case was dropped from the reviewed-list test. The three shape fixtures `notation_operand`, `expression_result` and `step_under_rejected_answer` now expect the Ground Zero outcome. New tests: 2 in the direct contract file (traceable figures; untraceable-operand typo regression), 2 converted there (no single table needed; shared-result number), and 2 for completion.
4. Review fixes after the implementation: `unsupported_step_dependents` and `dropped_parts` are now saved in the public draft diagnostics (they were computed but never persisted); the unused `gaps` parsing in `parse_direct_draft` was removed (the `gap` field stays in the drafting prompt); two stale comments were corrected.
5. Accepted consequence of removing the amount binding: a segment that uses no checked step is judged by the verifier alone. A malformed step whose figure is right is now published (shapes `notation_operand`, `expression_result`) rather than refused.

## 8. Outside this plan

- **Non-direct answer paths** (structured, prose and the repair path, including `evidence_repair_service.py` at 6,643 lines) are untouched and were not exercised: all 216 natural runs used the direct contract. The largest remaining simplification would be to route every turn through direct mode and retire the repair path. That needs its own evidence on the question types that still route there:
  - keyword calculations without user figures;
  - current-authority scope;
  - an ambiguous period;
  - applicability with missing inputs;
  - reviewed-proof chunks.
- **The TDS credit** (13 of the 14 key results GZ misses) is a retrieval or corpus issue.
- **Q08 cross-language narrowing.** The verifier accepts it 2 times in 3 in every pipeline. No post-LLM rule fixes it.
- **The drafting contract's `gap` field** is no longer used by verification. Removing it changes the drafting prompt and needs a paid drafting run.

## 9. Limits of this evidence

- Coverage is 18 questions, in one legal domain, on the direct path only.
- The verifier is noisy: identical runs flip 13% of outcomes (v63 section 5.7). Three verdict sets reduce that but do not remove it.
- There are 6 step injections, one live repetition each. The harm in GA is structural, because the code rewrites the figure, but the verifier's miss is a single sample.
- The final verifier prompt was run live only on the 54 recorded drafts and the 12 injected drafts (AC8): one sample each, with the same verifier noise.
- All runs are local replays of captured staging retrieval. Staging was not touched.

## 10. Artifacts (git-ignored, `artifacts/codex-runs/ab-v63-20261219/`)

- `g_pipeline.py`: the Ground Zero prototype and its variants (`e1`, `lead`, `noverify`, `noperiod`, `arith`, `nocov`, `strict`).
- `gz_batch.sh`: the zero-cost replay batches. The budget is pinned to the spend so far, so any live call is refused.
- `gz_metrics.py` and `step_analyze.py`: scoring. `verifier_rejections.txt`: every distinct verifier rejection in the natural runs.
- `step_inject.json`: the 6 step-operand injections.
- Runs:
  - natural replays: `A_C1`, `E_A1`, `E_A2`, `G0_*`, `G1_*` (GZ), `G1_C1b`, `GL_C1`, `GP_C1`, `GA_C1`, `GC_*`;
  - no verifier: `GN`, `GN_inj`;
  - text injections: `A_Ainj`, `A_Cinj`, `E_Ainj`, `G0_Ainj`, `G0_Cinj`, `G1_Ainj`, `G1_Cinj`;
  - step injections (live verifier): `Estep`, `G1step`, `GAstep`;
  - refined completion rule (7.1), zero cost: `GS_A1`, `GS_A2`, `GS_C1`, `GS_Ainj`, `GS_Cinj`.
