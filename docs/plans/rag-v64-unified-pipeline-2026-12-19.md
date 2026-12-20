# RAG v64: one answer pipeline (Ground Zero for every turn) — investigation (2026-12-19)

Status: section 10 implemented in the working tree on 2026-12-20 (uncommitted; free local gates only, no paid rerun, no staging or deployment). The text below is the investigation as written.

Investigation status at the time: complete; no production code, configuration, index or staging state was changed. Sections 1–7 started from free local evidence (static analysis, a routing census, saved trace exports). Section 8 adds a paired live comparison on the local index, run under the approved $2.50 cap (spent: $1.24). Section 10 is the minimal implementation plan.

Builds on `rag-v63-ground-zero-2026-12-19.md`, the direct path as implemented in the working tree.

## 1. Short answer

- **Remove the non-direct paths and evidence repair completely.** The live comparison (section 8, 88 turns, four arms) shows no measurable answer-quality reason to keep either.
  - Unified Ground Zero (U) against today's code (A): 9 key results against 6, the same wrong figures (2 and 2), 1 unanswered turn against 12, p50 11.6 s against 25.0 s, and about a third of the cost.
  - Every turn A sent to the non-direct path ended as a timeout, verification failure, refusal or needs-input (12 of 12). Only one still contained the key fact.
- **Evidence repair, even used for retrieval only (UR), did not earn its place.**
  - It added 1 key result over U (10 against 9). The pass bar was 2.
  - It added 1 wrong figure, 8 unanswered turns and 24 s of p50 latency, at 3.9× U's cost.
  - Its one real gain, a correct two-year comparison (C1), came once in 2 runs. U already had the enacted table in its context on that question, so missing retrieval was not the cause.
- **Supplementary retrieval has no demonstrated value here, so none is recommended.** U's misses split into two kinds:
  - the needed passage was retrieved but filtered before drafting (3 cases);
  - it reached the drafter, which did not use it correctly (4 cases).
  Extra retrieval addresses neither. Removing the pre-draft filters (arm UW) did not help either (8 key results, 3 wrong).
- **Removal potential:** about 9,900 production lines (a third of the conversations module) and about 11,000 test lines (section 4).
- **Target:** one pipeline for every turn: retrieval and admission → draft → step check → one verifier → publish. No new validation layer, fallback or recovery round.
- **Residual failures are shared by every arm:**
  - a multi-year schedule read for the wrong year (E3: Tk 625,000, the AY 2030-31 figure, in 8 of 8 runs);
  - an enacted figure treated as a proposal (C1).
  Removal neither causes nor fixes them.

## 2. What "non-direct" means today

`prepare()` in `message_execution_runner_service.py` chooses one of three answer modes and, separately, whether to run evidence repair first.

| Mode | When (code) | What runs after drafting |
|---|---|---|
| `direct_draft` (Ground Zero) | `direct_candidate` and no `reviewed_proof` chunk selected and the provider supports output contracts | Step check, one verifier, publish supported items |
| `structured_draft` (`answer.draft.v1`) | A selected chunk carries `reviewed_proof`, which only evidence repair produces | Requirement graph, calculation graph, operand registry, proof closure, applicability holds, compound-result check, sentence completeness, the 690-line non-direct claim mapping |
| `prose` | Everything else | Segmenting, lexical and semantic claim checks, then the same publication machinery |

A turn leaves the direct path when any of these holds:
1. The project's `evidence_approach` is not `authoritative` (`factual`, `multi_perspective`).
2. Presentation-only follow-up ("make it a table").
3. Ambiguous period. This becomes a clarification question, not an answer path, and stays as it is.
4. Applicability question that says an input was "not supplied/provided/given" (a regex).
5. A keyword calculation with no user money figure and no period difference.
6. Evidence repair ran and selected reviewed-proof chunks. For a direct candidate, repair runs only when applicability evidence is short or authority is unresolved.
7. The LLM provider has no output-contract support. Today that is only the echo provider used by CI and evaluation smoke.

Evidence repair (`repair_knowledge_evidence`, a single 2,594-line function in a 6,643-line service) runs before drafting:
- for non-direct turns that are calculations, comparisons, overviews or applicability questions;
- for relevance recovery;
- for unresolved authority.

It runs an LLM search plan, up to 8 initial and several follow-up searches, an LLM coverage review with exact quotes per requirement, deterministic fulfillment guards, selector repair and an independent review. It then hands "reviewed proof" to the structured path.

## 3. Evidence: how often non-direct paths run, and how they did

**Routing census (deterministic, free).** 95 first-turn questions were checked:
- all 75 questions in the evaluation fixtures;
- 20 new probe phrasings.

Only two first-turn patterns leave the direct path:
- keyword calculations without figures ("How is income tax calculated for a resident individual for AY 2026-27?", "করের হিসাব কীভাবে করা হয়?", "Compute the minimum tax for a company");
- "not provided" eligibility questions.

Comparisons, overviews, figure-bearing calculations, current/last-year lookups and Bangla calculations with amounts all route direct. All 75 fixture questions route direct.

**Saved trace exports (118 turns, 2026-10-10 to 2026-12-19).**

| Path | Turns | Answered | Partial | Refused | Timed out | Other | Median latency |
|---|---|---|---|---|---|---|---|
| Non-direct (prose or structured) | 20 | 1 | 1 | 4 | 12 | 2 (needs input, verification failed) | 29.6 s |
| Direct (v1 and v3) | 98 | 55 | 34 | 7 | 0 | 2 | 10.6 s |
| Direct v3 only (since v58) | 45 | 33 | 11 | 1 | 0 | 0 | 11.1 s |

- Every non-direct turn ran evidence repair. Its statuses were `coverage_incomplete`, `repair_unavailable` or `partial_answer`.
- In the 45 most recent staging turns, no turn left the direct path and repair never ran.
- The same questions that timed out on the repair path (first-AGM timing, the AY 2025–26 vs 2026–27 threshold comparison, the Tk 1,200,000 calculation) were later answered on the direct path.
- These comparisons are not paired: code and prompts changed between rounds, so they show direction, not effect size.

**Ground Zero without repair.** The 162 replays behind v63 (139 of 153 key results, 2 refusals) used no evidence repair at all.

## 4. Removal potential (static reachability, free)

Method: a name-based call graph over `backend/app` (`reach.py`, conservative). The non-direct branches of the shared functions were cut, then top-level definitions no longer reachable from any entry point were counted. Inline branch bodies were counted by hand.

| Removed | Production lines |
|---|---|
| Non-direct claim mapping in `map_claims` | about 690 |
| Other unreachable `grounding_service.py` helpers (lexical/semantic claim checks, compound results, coverage statements) | about 1,120 |
| Runner: structured-draft and prose branches, operand registry, requirement publication, closure loop, integrity notices | about 980 |
| `calculation_graph.py` (keeps `calculate` and `render_calculation`), `AnswerDraft` v1, requirement fulfillment, `publication_integrity.py`, smaller helpers | about 1,070 |
| **Subtotal: one publication path, evidence repair kept** | **about 3,860** |
| `evidence_repair_service.py` and its routing block in `prepare()` | about 5,200 |
| Repair prompts and coverage module (`prompts/evidence_repair.py`, `prompts/evidence_coverage.py`, `prompts/authoritative_compatibility.py`, most of `services/evidence_coverage.py`) | about 840 |
| **Total: evidence repair removed too** | **about 9,900** |

Tests that exist only for this machinery come to about 11,000 lines:
- `test_evidence_repair_service.py` (5,335);
- `test_phase2_completion.py` (1,614);
- `test_intent_and_proof.py`, `test_operand_period_binding.py`, `test_review5_initial_assessment_boundaries.py`, `test_comparison_recovery_scope.py`, `test_findings_repair_contract.py`, `test_review1_boundary_regressions.py`, `test_planner_json_contract.py`, `test_reliability_proof_v2.py`, `test_independent_assessment.py`, `test_saved_coverage_wire.py`, `test_coverage_integrity_retry.py`;
- parts of `test_chat_service.py`.

What must stay, because the direct path or retrieval uses it:
- `calculate` and `render_calculation`;
- the evidence gate and admission in `grounding_service.py` (about 900 lines);
- `known_dependency_targets` and `mentions_target` (the known-corpus-gap notice);
- `_validated_completion`. Web evidence review uses it, so it moves out of the repair service or is replaced by `generate_structured`.

## 5. Mechanism ledger

| Non-direct mechanism | What it protects against | Ground Zero equivalent | Evidence | Proposed |
|---|---|---|---|---|
| Separate prose mode for `factual` / `multi_perspective` projects | Different answer style and context grouping | Approach-specific system prompt and context grouping are prompt-builder concerns; the direct contract carries them | No QA project uses these approaches; journey fixture `evidence_approaches_v1` only | Remove mode; keep the prompt differences (live check in section 8, item F) |
| Presentation-only re-rendering in prose | Reformatting without new facts | Direct draft over the recalled cited passages, then verify | No trace data | Remove mode (live check, item P) |
| Keyword-calculation routing to repair | Calculating from an incomplete rate schedule | Step check traces every operand to an excerpt; verifier; coverage notice | v63: 0 wrong steps published in 6 injections; 8 correct code corrections | Remove the routing rule (live check, items K1–K4) |
| "Not provided" regex routing | Answering a personal question without inputs | The drafter states what it cannot determine; completion notice; Q06 in v63 handled a missing taxable income as a partial answer | Q06: 0 wrong figures, partial with notice | Remove (live check, N1–N2) |
| Requirement graph, applicability holds, compound-result check | An answer that cites a rule without proving it applies | Verifier checks applicability and conditions; Q08-style narrowing is the known residual | v63: verifier stopped 23 of 24 injected errors | Remove |
| Calculation graph and operand registry | Wrong period or role of an operand | Step check plus verifier; period/kind binding was already removed in v63 with no loss | v63 sections 5.1, 5.3 | Remove |
| Proof closure and dependency loop | A conclusion shown without its prerequisite | Each item stands on its own verdict | v63: no effect in 192 runs | Remove |
| Sentence completeness and fragment guards | Truncated sentences | Truncation is caught at parse (`draft_truncated`); 0 firings in 478 direct runs | v63 | Remove |
| `needs_input` outcome from repair's `missing_inputs` | The user should be asked for a fact | Partial answer with a "could not confirm" notice; the period clarification stays | Behavioural difference, not a correctness loss | Accept, or keep `needs_input` only for the deterministic period clarification |
| Evidence repair: search plan and follow-up retrieval | Missing evidence (first retrieval misses a rule) | None in Ground Zero | Section 8, arm UR: +1 key result over U, +1 wrong figure, +8 unanswered, +24 s p50, 3.9× cost; the one gain (C1) was not a retrieval miss | **Remove** |
| Evidence repair: coverage review, quotes, guards, selector repair, independent review, reviewed-proof handoff | Proving coverage before drafting | The verifier judges the draft against the excerpts | No incident where these caught what the verifier missed is recorded | Remove even if recovery stays |
| Echo provider without output contract (CI) | Deterministic CI | Give echo a direct-contract reply | Required for CI to exercise the one path | Change test infrastructure, not production |

## 6. Minimal recommended architecture

```
retrieval + admission + authority gate        (unchanged: tenancy, source scope, unresolved authority, known corpus gap)
  → direct draft (direct_answer_v3)           (every evidence approach, follow-ups and presentation requests)
  → step check (operand tracing) + restate
  → one verifier call (verdicts, citation fixes, settled parts)
  → figure check on calculation sentences
  → publish supported items; completion label and notices
```

Routing reduces to these deterministic exits before drafting, all existing:
- non-knowledge (casual) turns;
- the ambiguous-period clarification;
- refusal when no admitted evidence remains, with the existing web fallback where the project allows it.

No recovery round is kept (section 8). If a later corpus shows real retrieval misses, the smallest form to test would be one extra search with the drafter's "could not confirm" parts as the query, added to the same context. That is a separate, measured change, not part of this plan.

The admission and context filters before drafting stay as they are. Removing them (arm UW) changed nothing measurable, and they are retrieval-side, outside this plan.

No new check, fallback or validation is added.

## 7. Tradeoffs and risks

- **`needs_input` becomes rarer.** Personal questions with missing inputs get a partial answer with a notice instead of a question back. The period clarification stays.
- **Metadata contracts.**
  - `knowledge_repair` is read by the Test Lab (`frontend/src/features/lab/TestLab.tsx`) and the OpenAPI types.
  - `published_requirements` and `answerable_scope` have API consumers.
  - These need a deprecation note or constant values (for example `knowledge_repair.status = "not_needed"`), with docs under `docs/api/` and `docs/features/`.
- **CI and evaluation smoke** run on the echo provider (prose path today). Echo must return a direct-contract envelope, or those tests stop exercising the answer path.
- **Web evidence review** shares `_validated_completion` with repair. It must be moved before the repair service is deleted.
- **Not measured live:** non-authoritative projects (`factual`, `multi_perspective`) and presentation-only follow-ups. Neither has QA traffic, so section 10 includes one cheap paired check of each before merging.
- **One large PR is risky.** Proposed order:
  1. Route every turn to direct and stop selecting `reviewed_proof` (a small change, behaviour only).
  2. Delete the unreachable publication code.
  3. Delete evidence repair.

  Each step is measurable on its own.

## 8. Controlled live comparison (run 2026-12-19, local, $1.24 of the $2.50 cap)

**Setup.**
- Live local retrieval on the local `Income Tax & Budget` project, active build 2026-09-26 (24 documents: Income Tax Act 2023 EN/BN, Finance Act 2026, Finance Ordinance 2025, 2026–27 Nirdeshika and Paripatra, Budget Speech 2026-27, Companies, Partnership and Contract Acts, and others).
- Same LLM as staging (gpt-6-luna) and Cohere embeddings and rerank.
- Response mode forced to indexed-only (no web search).
- All writes went to session temp tables (conversations, messages, diagnostics, audit, snapshots, usage, embedding cache).
- This build is older than staging, so the results are a paired arm-against-arm comparison, not a staging quality figure.

**Arms**, as source patches in the git-ignored harness `live_ab.py`; nothing in `backend/` changed:
- **A:** current code, with today's routing, repair and non-direct modes.
- **U:** unified Ground Zero. `direct_candidate` is "authoritative and not presentation-only"; repair never runs.
- **UR:** U plus the existing repair on every turn, used for retrieval only. Its chunks are added to the direct context. Its evidence downgrades, failure, `missing_inputs`, `answerable_scope` and reviewed-proof handoff are ignored. This is the upper bound of what supplementary retrieval could add.
- **UW:** U with the pre-draft admission, coherence and independence filters bypassed. The drafter sees the reranked top-k. Superseded-provision redaction, the unresolved-authority exclusion and the context budget are kept. Added after pass 1, when U's misses traced to those filters.

**Scenarios** (11 questions, English and Bangla, in `scenarios.json`):
- K1–K4: keyword calculations without figures (non-direct in A).
- N1–N2: "not provided" eligibility (non-direct in A).
- E1: the TDS credit rule.
- E2: the Q07 first-turn balance (taxable BDT 1,200,000, TDS 25,000; expected 85,000).
- E3: the disability threshold.
- C1: the AY 2025-26 against AY 2026-27 threshold comparison.
- O1: AGM timing.
- P and F (presentation follow-up, non-authoritative project) were not run; section 10 covers them.

**Rubric.** `rubric.json` was fixed from the corpus before any paid run. Two corrections were made after reading the corpus more closely; both apply to every arm alike and are recorded in the file:
- E3: Tk 625,000 and 575,000 are the AY 2030-31 and AY 2028-29 schedules, so they were added as forbidden figures.
- C1: the AY 2025-26 key is Tk 350,000, the "existing" threshold in the Budget Speech, not 375,000, which is the proposal.
- One answer was overridden by hand: UW2 C1 asserts Tk 375,000 as the AY 2026-27 limit, so it counts as wrong.

**Results** (2 repetitions × 11 questions per arm; `results.json`):

| Arm | Key results | Wrong figures | Unanswered (timeout, failed, refused, needs input) | p50 / max latency | Cost | LLM calls |
|---|---|---|---|---|---|---|
| A (current) | 6 / 22 | 2 | 12 | 25.0 s / 60.1 s | $0.386 | 53 |
| **U (unified)** | **9 / 22** | **2** | **1** | **11.6 s / 28.7 s** | **$0.143** | **44** |
| UR (U + repair retrieval) | 10 / 22 | 3 | 9 | 35.9 s / 53.1 s | $0.553 | 94 |
| UW (U, no pre-draft filters) | 8 / 22 | 3 | 2 | 12.8 s / 22.5 s | $0.155 | 44 |

Key results per question, out of 2 per arm:

| | K1 | K2 | K3 | K4 | N1 | N2 | E1 | E2 | E3 | C1 | O1 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A | 0 | 0 | 0 | 0 | 1 | 0 | 1 | 2 | 0 | 0 | 2 |
| U | 2 | 0 | 2 | 0 | 0 | 0 | 1 | 2 | 0 | 0 | 2 |
| UR | 2 | 0 | 2 | 0 | 0 | 0 | 2 | 1 | 0 | 1 | 2 |
| UW | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 2 | 0 | 0 | 2 |

**What the numbers say.**
- **U against A passes every removal criterion.** It has more key results (+3), no more wrong figures, far fewer unanswered turns (1 against 12), half the latency and about a third of the cost.
  - A's six non-direct questions (K1–K4, N1, N2) all ended as a timeout, verification failure, refusal or needs-input (12 of 12 turns). Only one of them (N1, run 2, needs-input) still contained the key fact.
  - On the five direct questions A and U behave alike, as expected.
- **UR fails the keep criterion.**
  - It adds +1 key result (bar: +2) and +1 wrong figure (bar: none). That figure is a hedged Tk 425,000 female threshold on K2, labelled as a proposal.
  - Its p50 is +24 s (bar: under 10 s), and it leaves 9 turns unanswered against U's 1. That comes from repair's own timeouts and `needs_input` outcomes, even with its scope opinions ignored.
  - It won E1 once and C1 once.
  - On C1 the trace shows the enacted AY 2026-27 table was already in U's own context, in all U runs. The gain came from repair's extra LLM reasoning about enacted against proposed figures, not from evidence U lacked.
- **Where U's misses come from** (`needed.py`, chunk text from the local DB against each run's own retrieval trace):
  - **K4, N2, E1:** the needed passage was retrieved (top 12) and then cut by the pre-draft admission and context filters (12 → 2 chunks).
  - **K2, E3, C1:** the passage reached the drafter. The model used the general table for a female taxpayer, took the AY 2030-31 schedule for AY 2026-27, or treated the enacted table as a proposal.
  - **K4, N1:** the drafter declined to state a rule without the user's figures.
  - None of these is a first-retrieval miss, so supplementary retrieval has nothing to recover in this set.
- **UW** removed the filters and brought K4's rebate passage into context, without a key result. It lost E1 in both runs (one refusal, one answer that never said the deducted tax is credited) and added one wrong figure. Removing the filters is not justified by this evidence. Keeping them is not proven necessary either; that is a retrieval question outside this plan.
- **Shared residuals, the same in all arms:**
  - E3 gives Tk 625,000 (the AY 2030-31 figure) in 8 of 8 runs, citing the circular that says Tk 525,000;
  - C1 confuses enacted with proposed.
  Neither depends on the pipeline choice. Both are drafting and verification misses on multi-year schedules, and are recorded for a later, separate investigation.

**Limits.**
- 11 questions × 2 runs per arm.
- One local build, one LLM.
- Paired, but variance is visible: U scored 5 then 4.
- The differences that decide the recommendation are large and consistent across both repetitions: A's 12 unanswered turns, UR's latency and unanswered turns. The one-result key differences (U 9, UR 10, UW 8) are within noise.

**Cost control.**
- Every LLM call, Cohere embedding batch and Cohere rerank was reserved against one campaign ledger before it ran, and refused past $2.50.
- Embedding cost was estimated conservatively (bytes ÷ 2 tokens).
- Rerank was settled to billed search units where Cohere reported them.
- Total: $1.24.

## 9. Artifacts (git-ignored)

In `artifacts/codex-runs/unified-v64-20261219/`:
- `route_census.py`: the deterministic routing census.
- `trace_census.py`: the trace-export table.
- `reach.py` with `drops.json`: the reachability measurement.
- `live_ab.py`: the four-arm live harness, with temp-table writes and the cost ledger.
- `scenarios.json`, `rubric.json` (with both amendments), `grade.py`, `grep_corpus.py` (ground-truth lookup) and `needed.py` (where needed evidence fell out).
- `runs/<tag>/<case>-r1.json`: per-turn answer, metadata, retrieval trace, calls and cost (tags A1, A2, U1, U2, UR1, UR2, UW1, UW2).
- `logs/` and `results.json`.

The 118 trace exports are under `artifacts/codex-runs/` (`stage-*`, `staging-*`, `local-qa-20261103`, `rag-reliability-20261010`).

## 10. Minimal implementation plan

One PR, in three commits that can each be measured. Nothing new is added: each step deletes code or makes a constant.

1. **Route every turn to the direct path** (`message_execution_runner_service.py::prepare`).
   - `direct_candidate` becomes "not presentation-only", or simply true once step 2 removes the other modes.
   - Delete the calculation-keyword and "not provided" rules and the `reviewed_proof` condition on `direct`.
   - Keep the ambiguous-period clarification, non-knowledge turns, the unresolved-authority and known-gap refusals, and the web fallback exactly as they are.
2. **Delete evidence repair.**
   - Remove the trigger block (lines about 1010–1300: pre-review downgrades, the `repair_knowledge_evidence` call, union, post-repair downgrades, `missing_inputs` and `answerable_scope` from repair).
   - Remove `evidence_repair_service.py`, the repair and coverage prompts, and most of `services/evidence_coverage.py`.
   - Move `_validated_completion`, plus `_contains_quote` and `_quote_tokens`, to where `web_evidence_review` uses them, or replace that use with `generate_structured`.
   - `metadata.knowledge_repair` becomes the constant `{"status": "not_needed"}` for one release, so the Test Lab and OpenAPI clients keep working. Note the deprecation in `docs/api/` and `docs/features/`.
3. **Delete the non-direct publication paths:** about 3,860 lines (section 4).
   - The structured `answer.draft.v1` path and its graphs, registries and closure.
   - The prose claim mapping in `map_claims` and the runner's prose and structured branches.
   - `publication_integrity.py` and the unreachable helpers.
   - Approach-specific prompt text for `factual` and `multi_perspective` moves into the direct prompt builder.
   - The echo provider returns a `direct_answer_v3` envelope and supports output contracts, so CI and evaluation smoke exercise the one path.

**Tests and docs.**
- Delete the roughly 11,000 lines of tests listed in section 4.
- Keep and adapt the direct-path, admission, authority, web-fallback and clarification tests.
- Update `docs/features/conversation_module.md` and the API reference for `knowledge_repair`, `published_requirements`, `answerable_scope` and `needs_input` (now only the period clarification).

**Gates before merge.**
- Free: unit, ruff, mypy, architecture, migration check, evaluation smoke, frontend quality; integration tests with the explicit disposable database.
- Paid, about $0.20 under a fresh cap: rerun this harness's 11 questions × 2 against the real code (arm A then is the new code with no patches). It should reproduce the U row: at least 9 key results, at most 2 wrong figures, at most 1 unanswered turn, p50 near 12 s.
- Add one presentation follow-up (P) and one `multi_perspective`-project question (F), each paired against today's code, at a few cents. These are the only behaviours not measured here.
- Staging QA and deployment need their own approval, as always.

**Out of scope, recorded for later:** the shared multi-year schedule misreads (E3, C1), and whether the pre-draft admission filters should be loosened (K4, N2, E1).

## 11. Post-implementation live check (2026-12-20)

Real code, no harness patches (`live_ab.py --arm A`), local index, indexed-only mode, fresh ledger (`runs_v64final/`), cap $0.50, spent $0.197.

- **11 questions × 2 (22 turns):** 10 key results (target ≥ 9), 2 wrong figures (target ≤ 2; both the E3 disability threshold, the same case as before), 0 unanswered turns (target ≤ 1), p50 12.3 s, max 21.6 s, $0.144. Every turn ran one draft call and one verification call, no repair.
- **F (`--approach multi_perspective`, K1 and O1):** 2 of 2 key results, no wrong figures, `direct_answer_v3`.
- **P (presentation follow-up after K1):** "Make it shorter." resolved as `presentation_only` and was answered through the direct path (1 citation, shorter text, `direct_verification`). "Present that answer as a table." was not resolved as a follow-up: the turn resolver rejected its own rewrite (`mutated_effective_question`), treated the turn as standalone, and the turn ended `insufficient_evidence`. That resolver logic is unchanged by this work, so I did not treat it as a regression, but I did not run it against the previous code either.
- Not paired against the previous code: P and F were single runs on the new code only.

## 12. Pre-draft restrictions (2026-12-20)

Free evidence: 114 saved direct-path turns, a read-only look at the local QA project's source relationships, and code tracing. Paid probe: $0.066 of a $0.20 cap, local index, indexed-only mode (`live_ab.py`, arms `A` and `UA`, questions P1–P6 on base-act provisions).

- **Known corpus gap:** requires `blocks_generation(evidence)` already, so it only labels a turn that had no usable evidence (message text, and no web stand-in for an amendment). It never prevented an answer. Kept.
- **Prompt-size block:** a hard context-window limit. Largest observed prompt 51k tokens (byte upper bound) against a 1.05M window; 0 of 114 over budget. Dropping proof to fit would silently lose dependencies. Kept.
- **Unresolved-authority refusal:** the only real blocker. In the QA project all 11 "modifies" links are `provision_effect=unknown`, `target_provisions=[]`, unverified, so every passage of the base Income Tax Act 2023 is flagged for dates after the amendments. Resolved passages already displaced them (0 refusals in the 114 saved direct-path turns), but a question answerable only from base-act text was refused. Probe P1–P6: current code refused 4 of 6 (P1, P2, P4, P5); with the limits passed through and one prompt line, 3 of those 4 were answered, each citing the excerpt and stating that it is subject to authority limits (P2, P4) or a plain definition (P5) with the notice attached; P1 was drafted with the limit and then rejected by the existing verifier. No wrong or stale figure appeared; the share-transaction rate question (P6) stayed an honest "not established" in both arms.
- **Change:** `assess_and_select_knowledge` no longer turns unresolved passages into `UNRESOLVED_AUTHORITY`; the refusal text, the verification-failure and terminal-outcome producers for it, and the `blocks_generation` special case were removed. One prompt rule (item 8) tells the drafter to state the limit. Unresolved passages are still excluded whenever a resolved one exists, the notice is still attached, web still never replaces an amendment, and the enum and acceptance outcome stay for saved data.

Final-code live check (real code, no harness patches, fresh ledger, cap $0.35, spent $0.186): 11 questions × 2 gave 10 key results, 0 unanswered turns, p50 11.5 s, max 21.9 s. The rubric regex flagged 3 wrong figures: E3 twice (the known disability-threshold case) and K2 r2, which only mentions the 425,000 budget-speech figure and labels it a proposal that does not establish the enacted threshold, so it is a false positive of the pattern. P1–P6 once each: P1, P2, P4 and P5 answered, each stating the authority limit or carrying the notice; P3 partial; P6 (share-transaction rate) insufficient evidence. Unpaired, single run per probe question.

## 13. Staging QA follow-up (2026-12-20)

Input: `artifacts/codex-runs/stage-20261220-qa/report.md` (v64 on staging: 5 complete, 4 partial, 1 incorrect, 0 unanswered; previous run 4/3/1/2).

- **Fixed: contradictory closing line (Q09, also Q03 and Q08).** A part whose own published text says the excerpts leave it open was also named in "I could not confirm from the available sources: …", which reads as retracting the answer. Replaying the 64 saved local direct turns: 22 had the closing line and 17 of those repeated a part that already had published text. The line now names only parts with no published text (`silent_parts`). Completion is unchanged: such a part still makes the answer `partial`.
- **Removed:** the dead repair-era request purposes (`recovery_planning`, `structured_response_retry`, `selector_retry`, `coverage_review`, `scenario_input_review`, `semantic_repair`) from the provider deadline and reasoning tables and the progress map. The withheld-answer notice now reports `failure_stage: claim_verification`.
- **Not changed, out of scope for removal:** Q06 (employment exemption recall) and Q03 (AY 2025–26 threshold) are retrieval or corpus questions on the staging index. Q10 (section 22 condition omitted, labelled complete) and Q08 (“eligible for” paraphrased as “required to”) are drafting and verification judgments; no deterministic rule would fix them without becoming question-specific. Remaining retrieval recovery is follow-up rewrite retrieval (Q07 depends on it) and the configured web fallback; neither is removed.
- **Iterations:** one. The fix is a rendering change, verified by unit tests and the saved-run replay, so no paid run was needed.
