# v67 plan: final review and fix guide

Date: 2026-12-22. Code reviewed: `main` at `61c8b04`. Staging: project revision 20. **Step 1 and the code part of step 2 are implemented locally (uncommitted, prompt `v66`). Both QA rounds are done (sections 3a and 3b).** Not done: the staging deploy, the step 2 project settings and the ten-question rerun. Step 3 is not started. Evidence and test history are in the [investigation report](rag-v67-retrieval-evidence-journey-investigation-2026-12-22.md). Where the two differ, this plan is newer.

## 1. Plan in brief

| Order | Change | Type | Gate before shipping |
|---|---|---|---|
| 1 | Code computes and shows its working. It no longer edits or removes the model's sentences. | Deletion only | Done |
| 2 | Search just deep enough to reach section 261 | One raised limit (done), then project settings | Staging rerun |
| 3 | Heading fix and reindex | **Conditional** | Only if a benefit is shown |

No new layer, validator, verifier call, retry or recovery step.

## 2. Arithmetic: one ownership rule

**At `61c8b04` code does three jobs:** it recalculates formula lines, rewrites figures inside the model's sentences, and deletes sentences after the verifier approved them. The last two are interference.

**Rule after the change:**

| Who | Owns |
|---|---|
| Model | The wording and the figures in its sentences |
| Code | The recalculated working line, built only from figures traced to the user or the evidence |
| Verifier | Whether each sentence and each line is supported and consistent |

**Why this is better than a minimum/maximum rule.** The earlier draft of this guide hid mismatched `minimum` and `maximum` steps. That rule is dropped. In both broken Q06 answers the verifier had already rejected the wrong working lines by itself. The damage came only from code copying the wrong value into correct sentences. Removing the copying fixes this for every operation. It also removes the failure seen in v63, where code "corrected" a right answer to a wrong BDT 50,750.

**Evidence, from 178 saved local answers (replayed free, baseline reproduced 178 of 178):**

- The figure check removed a sentence in 6 answers. All 6 sentences were correct.
- Rewriting changed 7 answers: 4 fixed, 1 half fixed, 2 broken.
- Without both, no working line is lost and no saved label gets worse.
- **Not known:** what the verifier says about the 4 sentences that rewriting used to fix. Their working lines stay correct. This is what the comparative QA decides.

### Changes

All in [`grounding_service.py`](../../backend/app/modules/conversations/grounding_service.py#L757) unless named.

1. Delete `_calculation_figures_bound` and its branch in `map_claims`, plus `dropped_parts` ([answer_draft.py:348](../../backend/app/modules/conversations/answer_draft.py#L348), [message_execution_runner_service.py:2832](../../backend/app/modules/conversations/services/message_execution_runner_service.py#L2832)).
2. Delete `_restate_corrected`, its call and the `step_corrections` counter ([answer_draft.py:342](../../backend/app/modules/conversations/answer_draft.py#L342)).
3. Leave the verifier prompt as it is. A reworded sentence was tried and removed (section 3a). The grounded prompt version is bumped to mark the behaviour change.

**Keep the step-link recovery** (the block that finds a step a sentence used but did not cite). It looks like more arithmetic interference, but it is not. Without it, saved answers drop from 233 working lines to 62, and 69 of 178 answers lose at least one. `corrected_from` stays because this block reads it.

**Tests and docs:** remove the figure-check test and the `dropped_parts` assertions. In the `wrong_arithmetic` journey case, the model's sentence now stays as written and the verifier's verdict decides. Keep the `unverified_amount` value for stored messages. Update `docs/features/conversation_module.md`.

**Local result (2026-12-22):** 1,839 unit and architecture tests pass (2 skipped); format, lint, types and the migration graph pass. Integration tests did not run (no disposable database). Offline replay: 168 of 178 answers identical, 233 working lines before and after, no worse label. Of the 10 that differ, 6 get their correct sentence back and 4 have restored wording that the saved verdicts cannot judge.

## 3. Comparative QA for step 1

Use the existing harness: the frozen packets, `sim_full.py` in `artifacts/codex-runs/retrieval-v67/paid/`, and `app.cli.frozen_journey`. **Hold the draft constant and vary only the code and verifier**, so differences come from the change and not from drafting.

| Set | What | Purpose |
|---|---|---|
| Formula drafts | 97 saved drafts, one new verifier call each | Overall effect |
| Disagreements | The 9 drafts where code and model differ, 5 calls each | The risky cases |
| Injected wrong figures | The v63 cases in `ab-v63-20261219/inject.json` and `step_inject.json`, both arms | Does the verifier still catch errors, including BDT 27,500? |
| Unseen variants | V01, V04, V05, V07b, V07c, V08, V09, V10 from `ab-v63-20261219/cases.json` | Rewordings not used in v67 tuning |
| Cross-domain | H2, H4–H9 from `chunking-v60/qa_set.json`: refunds, company law, partnership, contract law | No harm outside income tax. Needs one retrieval capture each |

For the last two sets, draft once and verify twice. Older injected cases may need their replacements re-applied to current drafts.

**Budget:** keep the established hard cap of $0.50 for the first three sets (estimated $0.45) and ask before the run. The last two sets are estimated at $0.20 and need their own approval. Count actual spend with the guard already in `replay_instr2.py`.

**Pass if, against the current code:**
- wrong figures delivered are no more frequent, natural or injected
- no correct sentence is removed or altered by code
- correct working lines still appear
- unseen and cross-domain answers are no worse

**If it fails** only because wrong figures in sentences get through: ship the figure-check deletion alone and keep the rewriting. Do not add a rule in its place. **Rollback:** revert the commit. No data changes.

## 3a. First round result (2026-12-22)

218 paid verifier calls on saved drafts, $0.455 of the $0.50 cap. Old code (`61c8b04`) and new code saw the same drafts.

| Pass condition | Result |
|---|---|
| Wrong figures delivered no more often | **Met.** Natural: 2 wrong sentences before, 1 after. Planted in a sentence: 21% before, 23% after (13 cases, averaged per case) |
| No correct sentence removed or altered by code | **Met**, by construction |
| Correct working lines still appear | **Met.** 233 before, 231 after; the difference is verifier verdicts |
| Unseen and cross-domain no worse | **Not run** |

- **Formula drafts (97):** published sentences 271 → 273, complete answers 68 → 77. Part of this is noise: on 84 drafts where the verifier saw identical text, 12 became complete and 8 became partial.
- **Sentences that rewriting used to fix (7 drafts, 5 runs each):** the model's wrong figure was never published. The sentence is now dropped instead. The correct figure often survives only as a working line, sometimes not at all, and the answer is often partial.
- **Meaning errors (6) and wrong step inputs (3):** all stopped, before and after. The correct answer survived both mistyped-input cases, with one verifier rejection of a correct sentence.
- **A reworded verifier sentence showed no measurable benefit** and has been removed. It asked the verifier to check that figures in the text agree with the steps. In the 4 of 13 cases where a planted figure often got through, it was approved 11 times of 16 with the old wording and 11 of 16 with the new one. The old figure check did not catch these four either.

**Limits:** only Q05, Q06 and Q07 have formula drafts. The planted errors are hand-made, and the older v63 injections were re-applied to current drafts. Repeats covered the 7 rewritten drafts, not all 9 disagreements. Runner and outputs: `artifacts/codex-runs/retrieval-v67/step1/`.

## 3b. Second round: unseen questions and search depth (2026-12-22)

25 questions: the ten staging questions, 8 unseen rewordings and 7 cross-domain questions. Each was retrieved from staging (read-only) at today's settings and at 140/150 with passage scoring off, then drafted and verified locally with the new code. 152 model calls ($0.39) and 176 rerank units (about $0.35 to $0.44).

| Check | Today (80/100) | Deeper (140/150) |
|---|---|---|
| Complete answers, one run each | 21 of 25 | 22 of 25 |
| Q08: section 261 passage supplied | No | Yes, fifth place |
| Q08: states the registration rule, 3 runs | 0 of 3 | 3 of 3 |
| H2 (late refund): states the officials' misconduct, 3 runs | 0 of 3, partial | 3 of 3, complete |
| Q06: complete with all figures, 4 runs | 4 of 4 | 4 of 4 |
| H6 (company voting): complete, 4 runs | 4 of 4 | 1 of 4 |
| Rerank units per question | 2.8 | 4.2 |

- **Calculation figures** were correct in the published answers at both depths.
- **H6 is not a search loss.** The model received the same 17 passages; the deeper run only lacked one unrelated passage. Where its drafts stated the show-of-hands count, they attributed it to section 85(2), and the verifier rejected it. Complete answers at today's depth make the same attribution and were approved, although that section does not mention a show of hands (Schedule 1, regulation 61 does). This is verifier leniency, not something either change causes.
- **Cited passages:** two passages cited by complete answers at today's depth were not retrieved by the deeper search (section 262 on cancelling registration, for Q08; a worked example, for V07c). The strict condition in section 4 is therefore not met. Both answers stayed complete and correct without them.
- **Old code on the same drafts:** 18 had formulas and 2 differ. In both, the model miscalculated in a sentence. The old code would have rewritten it; the new code drops it and shows the correct working line.
- **Cost:** about $0.003 more reranking per question. Reranker time did not rise. Database time for the deeper search was not measured.
- **Limits:** mostly one run per question. V07b and V07c ran as standalone questions, without their original history. The answers were drafted locally, not on staging.

## 4. Step 2: smallest effective search depth

Section 261 ranks 125 to 128 in the meaning-based search, which stops at 80. Because that search has 124 or more candidates ahead of it, the current rerank window of 100 cannot reach it at any depth.

| Project setting | Now | New | Reason |
|---|---|---|---|
| `semantic_candidate_top_k` | 80 | 140 | Covers ranks 125–128 with some margin |
| `rerank_candidate_window` | 100 | 150 | Section 261 falls at about position 125–143 after merging |
| `passage_scoring_enabled` | on | off | Changed no evidence in 30 saved searches. Saves about 0.4 s |

**Code:** raise only the allowed maximum of the rerank window from 100 to 200: [config.py:570](../../backend/app/core/config.py#L570), [project_ai.py:84 and :211](../../backend/app/platform/config/project_ai.py#L84), [ProjectAISettingsFields.tsx:327](../../frontend/src/features/projects/ProjectAISettingsFields.tsx#L327), then regenerate API types. Defaults stay the same, so other projects are unaffected.

The limit change is made locally. 140 and 150 have been run (section 3b) and reach section 261.

Remaining, each needing approval:
1. Deploy the code.
2. Apply the three settings as one staging revision. The window of 150 needs the deployed limit.
3. Rerun the ten questions. Pass if Q08 states the section 261 rule and no complete answer gets worse.

Q08's conclusion still needs a person to read section 166(1)(e) against section 261(1)(d). **Rollback:** restore revision 20 by copy.

## 5. Step 3: headings and reindex, only if justified

Labels such as "Example 28" run on over unrelated chunks. The defect is real; its effect on answers is small so far.

**Start only if** wrong source names still appear in the QA after steps 1 and 2.

**Then:** try one rule, a label row without a title stays ordinary text ([`_scan`](../../backend/app/modules/knowledge/services/chunking/structure_inference.py#L247)). Build a candidate index (about $0.10–0.15). **Activate only if** it shows a gain (correct source names, or better evidence) and the 21-question evidence set is no worse than 32 of 33 groups. Compare the Companies Act schedules, where bare labels are real headings. Otherwise drop the idea. If an index is rebuilt, run `ANALYZE` on the two search tables afterwards.

## 6. Deferred

- Removing translation, passage scoring and result-cap code. These are platform-wide and can wait.
- The per-section cap. Its effect was one passage in ten questions.
- **Q03:** add the missing AY 2025–26 source when available. This is content, not code.
- **Q09:** the sometimes-missing three-director exception. Watch it in QA.

**Do not** add validators, operation-specific rules, thresholds, retries, stop-word lists or question-specific fixes, try more drafting sentences, or lower the 0.4 evidence threshold.

## 7. What was and was not checked

- **Checked offline, free, before implementation:** the code at `61c8b04`, 178 saved answers under three designs, saved verifier verdicts and saved searches.
- **Checked locally after both changes:** format, lint, types, migration graph, 1,839 unit and architecture tests (2 skipped), 2 evaluation smoke tests, and frontend format, lint, types and 148 tests.
- **Not checked:** integration tests (no disposable database), the Docker build, the heading rule, other projects and the deployed behaviour.
- **Not changed:** staging, index and corpus. Product code has the uncommitted step 1 and step 2 changes.
