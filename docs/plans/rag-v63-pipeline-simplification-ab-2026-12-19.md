# RAG v63: post-v62 regressions and a controlled A/B of the answer path (2026-12-19)

Superseded in part: section 7's plan is replaced by `rag-v63-ground-zero-2026-12-19.md`, which builds on the evidence below.

Status: investigation, isolated prototypes and plan only. No production code, configuration, index or staging state was changed. Staging was not accessed; the evidence is the owner's v62 staging QA exports plus local runs on captured staging retrieval.

Spend: $0.661 of real provider calls in this investigation (harness price table, not a provider bill). The v62 cycle cumulative is $0.931 against its $1.00 cap. No further paid run is planned.

## 1. Verdict

The concern is partly right. Two deterministic layers added after the verifier suppress correct answers far more often than they stop wrong ones:
- the post-verifier amount binding `_direct_values_bound`;
- the publication rule that hides a verified calculation step unless a published sentence uses it.

The verifier and the step recomputation `check_steps` earn their place. Removing the two layers, keeping a narrow calculation-consistency check, and dropping one verifier input gives the best result measured (arm E):

| Same 54 drafts | A (current), run 1 | A (current), run 2 | E (recommended) |
|---|---|---|---|
| Key result delivered (51 gradable) | 41 | 42 | **46** |
| Complete / partial / refused | 34 / 14 / 6 | 37 / 13 / 4 | **41 / 13 / 0** |
| Correct statements rejected by code | 8 | 8 | **0** |
| Injected material errors published (of 12) | 0 | n/a | **0** |
| Provider calls per turn | 2 (3 on follow-ups) | same | same |
| Verifier median latency | 2.80 s | 2.67 s | 2.55 s (noise) |

The net production change is a deletion of about 150 lines plus a check of about 15 lines (section 7). Not fixed by any arm, each for reasons outside this pipeline:
- Q08's legal narrowing (section 2.3);
- Q06's missing exemption rule and Q03's absent AY 2025–26 provision (corpus and cross-language recall);
- the verifier refusing to credit tax deducted at source, because no excerpt states the crediting rule (section 5.2).

## 2. The v62 staging regressions

The staging exports for Q01 and Q08 contain exactly the evidence captured in the local packets: 16/16 and 14/14 admitted chunks. The Q07 packet overlaps the staging Q07 evidence on 13 of 19 chunks, because the resolver worded the effective question differently.

### 2.1 Q01: confirmed defect, code amount binding (pre-existing, not caused by v62)

The trace shows the verifier accepted the one segment, and `_direct_values_bound` then rejected it (`rejected_draft.reasons = ["unverified_amount"]`, `verification_repair = withheld_unverified_answer`). The function has not changed since v60. The draft's wording varied this time.

A zero-cost probe against the cited table c9d7d075 rejects correct Tk 400,000 answers whenever the sentence also names another period:
- the table's own heading, "tax years 2026–27 and 2027–28";
- "AY 2026–27 (income year 2025–26)";
- "the 2025–26 threshold is not shown".

Plainer wordings pass. Probe: `artifacts/codex-runs/ab-v63-20261219/probe_q01.py`. The same check rejected correct answers 16 times in the two local runs of the current pipeline (section 5.1).

### 2.2 Q07: verifier strictness on the tax credit, then a publication rule hides the verified tax

v62 worked as designed up to verification:
- the resolver resolved the correction with AY 2026–27 (`routing_origin=resolver`);
- the period was carried, so the Tk 500,000 table was not used;
- `step_corrections=2` fired.

Then 3 of 4 items were rejected, and only a minimum-tax caveat was published. Locally, the current pipeline refused this question in 2 of 3 runs (A1) and 1 of 3 (A2). The same happened on unseen variants (V07b 57,500, V07c 150,000).

In every one of the 12 refusals of calculation questions in A1, A2 and C1, the verifier:
- rejected the remaining-payable sentence and the "tax − tax deducted at source" step, as `silence_as_rule` or `not_in_excerpts`, because no excerpt says tax deducted at source is creditable and the drafter wrote "assuming no other rebate or credit";
- supported the bracket step computing the correct tax (Tk 110,000, 67,500 or 190,000).

`_select_publication` then hid the supported step, because it shows a step only beneath a published sentence. The user received a refusal although the main computation was verified. When the drafter phrased the credit as a condition ("If the BDT 25,000 … is creditable"), the same verifier accepted Tk 85,000.

Classification:
- Hiding verified steps: confirmed defect (publication rule).
- The credit rejection: corpus or retrieval limitation (the crediting provision is not in the evidence) plus phrasing variance. It is not a code defect.

### 2.3 Q08: model translation accepted by the verifier (not a pipeline mechanism)

The corpus text of section 166(1)(ঙ) reads "ধারা ২৬১ অনুসারে করদাতা হিসাবে নিবন্ধনযোগ্য কোনো ব্যক্তি" ("a person registrable as a taxpayer under section 261"). Section 261 itself is not in the evidence. The drafter renders the term as "required to register", and the verifier accepts it as faithful translation.

This happened in every arm (published in 2–3 of 3 runs each). The "complete" label is mechanically correct given that acceptance: the leading segment was published and the verifier settled the parts.

Classification: model variability in translation, plus missing section 261 evidence (deferred item 8, cross-language recall). No change to these mechanisms affects it.

### 2.4 Other v62 checks (from the staging exports)

- `checking_source_versions` fell from 1.68–2.18 s to 0.51–1.13 s on the five questions that paid it in v60 (Q01, Q03–Q06). That is 1.0–1.2 s less, meeting the expected about 1 s fall; about 0.5 s remains outside the neighbour lookup.
- Q02, Q04, Q05 and Q09 did not regress. Q10's omission of section 22 and Q06's missing formula are unchanged from v60.

## 3. Method

- **Evidence:** frozen staging retrieval packets (build `d16fddaa`, configuration hash `0cfd31b9…`), with the real drafter, verifier and resolver (OpenAI gpt-6-luna), local `ape_test` temp tables, and one case per process loop. Harness: `run_ab.py`, derived from the v62 `run_v62.py`.
- **Questions, 18 cases × 3 repetitions:**
  - the 10 staging questions (Q07 as a correction after the v62 Q06 answer);
  - 8 unseen variants over the same evidence (V01, V04, V05, V07b, V07c, V08, V09, V10): a Bangla threshold question, a 60-year-old filer, a Bangla calculation of Tk 620,000, a standalone calculation, a second correction with other amounts, a non-resident filer, a one-person-company capital question, and a land sale by implied authority.
- **Paired design:**
  - Arm A drafted each case live. Every other arm replayed A's exact draft and resolver replies, so the drafting prompt was identical (checked byte for byte) and arms differ only after drafting.
  - Arms B and C called the verifier live.
  - Arms D and E change only what is published after the verifier, so they replayed C's recorded verdicts at zero cost. That replay reproduced C exactly (54/54 identical items and outcomes).
- **Noise control:** A2 re-verifies A1's drafts with the unchanged pipeline. Re-verification alone flips the outcome in 7 of 54 runs (13%) and the key result in 3. Differences smaller than that are not attributed to a mechanism.
- **Incorrect acceptance:** 12 single-edit material errors were injected into real drafts and verified live under A and C (D and E replayed C's verdicts):
  - wrong threshold category (Tk 450,000);
  - wrong-period zero band (Tk 500,000);
  - wrong result against a checked step (70,000, 95,000, 33,000 and 27,500);
  - wrong deadline (24 months);
  - wrong age threshold (60);
  - reversed yes/no (V08, V10);
  - wrong director count;
  - wrong capital floor (Tk 10 lakh).
- **Grading:**
  - Key results are checked with a regex over digit-folded text: the required figure or yes/no.
  - Forbidden figures are listed for Q07 and Q01.
  - Every disagreement between arms and every code-check rejection was read manually.

## 4. Arms

| Arm | Change from current (A) |
|---|---|
| B | B1 amount check reduced to literal presence; B2 no `drafter_gap`; B3 steps verified inline with their sentence (no step items, no step-verdict cascade) |
| C | C1 no post-verifier amount binding; C2 no `drafter_gap`; C3 the verifier's drafter_gap sentence replaced by "A condition or assumption the item itself states (if, unless, assuming) is not a rule and not an error; nor is taking the user's stated facts as given." |
| D | C + D1: `_select_publication` no longer hides a supported step whose sentence was rejected (an item still needs every step it uses) |
| E | D + E1: a narrow code check on sentences that use checked steps only. Each money figure must be the user's, a step's result or operand, or appear in the cited excerpts |

All arms keep:
- the drafting prompt;
- `check_steps` (recomputation, operand attestation and operand period);
- restatement of corrected results;
- the verifier call;
- the authority checks;
- the part-completion labels;
- withholding when nothing is supported.

## 5. Results by mechanism

| Arm (54 runs, same drafts) | Key | Complete | Partial | Refused | Rejected items | of which by code | Q08 narrowing published | Injected errors published |
|---|---|---|---|---|---|---|---|---|
| A1 current | 41/51 | 34 | 14 | 6 | 25 | 8 | 2/3 | 0/12 |
| A2 current, re-verified | 42/51 | 37 | 13 | 4 | 21 | 8 | 3/3 | n/a |
| B | 41/51 | 32 | 17 | 5 | 19 | 5 | 2/3 | not run |
| C | 46/51 | 41 | 9 | 4 | 12 | 0 | 2/3 | 1/12 |
| D | 46/51 | 41 | 13 | 0 | 12 | 0 | 2/3 | 1/12 |
| E | 46/51 | 41 | 13 | 0 | 12 | 0 | 2/3 | **0/12** |

No arm published a forbidden figure in the natural runs, and no arm published an uncited claim.

### 5.1 Post-verifier amount binding (`_direct_values_bound`): remove, keep only E1

- **Natural runs:** all 16 code rejections in A1 and A2 were correct statements. Under B's literal check all 5 were too. The causes:
  - amounts the source spells in words (Tk 25 lakh / 5 crore; 6% per annum);
  - a second period in the sentence;
  - the user's own gross income;
  - a correct derived figure (Tk 22,000).
- Each run lost a key result in V09 ×3 and V05 ×2 in both A runs, and completeness in V01, plus staging Q01. There were zero true catches.
- **Injected errors:** the binding caught one error that A's verifier missed: the age threshold changed to 60. It also covers a sentence whose figure contradicts a checked step (V07b "BDT 27,500" against step 57,500), which C's verifier passed.
- **Verdict:** its value is in calculation sentences. E1 keeps that part with about 15 lines and no period, kind, duration or number-spelling logic. On the natural runs E1 rejected nothing; on the injected set it caught V07b. Removing the rest restores five key results that both current runs lost, beyond the noise floor.

### 5.2 Step publication filter: remove (D1)

- This is the deterministic cause of every calculation refusal in the experiment.
- With D1, the 4 refusals in C become partial answers that publish the verified bracket calculation with its citation. The remaining-payable part is listed as not confirmed. This was measured by deterministic replay, so it is not verifier noise.
- No injected error was published because of D1. It only shows steps the verifier and `check_steps` both passed.
- The underlying credit rejection remains (section 2.2). It is honest given the evidence and is reported as a partial, not a refusal.

### 5.3 `drafter_gap` sent to the verifier: remove

- The verifier rejections without it are 14 (B) and 12 (C), against 13–17 with it (A1, A2): within noise.
- Q08 narrowing acceptance is unchanged in all arms.
- It adds a private input and a prompt rule with no measurable benefit.

### 5.4 Verifier sentence on stated assumptions (C3): neutral

It did not change the credit rejections: the Q07, V07b and V07c refusals are the same in A and C. It replaces the removed drafter_gap sentence, so the prompt does not grow. It is kept only because the tested configuration includes it; dropping it too is a valid simplification that would need one confirming verifier pass.

### 5.5 Verifying steps inline (B3): not recommended

Arm B matched A within noise (41/51, 5 refusals) and is a larger code change. The current step items and dependency closure stay.

### 5.6 `check_steps` and restatement: keep

- In 28 drafted steps, `check_steps` rejected none.
- It corrected one draft's wrong figures: 90,000 to 110,000, and 65,000 to 85,000 (Q07 r2). Staging Q07 also fired 2 corrections.
- No wrong arithmetic reached the user in any arm.

### 5.7 The verifier: keep. It is both the main gate and the main source of noise.

- It caught 11 of 12 injected errors per pass.
- It is the only judge of prose.
- It flips 13% of outcomes on re-verification of the same draft.
- Its remaining false rejections are wording-sensitive:
  - the credit;
  - a correct "18 months" statement rejected as `legal_effect` once;
  - two correct statements about what the excerpts do not establish (Q06).
- These are model variability. No further prompt rule is proposed: C3 showed that one did not move them.

### 5.8 Latency, cost and citations

- No arm adds or removes a provider call.
- Verifier medians of 2.55–2.80 s are within noise. The drafting median is 4.0 s, and the local turn median is 6.7 s on frozen retrieval.
- Local cost is about $0.005 per turn at harness prices, unchanged.
- The deterministic checks run in milliseconds.
- Citation handling is unchanged: every published claim is cited in every arm.

## 6. Do the safeguards help?

| Mechanism | Stops wrong answers? | Suppresses correct answers? | Keep? |
|---|---|---|---|
| Verifier (one call) | Yes, 11/12 injected per pass | Sometimes (wording, credit) | Yes |
| `check_steps` + restatement | Yes (wrong arithmetic corrected) | No (0/28 steps) | Yes |
| Amount binding on calculation sentences (E1) | Yes (contradicting figure) | No (0 in natural runs) | Yes, narrowed |
| Amount binding on prose (period, kind, duration, spelling) | Once, for an age threshold the verifier missed in one pass | Yes: 16/16 code rejections were false | No |
| Hiding verified steps without a published sentence | No | Yes: every calculation refusal | No |
| `drafter_gap` to verifier | No measurable effect | No measurable effect | No |
| Inline step verification (B3) | n/a | n/a | Not adopted |

Accepted residual risk: the prose amount check no longer backs up the verifier. In this sample, that loses one catch: an age threshold the verifier missed in one of two passes.

## 7. Minimal implementation plan (needs approval)

These are all deletions or narrowings in two files plus their tests and docs. There is no new LLM call, configuration, prompt rule or reindex.

1. **`grounding_service._map_direct`.** Replace the `_direct_values_bound` call with a check that runs only when the segment uses checked steps (E1). Delete these, which are only used here:
   - `_direct_values_bound` (105 lines);
   - `direct_quantity_occurrences` (31);
   - `_user_money` (8);
   - `_SIGNED_AMOUNT`.

   Keep `_period_clause` and `source_quantity_periods`, which `check_steps` uses.
2. **Stop sending `drafter_gap`.** Remove it from `_map_direct` and `ClaimEntailmentService.verify_direct`. Replace the verifier prompt's drafter_gap sentence with the C3 sentence, as tested.
3. **`message_execution_runner_service._select_publication`** (direct drafts). Delete the filter that shows a step only beneath a published sentence (3 lines). An item still needs every step it uses.
4. **Tests.** Update the 39 test references to `_direct_values_bound` and `drafter_gap`. Add one unit test per behaviour below.
5. **Docs.** Update `docs/features/conversation_module.md` (verification and publication).

### Acceptance criteria

| ID | Type | Criterion |
|---|---|---|
| I1 | Gate, unit | The four Q01 probe wordings and V09's "Tk 25 lakh … Tk 5 crore" publish. A sentence stating "BDT 27,500" against a checked 57,500 is rejected. A supported step whose sentence was rejected is published with a partial label. Every other existing test passes or is updated with a stated reason. |
| I2 | Gate, offline replay, zero cost | Replaying this campaign's recorded drafts and verdicts (`C1` natural, `Cinj` injected) through the implemented code gives the E results: 0 refusals, 46/51 key results, 41 complete, 0 code rejections in natural runs, and 0 of 12 injected errors published. |
| I3 | Gate, deterministic | Net production code removed ≥ 120 lines. No provider call added. Calls per turn unchanged. |
| I4 | Gate | `make quality` green, or the Windows adapter equivalent. Note that CI is currently red on main because of the integration test `test_rag_journey_smoke` (`evidence_gate.sufficient`), failing since `400a4ef`. That needs its own fix before CI can be a gate. |
| S1 | Gate, owner-run staging QA | Q01 complete. Q07 not refused: Tk 85,000 published, or a partial publishing the verified Tk 110,000 computation. No published figure contradicts a checked step. |
| S2 | Gate | Q02, Q04, Q05 and Q09 keep their v62 outcome. Q03, Q06, Q08 and Q10 no worse than v62. |
| S3 | Objective | Median latency no worse than v62 (10.36 s) beyond provider variance. Per-stage split reported. |

## 8. Limits of this evidence

- **Sample:** three repetitions per case, and a 13% verifier noise floor. Only differences that are deterministic (D1, E1 and the code rejections) or larger than A1–A2 are attributed.
- **Q07 evidence:** 13 of 19 staging chunks.
- **Variants:** they reuse the original question's retrieval. They test wording, not retrieval.
- **Recovery:** frozen retrieval returns nothing for recovery lookups, so repair and recovery paths were not exercised. The non-direct generation modes were not evaluated.
- **Injected errors:** synthetic single edits, 12 cases. The miss rate of 1 in 12 per verifier pass is a rough estimate.
- **Replayed arms:** D and E were measured on C's recorded verdicts. E's exact configuration has not had its own live verifier pass; I2 confirms its logic, and staging QA confirms it live.
- **Spend:** costs use the harness price table, not a provider bill.

## 9. Artifacts (git-ignored)

Everything is under `artifacts/codex-runs/ab-v63-20261219/`:
- **Harness and arms:** `run_ab.py`, `cases.json`, and `b_pipeline.py` through `e_pipeline.py`.
- **Error injection:** `inject.json`.
- **Analysis:** `analyze.py`, `percase.py` and `final_metrics.py`.
- **Runs:** `runs/{A1,A2,B1,C1,Crp,Drp,Erp,Ainj,Cinj,Dinj,Einj}`.

Staging exports are in `stage-v62-20261219/`. Captured packets are in `stage-v60-20261219/analysis/packets_v62/`.
