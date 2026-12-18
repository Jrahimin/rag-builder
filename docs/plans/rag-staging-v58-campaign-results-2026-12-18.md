# v58 staging campaign — results (2026-12-18)

Follows `rag-staging-v58-review-and-eval-plan-2026-12-18.md`. Changes are in the working tree only: nothing is committed, pushed or deployed, and no staging configuration was changed.

## Evidence classes

- **Staging (read-only):** retrieval captures for the 13 cases, gold-passage lookup and corpus probes. Project `f932c9e0…`, build `74560cb1…`, config hash `a6ab5281…` (revision 18). Deployed pipeline files matched local `e07b63e`.
- **Local, staging-faithful:** the captured staging retrieval is replayed under local generation and verification (gpt-6-luna), with history seeded from staging exports. The replay reproduced staging selection, admission and context for Q01–Q10.
- **Not run:** CI, Docker build, staging deploy, live UI. `mypy` is blocked locally by a Windows Application Control policy.

## Increments

| Increment | Decision | Change |
|---|---|---|
| I1 | Adopted (prompt v59) | Drafting rule: no yes/no unless an excerpt states the deciding rule. The verifier sees the drafter's private gap note for that part (`drafter_gap`), and `silence_as_rule` covers categorical answers worded about the cited provisions. |
| I2 | Rejected | Translation-on gained no target case and needs a config revision plus a model override. Cap, backfill and band variants cannot reach the gold passages. |
| I3a | Adopted | `validate_keeping_parts`: a rewrite-only or per-binding resolver error keeps the turn's relation and valid bindings; retrieval uses the raw message; `turn_resolution.kept_after`. |
| I3b | Adopted | Resolved follow-ups and corrections with matching or empty periods re-search the previous answer's cited passages under the current query. Results are merged by score without displacement; `metadata.carried_citations`. |
| I4 | Adopted | The verifier returns `asks` (`direct_verdicts_v3`). Completeness requires every ask to have a published item. Uncovered asks join the fixed "could not confirm" line, without amounts or rates, and are stored in `published_requirements.uncovered_asks`. |
| I5 | Not done | No measured removal. |

## Results (local, 13 cases × 3, rubric scorer and hand checks)

| Case | Baseline v58 | Final | Note |
|---|---|---|---|
| Q01, Q02, Q05, F2 | 3/3 | 3/3 | stable |
| Q03 | 0/3 (2025–26 undisclosed) | 3/3 | I4 discloses the uncovered part and labels the answer partial |
| Q04 | 1/3 | 2/3 | keyword variance; complete by hand |
| Q06 | partial 3/3 | partial 3/3 | employment-exemption passages lie beyond fused rank 100 (recall/corpus) |
| Q07 | 0/3 | 0/3 (targeted I3 run: 2/3) | general table carried into context 3/3; misses come after retrieval (see limitations) |
| Q08 | 1/3 ("No" in 2/3) | 3/3 | categorical "No" rejected |
| Q09 | 3/3 | 2/3 (3/3 by hand) | the missing keyword is satisfied in substance |
| Q10 | 3/3 | 1/3 | emergency-authority point omitted; also 1/2 at checkpoint A (v59, before I3/I4); possible I1 side effect |
| F1 | 0/3 | 0/3 | see limitations |
| O1 | refuses 3/3 | refuses 3/3 | |

Spend: about $0.96 of the $5 authorization (captures, rerank and LLM).

Checks: full unit and architecture suite, Ruff format and lint all pass.

## Limitations and owner decisions

1. **Q07 (traced by zero-cost replay of the recorded runs).** The carried general table reaches context in every run, and the three misses have three different causes. None calls for a code change:
   - **Dropped draft (r2):** the model wrote the subtraction operands as `[25000, S1]` with result 85,000. `check_steps` recomputes 25,000 − 110,000 and rejects the step (`arithmetic_mismatch`). The segment's 85,000 is then not bound (`unverified_amount`). The verifier had approved both items, because the arithmetic check runs in code and the verifier does not see it. This is the intended arithmetic safety check catching a model operand-order slip; loosening it would hide sign errors. The prompt already says to order operands so the result is the stated amount.
   - **Wrong table (r1):** the resolver's period binding was dropped (`value_not_in_reference`), so the turn had no period and the period guard did not run. The circular's p.20 table has its year (AY 2030–31) only in the preceding chunk's heading, and the document-level label reads "2026-27". With the period present (r2, r3) the guard excludes that table.
   - **Model step error (r3):** a wrong step result, and a `not_in_excerpts` rejection.
2. **Q10 is not an I1 regression (n = 5 each):** with the v59 sentence 2/5 complete, without it 1/5 (baseline v58 was 3/3 on 3 runs). The emergency-authority point is missing from the draft, never rejected by the verifier, in 3/5 and 4/5 runs. This is drafting variance; the sentence stays.
3. **F1** (presentation-only follow-up of a calculation) fails before and after the campaign for two reasons:
   - `rewrite_followup_mode` reads "that same calculation" as an added fact;
   - the presentation-only path's legacy verifier rejects reformatted calculation rows (`quantity_role`).

   This needs its own change: route such rewrites through the direct contract with checked steps.
4. **Recall gaps:** Q08 s.166(1) and the Q06 exemption passages are absent from the fused top 100. Q03 AY 2025–26 is absent from the corpus.
5. **Staging operations:**
   - The default translation model `gpt-5-nano` returns `model_not_found`: a configuration issue.
   - The "dense branch stays down" outage was seen only in my long-lived capture process. Staging logs show 0 `retrieval_branch_unavailable` against 10 dense retrievals in the last 24 h, so it is not an app defect. The code skips a failed branch per request, with no circuit breaker, and records it in `skipped_branches`.
6. Asks can repeat an unanswered part in different words in the disclosure line (cosmetic).
