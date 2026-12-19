# RAG v62: answer accuracy and latency investigation and plan (2026-12-19)

Investigation of the v60 end-to-end staging QA report
(`artifacts/codex-runs/stage-v60-20261219/report.md`, active build `d16fddaa`, configuration
`0cfd31b9`, chunker 3.5.0, rerank window 60). Investigation and planning only. No product code,
configuration, index or deployment was changed.

## 1. Evidence used

| Class | What | Where |
|---|---|---|
| Staging, read-only | Exports of the 10 QA turns (v60) and the v59 baseline. Read-only DB probes, each asserting `transaction_read_only = on`: admitted and cited chunk text and metadata, resolver history (61 attempts, 2026-09-05 to 2026-12-18), `EXPLAIN ANALYZE` of the neighbour lookup, table statistics. Exact dense ranks over all 2,206 chunks of the build. | `analysis/ids.json`, `chunks.json`, `history.json`, `rfail.raw`, `timing.raw`, `explain.raw`, `stats.raw`, `q06_rank.raw`, `q08_rank.raw` |
| Local, real providers | Retrieval captured against staging (`cap_*.raw`, overlap with live admitted context 13/13, 14/15, 14/14, 20/20). Retrieval is replayed from the packets and mocked. Drafting, verification and the resolver ran live against real providers, 3 runs per case, 15 runs in all. | `analysis/packets_v62/`, `runs_v62/v62a…v62e/`, `runs_v62.log` |
| Offline, zero cost | Strict-schema validation of saved resolver output. A simulation of the completion rule on the 15 saved drafts and verdicts. Code reading. | this document |

Paid spend for this investigation was about $0.13 against a self-set cap of $0.50.
- $0.05: upper estimate for the capture.
- $0.077: drafter, verifier and resolver calls.
- About $0.003: one rerank unit plus query embeddings.

Paths are relative to `artifacts/codex-runs/stage-v60-20261219/`.

## 2. Verdicts, with challenges to the QA report

| Case | QA verdict | Root cause established | Classification |
|---|---|---|---|
| Q07 | Incorrect: wrong AY table, verified | (1) The resolver timed out, so the fallback dropped Q06's AY 2026–27. (2) Without a requested period, `_coherent_units` cannot reject the AY 2030–31 table T4 #31 (Tk 500,000 zero band), whose own year line was cut from its table context at indexing. (3) The drafter and verifier saw the filename "…2026-27.pdf" and "অর্থ আইন, ২০২৬" and accepted the table as AY 2026–27. | **Confirmed defect** in fallback scope carry. A pre-existing chunking context gap makes it worse; it is not a 3.5.0 regression. |
| Q07 (secondary) | — | 2 of 6 reruns with the AY carried refused even though the evidence was correct. In one, the model's step arithmetic was wrong (105,000 instead of 110,000), so `check_steps` discarded it. In the other, the verifier rejected a correct 85,000 segment that also carried an assumption caveat (`not_in_excerpts`). | **Confirmed defect** (arithmetic collapse) plus model variability (caveat rejection) |
| Q08 | Partial: s.261 trigger missing; falsely complete | s.261 (T1 #337) was never retrieved: dense rank 128 for the English question, 9 for a Bangla paraphrase. The live "complete" label comes from `_publication_fulfillment` crediting a part whose leading answer segment was rejected. Local reruns labelled it partial 3/3. | Cross-lingual **retrieval limitation**. The label is a **weak rule exposed by model variability**. |
| Q06 | Partial: exemption evidence missing | The one-third / Tk 500,000 rule is in about 11 chunks. For the English question the best dense ranks are 55, 64, 65 and 94. The fused window kept dense-only candidates only to rank 33, so none reached the reranker. A Bangla query ranks them 1, 8, 9 and 28; once included, rerank scores them 0.87–0.93. | Cross-lingual **retrieval limitation**, not lost at a later stage |
| Q10 | Partial: opening contradicts the knowledge rule; s.22 omitted | s.22 is in context at rank 1, inside chunk #9 (ss. 20–23), yet it was omitted in 3 of 3 reruns and in the live answer. The opening dropped the third-party-knowledge condition in 2 of 3 reruns; the verifier accepted every claim each time (`omitted: false`). Emergency authority and the knowledge rule were present 3/3. | **Model variability** (drafting completeness and opening condition). No code defect. |
| Q03 | Partial | AY 2025–26 Tk 350,000 is absent from the corpus (confirmed earlier, H5). | **Corpus limitation** |

Challenges to the report:
1. "Structural context empty" for Q07 is a pre-existing truncation of table context: only 4 preceding lines are kept, and the year line "১.৩ … ২০৩০-২০৩১" was the 5th. The same gap exists in base chunking (#30). It is not caused by 3.5.0.
2. Q08 improved at retrieval: chunk #207 now holds all of s.166 including (ঙ). Only the label and the missing s.261 remain.
3. Q07 is not best explained as "verification passed a wrong table". The verifier is never shown the period scope of a chunk. The root fix belongs at scope carry, before any verifier change.
4. The report treats the median rise from 10.71 s to 13.78 s as a regression. Most of it is provider-side variance plus one resolver timeout (section 3). One database query is a real, fixable bottleneck.

## 3. Root causes in detail

### 3.1 Resolver fallback drops the conversation's period (Q07)

- Staging history (61 attempts):
  - 33 resolved and 4 standalone;
  - 22 fallbacks (36%): 14 timeouts (13 of them in September), 3 `schema_mismatch`, 4 `mutated_effective_question`, 2 `value_not_in_reference`, 1 `excerpt_not_in_message`.
  - December: 7 of 13 attempts fell back.
- Successful latency: p50 6.2 s, p90 8.1 s, max 9.97 s. The 10 s timeout sits at the tail, so raising it would only add tail latency.
- One `schema_mismatch` reproduced locally (Q07nat-r2):
  - The raw output was a correct correction resolution with AY 2026–27 bound from Q06.
  - It was rejected because `new_factual_facets` was non-empty on a `correction` (`TurnResolution.validate_outcome_shape`, `turn_resolution.py:917`).
  - That field is irrelevant to a correction, yet the whole resolution was discarded.
- In any fallback, `fallback_resolution` (`turn_resolution.py:1945`) produces a standalone scope with no requested periods.
  - `linked_scenario` (`turn_resolver.py:262`) does not run for timeouts.
  - It also needs money amounts shared with the previous user turn, which Q07 does not have.
- Without `requested_periods`:
  - `_coherent_units` (`grounded_context.py`) has no target to reject period-disjoint tables;
  - `carry_cited` does not re-search the previous answer's citations.
- Proof from the reruns: with the period carried (Q07res and Q07nat resolved), T4 #31 was retrieved but not admitted to context in 5 of 5 runs. Without it (Q07live), #31 was the winning chunk in 3 of 3.

### 3.2 Step arithmetic errors collapse correct answers (Q07; earlier v59 Q06)

- `check_steps` (`grounding_service.py:4806`) recomputes every step from attested operands and bands. When the model's figure differs it raises `arithmetic_mismatch` (line 4932).
- That step and every dependent step then fail. Segments citing them fail (`unverified_amount` or `dependency_failed`), and a single-part calculation becomes an `insufficient_evidence` refusal.
- The code already holds the correct value from verified inputs. The failure discards the right answer because the model's transcription was wrong.
- Seen in v59 Q06 (190,000), v60 Q07res-r2 (105,000 vs 110,000), and once among the three Q07live reruns.

### 3.3 Completion credited without the direct answer (Q08 label)

- `_publication_fulfillment` (`message_execution_runner_service.py:4280`) credits a part when any of its segments is published and the verifier lists the part as `settled`.
- The drafting contract (`DIRECT_ANSWER` rule 2) makes a part's first segment its direct answer. In live Q08 that segment was rejected, and the remaining "A return is also required…" segment carried the part to "complete".
- Simulation on the 15 saved reruns: requiring the leading segment changes no label (none of them was a false complete). The rule is narrow.

Q08's rejected leading segment, assessed apart from the missing s.261. The live rejected text was not persisted (the diagnostics payload has expired), so this uses the 3 local reruns. Their context matches the live admitted context 14/14 and contains all of s.166 (E2).

| Run | Leading segment of part 0 | Verifier | Correct? |
|---|---|---|---|
| r1 | "Not established by the cited provisions alone. s.166(1)(ঙ) requires a return from a person required to register under s.261; it does not say that holding an e-TIN creates that requirement." | supported; part not `settled` | Yes. s.166 alone cannot decide the e-TIN question. |
| r2 | Same conclusion, worded differently | supported; part not `settled` | Yes |
| r3 | "Yes, if the e-TIN reflects registration as a taxpayer under section 261…" | rejected, `legal_effect` | The rejection is correct. (ঙ) covers a person *required to register* (নিবন্ধনযোগ্য), not anyone who holds registration, so the "Yes, if" changed the legal condition. The remaining "Section 166(1) **also** requires…" segment matches the live published opening almost word for word. |

Conclusion:
- With s.166 alone, the right answer to part 0 is "not established; it depends on whether the person is required to register under s.261". The drafter gives that answer in 2 of 3 runs.
- The live rejection is the r3 pattern: drafting variance turned the reference into a condition, and the verifier rightly refused it.
- No verifier or drafting defect is shown. The only defect is that the remaining "also" segment carried the part to "complete" (item 3 below).
- Retrieving s.261 would let part 0 be answered rather than left partial. That is deferred item 8 and does not affect this conclusion.

### 3.4 Cross-lingual recall (Q06, Q08)

- The statutes are Bangla. English questions get no useful lexical hits, so their candidates are effectively dense-only, and the key provisions rank 55–128.
- A dense-only quota would not help: even an all-dense window of 60 reaches only one Q06 target and no Q08 target.
- The only levers proven here are a Bangla query (ranks 1–28) or better cross-lingual embeddings, which needs a reindex.
- The existing query translation feature adds an LLM call and needs a model override, since the default model is deprecated. The earlier campaign rejected it on the old build.

### 3.5 Table context and statute-year scope facts (Q07 at indexing; needs reindex)

- `structure_helpers.py:194`: the preceding window keeps at most 4 OCR lines, so period headings above longer preambles are lost.
- `scope_facts.extract_scope_facts` reads "অর্থ আইন, ২০২৬" as the period 2026. `structural_provenance.py:152` then sets `applicable_period_candidate = "2026"` on an AY 2030–31 table.
- `governing_periods`: #31 → ∅, #25 → {2027–28} only ("২০২৬-২০২৭ এবং" was lost).

### 3.6 Latency (v59 10.71 s → v60 13.78 s median)

Per-stage change summed over the 10 cases: +27.4 s; the median per-case change was +2.7 s.

| Stage | Δ | Cause | Actionable |
|---|---|---|---|
| Claim verification | +10.3 s | Provider throughput on Q01/Q05/Q06/Q09 (13→35 and 9→28 ms per output token with equal or fewer tokens); more claims on Q08 and Q10 | No (provider). Fewer claims follow from item 7 only. |
| Checking source versions | +5.7 s | `preceding_indexed_ids`: 0.93–1.13 s per call measured on staging, 3 cases × 3 repetitions. The exact recall after it takes 0.09–0.26 s. | **Yes** |
| Answer generation | +4.6 s | Evidence median about 9.5k vs 8.7k tokens, plus provider variance | No |
| Retrieval | +4.2 s | Rerank of 60 instead of 40, keyword DB variance | No (accepted in v61) |
| Resolver (Q07) | +2.5 s | Timeout at 10 s (the tail) | Indirectly: fewer fallbacks |

The neighbour query plan, from staging `EXPLAIN ANALYZE`:
- The planner estimates 1 row for `index_build_id = d16fddaa` but gets 2,206, because `chunk_keyword_index` was last analysed on 2026-09-13, before this build existed.
- So it drives from every indexed chunk of the build: a nested loop over document versions, 1.66M buffer hits, 920 ms. It should drive from the ≤24 anchor ids.
- `chunk_keyword_index` holds rows for 77 builds (184k). Changes since the last analyse (15.7k) are below the autovacuum threshold (about 18.5k), so new builds stay unanalysed.
- v59 had the same plan. v60 calls the lookup in more cases (period-scoped turns whose table chunks lack their own heading periods).

## 4. Review feedback: what was accepted, adjusted or challenged

| Feedback | Decision | Reason |
|---|---|---|
| Make period inheritance context-aware, with negative tests | **Accepted, implemented by consolidating existing logic** | The first draft carried the previous turn's period on any fallback. That is too broad. `linked_scenario` (`turn_resolution.py:1346`) already holds the context rules: correction markers, a topic-change veto, the current message naming no period, the referent being the immediately preceding user turn, no history truncation, and literal provenance. Item 2 reuses those rules instead of adding a parallel mechanism. |
| Correct arithmetic only from attested, applicable inputs; keep dependants consistent; prefer structured correction | **Accepted, with one challenge** | Dependants already recompute from the verified value of the step they reference (`check_steps` uses `passed[ref]["value"]`), so one rule keeps the whole chain consistent. The correction is structured: it changes the step's value in the step graph and only those quantity spans that the existing segment-to-step binding (`grounding_service.py:1693–1700`) already attributes to that step. It never does free-text search and replace. **Challenge:** applicability cannot be decided better deterministically than the existing provenance checks (attested literal, single table, and `wrong_period` when a period is requested). Correction relaxes none of them and adds no new applicability rule. The verifier remains the applicability authority on the corrected text; in Q07live-r1 it did reject a wrong-table step as `applicability`. A placeholder-based drafting contract would be more "structured" but changes the drafter contract, so it is not proposed. |
| Investigate Q08's rejected leading segment apart from s.261 | **Done** (section 3.3) | The rejection is correct verifier behaviour against drafting variance. The only defect is the completion label. No verifier change. |
| Keep existing fulfilment checks alongside the leading-segment rule | **Accepted** (this was the intent) | The leading-segment condition is an extra intersection. Every existing condition stays. |
| Separate local acceptance from post-deployment staging acceptance; latency as an objective | **Accepted** | Section 6 has two tables. Only the deterministic database timing is a gate. |
| Items 5 and 8 outside this cycle; Q10 prompt conditional | **Accepted** | Both need a reindex, a configuration change or an LLM call. |
| Avoid overfitting | **Accepted, with criteria changed to match** | Every rule is keyed on structure (step graph, part and segment order, resolver failure path, query shape), never on case text. Acceptance adds non-regression captures for 6 untouched questions and synthetic unit cases. The resolver criterion no longer promises a lower overall fallback rate: item 1 addresses only one class of failure. |

## 5. Implementation plan (this cycle)

Five items. All are code-only and deterministic: no new LLM call, no configuration change, no reindex, no change to grounding thresholds or verifier contracts.

### Item 1. Normalise follow-up-only resolver fields instead of rejecting the resolution

- Where: `TurnResolution`'s existing `mode="before"` normaliser in `turn_resolution.py`.
- Change: when `relation != follow_up`, clear `new_factual_facets` and set `followup_mode = not_applicable` before validation. The rule in `validate_outcome_shape` stays for any other inconsistency.
- Why it is safe: these fields have no meaning outside follow-ups, so nothing the resolution means is lost. The same normaliser already coerces booleans and fills clarify questions.
- Not in scope: the 4 December `mutated_effective_question` fallbacks. Their raw outputs were not persisted, so the cause is unproven. Cycle 0 records them with the resolver-only harness. A change follows only if one deterministic validation rule is shown to be wrong.

### Item 2. Context-aware period recovery on every resolver fallback, by extending `linked_scenario`

- Where: `turn_resolver._fallback` and `turn_resolution.linked_scenario`.
- Change:
  - (a) Call the deterministic recovery for every failure code, including `timeout`. Today it runs only for `schema_mismatch`, `malformed_json` and `mutated_effective_question`.
  - (b) Add a period-only branch to `linked_scenario`. It runs when the full identity recovery does not apply because no money amount is shared with the previous user turn. If every condition below holds, return a resolution that carries the single period binding with its literal message reference, the same way the function builds its existing bindings. The resolution passes through the same `validate_turn_resolution`.
  - The conditions:
    1. The current message carries a continuation marker. Use the existing correction regex, widened only by a short, language-paired list of generic continuation phrases (for example "what if", "instead", "same", and their Bangla equivalents).
    2. The existing topic-change veto does not match ("new/different/another person/scenario/topic").
    3. `_explicit_period_scope(current)` is empty, and the message has no relative-time phrase ("this/last/next/current year", "previous year", a date).
    4. The referent is the immediately preceding user turn, and `history_truncated` is false.
    5. That turn names exactly one explicit period (`_EXPLICIT_PERIOD_RE`).
  - Otherwise behaviour is unchanged: the standalone fallback, or the existing clarify.
- Why this shape: it adds no second inheritance mechanism. The period reaches `requested_periods` through the existing binding → scope path, and that is what lets `_coherent_units` and `carry_cited` work (section 3.1).
- Negative tests (each must leave the fallback period-free):
  - a topic change ("Different topic: what is the VAT rate on …");
  - a conflicting period in the current message ("Correction: for AY 2025–26 …");
  - an updated relative period ("Correction: for last year …");
  - a prior turn naming two periods;
  - a period only in an older turn, not the immediately preceding user turn;
  - truncated history;
  - no continuation marker (a plain new question).
- Positive tests: a correction or "what if" turn after a single-period turn, in English and in Bangla, recovers the period after each failure code (timeout, `schema_mismatch`, `mutated_effective_question`).
- Not changed: the 10 s resolver timeout, because successful calls run at p90 8.1 s and max 9.97 s.

### Item 3. Structured correction of step arithmetic from attested inputs

- Where: `grounding_service.check_steps` and the direct-draft mapping in `_map_direct` (`grounding_service.py:1649`).
- Change:
  - (a) In `check_steps`, when every literal passes the existing provenance checks and only the final `shown != expected` comparison fails, pass the step with the computed value and record `corrected_from = expected`. Every other failure (`unattested_operand`, `wrong_period`, `mixed_tables`, `invalid_brackets`, `dependency_failed`, and so on) is unchanged.
  - Dependants that reference the step by id already compute from the corrected value. A dependant that restates the old figure as a literal operand resolves to the corrected step only when exactly one passed step has that `corrected_from`. This mirrors the existing unique-value fallback.
  - (b) In the mapping, a segment quantity whose value equals a used step's `corrected_from` is rewritten to the step's value. "Used" means the step is cited, or is the step the bare number is uniquely bound to (existing logic). The rewrite applies only where exactly one such span exists in the segment, located by `normalize_quantities` spans and formatted in the segment's own number style.
  - Any other unbound number still fails `_direct_values_bound`, as today. The corrected text, not the model's, goes to the verifier, and publication bindings are computed from it.
  - Record `step_corrections` (step, from, to) in the draft diagnostics.
- What it does not do: rewrite free text, infer missing operands, relax applicability, or correct a step whose inputs are not attested.

### Item 4. Leading answer segment required for completion

- Where: `_publication_fulfillment` (`message_execution_runner_service.py:4280`).
- Change: a part counts as answered only if its first segment (the direct answer under `DIRECT_ANSWER` rule 2) is delivered. This is in addition to the existing checks: any delivered segment, `coverage["settled"]`, `omitted`, `draft_truncated`, `unresolved_facets` and `missing_inputs`.
- Effect: a part whose direct answer was rejected is reported as partial, so the answer is labelled partial instead of complete. Nothing is withheld from publication.

### Item 6. Neighbour lookup driven from the anchor ids

- Where: `RetrievalChunkRepository.preceding_indexed_ids`.
- Change: select the ≤24 anchors by primary key and confirm build membership through `uq_chunk_keyword_index_build_chunk_esv`. Then fetch each previous chunk through `uq_document_chunks_document_version_index` and confirm its membership the same way, for example with anchors as a `MATERIALIZED` CTE or `LATERAL`.
- Results must match the current query exactly.
- Owner-side option, outside this plan: `ANALYZE chunk_keyword_index, chunk_embeddings` after a build is activated.

(Item numbers follow the investigation draft. Item 5 is out of this cycle.)

### Conditional: item 7 (Q10 prompt sentence)

- What: one sentence in `DIRECT_ANSWER` rule 2: an opening condition must not omit an exception that the part's own later segments state.
- When: only if, after cycle 2, Q10 still shows an inconsistent opening in ≥ 2/3 local runs.
- Gate: L8 below.

### Out of this cycle

- **Item 5.** Table context period heading and statute-year periods. Needs a chunker version bump and a reindex. Plan it with the next corpus change and validate it offline with `artifacts/codex-runs/chunking-v60/product_run.py`.
- **Item 8.** Cross-lingual recall for Q06 and Q08. Owner decision; proposed as a translation experiment on captures. Not a dense quota.
- **Not recommended:** a longer resolver timeout, an extra verifier or repair LLM call, relaxing `applicability` or `legal_effect`, or changing the rerank window.

## 6. Acceptance criteria

### 6.1 Local implementation acceptance (gates for this cycle)

Local runs use real drafting, verification and resolver providers against captured retrieval packets for build `d16fddaa`. A run counts only if `original_dense` executed.

| ID | Criterion | Measured by |
|---|---|---|
| L1 | Item 1: the saved Q07nat-r2 resolver output validates as `resolved`/`correction` with its AY binding. A unit test covers a correction carrying follow-up fields. | Offline (zero cost) |
| L2 | Item 2: every positive and negative test in item 2 passes. Q07 with a forced timeout: `requested_periods` = AY 2026–27 in 3/3 runs, T4 #31 not in context in 3/3, and 0/3 answers use the Tk 500,000 zero band. | Unit tests; `run_v62.py Q07live --force-fallback` ×3 |
| L3 | Item 3, units: a mismatch with attested inputs is corrected and dependants are consistent. Unattested, `wrong_period` and `mixed_tables` cases still fail. An ambiguous span (two candidate occurrences) still fails. The saved Q07res-r2 draft and the v59 Q06 draft publish the code value. | Unit tests; offline replay of the saved drafts, plus one live verifier call each |
| L4 | Item 3, live: Q07 with the AY carried gives a correct Tk 85,000 in 3/3 runs with 0 refusals (baseline 4/6). At most one rerun round if a non-arithmetic refusal appears, reported as variance. | `Q07res` ×3 |
| L5 | Item 4: a unit case with a rejected leading segment is labelled partial. Every existing fulfilment unit test passes unchanged. The 15 saved reruns keep their labels. | Unit tests; simulation |
| L6 | Item 6: same mapping as today on fixtures. The local `EXPLAIN` shows an index-driven plan from the anchor ids. Read-only staging measurement: ≤ 50 ms for 24 ids (from 0.93–1.13 s), with identical results for Q01, Q03 and Q05. | Integration test; read-only staging probe |
| L7 | Non-regression across untouched questions. Q01–Q05 and Q09 are captured once in cycle 0 and run once each with the full change set: outcome and coverage no worse than their v60 staging result, and no new refusal. Q08 ×3 is labelled partial in 3/3. `make quality` is green. | Local runs; `make quality` |
| L8 (conditional) | Item 7: Q10 opening consistent with the knowledge rule in ≥ 4/5 runs, with no new omission of emergency authority or the knowledge rule; L7 non-regression ×1 again. | `Q10` ×5 |

### 6.2 Post-deployment staging acceptance (owner-run, after merge and deploy)

| ID | Type | Criterion |
|---|---|---|
| S1 | Gate | The same 10-question journey: Q07 uses the AY 2026–27 table and gives Tk 85,000. Q08 is not labelled complete while part 0 is unanswered. No case regresses against v60. |
| S2 | Gate | `checking_source_versions` median ≤ v59 + 0.3 s, a deterministic database cost. |
| S3 | Objective | Median end-to-end latency ≤ 12.8 s, from 13.78 s. Reported with a per-stage split, so provider variance in generation and verification is visible and not treated as failure. |
| S4 | Objective | Resolver: no `schema_mismatch` from follow-up-only fields. The overall fallback rate and timeouts are reported, not gated. |

## 7. Bounded investigation–fix–evaluate–refine cycles

- **Cycle 0, baseline and fixtures (≈ $0.03).**
  - Freeze the saved reruns, resolver outputs and staging timings as fixtures.
  - Write the L1, L3 and L5 unit tests and the item 2 tests first; they fail at this point.
  - Build a resolver-only harness from `run_v62.py` and run it once over the 13 December multi-turn inputs to record raw outputs and failure fields (S4 baseline, item 1 scope check).
  - Capture Q01–Q05 and Q09 retrieval packets for L7, with read-only staging access.
- **Cycle 1: items 1, 2 and 6 (deterministic, ≈ $0.03).**
  - Implement, run unit and integration tests, then L1, L2 and L6.
- **Cycle 2: items 3 and 4 (≈ $0.10).**
  - Implement, run unit tests, then L3, L4 and L5.
  - Then the L7 non-regression pass over the whole change set.
- **Cycle 3, conditional: item 7 (≈ $0.05).** Only if the Q10 check after cycle 2 shows the inconsistent opening in ≥ 2/3 runs.
- **Refinement.** At most 2 rounds per item. A round re-runs only the failing criterion's cases plus one non-regression run. Fixes stay generic: a refinement that only helps by naming case content is rejected.
- **Budget.** Paid cap $1.00 for the whole cycle, with a progress report at 80%. Retrieval is replayed from captures, so the only rerank spend is cycle 0's capture.

Stopping conditions:
- **Success:** L1–L7 pass (plus L8 if cycle 3 runs). Then hand over for merge and the owner-run staging acceptance (S1–S4).
- **Item stop:** an item that misses its criterion after 2 refinement rounds is left out, and the evidence is reported. The other items proceed when independent; item 3 does not depend on item 2.
- **Global stop and report:** any of these:
  - a non-regression failure that a refinement cannot fix;
  - spend reaching the cap;
  - a fix that would need configuration, a reindex, a verifier contract change or a new LLM call;
  - evidence that a planned rule mis-fires on an untouched question.
- **Journey runs:** the 10-question journey is not run inside the cycles. One staging QA after deployment closes the cycle.

## 8. Residual risks

- Item 2 can still carry a period when a user marks a continuation ("what if …") but means a different year without naming it. This is limited to fallback turns, and only tables with a disjoint period scope are dropped. The verifier sees the carried period in the effective question.
- Item 3 changes model text before verification. Guards:
  - the inputs pass every existing provenance check;
  - only spans bound to a corrected step are rewritten, and only when unambiguous;
  - the verifier still checks the result.
- Item 3 does not make a wrong-table calculation correct. A calculation on a mis-scoped table that is attested but not applicable remains possible when no period is requested. That is the item 2 and item 5 path and the verifier's applicability check, not arithmetic.
- Until item 5 ships with a reindex, a first turn that names no period can still choose a year-less table.
- Q06 and Q08 stay partial until the owner decides item 8.

## 9. Implementation status (2026-12-19)

Items 1, 2, 3, 4 and 6 are implemented. Items 5, 7 and 8 are untouched. Nothing was deployed, reindexed or reconfigured.

| Item | Change | Local result |
|---|---|---|
| 1 | `TurnResolution` normaliser drops `followup_mode` and `new_factual_facets` unless the relation is `follow_up` | L1 met: the saved Q07nat-r2 output now validates as `resolved`/`correction` with the AY binding |
| 2 | `carried_period_scenario` runs on every resolver fallback after `linked_scenario`; context rules and 9 negative cases in `test_turn_resolver.py` | L2 met on period handling: with the fallback forced, `requested_periods` = AY 2026–27 in 3/3, T4 #31 outside context in 3/3, 0/3 answers used the Tk 500,000 band. 1/3 gave Tk 85,000; the other 2 were refused by the verifier (`silence_as_rule`) and by the amount-binding check on caveat wording, not by the table or arithmetic |
| 3 | `check_steps` keeps the code's value when all operands are attested (`corrected_from`); `_restate_corrected` restates the model's figure, including uncited occurrences, when no other checked step has that value | L3 met by unit tests and saved-draft replay. L4 not met at 3/3: 4 of 6 live runs (v62h, v62i) gave Tk 85,000 against 4/6 before. The 2 refusals were a calculation stated outside any step, and a drafting variance that the new restatement fix (made after run set v62h) targets; the second set (v62i) ran with it |
| 4 | `_publication_fulfillment` requires the part's first segment to be published, in addition to every existing check | L5 met by unit test; the 15 saved labels are unchanged. See below on L7 |
| 6 | `preceding_indexed_ids` selects anchors by id, then checks build membership in a second bounded query | L6 met: 14–28 ms against 1.2–1.3 s on staging (read-only), identical mapping for Q01, Q03, Q05 and Q10 |

Corrections to the plan found while implementing:
- L7 asked for Q08 partial in 3/3. That was wrong: a part is complete when its direct answer is published, and in 2 of 3 runs Q08 published a correct answer that states the s.261 trigger (ঙ). Item 4 only prevents a complete label when the leading answer is missing. It labelled the one run whose leading answer was rejected as partial.
- Bangla digits are not matched by the carried-period rule, the same limit as `linked_scenario`.

Local non-regression (one run each, v62j): Q01–Q05 equal their live v60 outcome and coverage. Q09 was partial once (verifier `contradicts` on its one segment for part 2) and answered/complete on rerun, which is variance.

Paid local spend: about $0.10 for this cycle ($0.222 cumulative including the investigation), under the $1.00 cap.

Review fixes (same day):
- Restatement replaced the user's own amount when a step's wrong result happened to equal it. It also corrupted numbers written with lakh grouping or a unit ("1,05,000" became "110000,05,000"; "1.05 lakh" became "110000 lakh").
  - It now skips any figure found in the user's message or among the steps' inputs and results.
  - It only rewrites plain or Western-grouped ASCII numbers whose own value is the wrong figure. Anything else stays as written and fails as before.
- The binding block that worked out which steps a segment used, plus the dependency closure, is gone. One rule (a wrong figure produced by exactly one corrected step) covers cited and uncited cases.
- `linked_scenario` now reuses the shared topic-change pattern. The redundant ISO-date check was dropped (the year pattern already covers it).
- The saved draft with wrong figures 90,000 and 65,000 still restates to 110,000 and 85,000 in a zero-cost replay, with the user's 1,200,000 and 25,000 unchanged.

Follow-up fixes (same day), from the three gaps found in review:
- Period carry-over now finds the period text with one pattern that accepts a year range in ASCII or Bangla digits with its label before or after ("২০২৬–২৭ করবর্ষে", "2026-27 assessment year", "AY 2026-27"). `_explicit_period_scope` still decides that exactly one period exists. A single year ("for 2025") is no longer carried.
- A step that cites no excerpt of its own (an earlier result minus a user amount) inherits the excerpts of the earlier steps it uses. Before, the parser dropped it, so the final figure had nothing to bind to and the answer was refused. 6 of 209 saved steps had this shape. A step with no earlier step to inherit from is still invalid.
- `step_corrections` is a count in the draft and appears in the public draft diagnostics next to `candidate_count`, so corrections are visible in stored messages.
- Left alone: the verifier rejecting assumption caveats (`silence_as_rule`, `not_in_excerpts`) is model judgement on wording.
