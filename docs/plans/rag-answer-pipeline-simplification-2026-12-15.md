# RAG answer pipeline — final implementation plan

15 December 2026 · Baseline `main@3c3a979` · Design only

**Deliver every independently supported, useful part.** Aim for two ordinary LLM calls, one grounded draft and one compact verification batch. A missing detail, failed lookup or incomplete answer changes what the user is told about the gap. It must never erase an unaffected answer.

**Test every restriction against the user's risk.** Keep a block only when removing it could expose unauthorized material, mislead the user about a material fact or qualification, or produce an invalid calculation. Apply it to the smallest affected claim and its actual dependents. If only the broader conclusion is uncertain, give the supported rule, range or conditional explanation and state what remains unknown. Ask for clarification only when the missing input would change the result. Never require a second source, a particular phrase or a populated optional field for its own sake.

| Today, on the three incidents | Proposed default |
|---|---|
| Scope → hybrid search and rerank → admission → planning, requirements and proof review → possible search and coverage loops → draft or reuse → verification and semantic overrides → possible reverification → publication | Scope → hybrid search and rerank → coherent context → **grounded draft → one verification batch** → calculate and publish |
| A lookup can require a proof graph before drafting. A limitation can earn a partial-success label. | No preliminary model call or graph for ordinary requests. A useful partial must deliver at least one requested fact or an independently useful, directly relevant sub-result. |

Keep the model, embeddings, reranker, corpus, effective project settings, source restrictions and hard timeout fixed. Use the existing runner, data contracts, retrieval port, evaluation adapter and pytest. No new agent, classifier, judge, evidence service, model swap, reindex or parallel test framework.

**Order of work** · [Phase 1 and code changes](#phase-1--prove-answer-first-delivery) · [Replay and checkpoints](#three-level-evaluation) · [Phase 2 and removal](#phase-2--consolidate-and-delete) · [Acceptance and rollback](#acceptance-and-rollback)

## Why change the architecture

PR #31 preserved approved claims, citation integrity and calculation bindings. #32 improved scope, correction and structural review. `3c3a979` isolated some invalid selectors and reused complete planner drafts. Keep those safety outcomes. None of the changes guaranteed a supported result would reach the user. Together they added 3,570 lines and deleted 1,081 under `backend/app`. The runner, repair and grounding files now total 17,235 lines.

| Saved Regular run | Useful | LLM attempts | LLM input / output | Planning + coverage input | Embedding / rerank calls | Estimated total |
|---|---:|---:|---:|---:|---:|---:|
| #32, original eight | 0/8 | 17 | 178,707 / 16,612 | 161,474 (90.4%) | 32 / 17 | $0.11776 |
| #32, matched three | 0/3 | 6 | 64,410 / 5,397 | 52,521 (81.5%) | 14 / 7 | $0.04662 |
| `3c3a979`, matched three | 0/3 | 10 | 83,422 / 7,255 | 54,877 (65.8%) | 11 / 6 | $0.03879 |

Seven of eight stopped before drafting. Q01/04/08 failed review integrity, Q05 failed the optional exclusions shape, Q03 exhausted search admission and Q06/07 exhausted recovery. Q02 reached verification. On the matched three, **LLM input rose 29.5%**, total provider attempts stayed at 27 and cheaper reranking largely explained the lower estimate. One cancelled planner call has unknown usage. Median browser time fell from 26.775 to 22.840 seconds but two cases slowed. No useful-answer latency could be measured.

### Incident checkpoints and required outcomes

All three were standalone on revision 17, prompt v25, authoritative `bounded_v2`, indexed-then-web. No translation, resolver LLM, web call, rerank fallback or material queue wait occurred. Each initial search returned 80 dense and 80 lexical candidates, 100 fused, 40 reranked and 12 retained. The investigation found three distinct losses.

| Case | Observed before, including the first demonstrable loss | Required after, subject to source adjudication |
|---|---|---|
| **Q01** · AY 2026–27 threshold and exact table | 11 initial review IDs included Act `4fec8651` (p. 2) and circular `cb1c0ed2` (p. 17). **Initial proof composition** accepted the circular heading but failed to connect the value and period. Two searches and a 13-ID review repeated four IDs. E4 `ff88b416` failed integrity on two supplementary ranges. Focused planning expired at 16 s. No draft, table or citation. | Prefer the self-contained Act heading, category and zero-rate row. Verify the captured Tk 400,000 amount against the requested class and period. Cite the exact table/row. A damaged optional source cannot erase intact proof. Withhold only an unestablished locator or claim. |
| **Q02** · Bengali first AGM and maximum interval | Five review passages → one Companies Act §81 passage `f5c92c5f`, lines 5–7. Both requirements passed. Planner draft reused, four candidates rendered. **Verification** approved 0/8 attempts across two calls (5 unsupported, 3 unverified). Recorded methods include bounded and source entailment, dimensions period/scope. No published citations. Exact draft loss is unknown. | Answer in Bengali. Preserve the first-meeting rule tied to incorporation (18 months), ordinary subsequent interval (15 months), annual qualification and relevant extension limits without applying the later exception to the first event. Cite the governing clause. |
| **Q06** · Two annual thresholds, citations and difference | First review included the Act, with a validated partial evidence checkpoint. **Recovery for 2025–26** introduced circular row `6d493bcd` without preceding heading `c3a6b311`. Both are on p. 20. The heading says 2030–31. Review inferred a conflict for 2026–27. Three of four claims passed mapping, one lost a proof link. Two cited assertions survived with zero fulfilled items. | Isolate the later-period distractor. Give each supported year with its own citation. If the earlier row remains missing, deliver the independently proven later year, name the gap once and omit the difference. With both verified, compute the requested difference in taka. No false conflict. |

These are expectations from captured passages, not current legal advice. Validate exact labels against the pinned source before scoring. The missing earlier-year row cannot be filled from an older test fixture.

| Release case | Initial search s | LLM path and provider seconds | LLM in / out | LLM / embed / rerank | Browser s, prior → release | Estimate |
|---|---:|---|---:|---:|---:|---:|
| Q01 | 2.512 | Plan 5.175 → coverage 4.127 → cancelled plan 1.061 | 24,822 / 1,083 known | 3 / 5 / 3 | 27.813 → 17.783 | $0.01297 + unknown |
| Q02 | 2.957 | Plan with draft 6.500 → verify 5.919 → verify 5.203 | 24,674 / 2,572 | 3 / 2 / 1 | 13.793 → 22.840 | $0.01133 |
| Q06 | 3.912 | Plan 5.948 → coverage 7.207 → draft 4.442 → verify 7.459 | 33,926 / 3,600 | 4 / 4 / 2 | 26.775 → 35.358 | $0.01450 |

**Three offline probes constrain the redesign.** They isolate mechanisms using captured text and simulated decisions. Missing live drafts, original selectors and verifier replies prevent exact causal attribution.

- **Q01** — With fixed test metadata and the same sources, `_guard_review_fulfillment` left the value partial for both circular-heading/Act-row combinations. Both same-Act combinations passed. The cross-source restriction has a legitimate purpose. Prefer intact local proof before composing across documents.
- **Q02** — Across 15 fixed claim controls with forced affirmative entailment, current mapping kept 5/8 positives and 1/7 negatives. Disabling `_bounded_entailment_guard` kept 8/8 positives **and 4/7 negatives**. A separate Bengali negation (না) vetoed three faithful first-meeting paraphrases. Narrowing the clause recovered them but lost the extension exclusion. Keep material qualifications attached. The earlier direct draft also failed verification.
- **Q06** — The predecessor query requires an earlier page start. Equal starts exclude a same-page predecessor. Actual SQL fields were not captured. Even supplying the saved heading to the parser retained the wrong row until the year and period label shared one line. Resolve structure before comparing sources. An unknown period cannot establish a contradiction.

## Phase 1 — Prove answer-first delivery

First assemble the three cases and reproduce the observable failures at [Level 1](#three-level-evaluation). Record the current Level 2 baseline before edits where authorized. Then make the following changes on one candidate revision. Use a separate pinned baseline checkout or captured baseline outputs for comparison. Avoid a permanent second route.

Paths in this section are relative to `backend/app/modules/conversations/`. **Runner** means `services/message_execution_runner_service.py`. Line numbers refer to `3c3a979`.

1. **Keep authorization and selection.** Retain project access, conversation snapshot, build/generation, document filters, source policy, hybrid retrieval, RRF, calibrated reranking and cancellation. In `grounded_context.py:35–153` and `context_builder.py:25–124`, use existing `ContextChunk` and `EvidenceBundle`. Start with the strongest coherent passage for each distinct target. Expand to the enclosing clause, heading, row or exception when needed. Deduplicate, then stop when additional passages add no material scope or support. Keep existing context caps as ceilings, with no fixed fill quota.
2. **Preserve structure proportionately.** Reuse `backend/app/composition/message_retrieval.py:73–78` and `modules/retrieval/repositories/retrieval_chunk_repository.py:36–120`. Allow same-page neighbors in the same authorized document, version and build. Prefer indexed section/table links and contiguous text. Stop at a competing heading or ambiguous join. Require period/category for an applicable rate, event and condition for an interval, and an exact locator only when claimed. Missing optional page, title or category metadata is harmless when the source establishes the fact. A bare title, proximity or publication date cannot establish applicability.
3. **Draft directly.** Change runner `prepare:839–1055`, `generate:1805–1867` and `_requires_answer_draft`. With usable scoped evidence, bypass mandatory planning, coverage and graph creation. Preserve clarification for material ambiguity and legitimate follow-up resolution. No evidence means no invented answer. Use `answer_draft.py:15–77` and `prompts/registry.py`. Give the question, relevant history, project guidance and labeled excerpts once. Ask for independently useful claims with proof IDs, attached conditions and concise gaps in the user's language. No copied graph, exhaustive schema example or duplicate topical checklist.
4. **Decouple drafts from planner IDs.** Runner `_render_structured_answer:5222–5339` assumes approved requirement/proof pairs. Bind direct claims to selected evidence, with no invented `reviewed_proof` or requirement IDs. In `answer_draft.py`, allow omitted optional fields, including empty requirement lists. Parse the response once and handle separable segment errors locally. A malformed notice, duplicate ID or unknown citation cannot disqualify unrelated valid segments. Never guess a source, salvage fragments from unreadable output or split a condition from its conclusion. In `grounding_service.py:986–1119`, supply the scoped excerpt even without planner metadata.
5. **Verify support once.** In `services/claim_entailment_service.py:121–381` and `grounding_service.py:927–1630`, send the original question, essential scope, shared labeled passages and short claim IDs. Judge each claim as written, including conditions. Replace the whole-batch validation at `services/evidence_repair_service.py:3351` and verifier line 288 on this path. Parse the bounded envelope once and match rows independently by unique ID, never by position. Bind the exact claim, scope and proof locally. An explicit negative, inconclusive evidence and technical failure are distinct. A missing, invalid or ambiguous row leaves only that claim unverified. An unreadable response or outage cannot confer approval. Preserve any still-valid prior approvals.
6. **Remove semantic vetoes in Phase 1.** Stop applying `_bounded_entailment_guard` as a second opinion on meaning, including the whole-passage negation comparison at `grounding_service.py:3931–3934`. Bypass `semantic_guards.py` domain grammar and subject/alias guesses for direct claims. Let the same verifier interpret obligations, exceptions, paraphrases and event roles against the governing clause **with its material exceptions**. Keep objective checks on cited identities, explicit values, units, bounds and arithmetic. A failed language heuristic cannot overturn verified meaning. Use the existing reversed-bound, swapped-event and extension negatives to test the replacement before rollout.
7. **Publish from one approved set.** Update runner `_select_publication`, `execution_contracts.py:384–603` and `terminal_outcome.py:55–80`. Use the same visible claims for citations, checkpoints, terminal status and all transports. No raw draft enters chat, SSE, GET or reusable history.

| Separate decision | Effect on what the user sees |
|---|---|
| Factual support | Publish only independently supported wording and verified calculations. Keep a supported conditional rule even if personal applicability is unknown. Have the draft separate the general rule from the personal conclusion. Never promote an unchecked verifier rewrite. |
| Relevance | Include facts that answer or materially qualify a requested part. Omit tangents even when true. Use the question and claim context in the same batch. No required relevance score, extra model call or exact wording match. |
| Completeness | Assess the visible response after selection. Missing parts affect the status and a short limitation, never the validity of retained facts. Missing optional coverage labels cannot block delivery or establish full completion. A caveat alone earns no answer credit. |

### Direct arithmetic in Phase 1

Q06 must work with `knowledge_repair` absent. Deleting the planner alone leaves no authorized pair. Runner `1471–1486` gates operands on reviewed proof, `_calculation_operands:4840–5041` attaches comparison requirement IDs, and `_verified_comparison_pairs:4810–4839` recursively requires full coverage and dependencies. Finalization `2097–2227` also derives the operation and proof links from the graph.

- **Draft the facts first.** Use the existing claim and source references. For an explicit calculation, let the draft identify the operation and operand references. In the same verification batch check the requested operation, direction and each value's meaning against the original request and scoped source. Treat proposed numbers and results as untrusted.
- **Calculate after operand approval.** For direct comparisons bypass `_verified_comparison_pairs()`. Adapt `calculation_graph.py:33–63,100–130` to accept the two approved source references directly. Bind each to its exact cited occurrence, requested period, comparable measure/category and compatible units. These may be established by source text. Never infer a pair from the first two amounts. Permit distinct periods only for the requested comparison. Reuse Decimal subtraction and precision checks without constructing a requirement graph, synthetic coverage or shadow IDs.
- **Render the computed value with both citations.** Use the verified operation for the magnitude label in `_render_supported_claims:4548–4565`. Respect explicit subtraction order, give the absolute gap for an undirected difference, and do no arithmetic for comparison alone. If direction, binding or an operand is unresolved, withhold only the dependent result and give the verified facts. Drop a derived result if either supporting claim is later removed. No extra verification call for deterministic arithmetic.

**Phase 1 checkpoint.** Run Levels 1 and 2 without speculative recovery. Test the existing complete two-year control and the incomplete Q06 packet with no planner requirements, coverage or reviewed proof. Verify signed, unsigned and comparison-only behavior. Fix the first demonstrated loss, then evaluate the original three in local Chrome. Defer broad deletion until delivery and safety are demonstrated.

## Three-level evaluation

### Why the old checks passed

| Inspected tests and utilities | Blind spot and decision |
|---|---|
| `tests/unit/modules/conversations/test_post_qa_contract.py:102–316,608–640`, `test_intent_and_proof.py:646–688` | `CapturedProvider.review()` supplies full checks, `answer()` copies them, verification approves exact matches and returns fixed usage. `journey()` supplies one preselected source, v24 and mock persistence. Even Bengali variants assert English amounts or “months”. Keep contract and failure tests. Replace three identical deterministic AGM repetitions with one and test language, event, locator and qualification against the captured context. |
| `test_phase2_completion.py:49–80,811–877`, `test_saved_timeout_replay.py`, `test_saved_coverage_wire.py`, `test_answer_delivery.py` | Fixture helpers echo valid identities. Some tests reconstruct responses, time or admission and assert old phases. `execute_contract` checks service events and message projection, not browser bytes. Reuse the clock, negative bindings, cancellation, calculation and projection checks. Retire exact planner order, selector counts and expired-phase expectations only after their behavioral replacements pass. |
| `tests/conftest.py`, `tests/integration/test_conversations_api.py`, `test_rag_journey_smoke.py`, `tests/evaluation/test_ci_smoke.py` | Echo/hash/noop and HTTP guards isolate tests. Integration covers DB, routes, errors, ingestion and cleanup. Journey smoke includes synthetic corpora and concept vectors. CI smoke uses lexical overlap. Keep these fast safety and wiring checks. None measures the actual model's reading of the selected text. |
| Prior private `kit/README.md`, `paired.py`, `chat.py`, `probe.py`, `journeys.py` | The eight scripted scenarios used controlled defects. The AGM source differed and comparison supplied both years. Reuse one damaged-supplement control. Keep the complete comparison as a positive arithmetic control, separate from the incomplete live case. |

The project `rag-evaluate` skill and Cursor shortcuts already distinguish offline diagnosis from authorized live work. Keep their isolation, capture privacy and cumulative spending rules. Do not enable paid HTTP in pytest.

### Freeze once

Use `artifacts/codex-runs/phase2-delivery-20261215/` locally. Take the **exact** Q01, Q02 and Q06 strings from `questions.json` at zero-based indices 0, 1 and 5. Match them to the user turns and saved assistant records. Record file hashes and mark fields **captured**, **reconstructed**, **synthetic** or **missing**. Do not commit private packets or change original captures.

- **Available** — `release-messages.jsonl` has normalized scope, initial review IDs, recovery branch assessments with rank, rerank/semantic scores, span hashes and offsets, selected IDs, usage, timing, terminal results and public citations. `release-source-check.jsonl` and `release-comparison-source.jsonl` contain five source excerpts. Verify joins by identity and hash. `release-chrome.md` captures the displayed result. Prior eight are in sibling `phase2-live-qa-20261215/messages.jsonl` and `qa-report.md`.
- **Missing** — All three initial `retrieval_trace` candidate, retrieval-selected and context-selected arrays are empty. Review IDs do not recover the full ranked input. Neither complete model requests/replies nor the rejected drafts survive. The earlier `kit/inputs.json` is reduced. Never describe a reconstruction as an exact live replay.
- **Smallest new capture** — First attempt a read-only join to the identical authorized build for missing text and structure. If rank inputs are still absent, capture one retrieval per missing question at the existing retrieval adapter boundary, without generating. Freeze ordered post-rerank hits **before conversation admission**, their scores, passage offsets, branch contributions, calibration, text, source hashes, effective filters and structural neighbors. Save pre-cutoff candidates and rerank results when exposed in that pass. Record authorized recovery results once only if needed. A fresh capture is a new matched baseline. Collect missing draft and verifier output during Level 2 to avoid a separate diagnostic generation. Never backfill historical scores from a fresh search.

### Level 1 · Offline, one case at a time

Extend the existing conversation pytest fixtures using `ports.py:35–100,218–260`, `journey()`, `execute_contract` and `DelayClock`. Replay ordered retrieval results, neighbor lookups and provider responses by request/purpose. Stub external search, reranking, embeddings, network and timing. Fail on unexpected calls. Run **real** admission, context selection, draft parsing, verification mapping, arithmetic and publication. Never stub the stage under investigation. Use a small sanitized fixture under `tests/fixtures/evaluation/` for shared controls and keep private source packets local.

Reproduce the pre-change boundary first. Q01 should expose cross-source dependency loss and a damaged optional selector. Q02 should expose the multi-clause polarity veto with an explicit positive stub and swapped-duration negatives. Q06 should expose the split heading and wrong-year conflict. Pair with a recovery timeout that retains an unaffected result and a changed-scope control that invalidates it. Reuse existing signed, unsigned and no-operation tests. After the change assert safe delivered facts and citations. Keep the original failures as baseline evidence, not permanent expected product behavior.

### Level 2 · Frozen retrieval with real LLM, primary development check

Use `backend/app/composition/evaluation.py:357–471,618–755`, `GroundedEvaluationAnswerAdapter.answer_for_case(execution_retrieval=…)` and the existing evaluation entry point. The hits-only adapter serves the first request and cannot perform a second search. Supply a small fixture-backed retrieval port for frozen neighbor and recovery lookups, with no network fallback. `rag-journey --replay-raw-retrieval` runs a separate query **after** the turn and cannot feed frozen generation.

1. Run current **A** and candidate **B** once each per question on byte-identical ordered inputs and authorized lookups. Pin project instructions, scope, clock reference, provider deployment, reasoning, sampling and comparable token ceilings. Retain each arm's actual evidence selection. Record unmatched lookups as missing replay data. Do not silently add live retrieval, translation, web or Cohere calls. If needed, isolate a downstream loss by replaying only that stage on identical selected text.
2. Capture the private model response immediately before parsing, including reused planner drafts, then the verifier response and final projection. Use evaluation-only capture, no hidden reasoning or secrets. Keep private under the run directory with limited retention. Do not widen `message_diagnostic_service.py:38–69` or public schemas. **Direct generation is B's own raw draft**, scored against the same independent labels. It costs no third generation call. A blocked before generation has no draft to score.
3. Compare the three checkpoints for each fact. Missing in context means selection loss. Present in context but missing or wrong in draft means generation loss. A correct draft removed by the verifier is a possible false rejection, requiring source review. An accepted claim lost or distorted in rendering is a publication failure. Only rerun the affected question after a material change.

The frozen mode is a **planned small extension** to the existing evaluation tooling. Add a local packet input and case filter to `backend/app/cli/rag_journey_cli.py` before the normal journey setup, without provisioning a project or ingesting a corpus. Do not introduce a separate CLI or imply the current raw-retrieval switch supports this mode.

### Level 3 · Local Chrome

After Level 2 demonstrates useful delivery and meets the safety requirements, check direct and Vite-proxied health, authenticated project, source/build identity and effective model settings. Use the local Test Lab in Chrome. Run Q01, Q02 and Q06 once each in fresh Regular conversations. Observe before sending. Record actual response bodies, IDs, timings, displayed text and saved messages where available. Mark missing capture explicitly. If local data differs, report a separate environment result.

Only after all three show useful, safe progress, run the original eight once in seven conversations, preserving Q03 → Q04. During Phase 2 include a focused streaming check. Parse fetch-SSE, compare approved text, citations, notices, IDs and terminal state to the same turn's GET and UI. Check Regular against its own GET. Independent live generations need semantic equivalence. Deterministic fixture projections should match exactly.

**Budget boundary.** The first Level 2 comparison is six executions, not six LLM calls. Level 3 starts with three messages. Before dispatch, bound all providers, retries, captures, messages and writes across arms and levels under explicit authorization and [existing cost controls](../features/provider_cost_controls.md). Cohere limits alone do not bound LLM use. Keep paid work outside normal tests. No live execution is authorized by this document.

### One comparison record per case

Use the existing run report. Fill the same fields for A and B, with B's raw draft scored privately. Keep actual text and provider replies in the private capture only. Use “unavailable” for missing evidence and “not reached” for skipped stages.

| Checkpoint | Record before → after |
|---|---|
| Retrieved → retained → supplied | Correct source IDs/ranks, exact selected spans and prompt evidence order. Mark governing heading, period, category, exceptions and any lost qualifier. |
| Raw draft → verification | Requested facts present, missing or wrong. For each claim record semantic verdict, evidence IDs, technical error, local override and first rejection reason. |
| Publication → user | Actual final text, supporting citations, omitted parts and first loss per fact. Distinguish technical failure, unsupported claim and correct abstention. |
| Work and result | Useful/full/partial, correct requested parts, false rejections, wrong acceptances, citation support, provider attempts and tokens by purpose, wall time and estimated cost. Report frozen and end-to-end timing separately. |

### Fast feedback on Windows

From repository root, these current offline commands cover the adjacent behaviors. Run only the relevant line. All **30 parameterized cases passed** in a combined focused run at the baseline. They are controls, not the new incident replay.

```powershell
$py = '.\backend\venv\Scripts\python.exe'
$c = 'tests/unit/modules/conversations'
$i = "$c/test_intent_and_proof.py"
$p = "$c/test_post_qa_contract.py"

# Threshold and meeting language controls
& $py -B -m pytest -q -p no:cacheprovider "${i}::test_threshold_language_variants_keep_the_same_approved_value"
& $py -B -m pytest -q -p no:cacheprovider "${i}::test_meeting_variants_keep_both_events" "${i}::test_duration_must_belong_to_the_same_event"

# Comparison, period binding and stale recovery
& $py -B -m pytest -q -p no:cacheprovider "${p}::test_saved_cross_page_calculation_publishes_both_citations_and_difference" "${p}::test_wrong_period_claim_cannot_reuse_current_schedule_proof"
& $py -B -m pytest -q -p no:cacheprovider "$c/test_saved_timeout_replay.py::test_changed_source_scope_cannot_restore_stale_partial_at_timeout"
```

Phase 1 should add one parametrized `test_incident_replay` in `test_post_qa_contract.py`. The planned selector is `& $py -m pytest -q "${p}::test_incident_replay[Q02]"`. Substitute Q01 or Q06. Aim for a local offline trio under 30 seconds. The full quality gate is separate.

## Phase 2 — Consolidate and delete

Work only on losses demonstrated by the three cases or the existing correction and safety controls. Preserve personal inputs, explicit corrections, source restrictions and period types. Keep domain policy in project configuration. Use one answer route across Regular, SSE and evaluation.

**One optional recovery.** A draft may identify a specific missing source fact that could change a requested result. Use one focused search and at most one supplemental draft for affected parts **before** the shared verifier. No recursive planning or further retries. Keep unaffected evidence and draft segments. Only material, applicable counterevidence can reopen them. If evidence was already verified, reuse approval only under unchanged text, scope, identity and qualifications. Ask for missing user facts instead of searching for them. Handle genuine supersession and same-scope conflicts through existing source relationships. Never weaken authorization or use web to bypass restrictions.

**Time policy.** Keep the existing 60 s standard outer limit, cancellation, provider caps and persistence margin. Reserve time for verification and publication before optional work, using existing estimates. Skip recovery if it cannot finish. Today evidence ends at 30 s and follow-up planning ends at 30 − 10 − 4 = **16 s**. Q01 started that call at 14.937 s. Remove those speculative nested cutoffs from the new path. Do not publish unverified text on timeout.

| Decision | File or function | Replacement and deletion condition |
|---|---|---|
| KEEP | `chat_service.py`, `execution_contracts.py`, `calculation_graph.py`, `quantities.py` | Keep scope, verified checkpoints, persistence, typed inputs, Decimal arithmetic, units, ordered operands and provenance. Missing operand blocks only dependent arithmetic. Keep comparison-only and reversed-order controls. |
| REMOVE | Runner `_requires_current_rule_coverage`, `_complete_initial_assessment_draft`, ordinary `repair_knowledge_evidence` entry and `_omitted_proven_deliverable_rows` retry | No rule-word, year or language trigger, pre-answer graph, embedded draft or automatic second verification. Retire once direct and partial outcomes pass. |
| MERGE | `turn_resolution.py`, `turn_resolver.py`, `context_builder.py`, repair `_requested_parts`, `_difference_intent`, `_period_comparison` | Preserve one trusted interpretation and literal user parameters. Remove repeated prose classification. Retain correction, negated calculation and operand-order regression coverage. |
| REMOVE | `services/evidence_repair_service.py` ordinary `_SearchPlan`, `_TurnProofMap`, `_guard_review_fulfillment`, `_validated_completion` review/retry branches and `_preceding_assessment_periods` | Delete the ordinary review loop, separate gap classification and PDF-specific year reconstruction. Retain shared provider parsing and integrity checks used elsewhere. |
| MAKE CONDITIONAL | `services/evidence_coverage.py`, `services/recovery_schedule.py`, `RequirementGraph`, `platform/providers/request_work.py` | Keep genuinely required authority and arithmetic dependencies, one optional action and the absolute clock. Remove unused schedule/graph code after checking other profiles and stored-message readers. |
| SIMPLIFY | `prompts/authoritative_compatibility.py`, `prompts/evidence_repair.py`, `prompts/evidence_coverage.py`, `prompts/registry.py`, `AnswerDraft.instructions` | Drop ordinary planner/coverage prompts, repeated full schema examples and topic lists. The old planner both permits a draft and forbids answering. Delete unreferenced prompt constants or files after checking remaining callers. |
| REMOVE | `semantic_guards.py` and redundant prose vetoes in `grounding_service.py:3673–3992,4140–4267` | Phase 1 bypasses them on direct answers. Phase 2 removes unused code and implementation-specific assertions after checking remaining callers. |
| MERGE | Runner `_publication_fulfillment`, `_publication_rejection`, `published_requirement_fulfillment` in `execution_contracts.py`, `terminal_outcome.py` | Compute fulfillment from approved visible results once. Remove duplicate closure and prose-based status inference. Keep old snapshots readable. |

## Acceptance and rollback

| Decision | Evidence and interpretation |
|---|---|
| Phase 1 offline | Reproduce each known mechanism or explicitly mark missing historical inputs. Candidate preserves sound siblings and rejects wrong period, swapped events, reversed bounds, invalid extension, forged/stale references and unsupported arithmetic. A malformed verdict cannot erase a separately bound valid sibling. |
| Useful delivery · Phase 1 | Aim for **3/3 useful** at Level 2 and again in Chrome. Count full plus useful partial responses, reporting each separately. Every case with defensible evidence must deliver the supported parts. A verified threshold without a locator, one independently established meeting rule or one supported year counts as useful partial. A refusal, generic caveat or unsupported conflict scores zero. |
| Full completion · separate score | Q01 needs the applicable amount and exact table. Q02 needs both rules and material qualifications in Bengali. Q06 needs both year-specific amounts, individual citations and correct difference. Report full answers out of three and correctly delivered items out of seven. A missing source can explain a partial but cannot turn it into a full answer. Require the complete two-year control to succeed independently. |
| Firm safeguards | No unsupported consequential claim, false conflict, unbound calculation, unauthorized source or user-visible unchecked draft. Every material factual claim must be traceable to its support. Investigate any omitted independently verified useful result. If no defensible result exists, explain why and record zero delivery without guessing. |
| Architecture | No mandatory planner, coverage review, graph or semantic routing call on ordinary turns. Target one retrieval pass, one draft and one compact verification batch. One justified recovery adds at most one supplemental draft. Record all attempts, including retries and cancellations. |
| Optimization goals only | Aim for ≤6 LLM calls on the trio without recovery, ≥30% less LLM input and ≥25% fewer instruction/schema bytes on matched ordinary cases. Track total attempts against the historical 27 and fresh baseline. Seek fewer production lines and duplicated tests. Never trim a material exception, suppress a verified answer or weaken safety to hit a target. |
| Timing goals only | Aim for median Chrome ≤15 s and each ordinary case ≤30 s. Report per-case wall time, tokens and estimated cost, flagging unknown usage. Three cases cannot establish p95. Missing an optimization goal alone does not block progression or trigger rollback. |
| Phase 2 finish | Review the original eight by answerable part. Preserve Q03 → Q04 corrections, Q05 language/locator, Q07 obligation versus permission and Q08 separate duties. Confirm Regular/SSE/GET consistency and no leakage. Report removed stages, functions, prompts and tests alongside delivery and safety. |

Keep quick checks separate from `make quality` and migration drift. On Windows use `& $py scripts/check_windows.py --target quality --dry-run` first, then the documented approved disposable integration setup in [Codex workflows](../learning/codex-workflows.md). Update [conversation behavior](../features/conversation_module.md), [reliability](../features/rag_reliability_contract.md) and [API documentation](../api/conversation_api.md) with implementation. Defer broad benchmarks, repetitions and production qualification.

**Rollback.** Keep Phase 1 separately revertible from Phase 2 deletions. Hold expansion for unresolved safety or delivery failures. Revert the candidate revision for unauthorized evidence, incorrect consequential claims, lost supported facts or transport leakage. Reuse the pinned corpus and settings. The baseline restores prior behavior only. Do not keep a permanent dual pipeline or enable a new default based solely on offline passes.

## Evidence and design references

- Release assistant IDs in Q01/Q02/Q06 order are `8b7424ce-9346-418f-8b75-e1c2e4dba063`, `4c4f062d-7894-46b9-bdbe-57c0697cb066` and `b38e977b-84c8-4f7d-96c0-54efaa6d2f60`. Release and prior message SHA-256 prefixes are `92585f2ca3ea1da0` and `0bee864b8e70706a`. The local LF-normalized runner matches release fingerprint `4e81de5b667f9fcc`.
- Project `f932c9e0-40af-4ff3-8704-ac3e542f2a8c`, build `74560cb1-3cb3-43df-bf84-9b90b20ad5ba`, generation 123, configuration `1f5e46063c2999c3…`. Cohere `embed-v4.0`, `rerank-v4.0-pro`, OpenAI `gpt-6-luna`, low reasoning, JSON-object mode. Historical `release_metrics.py` uses $0.10/$0.50 per million LLM input/output tokens, $0.12 per million embedding tokens and $0.0025 per rerank unit. These estimates exclude unknown usage. Live sampling details and HTTP/SSE bodies were unavailable.
- [Azure AI Search](https://learn.microsoft.com/en-us/azure/search/retrieval-augmented-generation-overview) and [Amazon Bedrock](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-how-retrieval.html) support straightforward ranked retrieval and independent retrieval/generation evaluation. [Layout-aware chunking](https://learn.microsoft.com/en-us/azure/search/search-how-to-semantic-chunking) supports preserving structure. [Adaptive-RAG](https://aclanthology.org/2024.naacl-long.389/) motivates variable effort, without justifying a new classifier here. [RAGAS](https://aclanthology.org/2024.eacl-demo.16/) and [ALCE](https://aclanthology.org/2023.emnlp-main.398/) motivate separating retrieval, faithful use, correctness and citation support. Use these distinctions with local labels, without adding evaluation dependencies.
