# Where a grounded answer gets lost

**RAG Builder · 17 December 2026 · v49 engineering review and change guide**

**Scope.** Rechecked against `main` at `b0fcf7a`, which includes the v49 work previously reviewed on `817191f`. Sections 2–7 preserve the earlier investigation and identify additional component checks. Sections 8–9 define the revised plan. This revision changes only this document. The v38–v49 labels identify saved evaluations and prompt versions.

**Reading guide**

[Decision and score](#1-decision) · [Evidence limits](#2-what-i-checked) · [Earlier attempts](#3-what-we-kept-trying) · [Function walkthrough](#4-walk-one-turn-from-http-to-the-saved-message) · [Eight traces](#5-where-each-answer-changed) · [Counterexamples](#6-failures-that-an-eight-question-score-will-miss) · [Measured work](#7-what-the-extra-work-actually-costs) · [File changes and deletions](#8-implementation-guide-for-one-focused-change) · [Acceptance](#9-how-to-verify-the-improvement-without-repeating-the-cycle)

## 1. Decision

**Keep the two-call direct path. Stop tuning it one question at a time.** The largest remaining design problem is that a later stage often needs to *rediscover* a decision the previous stage already made. A period is resolved and then normalized again. Evidence is selected and then made unavailable by citation choice. A value passes factual verification and then loses its period when used for arithmetic. A complete flag describes what the verifier saw before the final answer exists.

There is a second problem in the opposite direction. The code sometimes treats an easy check as proof of a harder fact. Equal amounts need not be the same economic fact. An ordered table need not contain bracket widths. A paragraph can cite the right section while changing what the section permits. Removing every check would make those errors more likely.

**Treat answer composition and exact operations as equal priorities in one cycle.** If the only changed outcome were the Q05 subtraction, the revised core score would rise from 3/8 to 4/8. That is a useful fix and insufficient evidence of a broader improvement.

| Priority | Loss to reverse | What demonstrates improvement |
|---|---|---|
| Answer the actual question | Q02 changed permission into duty. Q06 lost a separately supported explanation. Q09 answered a related count. | A faithful, explicit conclusion with sufficient proof reaches the user on original and unfamiliar wording. |
| Carry meaning into exact operations | Q05 lost a shared date. A separate probe showed that reversing citations changed a calculated fee from 30 to 40. | Correctly bound results survive natural phrasing and citation permutations. Conflicting tables cannot silently determine a total. |
| Preserve the result through delivery | Literal brackets were erased, optional failures could affect status and a resolved calendar could turn back into a clarification. | Independent results and literal text survive. The displayed limitation describes only the specific unresolved part. |

The biggest deletion opportunity is competing interpretations of a fact, a citation or a missing result. Compatibility exports and repeated pure formatting have a lower priority. Keep the existing calculator, source governance and one support batch.

### What happened to 7/8

| Same eight local cases | v48 | v49 | Interpretation |
|---|---:|---:|---|
| At least one useful supported point | 8/8 | 8/8 | No collapse in basic delivery. A useful response can still contain a serious error. |
| Explicit core requested results, no material error under the revised review | 7/8 | 3/8 | Q02, Q05, Q06 and Q09 changed category. Q03 remained evidence-limited. |
| Application status answered / partial | 6 / 2 | 5 / 3 | The application marked Q02 and Q09 complete in v49. |
| Published / attempted units | 24/25 | 27/28 | Includes calculation steps. More supported units can cover fewer requested outcomes. |
| Calls, generation + verification | 8 + 8 | 8 + 8 | No extra model stage in either set. |
| Median / sum of elapsed seconds | 7.66 / 66.88 | 7.58 / 61.30 | Small median change. One run per case limits interpretation. |
| Input / output tokens | 48,120 / 6,362 | 45,812 / 5,485 | Lower spend did not settle the quality question. |
| Estimated provider cost | $0.015986 | $0.014647 | Recorded local estimates, excluding live retrieval. |

The original [v48 scorecard](../../artifacts/codex-runs/delivery-v32/v48-eight-report.md) gave **5/8** under a stricter standard. The [v49 comparison](../../artifacts/codex-runs/delivery-v32/v49-eight-report.md) rescored v48 as **7/8** by treating a surplus calculation warning and weaker citation placement separately. Keep the rubric fixed when comparing versions. Even the revised score combines very different problems. The difference between “two signatories” and an explicit answer about shareholders should not have the same operational priority as turning permission into duty.

One real generation per case per version cannot establish a change in reliability. The evidence blocks and verifier system instructions matched. Generation wording changed and generated claims, references and verifier inputs changed with it. We can attribute specific losses to particular stages. We cannot assign all four losses to shortening the prompt.

## 2. What I checked

- **Baseline.** HEAD `817191fbee2b01cd967b21e53d42385f136204bc` plus 13 existing modified files. The aggregate diff before this report was 435 insertions and 434 deletions. Backend application code was **104 lines smaller**, tests grew by 86 and docs by 19. The overall line count hides the shift in responsibility. The current backend runtime fingerprint matched all eight v49 captures, `d2404debb891d22362290339447859312d3ca11b0ad81abbcd70f24591706b47`.
- **Recorded runs.** Compared packet hashes, ordered generation evidence, provider messages, returned drafts, verification decisions, selected evidence, final text and usage. The eight paired packet hashes matched. The recorded runs used OpenAI `gpt-6-luna`, low reasoning effort and structured responses. All 32 recorded provider calls stopped normally. Both versions used the same local source snapshot, build `74560cb1-3cb3-43df-bf84-9b90b20ad5ba`, metadata generation 123, configuration hash `1f5e46063c2999c34befc1f694f8493f9e258430c32ce8f1f34b5d46661a897b` before local overrides.
- **Reproduction in this review.** Replayed all eight through `ChatService.send_message` in memory using the existing journey setup and original captured model replies. Checked generation messages and verification requests, matching request-local handles and ignoring volatile message IDs. Kept Q07 → Q08 in one history. **8/8 final texts reproduced exactly.** Counted selected synchronous calls during that replay. This isolates application behavior for fixed replies. It does not measure fresh model performance.
- **Counterexamples.** Used separate, synthetic inputs against real functions and the in-memory journey. Where the test stipulated a positive verifier decision, it tests local behavior only. No synthetic verdict is counted as a model success. The Q05 sensitivity test changed only a transient operand binding in memory. The probes did not change repository files or provider settings.
- **Limits.** No new provider calls, live search, paid QA, server, database writes, browser or legal audit. The original runs checked saved content in temporary local tables. Database and UI code were reviewed statically. A separate synthetic formatting probe exercised the service stream and in-memory saved projection, without HTTP or a browser. All legal and monetary observations below compare delivered text with provided evidence. They are not independent findings about current law.

### What “same frozen evidence” really means

The [local driver](../../artifacts/codex-runs/delivery-v32/qa.py#L28) used `delivery12-20261216/qNN.json` and `calc/q07.json`, `calc/q08.json` under the ignored local artifacts directory. Q02 and Q03 are reconstructions. The other six are controlled sets with assembled evidence or simulated ordering. The cap in the salary fixture includes a paraphrase. Do not use these packets to infer the quality of live extraction, indexing or ranking.

The driver forces indexed-only execution with translation off. The staging policy allowed indexed-then-web. The driver overrides the [normal frozen lookup checks](../../backend/app/cli/frozen_journey.py#L69), permits a different query and stamps snapshot diagnostics on an uncaptured lookup returning no new rows. It still checks build and certain filters. Q08 actually sent a rewritten follow-up to retrieval while the frozen packet represented the original correction. The same rows would be returned even for a bad rewrite. Q03 had a captured supplement and incomplete predecessor coverage. Some other packets omit predecessor data. **Missing capture, zero search hits and missing corpus content are three different findings.**

Private drafts, diagnostic payloads and raw model responses are omitted. Local references in this document require the original checkout. See the [delivered examples](../../artifacts/codex-runs/delivery-v32/v49-eight-delivered.json), [ledger](../../artifacts/codex-runs/delivery-v32/v49-eight-budget.json), [earlier staging report](../../artifacts/codex-runs/staging-v31-20261216/report.md) and [original simplification plan](rag-answer-pipeline-simplification-2026-12-15.md).

## 3. What we kept trying

| Saved run | What improved or returned | What the sequence teaches |
|---|---|---|
| [v38](../../artifacts/codex-runs/delivery-v32/v38-eight-report.md) → [v39](../../artifacts/codex-runs/delivery-v32/v39-eight-report.md) | Separate operand references and a conditional balance worked. A grouped comparison and unconditional credit had failed. The extension cap then disappeared and a general rule was rejected for an included case. | The model can satisfy a carefully worded request once and miss a neighboring condition next time. |
| [v40](../../artifacts/codex-runs/delivery-v32/v40-eight-report.md) → [v41](../../artifacts/codex-runs/delivery-v32/v41-eight-report.md) | The broken calculation chain with a self-reference and nonexistent steps recovered. The extension disappeared again. The correct amount was attached to the wrong schedule name and approved. | Valid JSON cannot establish dependency meaning or source identity. Prose duplicates information already present in citations. |
| [v43](../../artifacts/codex-runs/delivery-v32/v43-eight-report.md) → [v44](../../artifacts/codex-runs/delivery-v32/v44-eight-report.md) | The extension came back first, then the waiver. The subsidiary qualification disappeared and a registration explanation cited the filing provision. | Success moved between related clauses. Per-question instructions competed with general answer composition. |
| v45–v48 targeted citation runs → [v48](../../artifacts/codex-runs/delivery-v32/v48-eight-report.md) | Both formation provisions were finally cited together. The direct dual-role reference then disappeared. The full gross calculation carried an unnecessary failure warning. | Keeping all proof in the prompt does not ensure the right subset reaches each assertion. An incidental loss contaminated the whole-answer status. |
| v48 → v49 | Removed concrete founder, deadline and withholding examples. The generation system message fell by 702 characters on ordinary cases, 1,213 on comparisons and 524 on calculation cases. Source naming and the salary warning improved. Four core results worsened. | Keep the reduction. Reintroducing each example would disguise the shared contract problems and still leave unrelated domains exposed. |

The [first controlled repair report](../../artifacts/codex-runs/delivery-v32/report.md) already documented Q02’s verb mismatch and Q09’s incomplete proof. We corrected the latest wording, got one successful response, then counted the next missing detail as a new problem. For a deterministic defect, replay the exact failing output and change one input. For semantic variation, compare the **draft, cited proof and judgment** before proposing a change. No amount of post-processing can recover a fact never drafted from a source that was never selected.

## 4. Walk one turn from HTTP to the saved message

Line references point to this working tree. The recurring files under [conversations](../../backend/app/modules/conversations) are [ChatService](../../backend/app/modules/conversations/services/chat_service.py#L236) (**C**), [MessageExecutionRunner](../../backend/app/modules/conversations/services/message_execution_runner_service.py#L381) (**R**), [GroundingService](../../backend/app/modules/conversations/grounding_service.py#L375) (**G**) and [ClaimEntailmentService](../../backend/app/modules/conversations/services/claim_entailment_service.py#L150) (**V**). Numbers after C, R, G and V are source lines. A branch may exit before the next row.

### Entry, scope and history

| Handoff | What the code does | Decision for a simpler path |
|---|---|---|
| [Router](../../backend/app/api/v1/routes/conversations_router.py#L255) → [get_chat_service](../../backend/app/dependencies/conversations.py#L131) | Resolves access and conversation, uses the pinned conversation configuration or effective project configuration, wires retrieval, model and request work. List, Regular and stream are separate adapters. | **Keep.** A correct answer from the wrong tenant, build, document or as-of date is a failure. |
| C236, 266, 433, 467, 497 → [RequestWork](../../backend/app/platform/providers/request_work.py#L396) | Both transports begin a request, snapshot a first scope, freeze a time policy and may read timing estimates. This first parse lacks the final reference time, project calendar and message identity. | Start accounting at entry. Avoid a full preliminary semantic parse just to choose a time budget. Reuse one correctly scoped parse wherever the policy needs it. |
| C1166, 770, 1124 → R381 | Commit the user message, load history and cited identities, bound resolver history, release the read transaction before provider work. Service state is copied into the runner again. | Keep transaction release and cancellation. Retain the configured message limit and apply the same narrower resolver history bound on fallback. Avoid repeatedly wiring objects already supplied at construction. |
| R440–481 → [turn_resolver.py](../../backend/app/modules/conversations/turn_resolver.py#L378) | Parse original scope with calendar and filters. Bypass standalone turns, try correction or presentation preflight, otherwise a history-dependent resolver can call a model. A historical ambiguity may require clarification. | Keep the cheap standalone path. A resolver is justified for a genuinely ambiguous reference. An irrelevant previous turn should not force reinterpretation. |
| [effective_retrieval_inputs](../../backend/app/modules/conversations/turn_resolution.py#L1469) → R483–550 → [TurnIntent](../../backend/app/modules/conversations/execution_contracts.py#L22) | Parses both original and effective text again, then mixes task, subject, periods, origin, uncertainty, facts and filters across copies. A period ambiguity triggers clarification before retrieval. | **Merge.** Preserve one original scope. Apply only resolved changes to it. Keep explicit document, metadata, temporal and source constraints outside any generated rewrite. |

**Reproduced outside the eight.** With a valid July-start UTC fiscal calendar and current-period resolution enabled, “What is the price for the current fiscal year?” resolved to FY 2026–27 at R440. The reparse at `turn_resolution.py:1501` lacked that calendar. R505 combined the ambiguity flags with `or`. The user got “Which year or period should I use?” and retrieval ran **zero** times. The phrase “this fiscal year” also differed from “this year” in a component probe. Adding phrases to a word list would leave the conflicting sources of truth intact.

**Change.** Feed the already resolved scope into `effective_retrieval_inputs`. For an unchanged query, carry it through. For a real rewrite, apply validated bindings once under the same reference time and calendar. Take the period, kind, origin and ambiguity together from the winning source. Preserve the strictest as-of and source filters. When the project calendar is disabled, a domain instruction alone does not establish a year. An unrelated business question must remain free of assumed tax periods.

**Correction journey.** [linked_scenario](../../backend/app/modules/conversations/turn_resolution.py#L1279) and `correction_preflight` use prior user statements to disambiguate a repeated amount. In Q08 the effective question inherited the assessment year and identity. It replaced gross with already-taxable income and added withholding. R1527 suppressed stale history and both model calls used the corrected wording. That prevented the earlier exemption from being applied twice. However, the rewrite dropped “no investments, tax credits or surcharge” as a group. A previous “no credits” may be superseded while “no surcharge” may remain true. Avoid turning the rewritten search string into the only user context. Retain unconflicted, relevant premises from the resolved turn, keep old assistant conclusions out of user facts and use the same premise set for both calls. [R3982](../../backend/app/modules/conversations/services/message_execution_runner_service.py#L3982) also deserves attention where fallback can reintroduce the full loaded history after resolution fails. Do not build a scenario graph.

### Retrieval, reranking and selection

| Handoff | Purpose and possible loss | Decision |
|---|---|---|
| R574–651 → [retrieve_rewrite_context](../../backend/app/modules/conversations/services/rewrite_retrieval.py#L497) | Reuse exact cited evidence for presentation follow-ups when source identity and current authority still hold. Otherwise search normally. | **Conditional.** Skip reuse setup for an ordinary new question. Retain change-of-version and authorization checks on actual reuse. |
| [SearchServiceRetrievalAdapter](../../backend/app/composition/message_retrieval.py#L208) → [SearchService](../../backend/app/modules/retrieval/services/search_service.py#L201) | Applies project/build scope, source policy, filtering, candidate lookup, hydration and diagnostics. A passage can be absent here regardless of the prompt. | Keep scope, hydration and provenance. Measure misses at this boundary on real captures. The frozen driver substitutes this part. |
| [HybridRetriever.retrieve](../../backend/app/modules/retrieval/retrievers/hybrid_retriever.py#L98) → `_rerank_candidates` at 723 → [duplicate suppression](../../backend/app/modules/retrieval/services/duplicate_suppression_service.py#L36) | Semantic and lexical branches, rank fusion, applicable modifier branches, score backfill and reranking. A degraded reranker may leave fused order. Scoped duplicates and contribution caps influence the returned set, with deferred backfill. | Do not equate rerank, fusion and admission scores. No evidence here supports lowering thresholds or increasing top-k. Exact same-scope copies can go. Identical rows under different governing headings can be distinct evidence. |
| R850 → [assess_and_select_knowledge](../../backend/app/modules/conversations/grounded_context.py#L41) → G392, 439, 514, 652, 750, 780 | Remove superseded material. Assess candidates with or without reranker evidence. Optional passage rescue can reassess the entire set and merge admissions monotonically. | **Reduce.** Reuse previous decisions if rescue changes nothing. Re-evaluate only affected decisions where corroboration permits. A failed rescue must never demote prior valid evidence. |
| [`_coherent_units`](../../backend/app/modules/conversations/grounded_context.py#L198) → [ContextBuilder](../../backend/app/modules/conversations/context_builder.py#L26) → [current authority](../../backend/app/modules/conversations/current_authority.py#L290) | Reattach governing context, recover predecessors, deduplicate contained passages, pack linked components under limits and check required authority after packing. An individually affordable expansion can displace another independent answer. | Prefer a self-contained governing passage and its required context before optional expansion. Keep multi-perspective ordering in that mode. Preserve the identity of the admitted row when aligning a prepended heading in `_align_winner_to_selected`. |
| R826–847, 904–1001, 1282, 1516 → prompt | Chooses direct eligibility, decides whether special evidence work is needed, applies source/web policy, then checks selected proof and provider contract capability. | Separate the user task from whether selected evidence can safely be used. Resolve the answer mode once. Skip building review-only data when the direct path is already established. |

**A structural mismatch.** In a synthetic chain C → B → A, a limit of two selected none. Three selected all. A draft citing C bound C and B only. `ContextBuilder.select` treats links as an undirected connected component and `parse_direct_draft` expands direct references. [Authority annotation](../../backend/app/modules/conversations/current_authority.py#L367) can replace the structural link set when attaching a compound provision. The same field is doing different jobs. This is a reproducible contract mismatch and a risk in larger documents. It did not cause the four observed regressions.

**Smaller fix.** In the existing coherent-unit construction, decide which heading, continuation or modifier the passage actually depends on. Preserve those required IDs when adding authority context. Reuse the resulting set for packing and proof. A common heading should not automatically force all sibling rows into every answer. Where A truly governs C, do not admit C without A. Where A is optional, drop only the optional material. No new graph or second pass over all documents.

### Routing and the older path

A single request currently has a task kind, several intent booleans, `inline_calculation`, `difference_order`, `simple_turn`, `direct_candidate` and a final `direct` choice. Prompt and schema selection repeat part of that decision at R1534 and R1905. Some are legitimate independent facts, such as provider capability. Several are competing interpretations of the same words.

| Synthetic question | Current predicate behavior under authoritative defaults | Practical consequence |
|---|---|---|
| “Do I need to register?” / “Must I register?” / “Must I register at age 21?” | Direct via `asks_about_duty` / eligible for heavier review / direct via a stipulated fact. The Bengali variant “আমাকে কি নিবন্ধন করতে হবে?” was a direct lookup. | Wording and an incidental fact change cost before evidence establishes any difficulty. |
| “Compare the cancellation policies.” | Comparison instructions ask for amounts, period and operand IDs. | A qualitative comparison gets a numerical contract. |
| “What is the difference between Premium and Basic?” / “Calculate the difference between Premium and Basic.” | Comparison with no executable difference order / calculation eligible for review. | A verb changes the execution family. Neither wording alone establishes a numerical operation. |
| “How much more is Premium than Basic?” | Lookup with a detected natural difference and comparison contract. | Independent flags can disagree even where the final route happens to work. |
| Equivalent “How much do I owe …” examples with USD 600 and CAD 600 | Recognized USD reaches inline calculation. CAD fell back to lookup in the probe. | Currency recognition and turn routing are coupled. Never silently convert an unknown currency. |

These examples test **scope and route predicates** offline. The final route also depends on source authority, selected evidence, presentation mode and provider support.

Use the existing intent to choose ordinary prose, a genuinely requested numerical comparison or an executable calculation. Use the same choice for template, response schema and executor. If the task is qualitative, the ordinary evidence-backed answer can compare it. If units are uncertain, preserve the rule or method. Reserve special handling for unresolved applicability and source requirements. Remove the dependency on a particular English verb or the presence of any user fact.

**Boundary of the proposed cut.** [`repair_knowledge_evidence`](../../backend/app/modules/conversations/services/evidence_repair_service.py#L3512), `_validated_completion` at 2883, `_guard_review_fulfillment` at 1144, [evidence coverage](../../backend/app/modules/conversations/services/evidence_coverage.py) and [recovery scheduling](../../backend/app/modules/conversations/services/recovery_schedule.py) still exist for special paths. They can plan, review, recover and checkpoint. No reviewed execution was observed here. Keep them out of ordinary execution and measure actual entry by reason before deleting code used by historical, authority-sensitive or other configurations. A large file is not proof that it slowed these cases.

The indexed-then-web decision at R1282 precedes drafting. A missing fact discovered after generation cannot retroactively trigger it. Indexed-and-web uses separate balancing. Preserve opt-in source scope and historical restrictions. A previous `not_requested` diagnostic alone cannot tell us a web search would have helped. Do not add a general after-draft web call.

### Prompt, structured generation and recovery

1. **Build the prompt.** [PromptBuilder.build](../../backend/app/modules/conversations/prompt_builder.py#L73) combines the reference date, project profile, domain instructions, [direct templates](../../backend/app/modules/conversations/prompts/registry.py#L20), untrusted evidence and applicable history. [`labeled_evidence`](../../backend/app/modules/conversations/answer_draft.py#L111) assigns E1…En in final selected order. The explicit boundary around untrusted evidence is essential. Every generation received the same 2,377 characters of project instructions, even for unrelated subjects. The ordinary direct platform instructions were roughly 600 characters. Inspect the **assembled** request before tightening that small part again. Review project defaults separately without overriding project policy in code.
2. **Choose and budget the right contract.** R1516–1597 and [R1893](../../backend/app/modules/conversations/services/message_execution_runner_service.py#L1893) choose prose, difference or ordered calculation schema. [The adapter](../../backend/app/platform/providers/implementations/openai_compatible_chat.py#L85) supports a strict structured contract on this path. The earlier JSON-only concern is not an explanation for v49. The runner forecasts the prompt and can mark evidence insufficient as `CONTEXT_SELECTION_EMPTY` on overflow. R1631 still carries the selected list. C349 uses that list to decide whether to generate. [The provider wrapper](../../backend/app/platform/providers/request_work.py#L746) checks the actual call again. Those decisions can disagree. A budget shortfall is different from absent evidence. Keep the actual budget enforcement. Use the forecast only to reduce optional context before dispatch or report the real cause. Never cut a required row mid-proof.
3. **Generate privately.** Regular collects the structured response. Streaming also accumulates the draft privately. The UI should see progress and the approved result, never provisional JSON or unverified claims. The direct path gets no automatic second attempt to improve the wording.
4. **Parse once.** [`decode_envelope` → `parse_direct_draft`](../../backend/app/modules/conversations/answer_draft.py#L148) checks envelope, finish reason, per-row shape, unique references, E labels, linked proof and previous calculations. Valid siblings can survive a bad row. Preserving the position of failed arithmetic prevents later references from silently pointing at a different result. Keep this. Lines 279–281 turn an entirely uncited draft into `draft_empty` even though the issues say `missing_proof`. Retain the existing invalid-segment diagnosis instead. Missing references are not evidence of a corpus gap.
5. **Recover only a specific missing period.** [R1956–2160](../../backend/app/modules/conversations/services/message_execution_runner_service.py#L1956) checks two explicit same-kind periods, one missing target, source snapshot, retained answer, space and time. It may search once more, admit new units under remaining budget, draft the delta and verify together. This can cost a third LLM call. The old “every extra passage has to fit” check is already gone. Preserve the existing prefix and no-op on timeout. Current eligibility re-reads periods from the prose. Selection looks for year-matched money or numbers, excluding a standalone percentage. A single target-bearing delta row then admits the entire parsed delta and clears the missing flag before verification. Use the same applicable evidence binding as arithmetic. Credit recovery only when the new requested fact actually survives. Avoid a generic recovery pass.

### Verification, calculation and publication

The order depends on the operation. Treating every answer as “generate → verify → format” conceals the most important difference.

~~~text
Ordinary          parse → one verdict batch → bind literal facts → publish surviving claims
Ordered steps     parse → compute steps → one verdict batch on equations and rules
                        → retain supported steps with valid parents → publish
Two-sided gap     parse → one verdict batch on facts and proposed direction
                        → bind each fact → compute difference → publish with both parents
~~~

| Handoff | What happens | Where to simplify |
|---|---|---|
| [R2162](../../backend/app/modules/conversations/services/message_execution_runner_service.py#L2162) → G940 → [G1650](../../backend/app/modules/conversations/grounding_service.py#L1650) | Bind the request and selected evidence. Direct drafts return through `_map_direct`. Legacy lexical, embedding and graph-backed claim checks are separate paths. | Keep that early exit. Deleting an inactive legacy matcher will not unblock an ordinary draft. |
| G4857 → [calculation_graph.py](../../backend/app/modules/conversations/calculation_graph.py#L56) | Resolve user inputs, source amounts and earlier results. Compute steps with decimal arithmetic, inherited evidence and labels before semantic review. | Let code own references and equations. Ask the model to choose the applicable rule, operands and assumptions. Never ask it to repeat the rendered equation. |
| [V150–272](../../backend/app/modules/conversations/services/claim_entailment_service.py#L150) | Hash short request-local handles from claim and context. Rebuild evidence labels, restrict the request to nominated proof, linked context and limitations. One structured batch returns support, relevance, reasons, overall completeness and optional difference approval. | Reuse the evidence representation for the same selection. Keep valid unique verdicts when another row fails. A missing verdict is a technical uncertainty. Do not parse a free-text rationale to override its decision. |
| G1668–1749 → [G4922](../../backend/app/modules/conversations/grounding_service.py#L4922) | Support can still fail on relevance, unresolved authority, invalid dependencies, amounts or explicit contradictory duration bounds. A successful row gets a bound approval and evidence snapshots. | Preserve objectively checkable invariants. Resolve a value once and return its usable provenance along with success. Avoid separate interpretations for a displayed fact and its use as an operand. |
| [R4902](../../backend/app/modules/conversations/services/message_execution_runner_service.py#L4902) | After verification, `_direct_difference` checks proposed operation, IDs, units, periods, direction and category consistency, then calls `source_difference`. A mismatch drops the result only. | Consume the actual two bound operands and order. Keep explicit signed order and magnitude distinct. Avoid reinterpreting a natural comparison after its direction is verified. |
| [R4382–4454](../../backend/app/modules/conversations/services/message_execution_runner_service.py#L4382), R4663, 4719 → [publication_integrity.py](../../backend/app/platform/domain/publication_integrity.py) | Match approved text, evidence and request context, reject damaged units, then walk direct claims in order. A derived result can be shown only with its surviving inputs. The graph-backed loop below the direct return is separate. | Keep the compact final integrity check. Verification establishes approved dependencies. Publication establishes delivered dependencies. Those are different facts when a parent is damaged later. |
| R2775, [R4818](../../backend/app/modules/conversations/services/message_execution_runner_service.py#L4818), [R4596](../../backend/app/modules/conversations/services/message_execution_runner_service.py#L4596), R3048 | Build snapshots, filter and renumber surviving citations, render direct content once with nearby references, optionally attach one limitation. | Keep the single render. Stop inferring a missing period by running `extract_year_ranges` on rendered prose. Use surviving evidence and results. Generate previews from actual bound spans where available. |
| [R4491](../../backend/app/modules/conversations/services/message_execution_runner_service.py#L4491), R3110 → [terminal_outcome.py](../../backend/app/modules/conversations/terminal_outcome.py#L10) | Combine verifier completeness with missing inputs, unresolved facets, rejections, truncation, missing periods and calculation failures. Terminal projection chooses answered, partial or failure. | Compute one final coverage decision from delivered work. Use the same missing result to select any notice. Keep technical failure distinct from insufficient evidence. |

### Persistence and the reader

R3203 seals the final result. [`VerifiedAnswerCheckpoint` and finalization contracts](../../backend/app/modules/conversations/execution_contracts.py#L466) support the deadline path at R1705. [C863–949](../../backend/app/modules/conversations/services/chat_service.py#L863) and C1191–1267 persist the assistant turn and handle commit acknowledgement separately from optional telemetry. A successful provider response alone cannot establish delivery. Keep the checkpoint for verified progress, transaction boundaries, cancellation and acknowledgement behavior.

Regular response, [stream done event](../../backend/app/modules/conversations/services/chat_service.py#L1061) and saved-message reload use [message projection](../../backend/app/modules/conversations/schemas/message.py#L191). [Test Lab](../../frontend/src/features/lab/TestLab.tsx#L125) derives UI indicators from application flags and optional text checks. A green indicator cannot prove that the question was answered accurately. Compare actual text, citation identities and terminal status across transports, including saved GET. The saved local results support text equality only.

**Unnecessary payload.** All eight saved v49 assistant projections carried the same 2,377-character project instructions in `metadata.normalized_scope.project_defaults`, `metadata.turn_resolution.normalized_scope.project_defaults` and `metadata.execution.normalized_scope.project_defaults`. That is 7,131 characters of project policy per message before serialization. Locally reserialized examples were roughly 46–124 KB for 198–1,615 bytes of answer text, including trace fields. These sizes describe local objects. Wire traffic was not measured. Check the intended audience and existing response contract. Duplication is confirmed. The traces do not establish unauthorized access.

Keep one private effective scope and a stable identifier. Project a small public subset at the common response boundary. Do not expose internal prompts or private reasons by default. Preserve authorized diagnostic access and read-time sanitization for old records. Check consumers before removing fields. The sealed checkpoint does not need to duplicate a large mutable operator diagnostic to guarantee answer recovery.

## 5. Where each answer changed

### Funnel from the v49 captures

“Seen at check” counts unique evidence excerpts supplied to the verifier. Each assertion still nominates its own proof. “Cited” counts distinct final citations. Shrinking the set is often correct. The diagnostic question is whether a **needed** source disappeared.

| Turn | Frozen candidates | In generation | Seen at check | Cited | Generate / verify seconds | First confirmed issue or success |
|---|---:|---:|---:|---:|---:|---|
| Q02 | 12 | 5 | 1 | 1 | 3.72 / 2.88 | Draft changed permission. Verifier accepted it. |
| Q03 | 12 + 12 supplement | 10 | 1 | 1 | 3.91 / 1.92 | No usable earlier-year amount established in the packet. Good partial. |
| Q05 | 9 | 9 | 2 | 2 | 3.64 / 2.56 | Both amounts and direction approved. Local operand lost the shared year. |
| Q06 | 3 | 3 | 1 | 1 | 4.17 / 3.74 | Generation attached only the filing provision to a registration explanation. |
| Q07 | 7 | 7 | 5 | 5 | 6.73 / 4.01 | Complete calculation survived. |
| Q08 | 7 | 7 | 3 | 3 | 5.59 / 2.80 | Corrected base and balance survived. A material condition was one paragraph away. |
| Q09 | 4 | 4 | 3 | 3 | 4.34 / 2.95 | Draft answered a related count and omitted the bridging provision. |
| Q10 | 4 | 4 | 4 | 4 | 4.16 / 3.60 | Four supported statements reached the reader. |

### A. Q05 demonstrates a false rejection after semantic success

The user asked for two categories in **one** assessment year and how much more one received. This is the most certain recoverable loss.

1. The request resolved to assessment year 2026–27. The selected statutory heading E3 covers **both** 2026–27 and 2027–28. A linked continuation E4 supplies the category amount. The general amount occurs twice under that heading, as an initial band and a later width.
2. In v48 the generator used guidance E1/E2 and repeated the year. It also duplicated the gap in prose and an equation. In v49 it used the statutory evidence, explicitly dated the first statement and naturally omitted the repeated date in the second. Both quoted amounts were independently cited.
3. The subtraction proposal referenced the correct two assertion IDs in the requested direction. The verifier supported both, returned `difference_valid=true` and judged the answer complete. Null category labels did not cause this failure.
4. [G4957–5018](../../backend/app/modules/conversations/grounding_service.py#L4957) found both values in applicable proof. However, the operand's typed period comes from `_comparison_period_keys(text)`. Its fallback only runs when a bare date range is present. The first operand got `[(assessment, 2026, 2027)]`. The second got `[]`.
5. [R4943–4946](../../backend/app/modules/conversations/services/message_execution_runner_service.py#L4943) requires exactly one typed period per operand when periods were requested. It returned before subtraction. The reader got Tk 450,000 and Tk 400,000 followed by “পার্থক্য যাচাই করা যায়নি।” The publication filter never had a difference to drop.
6. **Isolation test.** After checking the cited matching occurrences against the single requested year, I supplied just the missing typed binding in memory. The unchanged `_direct_difference` produced **৪৫০০০০ − ৪০০০০০ = ৫০০০০ টাকা**. This confirms the arithmetic blocker. It is not a new published response or evidence that arbitrary missing dates can safely be inferred.

**Better ownership.** At the existing quantity match, retain the intersection of requested period, explicit claim period when present and typed governing source periods. For a shared single-period question the second sentence may inherit that period **when the cited source establishes it**. A multi-year heading can have one applicable intersection. A two-year request with indistinguishable sides cannot safely inherit either year. Preserve kind, unit, subject and actual source occurrence. A claim can be supportable while an operation using it is ambiguous.

There is a second issue here. G4994 picks `matches[0]` and G5006 extends the span to the last matching occurrence in that chunk. In this case the interval 298–381 covers more than one row. That is not a unique cell. Retain the precise matched row when distinguishable, or retain the governing passage honestly when several instances agree. Do not use first-match selection to resolve contradictory categories. The two approved facts must survive either way.

### B. Q02, Q06 and Q09 have different semantic failures

**Q02 · distinguishing a permission from an obligation.** The selected excerpt E3 contains an annual rule followed by a distinct first-meeting provision using “করিতে পারিবে”. The draft said “করতে হবে”. Both deadlines, the waiver, later-meeting limitation, application window, authority and controlling extension limit survived. The verifier treated the first proposition as supported while restating it with the permissive “যায়”. Publication reproduced the approved text faithfully. There is no evidence of a renderer changing the verb.

[The verifier already forbids this reversal](../../backend/app/modules/conversations/services/claim_entailment_service.py#L118). Another synonym list would not reliably separate an ordinary obligation from a qualifying permission in the same paragraph. Keep the operative clause with its attached qualification. If changing the existing check, replace general repetition with a short direction to judge the **exact sentence being published** against the applicable clause, including what is permitted, required or conditional. Do not publish the rationale as a replacement or mechanically translate it. This remains a probabilistic risk even after simplification.

**Q06 · a cited paragraph claims more than its evidence.** The packet contained procedure, the filing triggers in section 166 and the registration provision in section 261. All three reached generation. All three draft rows pointed only to E2, section 166. The verifier therefore saw only E2. A paragraph mixed a useful distinction about holding an identifier with a further account of who registers under section 261. The batch rejected the combined paragraph and kept the filing triggers and exceptions. That rejection is defensible for its actual proof. Lowering the verifier threshold would allow a weakly cited explanation.

Give the user the governing answer first. A second independent explanation can carry another provision. Where an inference actually depends on both, cite both on that point. The source should travel with the claim. Adding a citation in the renderer after verification cannot repair this.

**Q09 · an answer about a proxy.** E1 covered directors, E2 formation, E3 subscription and E4 overlapping roles. All four were in the prompt. Generation gave two signatories and said the three friends could be shareholders. It never made the requested minimum shareholder conclusion explicit and did not nominate E3. The verifier received E2, E1 and E4. It approved all three statements and marked the response complete even though its rationale qualified what the formation section alone established. Both director minima and the overlapping-role answer were useful. v48 had made the formation connection explicit but missed the direct overlapping-role citation.

This is a gap between the requested concept and the drafted one. No post-publication deletion caused it. Ask for the requested result in the user's terms, with its supporting provisions. A correct adjacent fact may still be a useful partial. Widening verifier evidence alone would not create the missing sentence.

**Implication for this cycle.** Compare the actual draft, nominated evidence, verdict and final result separately. Section 8A addresses the missing or misstated conclusion. Section 8B tests whether existing companion evidence can support a proposition that was drafted correctly. These interventions solve different failures.

### C. Q03 shows where to stop

A user asked for two years and the difference. Ten initial excerpts went to generation. The later amount was present. No usable earlier row was established. The draft retained the cited later figure and named the missing earlier period. The additional lookup returned 12 candidates. Six remained after the initial candidate filters. After admission and period-aware filtering there was no qualifying additional unit. No supplementary LLM generation ran. The surviving figure was verified and delivered with a specific limitation and no invented difference.

This is an appropriate safe partial. A better score would require the actual earlier governing row. Distinguish a document absent from the build, a relevant row lost in extraction, a search miss, an unavailable preceding heading and an admission loss. The smallest further evidence is the relevant indexed row and heading identity, the actual scoped candidate order before and after reranking and the admission reason for that identity. The frozen result does not justify a higher search limit, another recovery pass or a claim that the corpus lacks the provision.

### D. Q07 → Q08 shows both the value and the cost of deterministic arithmetic

| Checkpoint | Q07 | Q08 |
|---|---|---|
| Premise | Gross 1,200,000, no adjustments in the original scenario | Corrected 1,200,000 already taxable and 25,000 withheld |
| What the model produced | Nine rows, five operations. Divide the base by three, cap it, subtract the exemption, apply ordered brackets and compare the floor. | Four rows, two operations. Apply brackets to the corrected base and subtract the stated withholding. |
| Independent arithmetic against this fixture | min(400,000, 500,000) = 400,000. Taxable 800,000. 300,000 × 10% + 100,000 × 15% = 45,000, above the supplied floor. | 300,000 × 10% + 400,000 × 15% + 100,000 × 20% = 110,000. If the adjustment is creditable, 110,000 − 25,000 = 85,000. |
| What reached the reader | Both requested results with working and no false failure warning. | Both results. The deposit condition was stated separately from the balance. |

The calculation prompt offered 20 and 21 keys respectively. The schedule operation only needed the base and governing table. Exposing every extracted number increases the chance of selecting a width as a rate, an example as a rule or the wrong numbered node. Keep internal offsets and IDs stable. Omit schedule-only cell choices from the model-facing list when code already consumes the table. Preserve separately usable caps, factors, floors and the source text. Keep `previous` for simple chains and explicit prior references where genuinely needed. Do not add a new expression language.

The Q08 balance depends on a condition that is **not an arithmetic parent**. If the condition sentence is rejected but both numeric inputs survive, dependency closure alone cannot preserve that qualification. Keep the assumption in the result label, as the calculation template already requests, and judge the labeled result as a unit. Avoid building a second graph for prose. A subtotal remains useful even if the adjustment is unproven.

### E. Q10 is a useful control

The staging export recorded five supported attempts followed by `incomplete_publication`. The available export does not include the private rejection reason. Numbered-list punctuation reproduced a historical failure mechanism. It does not establish the historical root cause. In current [`complete_publication_unit`](../../backend/app/platform/domain/publication_integrity.py#L31) reviewed text tolerates a closing list marker. The local v49 run published all four claims with all four cited excerpts. A separate damaged control, “The monthly fee (USD 25.”, was correctly withheld despite a stipulated positive verdict. Keep corruption and identity checks. Do not build another prose grammar or remove the last integrity check to improve the score.

## 6. Failures that an eight-question score will miss

### A plausible wrong total can pass structural checks

I exercised [`_source_operands` → `_inline_steps` → `_schedule`](../../backend/app/modules/conversations/grounding_service.py#L4693) with a USD 350 base and two equivalent **progressive** tables. The examples use a fictional fee schedule.

| Representation | Row one | Row two | Row three | Correct | Local result |
|---|---|---|---|---:|---:|
| Widths | First USD 100 at 0% | Next USD 200 at 10% | Remaining at 20% | 30 | 30 |
| Cumulative upper bounds | Up to USD 100 at 0% | Up to USD 300 at 10% | Remaining at 20% | 30 | **25** |

The second calculation consumed 100 at zero and the remaining 250 at 10%, then stopped. The correct second width is 300 − 100 = 200, leaving 50 at 20%. G4748 takes the first table-like cited chunk. G4781–4854 checks ordering, rows, cell positions, remainder and layout, then subtracts the first cell as a width. A correct cell count says nothing about the meaning of that cell. The model is told that code computed the equations. This is a demonstrated local arithmetic error. It is unknown whether the verifier would have caught this particular result.

**Recommendation.** Establish the applicable table and meaning of the first column once, before executing the existing operation. Use already available column semantics when unambiguous. Convert established cumulative limits to adjacent widths once. If the representation is genuinely unresolved, show the rule, base and any reliable subtotal without a fabricated total. Do not infer widths merely from increasing numbers, pipes or the first table in the citation set. Do not add a catalogue of English and Bengali row-name tests. If the present inputs cannot distinguish the two representations, leave that arithmetic unresolved until the existing generation step can convey the distinction economically.

### The same assertion has different numerical standards

These component probes assume an already positive semantic verdict. They isolate the **local guard**. Actual user harm is unproven.

| Input and proof | Observed | Logical flaw |
|---|---|---|
| “AY 2025–26 fee is USD 75” against FY 2025–26 with the same amount | `_direct_values_bound` returned true for an ordinary fact and false when asked to collect a comparison operand. | Period-kind consistency depends on what the caller plans to do with the fact. |
| Same claim against 2024–25 | Rejected without a user premise. Accepted when the user also said “I paid USD 75. What is the fee for AY 2025–26?” | G4968 skips a quantity matching a user value and currency. A payment and a source-defined fee can be equal without being the same fact. This bypass did not supply a valid comparison operand. |
| A source cap without a repeated year in an otherwise applicable provision | G4717–4729 can exclude it from calculation choices unless linked period text or matching `applicable_period` exists. | Do not require every continuing rule to repeat a schedule heading. Equally, a current document alone cannot establish applicability to any historical year. |

The first two are reproduced. The third is a code-path risk. Use the existing user-input identity for a user premise and the actual proof occurrence for a rule. Reuse established applicability from the governing provision or validated link when available. Do not exempt a sourced obligation solely because it matches an amount the user supplied. Avoid trying to infer all economic roles from prose. Preserve [bilingual quantity normalization](../../backend/app/modules/conversations/quantities.py#L108), signs, scales, units, exact source identity, decimal math and unequivocal opposing bounds.

### Removing punctuation can erase the answer

[`parse_direct_draft` lines 237–242](../../backend/app/modules/conversations/answer_draft.py#L237) remove apparent inline citation syntax from the text before verification. [`_render_supported_claims` lines 4617–4625](../../backend/app/modules/conversations/services/message_execution_runner_service.py#L4617) strip numeric brackets again. The integrity helper also strips those patterns for its own check. The system already has structured `proof_ids`.

I ran two plain lookups through the real direct service with matching synthetic source text and draft, a stipulated positive batch, in-memory persistence and both Regular and service streaming. In each case the verifier **already saw the altered text**. Both delivery paths and the saved projection agreed on the wrong result.

| Source and original draft | Verifier received | Delivered |
|---|---|---|
| `The first value is items[0].` | `The first value is items.` | `The first value is items. [1]` |
| `Use field [2] in the invoice.` | `Use field in the invoice.` | `Use field in the invoice. [1]` |

A parser-only check also changed `Valid configurations are [1, 2].` to `Valid configurations are.`. This is an actual loss of information before any semantic judgment. A real verifier might reject the broken sentence. It cannot restore the missing characters.

**Remove the general bracket scrub from the direct prose path.** Use structured proof references as the only source of citation links. Handle an unambiguous provider marker once before approval. Preserve literal source notation. Never let model-written numeric text create a clickable citation or bind to another document. [Test Lab scans all bracketed numbers](../../frontend/src/features/lab/TestLab.tsx#L2733) and [turns in-range numbers into links](../../frontend/src/features/lab/TestLab.tsx#L2888). Update both consumers together to use application-generated citation placement from the existing claim evidence. Removing only the server scrub would leave a second ambiguity. Keep legacy free-text marker handling isolated from structured direct claims. Do not extend the regex with a list of technical exceptions.

### A year near a table is not necessarily its governing year

The following controls exercised [`_period_clause`, `_period_heading` and `_direct_values_bound`](../../backend/app/modules/conversations/grounding_service.py#L4574). The requested claim was a USD 75 fee in AY 2026–27, with both simple and operand checks. The vertical separators below are literal table delimiters.

~~~text
Evidence                                                   Local observation
AY 2025-26 USD 75 and AY 2026-27 USD 90                    Correctly rejects 75, accepts 90
AY 2025-26 | USD 75 | AY 2026-27 | USD 90                  Accepts BOTH 75 and 90
AY 2025-26 | AY 2026-27  [next line]  USD 75 | USD 90     Rejects BOTH 75 and 90
For comparison, see AY 2026-27.
Unrelated service fees
Fee | USD 75                                              Accepts 75 for the comparison year
AY 2026-27
New rates
Published in FY 2025-26.
Fee | USD 75                                              Rejects 75 for the actual heading
~~~

A pipe makes G4584 return the whole clause, allowing both years to support either cell. The upward heading scan skips lines containing pipes, then takes a nearby year-bearing line even if it is commentary. The previously reported explicit “2030–31 rate table” following a comparison sentence now wins correctly. A legitimate wrapped multi-year heading also works. The earlier repair fixed those shapes and left other representations inconsistent.

**Change the evidence unit.** When the captured structure already pairs headers and cells, use that relationship. A date in a different column or a publication note should not override it. For unstructured passages, keep the local clause or genuine governing context and let the existing semantic verifier assess meaning. Where the layout cannot identify an operand, retain the supported qualitative description or single clearly bound amount. Do not infer that every cell in a multi-year row belongs to every year.

### Completion can be too generous and too strict

I exercised the real parser, mapper and publisher in the existing [`direct_turn` fixture](../../tests/unit/modules/conversations/test_post_qa_contract.py#L1481) with controlled judgments to isolate this contract.

| Control | Current behavior | Desired behavior |
|---|---|---|
| Request both Plan A and B. B references unknown E99. A is supported. The batch returns complete. | B disappears before the batch. A alone can be `answered / verified_answer`. | Preserve A. B is a known missing requested result in the example. |
| Same request. B is unverified, yet the batch reports complete. | All handles have decisions, so A alone can still be complete. | Coverage should describe what the supported subset answers. |
| An optional fact fails while the requested calculation survives | G1711–1714 and R4496–4515 can lower overall status for a local amount failure, failed extra calculation or a publication rejection. | A missing optional explanation must not create a warning that a delivered total is unavailable. |
| All rows lack proof IDs | Issues identify missing proof. Top-level reason becomes `draft_empty`. | Retain the existing structural cause for operators. Do not tell the user that the corpus was searched exhaustively. |

A single `complete` flag is a useful **semantic estimate**. It cannot prove an arbitrary multi-part question was answered. `DirectBatch` already has per-claim relevance, support and overall completion. Use them separately. Ask the current verifier to assess the supported text as the reader will see it. Have code account for specific requested computations, explicit missing periods and known losses after that judgment. For ordinary open-ended questions, avoid guessing which optional sentence was mandatory. If an apparent complete result is uncertain, qualify the status without suppressing valid text. Do not create a hidden checklist or downgrade every response with one discarded row.

The v49 Q02 and Q09 outcomes demonstrate the limit of a positive completion judgment. No deterministic status change can turn either draft into a better answer.

## 7. What the extra work actually costs

Counts below come from an instrumented offline replay of ordinary synchronous functions. They include repeated calls from different responsibilities. Counts do not measure CPU time or additional provider calls.

| v49 turn | Scope parses | Quantity parses | Year-range extractions | Context selections | Evidence snapshots | Direct renders |
|---|---:|---:|---:|---:|---:|---:|
| Q02 | 4 | 3 | 66 | 1 | 2 | 1 |
| Q03 | 4 | 6 | 353 | 3 | 1 | 1 |
| Q05 | 4 | 6 | 186 | 1 | 3 | 1 |
| Q06 | 4 | 4 | 36 | 1 | 3 | 1 |
| Q07 | 4 | 15 | 316 | 1 | 19 | 1 |
| Q08 | 4 | 22 | 317 | 1 | 6 | 1 |
| Q09 | 4 | 4 | 15 | 1 | 3 | 1 |
| Q10 | 4 | 5 | 12 | 1 | 5 | 1 |

- **Remove repeated interpretation first.** Of Q07's 316 year extractions, 191 came through `_period_heading`. Only 55 distinct argument texts occurred across all 316. Q03 had 241 of 353 through the heading helper and 119 distinct texts overall. Work from the same source occurrence and heading during selection, computation and verification. Do not add a global cache across tenants, versions or requests.
- **Reuse pure projections.** `labeled_evidence` ran twice on every turn. [`_evidence_snapshot`](../../backend/app/modules/conversations/grounding_service.py#L5271) ran 19 times for five cited passages in Q07. Reuse an immutable representation for an unchanged selection or proof span. Rebuild only when the selected suffix or authority actually changes. Avoid sharing mutable citation numbers across claims.
- **Keep purposeful boundaries.** `_publication_context` ran twice per turn, before an asynchronous verifier and at publication. Nested dictionaries remain mutable. A second comparison can detect a real change. Three `prompt_budget` evaluations mean a generation forecast plus one budget check per real call. Q03's three selections reflect base, supplement and combined packing.
- **Do not promise seconds from this cleanup.** Recorded v49 generation consumed 36.265 seconds and verification 24.463 seconds over eight turns. Together that is 60.728 of 61.300 seconds, about 99.1% with retrieval frozen. Everything else accounted for approximately 0.572 seconds combined. v48 was 41.524 and 24.671 seconds. The primary reasons to remove repeated local work are consistent meaning, lower maintenance risk and smaller payloads.
- **No sign of output exhaustion.** v49 used 31,570 generation input tokens and 14,242 verification input tokens. Per-turn output was 214–794 against a generation ceiling of 8,192 and 147–494 against verification ceilings of 1,124–1,924. No observed truncation, provider interruption or phase deadline explains the four losses. Keep the configured model, normal budgets and reserved publication time. Review optional verifier text and excess operand lists before increasing any limit. Count both calls from `lifecycle.all_llm_usage` or provider records. Do not add overlapping stage spans or rely on answer-generation counters alone.

## 8. Implementation guide for one focused change

**One cycle, two calls.** Resolve the question once, retain a coherent set of authorized excerpts, generate the answer, assess material support in one batch and publish the supported results once. Compute ordered steps before verification and differences from approved operands afterward. Both operations use the same applicable source values. Sections 4–7 document the investigation. This section defines the implementation scope.

### A. Make generation responsible for the answer

**Failure.** Q02 restated a permission as a duty. Q06 combined an answer with a separately sourced explanation and cited only one provision. Q09 answered a related question about signatories. All three failures began while the necessary evidence was still available. Fixing calculation code alone would address none of them.

**Replace overlapping instructions.** Read the actual messages assembled by [PromptBuilder.build](../../backend/app/modules/conversations/prompt_builder.py#L73), including the effective question, reference date, project text, evidence and [direct templates](../../backend/app/modules/conversations/prompts/registry.py#L20). On main, direct generation skips the legacy final instructions at line 253. Editing that template would have no effect here. The captured project text already requests a result first, nearby citations, exceptions, partials and a single explanation of uncertainty. It also asks for exact locators while the comparison template delegates titles and arithmetic to code. The eligibility verifier receives the entire project text again through `project_defaults`.

- **Platform** owns evidence boundaries, direct answers, faithful meaning and the output contract. Replace repeated instructions and the language-specific verb gloss in `_DIRECT` and `DIRECT_ANSWER` with one concise direction. Use the ordinary fact schema for ordinary answers. Leave operand references and operations in the applicable calculation or comparison contract only.
- **Project** owns domain terminology, authority preferences, calendar policy guidance and special applicability. Keep the saved project configuration fixed for the primary comparison. Prepare a shorter project wording in the existing local evaluation setup only if real traces implicate the overlap. Remove duplicated presentation advice there, retain domain policy and measure separately. Do not silently edit administrator text, infer calendar settings from prose or introduce a prompt router. A platform change must work with current defaults.
- **Application** owns exact reference formatting, source titles from verified metadata, identifiers and arithmetic. Do not require guessed locators. If the user requests a precise location, surface the available verified locator and identify a missing one only when material. Preserve the untrusted-evidence boundary and the user's language.

Candidate replacement for the common answer guidance addressing section 5B.

> Lead with the answer to each question in the user's terms. State what follows from the evidence, preserving what is allowed, required or conditional. Keep a qualification with the conclusion it changes. Cite all excerpts needed for that conclusion together. Keep independent answers separate and name any remaining uncertainty once.

Keep the wire instructions short and separate. This wording is a hypothesis. The existing template already asks for joint citations and correct modality. **Measure at the draft** whether each requested conclusion is explicit, materially faithful and accompanied by the right proof. A correct verdict that rejects a bad draft improves safety but earns no extra delivery credit.

### B. Give the existing verifier the evidence it can use

**Current limitation.** [`verify_direct`](../../backend/app/modules/conversations/services/claim_entailment_service.py#L150) sends the union of nominated proof, linked passages and authority limitations. [`_map_direct`](../../backend/app/modules/conversations/grounding_service.py#L1650) constructs the final evidence from the row's original proof IDs. `DirectVerdict` has no place to identify a different supporting excerpt. Broadening the prompt alone can therefore approve text with a misleading citation. Q06 and Q09 each omitted E3, a separate statutory extract in their respective packets. A rule based only on same-document proximity can miss both.

**Test the smallest viable change in this cycle.** First inspect the original selected excerpts and proof links with the fixed replies. Use [`parse_direct_draft`](../../backend/app/modules/conversations/answer_draft.py#L252) to bind already established governing companions consistently before the batch. Reuse the same selected evidence labels and required links for generation and verification. Remove duplicate reconstruction when the selection is unchanged. Preserve the exact scope and attached authority limitations. Avoid forcing optional siblings into every claim.

For independent passages without a structural link, compare the current nominated evidence with a single-batch alternative during the controlled evaluation. Hold the draft fixed. Use the already selected authorized excerpts in the small packets, including the distractor. Let the existing verifier judge which directly support the exact statement. Do not invent a keyword matcher, send the entire retrieval pool or run a second verifier on a production turn.

- If existing proof links suffice, keep the present verdict schema. Otherwise the smallest candidate for the experiment is one nullable list of supporting excerpt labels on an ordinary verdict. The original handle identifies the submitted claim. Resolve any returned labels only within the evidence the batch actually saw. Bind that exact supporting set, including required governing links, before local value checks, snapshots and publication approval. Keep any mandatory limitation. Never replace an arithmetic operand, change text, infer support from a rationale or attach proof after approval.
- A missing or unusable alternate reference cannot justify a claim on other evidence. Preserve independently valid original decisions. A relevant but contradictory, unauthorized or wrong-period source cannot rescue the claim. If the approach needs extra orchestration, a new evidence scorer or a second call, discard it.
- **Decision rule.** Retain alternate attribution only if it restores a correctly drafted, previously lost conclusion with the right final citation on the original case and a novel control, without approving the misleading control or materially increasing ordinary context. Otherwise keep nomination plus established links. Report proof selection as unresolved. A cleaner generator may make the extra field unnecessary.

Replace repeated wording in `_DIRECT_CHECK` with a direct judgment of the exact claim, its operative clause and material conditions. Assess support, relevance and coverage of the supported subset separately in the existing batch. Q02 already had the right excerpt. Q09's unstated conclusion cannot be supplied by a verdict. A positive rationale that paraphrases a different statement is a failed check. Never parse that rationale into a rule or show it as the answer.

### C. Make numerical meaning survive the handoff

**New reproduction on main.** With a USD 350 base, two synthetic schedules shared a zero first 100 and 20% remainder. The next 200 was 10% in A and 15% in B. I held the source list, bindings and operation fixed and reversed only the draft proof IDs. [`_inline_steps`](../../backend/app/modules/conversations/grounding_service.py#L4857) passed them in that order to [`_schedule`](../../backend/app/modules/conversations/grounding_service.py#L4742), which takes the first table-like chunk. A then B produced **30**. B then A produced **40**. Neither execution reported a failure. This is a calculator reproduction before semantic review.

| Failure | Replace or remove in the current functions | Observable result |
|---|---|---|
| Q05 lost a shared date. Ordinary facts and comparisons disagree on period kind. | In G4574–4740 and G4922–5018 reuse the matched source occurrence, typed governing period, value, unit and role across `_direct_values_bound`, `_source_operands`, R2068 and R4902. Remove the second requirement to write the year in each sentence and the span from first to last equal value. Distinguish a user premise from a rule of the same amount. | The original Q05 draft publishes the correctly directed 50,000 difference once. A single requested year can intersect a multi-year heading. Wrong columns, conflicting kinds and ambiguous two-year sides cannot supply a calculation. Q03 retains the cited side. |
| The first cited schedule wins. | Remove first-match choice. Use the table applicable to the operation, identified by its own cited schedule and existing document/table identity, governing scope and row order. Treat linked fragments as one schedule. Keep explanatory citations separate from the table choice. If multiple incompatible tables remain equally plausible, preserve the base, method and supported steps and state the specific ambiguity. Sorting IDs only makes a wrong choice repeatable. | Reverse citation order, reorder linked fragments and add an unrelated table. The same applicable schedule, equation and source must survive. With no basis to choose A or B, neither order may produce a definitive total. |
| Widths and cumulative limits are treated alike. | In G4742 and [`calculate`](../../backend/app/modules/conversations/calculation_graph.py#L239), use established column meaning. Convert cumulative bounds to adjacent widths once before the existing decimal operation. Remove reliance on pipe layout as proof of meaning. Hide schedule-only cells from the generated operand menu while retaining independent caps, rates and stable references. | Both equivalent schedules in section 6 produce 30 when their semantics are established. An ambiguous or incomplete schedule yields a useful partial. Q07 and Q08 preserve their subtotals and conditional balance. |
| A valid correction may lose assumptions or reapply an exemption. | Reuse resolved user premises for both calls. Keep a material condition on the result it qualifies. Let the calculator render the single equation. Remove redundant prose totals and repeated citation demands for inherited inputs. | Q08 uses the corrected base once. The balance states its condition without claiming entitlement. Loss of the adjustment leaves the verified subtotal. |

### D. Publish what survived, with one owner for coverage

| Failure | Change and removal | Measure |
|---|---|---|
| Literal brackets vanish before verification and can be mistaken for citations in the client. | Remove broad bracket substitutions in `answer_draft.py:237` and R4617. Handle unambiguous provider markup once. Use the structured claim evidence and application-generated citation placement in R4818, [Test Lab citation discovery](../../frontend/src/features/lab/TestLab.tsx#L2733) and [inline rendering](../../frontend/src/features/lab/TestLab.tsx#L2888). Keep legacy plain-text handling separate. | `items[0]`, `field [2]` and `[1, 2]` survive unchanged. Only real citation links open the correct passage, even when literal numbers are in range. Compare verifier input, Regular, final stream event and saved GET. |
| A useful answer loses complete status because a supplement failed, or remains complete after losing a requested result. | Make R4431 `_select_publication` and its existing R4491 fulfillment calculation the single decision point for the visible answer. Use the verifier's supported-subset assessment plus known missing requested results after local checks. Remove blanket failure tests for any rejected row or calculation. Stop R4596 searching rendered prose for years. `terminal_outcome.py` and `execution_contracts.py` consume that decision. | Dropping optional background leaves the answer and status intact. Dropping a requested operand leaves a cited partial and one precise limitation. A rejected parent removes only its dependents. No contradictory warning or duplicate equation. |
| Missing proof can look like an empty source set. | Keep `parse_direct_draft`'s existing segment reason instead of overwriting it with `draft_empty` when every row lacks proof. Retain valid siblings. Preserve private operator details and existing approval, corruption and checkpoint safeguards. | A technical or malformed response is distinguishable from missing evidence. No raw draft leaks. Only verified surviving units reach the reader. |

A single completion flag cannot establish arbitrary missing concepts. Use the same batch to judge whether the supported answer addresses the user's terms. Do not rebuild a requirement graph, infer completeness from claim count or invent an explanation for a lost result. If a semantic omission remains, record it in the evaluation even when application status is complete.

### E. Fix demonstrated scope and route disagreements

- **Calendar and corrections.** C467, R440–550 and [`effective_retrieval_inputs`](../../backend/app/modules/conversations/turn_resolution.py#L1469) should reuse the original scope when the question is unchanged. Remove the calendar-free reparse and conflicting ambiguity merge. Apply a validated rewrite under the same reference time and restrictive filters. The enabled-calendar control must search the resolved period. Truly ambiguous requests still clarify. Unrelated subjects inherit no calendar.
- **Qualitative answers.** Align `TurnIntent`, R826, R1534, R1905 and `DirectDraft.contract` around one existing choice for prompt, schema and executor. Remove numeric fields for qualitative comparisons and accidental dependence on one duty phrase or incidental age. Equivalent registration questions should take the ordinary path when authority is clear. Comparing cancellation policies should ask for prose. Explicit arithmetic must retain its correct operation. Keep actual authority or historical review when required.

### Outside this cycle

The inventory below is deferred, except for the safeguards marked KEEP. It does not explain the four lost results. Only remove a helper in this cycle if its responsibility disappears through the changes above. Leave compatibility migration, general service rewiring, broad metadata projection changes, retrieval tuning and latency optimization for separate evidence. Judge any later cleanup by unchanged public behavior, fewer duplicate operations and measured resource savings. Do not count deleted lines as delivered answers.

### Deferred deletion and consolidation inventory

| Disposition | Concrete target | What must remain |
|---|---|---|
| **Remove** | `chat_service.py` unused `_context_builder`, `_prompt_builder` and `_grounding` construction at 209–214, its unused `_WEB_QUERY_STOPWORDS` and the runner's unused `_NOT_FOUND` and `_DELETED` constants. | The actual runner builders, per-turn grounding, active web stopwords and conversation error definitions on the owning side. |
| **Remove after moving tests** | R4258 `_prune_unverified_partial_paragraphs`, R4274 `_coverage_scope_fallback` and R4305 `_repair_missing_citation_claims`. Current repository references are compatibility exports and tests. | Test independent survival and citation integrity on `_select_publication` or the service. Do not revive text repair in production. |
| **Merge** | The 26 compatibility exports in C55–94, test-facing C1090 `_citations_for`, forwarding `_build_metadata`, unused service `_llm_max_tokens`, the cast that calls the runner's insufficient wording on a service instance, and eleven per-turn `setattr` copies. | Point active callers at their actual owner. Preserve intentional per-turn request work and effective settings. Update test doubles which mutate service internals and check imported names before deleting aliases. |
| **Retire test-only alternate implementations** | [`render_verified_segments`](../../backend/app/modules/conversations/answer_draft.py#L395), R4701 `_publication_claim_complete` wrapper, `turn_resolution.py` `replace_active_parameter` and `bindings_after_topic_change`. Check unreferenced `money_values`, `utc_reference_date` and `resolution_from_mapping` for external callers. | Assert actual production rendering, mutation detection, topic changes and correction behavior. The wrapper itself is low priority. Keep it if deletion would simply copy logic into tests. |
| **Make conditional** | Reuse planning on no-history requests, rescoring when no candidate changed, review-only flags and coverage structures, optional supplementation, large diagnostic payload construction. | Actual reuse, explicit source policy, unresolved authority handling, finite budgets and authorized diagnostics. |
| **Keep** | Tenant and source governance, exact build and as-of constraints, untrusted evidence boundaries, stable proof IDs, approval binding, row integrity, literal numeric consistency, one support batch, decimal arithmetic and verified checkpoint. | Remove duplication within those responsibilities. Never replace them with blind trust in generated prose. |

No new framework, routing service, provider setting, model, embeddings, index, requirement graph, grading model, general repair call or permanent feature flag is warranted by this evidence.

## 9. How to verify the improvement without repeating the cycle

**Why the suite stayed green.** [`checked`](../../tests/unit/modules/conversations/test_post_qa_contract.py#L1707) returns support for every supplied row and sets complete true. This is useful for identity and transport tests. It cannot detect a changed legal meaning, an omitted conclusion or a missing source the model never selected. The [same-period test](../../tests/unit/modules/conversations/test_post_qa_contract.py#L1890) largely exercises explicit periods. The old rendering helper is tested in [wire](../../tests/integration/test_phase3_provider_wire.py#L122) and [rendering tests](../../tests/unit/modules/conversations/test_phase3_provider_rendering.py#L167) even though the active renderer is elsewhere. Testing a compatibility function and monitoring model latency are both insufficient measures of user outcomes.

### Freeze the rubric before changing the code

Use the revised v49 definition for both arms. Record useful supported content, explicit core completion, consequential errors, citation support and optional omissions separately. A core pass needs the requested result and material conditions without a consequential error. A useful partial earns delivery credit. Keep evidence-limited Q03 in the denominator. Keep the historical scores of 3/8 core and 8/8 useful separate from any fresh paired baseline. Never combine simulated and real outputs into one score.

| Case | Same core expectations for both arms |
|---|---|
| Q02 | Preserve the first-meeting permission, 18-month window and associated waiver, 15-month ordinary interval, later-meeting eligibility, authority, application window and controlling extension cap. A duty substituted for permission is a material error. |
| Q06 | Directly explain what follows from a TIN and low income, the material filing triggers and applicable exceptions. Support the registration distinction with the relevant proof. An exhaustive catalogue of exceptions is unnecessary. |
| Q09 | Explicitly answer the shareholder minimum with the formation and subscription basis, both director minima where applicable and whether roles can overlap. A signatory count alone is insufficient. |
| Q03 and Q05 | Preserve the one evidenced year with a precise gap and no invented difference. For the category comparison, deliver both cited amounts and the requested directed difference once. |
| Q07 → Q08 and Q10 | Preserve the original gross calculation, correction, conditional credit and balance in one history. Keep the independent partnership and personal liability conclusions with their material conditions. |

These are evaluation expectations only. They never enter production instructions or rules.

### One implementation and evaluation cycle

1. **Replay all eight saved responses first.** Use the [existing journey](../../tests/unit/modules/conversations/test_post_qa_contract.py#L286) and the recorded replies on main, then run the same replies through the candidate. Confirm the baseline texts, preserve Q07 → Q08 and compare retained evidence, bindings, visible calculations, limitations and saved content. Match identities by original text and proof. When a changed request makes an old verdict incompatible, stop that comparison at the changed boundary and use the real batch below. Never fabricate approval. Parameterize the nearest existing tests with the numerical, citation-order, literal, calendar, qualitative routing and optional-loss counterexamples. Preserve the negative safety controls.
2. **Compare real generation and verification on frozen evidence.** Use the [existing local driver](../../artifacts/codex-runs/delivery-v32/qa.py#L28) with the approved provider budget for the future run. Pair main and candidate on the eight original packets, one unseen paraphrase each for Q02, Q06 and Q09, and one unrelated control. Freeze these before viewing candidate output. For example, use a fictional leave policy in which permission, eligibility and a separate exception are in different passages alongside a distractor. Mark synthetic evidence separately. Mock only upstream search, embeddings and ranking. Keep the same packet hashes, rank order, model, effort, project instructions, indexed-only overrides, history and persistence. Run Q08 after each arm’s own Q07. Capture the actual resolved query because the frozen driver may accept a changed one.
3. **Isolate the evidence question inside that comparison.** For a correctly drafted point missing companion proof, compare nominated-only and related-evidence inputs on the same saved draft in isolated evaluation arms. Reuse an existing matching verifier result where available. Use the real verifier for any changed input. Include a misleading or contradictory companion as a negative control. No additional generation for this comparison, no runtime retry and no new search. Check the source actually cited after publication. Drop the alternative if it cannot meet section 8B.
4. **Review once and repair only demonstrated losses.** Keep a private row per case showing selected proof → original wording and citations → verifier-visible excerpts and verdict → surviving result, citations and status. Mark the earliest loss. Record both calls, tokens, elapsed time and estimated cost. Review paired outputs without version labels where practical. Rerun affected cases once after repair, retaining all earlier outcomes. Verify Regular, stream and saved response parity locally. No score shopping.

**Decision to advance.** Require an improvement beyond Q05. A practical target is at least two of Q02, Q06 and Q09 becoming core passes against the saved baseline, with improvement also visible on unseen wording and no new material errors. Preserve 8/8 useful original responses, the working calculations and Q10. Report the actual paired main result if it differs from history. If main already passes a target, count preservation separately. If only the fixed replay improves, report a deterministic repair and leave semantic reliability unresolved. One small paired run guides the next decision and cannot establish a production success rate.

Suggested commands for a future implementation, from the repository root in PowerShell. Run these focused checks separately from the repository gate.

~~~powershell
$python = '.\backend\venv\Scripts\python.exe'
$conversationTests = 'tests/unit/modules/conversations'
& $python -m pytest "$conversationTests/test_post_qa_contract.py" -q -k "category or period or schedule or balance or credit or rejected_detail or reviewed_list"
& $python -m pytest "$conversationTests/test_turn_resolution.py" "$conversationTests/test_turn_resolution_safety.py" "$conversationTests/test_context_builder.py" -q
& $python -m pytest "$conversationTests/test_publication_approval_lifecycle.py" "$conversationTests/test_review2_publication_identity.py" "$conversationTests/test_chat_service.py" -q
~~~

Use `make quality` for the full gate after implementation. On Windows without Make, first inspect `backend\venv\Scripts\python.exe scripts\check_windows.py --target quality --dry-run` and follow the repository's disposable integration configuration. No new unit-suite, full-gate or paid evaluation result is claimed here.

### Acceptance and rollback

| Evaluate separately | What success looks like |
|---|---|
| Consequential correctness | No demonstrated wrong amounts, conflicting period kinds, accidental obligations, unsupported entitlement or citation substitutions in the agreed controls. A single such regression deserves investigation even with seven excellent answers. |
| Useful delivery | Preserve every independent supported point, even when another target is unavailable. No empty response after an unrelated failure. A useful response can still be flagged unsafe. |
| Core fulfillment | The reader gets the requested decision, quantities and material conditions when the supplied evidence suffices. Report evidence-limited cases separately and keep their original denominator visible. Count missing optional background separately from missing a core answer. |
| Citation and clarity | Governing references travel with the relevant result. No duplicated equation, internal ID, altered literal, technical warning or contradictory limitation. |
| Cost and latency | Two calls on ordinary direct turns. Attribute exceptions by cause. Track median and per-stage time, tokens and context size. Require evidence of a user benefit before adding processing. Use line count and latency as optimization measures. |

Keep a known-good fixed-reply baseline for each change. If an arithmetic fix produces an ambiguous or wrong amount, revert that change and preserve the supported facts. If projection changes affect access, citations or saved-message parity, revert the projection independently. If a wording change only moves omissions between cases, discard it. No schema migration or live configuration rollback should be needed for these recommendations.

**Stop condition.** Keep the smallest change that improves actual supported answers. If a new field, prompt expansion or cleanup fails to improve its target or simply moves the omission elsewhere, remove it.
