# RAG staging v58: end-to-end review, fix plan and autonomous evaluation plan

Date: 18 December 2026, revision 2. Status: **review and planning only**. Nothing in this document has been implemented, run against a paid provider, deployed or configured.

Inputs:
- The v58 staging QA report `artifacts/codex-runs/stage-20261218-focused/report.md` and its ten response-and-trace exports.
- The current code on `main`, commit `e07b63e`, which contains prompt v58, the tolerant reader and the two "Fix both" changes.
- The local v56–v58 runs under `artifacts/codex-runs/local42/`.
- The earlier plan `docs/plans/rag-architecture-review-v54-2026-12-17.md` (sections 15–16).

---

## Revision 2: decisions on the review concerns

Each concern was checked against the current code before deciding.

| Concern | Decision | Verified in code, and why |
|---|---|---|
| Keep retrieval configuration meaningful; test relaxed document caps before removing their effect | **Accepted.** Revision 1's "skip the document cap after reranking" is dropped. Offline replays on the captured pools compare the current cap (10), relaxed caps (15, 20) and a floor-aware backfill. The first choice is a cap **value**, which is a project-scoped configuration revision with no code change. Code changes only if no value works. | `max_chunks_per_document` is a project setting (default 4; staging 10). Ignoring it whenever reranking runs would silently change a configured meaning for every project. The replay costs nothing, so there is no reason to guess. |
| Reused follow-up evidence must be relevant, authority-safe, period-appropriate and reach generation | **Accepted, which changes the design.** Carried passages go only through the existing restricted search (`retrieve(..., cited_chunk_ids=…)`). The provenance-gated admission option is dropped. Carrying happens only when the periods are compatible, and a check confirms the carried passages reach the prompt. | Exact recall returns `rerank_status: skipped` (`message_retrieval.py:284–316`), so admission would need a bypass. The restricted search reranks against the **current** query and keeps the source-lifecycle, build and `as_of` filters (`search_service.py:323–328`). Admission and context selection then apply unchanged. Context selection takes chunks in input order (`context_builder.py:45–125`), so carried passages are merged into the ranked list **by score**, not appended at the end where the 20-chunk cap would cut them. |
| Higher priority for consequential errors, especially unsupported categorical conclusions | **Accepted.** This becomes the first increment (I1). Any change that adds a categorical error is rejected, whatever else it improves. | The Q08 "No" passed because **both** contracts allow it. `DIRECT_ANSWER` rule 2 says to lead with yes/no, and rule 3 allows absence-based statements "about the cited provisions". The verifier's `silence_as_rule` exempts "a statement about what the cited provisions do or do not say" (`claim_entailment_service.py:117–137`). One aligned rule in both places fixes the class, not just the question. |
| Completeness from the finally published answer, without new publication barriers | **Accepted, which changes the design.** The verifier lists the asks and the item ids that answer each (an ask→items map). Completeness is computed **after** publication: an ask counts as covered only if one of its items was actually published. It affects only the status and the existing disclosure line; no item is withheld. | The verifier already receives the question and stable item ids (`handles`, `claim_entailment_service.py:165–191`). `_publication_fulfillment` already receives the published claims. Revision 1 judged drafts before code checks ran, so an item removed later could still count as answering. |
| Defer corrective retrieval, re-draft and re-verify loops | **Accepted.** Removed from this campaign and from the budget. Initial evidence selection comes first. | Its queries are only known at runtime, so frozen captures can't evaluate it faithfully, and it adds calls and latency. The capture can still show whether any gold passage lies outside the 40-candidate window (fused ranks 41–100), which would be a selection finding, not a reason for a loop. |
| Frozen evidence must carry every field admission needs | **Accepted.** §9.3 lists the fields. A deterministic fidelity check is added: replayed selection and admission must reproduce the staging counts and reasons exactly. | Admission makes no embedding call. It reads `rerank_relevance_score`, `evidence_calibration_id`, `semantic_score`, the `passage_*` scores, spans and hashes, `query_variants`, `branch_contributions`, `metadata` (`element_type`, source and authority fields) and `content` (`grounding_service.py:513–651, 1943–2010, 5457–5473`). These come from `ContextChunk.from_retrieval_result` (`message_retrieval.py:251`), so the packet stores complete `RetrievalResult` dumps and the harness reuses that conversion. |
| Targeted QA after each change; broad validation at checkpoints | **Accepted.** Each change re-runs only the cases whose inputs it alters (computed offline) plus named related controls. Full validation happens at two checkpoints. | This cuts paid runs roughly in half and keeps regression cover where the change can reach. |
| Account for LLM variability; no rigid baseline reproduction; no early termination on one issue | **Accepted.** The LLM baseline measures rates and is not a gate. Fidelity is proven deterministically instead (retrieval, selection and admission). Borderline results are extended from n = 3 to n = 5. An issue gets up to 3 **distinct** hypotheses before it is parked, and the campaign continues on the others. | Staging and local Q07 runs varied: resolved, clarify or fallback across 6 runs. Single runs, or a "2 attempts then stop" rule, would make decisions on noise. |
| One campaign-level authorization for read-only staging capture and the cumulative $5 | **Accepted.** One owner approval covers read-only capture sessions during this campaign and all spend up to $5. | Read-only capture is not among the actions CLAUDE.md requires to be requested each time (deploys, pushes, production writes, job reruns, messages). Configuration revisions, commits and deploys still need their own approval, and the authorization ends with the campaign. |

The simplification philosophy, real generation and verification in local QA, the refinement loop and the stopping rules are unchanged.

---

## 0. What was checked, and the limits

| Evidence | Source | What it can and cannot show |
|---|---|---|
| Staging | Ten Test Lab exports (`Q01..Q10-rag-response-*.json`). Project `f932c9e0`, index `74560cb1`, source generation 123, configuration revision 18, prompt v58. | Can show: delivered answers, citations, stage counts (fused, reranked, de-duplicated, admitted, context, cited), loss-reason counts, claim counts, turn-resolution outcome, completeness flags. Cannot show: candidate texts, per-candidate scores, the private draft, rejection reasons, the deployed commit. |
| Code | `main` at `e07b63e`, read for this review. | Every mechanism named below as "code-confirmed" was read in the current code. |
| Local | The v56–v58 frozen runs (`local42/updated*`), the v58 a/b/c repeats (`local42/v58-report.md`) and the owner's `updatedv58` run. | They show how the model behaves when the right passage is present. They are **not staging-faithful**: composite packets of 3–12 chunks, one synthetic English exemption chunk, configuration revision 17. This is why local scored 6/8 while staging scored 5/10. |
| CI / production | None. | Not checked. |

The staging deployment's commit is not established, and staging cost is unknown (the QA report says the same).

---

## 1. Summary

**Verdict.** The v58 answer stage works when it gets the right evidence. Calculations were correct every time they were published (Q05, Q06 conditional, Q07 special schedule). Citations supported what was published. Verification removed unsupported items. The remaining failures fall into four groups:

1. **A categorical conclusion drawn from silence.** Q08's "No" is the only incorrect answer. Both the drafting rules and the verifier allow a bare yes/no that rests on what the cited provisions don't list, as long as it is worded as a statement about those provisions. *Code-confirmed.*
2. **Relevance gets overruled before admission.** After Cohere reranks 40 candidates, a per-document cap keeps at most 10 chunks from any one document and fills the other slots with lower-ranked chunks from other documents. Then an admission rule asks for lexical or semantic corroboration that cross-language passages rarely get.
   - Code-confirmed. Seven of ten questions lost 11–20 reranked candidates to the cap.
   - Q06, Q08 and Q10 each lost 20.
   - In Q06, half of the 20 selected chunks then failed the reranker floor.
3. **Follow-ups lose their context.** If the resolver's rewrite fails a lexical check, the whole interpretation is thrown away: the turn becomes standalone, with no bindings and no period. Separately, a follow-up never carries forward the passages the previous answer was verified against. Q07 failed this way.
4. **Completeness is graded by the generator itself.** A requested part counts as answered if any one of its segments is published, and the model's own gap notes are private. Q03, Q06, Q08 and Q10 were all labelled complete despite missing parts.

A process-level cause sits under all four: **local evaluation was not staging-faithful**, so these losses were invisible before staging.

**Recommended increments.** All are small and generic. None adds a pipeline stage or a loop.

| # | Change | Main files | Fixes the class of |
|---|---|---|---|
| I1 | One rule, aligned in the drafting prompt and the verifier: a yes/no that rests only on what the excerpts don't mention is not an answer. | `prompts/registry.py`, `claim_entailment_service.py` | Q08 incorrect → at worst partial |
| I2 | Better initial evidence: replay relaxed cap values and a floor-aware backfill; adopt the smallest that recovers the missing passages. Optionally enable the existing high-confidence admission band. Configuration first. | project configuration; `duplicate_suppression_service.py` only if needed | Q06, Q10, Q08 |
| I3 | Follow-ups keep context: (a) a rejected rewrite falls back to the literal words while keeping the validated structure; (b) the previous answer's cited passages are re-searched under the current query and merged by score. | `turn_resolver.py`, `message_execution_runner_service.py`, `rewrite_retrieval.py` | Q07 and every follow-up calculation |
| I4 | Completeness from the published answer: the verifier maps asks to items; an ask is covered only if one of its items was published. | `claim_entailment_service.py`, `grounding_service.py`, `message_execution_runner_service.py` | Q03; honest labels everywhere |
| I5 | Measured removals: `linked_scenario`, the `ADDS_FACTS` special path, redundant lexical and period rules. | see §7 | Simplification |

Deferred: corrective retrieval, re-drafting and re-verification loops (§6, "Deferred").

**Evaluation.**
- Capture the real candidate pools from staging, read-only, with every field admission reads.
- Prove deterministically that the replay reproduces staging's selection and admission.
- Locate each lost passage offline, at no cost.
- Then run targeted real-LLM QA after each change, with full validation at two checkpoints.

Expected spend is about $1.3 of the single $5 authorization, with a hard stop at $4.50 settled (§10).

---

## 2. Staging evidence by stage

Configuration revision 18 (staging overrides):
- Retrieval: candidate top K 80 keyword and 80 semantic, RRF k 60, rerank window 40 (Cohere rerank-v4.0-pro, always on), retrieval top K 20.
- Selection caps: `max_chunks_per_document` 10, `max_chunks_per_section` 6.
- Context: 20 chunks, 48,000 characters.
- Admission thresholds: reranker floor 0.4; semantic 0.35; cross-language 0.30; lexical 0.30; high-confidence band 0.7 but `high_confidence_band_enabled: false`.
- Other: grounding mode balanced, translation off, no retrieval-level rerank floor (`below_score_floor: 0`).
- Code defaults, for comparison: `max_chunks_per_document` 4, `max_chunks_per_section` 2, `default_top_k` 10.

| Q | Verdict | Lost at selection, of 40 reranked (document cap / result limit) | Admitted of 20 (reasons for loss) | Context | Cited | Items drafted / supported / rejected | Label |
|---|---|---|---|---|---|---|---|
| Q01 | Complete | 0 / 20 | 20 | 18 | 2 | 1 / 1 / 0 | complete |
| Q02 | Complete | 5 / 15 | 13 (7 below floor) | 13 | 1 | 3 / 3 / 0 | complete |
| Q03 | Partial | 11 / 9 | 19 (1 below floor) | 16 | 1 | 1 / 1 / 0 | **complete** |
| Q04 | Complete | 18 / 2 | 20 | 19 | 1 | 2 / 2 / 0 | complete |
| Q05 | Complete | 19 / 1 | 20 | 18 | 2 | 2 / 2 / 0 | complete |
| Q06 | Partial | **20 / 0** | 10 (**10 below floor**) | 9 | 2 | 3 / 3 / 0 | **complete** |
| Q07 | Partial | 12 / 8 | 12 (8 below floor) | 10 | 1 | 6 / 5 / 1 → 3 published | partial |
| Q08 | Incorrect | **20 / 0** | 13 (3 below floor, **4 no corroborating signal**) | 12 | 3 | 5 / 3 / 2 | **complete** |
| Q09 | Complete | 6 / 14 | 11 (9 below floor) | 11 | 2 | 3 / 3 / 0 | complete |
| Q10 | Partial | **20 / 0** | 20 | 20 | 6 | 8 / 7 / 1 | **complete** |

How to read it:
- A result-limit loss of 0 (`top_k_excluded: 0`) means every candidate the cap did not defer was taken, down to the bottom of the 40.
- None of the losses came from the section cap.
- Backfill was 0 everywhere, because the deferred chunks are only restored when fewer than 20 were selected.

---

## 3. End-to-end trace through the code

### 3.1 The path every question takes

| Stage | Code | What it does |
|---|---|---|
| 1. Interpret | `turn_resolver.py`, `turn_resolution.py` | Follow-ups only: LLM resolver prompt v8, then `validate_turn_resolution`. `_validate_effective_question_parameters` (`turn_resolution.py:446`) applies about 15 lexical rules to the rewrite. On failure, `_fallback` (`turn_resolver.py:244`) tries `linked_scenario`, otherwise `fallback_resolution(current_message)`: standalone, no bindings, no period. |
| 2. Retrieve | `hybrid_retriever.py`, `search_service.py` | Dense 80 + lexical 80 → RRF 100 → rerank window 40 → Cohere scores. The retrieval floor is unset on staging. |
| 3. Select | `search_service.py:436` → `DuplicateSuppressionService.select` (`duplicate_suppression_service.py:36`) | Rank order with content-hash dedupe. The document cap (line 60) and section cap run **before** the result-limit check (line 74). Deferred items are restored only when fewer than `limit` were selected (line 82). |
| 4. Admit | `_assess_reranked_candidate` (`grounding_service.py:513`) | Needs reranker ≥ 0.4 **and** corroboration: semantic span ≥ 0.35, cross-language ≥ 0.30, lexical coverage, or translated lexical. Otherwise the reason is `no_aligned_independent_signal`, unless the 0.7 band is enabled (`grounding_service.py:2252`). It is disabled on staging. Deterministic: no provider calls. |
| 5. Context | `context_builder.py` `select` | Takes admitted spans **in input order** within 20 chunks and 48k characters (`authority_or_context_budget`). |
| 6. Generate | `prompt_builder.py`, `DIRECT_ANSWER` | System: domain instructions, JSON evidence (E-labels), interpretation. Then history messages. User message: the literal text, except for a resolved correction turn with bindings, which gets the validated rewrite (`message_execution_runner_service.py:489, 1515`). |
| 7. Check | `parse_direct_draft` → `check_steps` (`grounding_service.py:4790`) → `_map_direct` (`:1649`) → `verify_direct` (`claim_entailment_service.py:152`) → `_direct_values_bound` (`:4938`) → dependency fixpoint | Arithmetic is recomputed. Operands must be attested in current evidence or user literals. One verifier call judges material errors only. Items that depend on a rejected item are dropped. |
| 8. Publish | `_select_publication` (`:4121`), `_publication_fulfillment` (`:4187`), `_render_supported_claims` (`:4299`) | A part is answered if any one of its segments is published. Model gap prose stays private. "I could not confirm from the available sources: …" appears only for parts with **zero** published segments. |

Recovery (knowledge repair, bounded recovery) is skipped for direct turns. Every staging question shows `knowledge_repair: not_needed`.

### 3.2 Q06: a calculation on one source

The question asks for taxable employment income and tax on gross Tk 1,500,000 for AY 2026–27.

- **Interpret.** First turn, so no resolver call. Period AY 2026–27 is extracted correctly.
- **Retrieve and select.** The cap deferred 20 of 40, and nothing was excluded by the result limit. Every non-capped candidate down to rank 40 was taken. *Confirmed mechanism.*
- **Admit.** 10 of 20 were admitted; the other 10 fell below the 0.4 floor. This is consistent with low-ranked fill-ins from other documents taking the slots of deferred, higher-ranked Nirdeshika passages. *The capture will show which chunks.*
- **Generate, check and publish.** The model saw the rate table (chunk 31) and a salary example (chunk 59), but no exemption rule. It correctly wrote "not determinable" plus a fully-taxable conditional (Tk 170,000, arithmetic correct). The label was **complete**.
- **Loss point.** The exemption rule (one-third or Tk 500,000) was absent from the evidence. *Hypothesis H1: deferred by the cap, or never in the top 40.* Locally, when the rule was present, the model applied it correctly. Secondary: the label overstated completeness.

### 3.3 Q07: a follow-up correction after Q06

- **Interpret.** The resolver ran and failed with `mutated_effective_question` on `effective_question`, so the turn became standalone, with no bindings and `period_origin: unspecified`.
  - The same code path rejected Q07 rewrites in 2 of 6 local runs. The local reproduction pinned the cause to the protected-role comparison (`turn_resolution.py:470–481`): the user's Tk 1,200,000 was tagged `income` and the faithful rewrite tagged it `taxable`.
  - `linked_scenario` found no money amount shared with the previous user message, so it returned nothing. *Confirmed on staging (failure code) and locally (cause).*
- **Retrieve.** The query was the raw message, with no period and no "general schedule". No passages carried over from Q06's answer: `rewrite_followup_mode` returns `NOT_APPLICABLE` unless the turn resolved as a follow-up (`rewrite_retrieval.py:129`). Q06's cited rate table (chunk 31) was therefore never a candidate unless search found it again. *Confirmed mechanism.*
- **Generate and check.** Six items were drafted. The verifier rejected 1, and 2 more supported items were not published: code checks or dependency closure removed them, and the export does not say which. The special-category schedule (chunk 118) published; the general schedule did not.
  - *Hypothesis H2:* the general-schedule steps used band operands the model knew from Q06's answer in history, and `check_steps` rejected them because they were not in Q07's evidence.
- **Publish.** Partial, with "could not confirm … general individual rate schedule". The disclosure was honest, but the user's main result was missing.

### 3.4 Q08: a yes/no legal question, English question over a mixed English and Bangla corpus

- **Select.** The cap deferred 20 of 40, and the result limit excluded none.
- **Admit.** 13 of 20 were admitted: 3 below the floor and 4 at or above 0.4 but without lexical or semantic corroboration. The 0.7 band that admits strong reranker scores is off on staging. *Confirmed counts.*
- **Generate and verify.** The published opener was "No. Having an e-TIN, by itself, is not stated as a filing trigger in the cited provisions…", citing s.261 (chunk 243), s.166(2) (chunk 148) and the Nirdeshika (chunk 26). The s.166(1) triggers were missing.
  - Two of five items were rejected; the reasons are not exported.
  - The draft followed `DIRECT_ANSWER` rule 2 (lead with yes/no) and rule 3 (absence-based conclusions are allowed when stated about the cited provisions).
  - The verifier's `silence_as_rule` exempts the same wording. *Code-confirmed: both contracts permit this shape.*
- **Publish.** Labelled **complete**.
- **Loss points.**
  - The categorical answer was permitted by the contracts (confirmed).
  - s.166(1) was not in the cited evidence. *Hypothesis H1:* lost to the cap, lost to the corroboration rule, or never retrieved. *Hypothesis H3:* the two rejected items were the trigger statements.
  - Locally, with the s.166 chunk present, every v58 draft listed the triggers.

### 3.5 Q10: a multi-aspect question on one statute

- **Select.** The cap deferred 20 of 40, and the result limit excluded none.
- **Admit.** All 20 selected were admitted. So the other-document fill-ins were above the floor, but they still displaced lower-ranked chunks of the Partnership Act. A floor-aware backfill alone would not change this case; a relaxed cap value would.
- **Generate and publish.** Seven of eight items published, citing chunks 46, 50, 51, 29, 57 and 59. Section 20 (restriction of implied authority and third-party notice), which would sit between chunk 46 (s.19) and chunk 50 (s.21), was not cited. Labelled **complete**.
- **Loss point.** *Hypothesis, strong:* s.20 was a deferred Partnership Act chunk. Alternative: it was in context but omitted, or it was the one rejected item (H3). Locally s.20 appeared in 3 of 4 drafts when present.

### 3.6 Q03: a two-period comparison

- **Interpret.** Both requested periods were extracted (2025–26 and 2026–27). *Confirmed.*
- **Generate and publish.** One item: AY 2026–27 at ৳400,000. `direct_complete: true` and `unanswered_parts: []`.
  - So the model either wrote a single part, or wrote a gap for 2025–26 inside an answered part. That gap is private under the v57 change (W6).
  - The earlier staging run on `42c775a` (two commits before `e07b63e`) still showed an uncertainty notice for this question; this run does not.
- **Loss point.** *Hypothesis H5, likely:* the AY 2025–26 general threshold is not in the corpus. An earlier real capture found only an income-year example and a circular's rate table. *Confirmed:* nothing outside the generator can detect a missing requested element, so the omission was labelled complete and not disclosed.

### 3.7 The questions that passed

The controls show the capabilities to keep:
- Q01, Q05: threshold and arithmetic.
- Q02, Q09: multi-part statute answers.
- Q04: Bangla yes/no.

Two of them use correct absence-based statements that I1 must keep:
- Q09: "The cited … provisions do not prohibit the same individuals from being shareholders and directors."
- Q10: "The cited provisions do not make prior consultation a condition."

Q04, Q05 and Q09 also lost many candidates to the cap, but each needed only one or two top-ranked chunks. The cap does the most harm on multi-aspect questions answered from one large source.

---

## 4. Findings: confirmed defects and hypotheses

| ID | Finding | Status | Questions |
|---|---|---|---|
| C0 | The drafting rules (lead with yes/no; absence-based conclusions allowed when worded about the cited provisions) and the verifier's exemption for the same wording together let a bare categorical answer rest on silence. | **Confirmed**: code and the published Q08 text | Q08 (incorrect) |
| C1 | One rejected rewrite discards the whole interpretation (relation, bindings, period). The rejection here was a role-label mismatch between the user's and the rewrite's tags (`income` vs `taxable`), not a real change of meaning. | **Confirmed**: code, staging failure code, local reproduction | Q07 |
| C2 | Follow-ups don't carry forward the previous answer's verified evidence. Prior numbers exist only as history prose, which the checks correctly refuse as evidence. | **Confirmed** mechanism; Q07 impact likely (H2) | Q07, any follow-up calculation |
| C3 | The per-document cap runs before relevance. Lower-ranked chunks from other documents take slots, deferred higher-ranked chunks are dropped, and nothing restores them. | **Confirmed**: code and staging counts. Which gold passages it dropped is H1. | Q06, Q08, Q10 (Q03, Q07 partly) |
| C4 | Admission demands independent lexical or semantic corroboration on top of a cross-encoder score, with the 0.7 band off. Cross-language and paraphrased passages fail it. | **Confirmed** mechanism and counts; content of the 4 dropped chunks unknown | Q08 |
| C5 | Direct turns have no gap-driven second retrieval. | Confirmed by design; **deferred**, not treated as a defect in this campaign | — |
| C6 | Completeness is self-graded by the generator's own parts, and gaps inside answered parts are private, so omissions are labelled complete and not disclosed. | **Confirmed**: code and staging flags | Q03, Q06, Q08, Q10 |
| C7 | Local evaluation packets are not staging-faithful (composite, synthetic chunk, revision 17). | **Confirmed** | Process |

Hypotheses for the capture to settle:
- **H1.** The Q06 exemption rule, Q08 s.166(1) and Q10 s.20 passages were in the 40 reranked candidates and were lost to C3 or C4. They might instead never have been retrieved.
- **H2.** Q07's general-schedule steps failed operand provenance.
- **H3.** The rejected items in Q08 (2) and Q10 (1) carried the missing content.
- **H4.** Q03's model wrote a private gap, or only one part.
- **H5.** The AY 2025–26 table is absent from the corpus.

Not found: no arithmetic errors, no citation-mismatch errors, no verification false-acceptance of fabricated numbers.

---

## 5. Shared root causes

1. **The contracts allow a conclusion from silence.** Drafting and verification share the same exemption, so neither catches it. *(C0)*
2. **Selection settings overrule the strongest relevance signal.** The cap value and the corroboration double-gate were tuned for unreranked, single-language lists. *(C3, C4)*
3. **Conversation state is all-or-nothing and lives only in the prompt.** *(C1, C2)*
4. **The generator is the only judge of its own completeness.** *(C6, with W6 making it silent)*
5. **The evaluation measured a different system.** *(C7)*

Generation quality is **not** a primary cause on the current evidence: when the right passage was present, the v58 model used it, in local runs. The targeted QA on staging-faithful packets tests whether that holds with 20-chunk contexts.

---

## 6. Fix plan: file-level guidance by increment

Rules for every increment:
- Generic behaviour only. No question-specific prompt rules and no lexical patches for particular phrases.
- No lower verification thresholds and no activated candidates to claim success.
- One increment at a time, each with its own tests and documentation (AGENTS.md: `docs/features/` and `docs/api/`).
- Prefer configuration values over code when a configured setting already expresses the intent.

Order: I1 (consequential errors) → I2 (initial evidence) → I3 (follow-ups) → I4 (completeness, measured on the improved evidence) → I5 (removals). I1 goes first because it is cheap, independent of retrieval, and turns an incorrect answer into at worst a partial one. I2 then supplies the missing passages, so the partial answer can become complete.

### I0. Staging-faithful evidence (no product code). See §9.

### I1. No categorical answers from silence

*Change.* One rule, aligned in both contracts:
- `backend/app/modules/conversations/prompts/registry.py` `DIRECT_ANSWER`:
  - Rule 3 keeps statements about what the cited provisions say.
  - Add: "Do not answer yes or no when the answer rests only on what the excerpts do not mention. Say what the excerpts do establish and that they do not settle the point."
  - Rule 2's "start with the direct answer" stays, for answers the excerpts support.
  - Prompt version → v59.
- `backend/app/modules/conversations/services/claim_entailment_service.py` `_DIRECT_CHECK`, `silence_as_rule`: the exemption for "a statement about what the cited provisions do or do not say" does not cover a yes/no (or other categorical conclusion) whose only basis is absence. The schema is unchanged.

*Why this and not more.* Both places share one exemption today, and closing it in one place only would leave the generator writing items the verifier then drops (a worse answer) or the reverse. No new check, no new rejection type.

*Tests:*
- `test_direct_answer_contract.py`: prompt text and version.
- Verifier prompt fixture: the item shapes are recorded; the judgement itself is measured by targeted QA.
- `docs/features/provider_output_contracts.md` and `docs/features/conversation_module.md` updated.

*Targeted QA:* Q08 at n = 3. Related controls at n = 1: Q04 (positively supported yes/no), Q09 and Q10 (correct absence-based statements).

*Gate:*
- Q08 never states that e-TIN alone does not trigger filing.
- Q09 still says the same people may hold both roles.
- Q04 still answers yes/no.

### I2. Better initial evidence selection (configuration first)

*Step 1, offline and free.* On the captured pools, replay these variants with the **real** `DuplicateSuppressionService.select`, `ContextChunk.from_retrieval_result`, admission and context selection:

| Variant | Kind |
|---|---|
| (a) cap 10 (current) | — |
| (b) cap 15 | configuration value |
| (c) cap 20 (= top K) | configuration value |
| (d) floor-aware backfill at the current cap: a below-floor candidate never takes a slot while a deferred above-floor candidate remains | small code change |
| (e) admission band on, for each of the above | existing configuration flag |

Measure for every case:
- gold passages reaching context;
- the admitted and context counts;
- whether any currently cited gold passage is lost;
- the source mix, meaning statute against guidance (authority).

*Step 2, decision rule, fixed before the replay.*
1. Choose the **least** relaxed cap value that recovers the most target gold passages without losing any control's cited passage or shifting a control's evidence away from its governing source.
2. If no cap value works but (d) does, take (d).
3. Add (e) only if it admits gold passages scoring ≥ 0.7 that were dropped for lack of corroboration, and it admits nothing for the out-of-scope control O1.

*Files.*
- Configuration values: a project configuration revision (owner approval), plus `docs/features/retrieval_module.md` guidance on choosing caps with a reranker. No code.
- (d) only if chosen, in `backend/app/modules/retrieval/services/duplicate_suppression_service.py` `select()`:
  - The floor is derived from the admission floor (`minimum_reranker_evidence_score`) where `platform/config/project_ai.py` builds the retrieval configuration. It is not a new setting.
  - Unreranked lists keep today's behaviour.
  - Tests in `tests/unit/modules/retrieval/test_duplicate_suppression_service.py`.
- Not chosen: a retrieval-level `rerank_score_threshold`. If every candidate falls below it, the retriever falls back to the unreranked fused list (`hybrid_retriever.py:834`), which changes out-of-scope behaviour.

*Targeted QA:* every case whose context changes under the chosen variant (expected: Q06, Q08, Q10, maybe Q03 and Q07) at n = 3, plus Q01, Q02 and O1 at n = 1.

*Then checkpoint A: full validation* (§10.2), because evidence changes reach every answer.

### I3. Follow-ups keep their interpretation and their evidence

**I3a. Rejected rewrite falls back to the literal words, not to nothing.**

*Change.* `backend/app/modules/conversations/turn_resolver.py`, where `validate_turn_resolution` raises `mutated_effective_question`:
- Re-validate the parsed resolution once, with `effective_question` set to `payload.current_message`.
- If that validates, keep relation, bindings and periods, and record `effective_question_source: "literal"` in the diagnostics.
- Otherwise take today's `_fallback`.

*Why this is safe.*
- The literal text can't mutate a quantity.
- Bindings and periods still pass their own validation.
- Generation already receives the literal message except on resolved correction turns, which would now also get the literal words.

*Not recommended:* patching the role tagger for this phrase.

*Tests:* `tests/unit/modules/conversations/test_turn_resolver.py`
- Replay the two recorded rejected Q07 resolver outputs (local v57 and v58c). Expected: resolved, follow-up, AY 2026–27 retained.
- A correction must not keep a superseded binding.
- `test_turn_resolution_safety.py` passes unchanged.

**I3b. Carry the previous answer's cited passages, under the same rules as new evidence.**

*Change.* `message_execution_runner_service.py`, retrieval block (lines 545–628), and `services/rewrite_retrieval.py`.

*When to carry.* All of these must hold:
- The turn is a knowledge turn, and the previous assistant answer has indexed citations (`used_prior_citations`, already computed).
- The turn is not "resolved as standalone". Follow-ups and resolver fallbacks carry; unrelated questions don't.
- **Periods are compatible.** The current requested periods are empty or equal to the previous answer's (`requested_scope.requested_periods`, saved in the previous assistant's outcome metadata and available through `assistant_metadata_by_id`).
- The existing guards pass: `request_scope_conflicts`, `citation_scopes_conflict`, mixed-web blocking.

*How to fetch.* Use the existing restricted search `retrieve(..., cited_chunk_ids=seeds)`, which the `ADDS_FACTS` path already uses. It reranks the cited passages against the **current** query and applies the normal source-lifecycle, build, metadata and `as_of` filters. A superseded or inactive source, or a changed build, therefore drops out by itself, so the carried evidence is relevant and authority-safe. It costs one extra Cohere rerank per follow-up turn (about $0.0025).

*How to merge.*
- Merge the restricted and normal results by reranker score (same reranker, same query), dropping duplicates.
- Allow the total to exceed `top_k` by the number of carried passages, at most the existing 24-seed limit, so carried passages never displace search results.
- Admission and context selection then run unchanged.
- No admission bypass.

*Reaches generation.* Record diagnostics `carried: {seeds, recalled, admitted, in_context}`. The harness asserts that each admitted carried passage appears in the generation prompt's evidence. If carried passages are admitted but never reach context, the merge order is wrong, and I3b is not adopted until fixed.

*Tests:*
- Seeds are chosen on follow-up and fallback turns.
- No seeds when: resolved standalone, periods conflict, scope conflict, web citation, or build change.
- The merge keeps search results.
- Presentation-only exact reuse is unchanged.

*Docs:* `conversation_module.md`, `turn_resolution_held_out.md`, `conversation_api.md`.

*Targeted QA:* Q07 at n = 3; related controls F1 and F2 at n = 2.

*Gate:*
- Q07's context holds the general rate table.
- Q07 publishes 110,000 − 25,000 = 85,000 in a majority of runs.
- F1's exact reuse and F2's standalone answer are unchanged.

### I4. Completeness from the finally published answer

*Change.*
- `backend/app/modules/conversations/services/claim_entailment_service.py`:
  - `DirectBatch` gains `asks: list[{ask: str, item_ids: list[str]}]`: up to 5 short phrases for the outcomes the user's question requests, each with the ids of the items that answer it (empty if none).
  - The contract goes to `direct_verdicts_v3`; `max_tokens` grows by about 150.
  - The question and the item ids are already in the payload.
- `grounding_service.py::_map_direct` translates the item ids to assertion ids and stores the map in the draft diagnostics.
- `message_execution_runner_service.py::_publication_fulfillment` (direct branch):
  - An ask is covered only if at least one of its assertions is in the **published** set, so items removed by code checks or dependency closure count as not answering.
  - `direct_complete` additionally requires every ask to be covered. Today's zero-segment-part rule is kept as a fallback when `asks` is empty (for example, when the verifier failed).
  - The uncovered asks are added to `published_requirements`.
- `_render_supported_claims`: the existing fixed lead-in lists uncovered asks plus zero-segment part phrases, without duplicates. Phrases containing money amounts or percentages (`normalize_quantities`) are dropped, so no unverified number is published.

*No new barrier.* The map only sets the status and that one line. Nothing is withheld, re-ordered or re-approved beyond today's binding of the rendered text.

*Tests:*
- `test_direct_answer_contract.py`: schema.
- `test_direct_draft_replay.py`:
  - every ask covered → complete;
  - an ask whose only item was removed by dependency closure → partial plus the line;
  - a phrase with an amount → dropped.
- `test_publication_approval_lifecycle.py`.
- Add a Q03-shaped case to `tests/fixtures/evaluation/direct_incidents.json`.

*Docs:* `provider_output_contracts.md`, `conversation_module.md`, `rag_reliability_contract.md`, `conversation_api.md`.

*Targeted QA:* Q03 and Q07 at n = 3; every other case at n = 1, because labels change everywhere. In practice this is checkpoint B.

*Gate:*
- Q03 discloses AY 2025–26 (or answers it if the corpus has it) in every run.
- Controls carry no uncovered ask in ≥ 95% of runs.
- The label matches the rubric in ≥ 95% of runs.

### I5. Measured simplifications. See §7.

### Deferred: corrective retrieval, re-drafting and re-verification

Not in this campaign and not budgeted. Revisit only with evidence: after I2–I4, at least 2 cases still have uncovered asks whose gold passages exist in the corpus (probes) but never reach the candidate window.

Even then, test first whether a larger rerank window fixes it. The capture includes fused ranks 41–100 and their scores, so this is an offline configuration replay rather than a loop.

`DIRECT_ANSWER` changes only in I1 (v59). Any further prompt change needs evidence that generation omits passages present in context, and would be one generic rule.

---

## 7. Simplify, remove or consolidate (measure first)

| Item | Why it may go | Measure before removing |
|---|---|---|
| `linked_scenario` (`turn_resolution.py:1292`) and its call in `_fallback` | A narrow heuristic for what I3a's literal retry does generally. | Its tests pass through I3a; no resolver regression in the held-out set |
| `FollowupMode.ADDS_FACTS` special path in `retrieve_rewrite_context` | With I3b, "search plus carried citations merged by score" becomes the default, so this mode adds nothing. Leaves two modes: presentation-only exact reuse and knowledge turn. | Rewrite tests; F1 and F2 controls |
| Resolver rules that only shape the retrieval query (operation words, subtraction order) | Generation uses the literal message, and `check_steps` recomputes arithmetic. | Count the rules that fire across fixtures and recorded runs; remove only rules with zero true positives |
| `_direct_values_bound` period-kind rules | Overlap with `check_steps` `wrong_period` and verifier `applicability`. | Count unique rejections across all campaign and recorded replays |
| Zero-segment-part completeness rule | May become redundant once the ask→items map is reliable. | Keep while the verifier can fail; remove only if `asks` is never empty in campaign runs |
| Composite local packets (`delivery12-20261216/pack.py`) | Caused C7. | Keep for unit-shape tests only; never for decisions |
| Legacy non-direct paths (`map_claims` legacy heuristics, `AnswerDraft` v1, knowledge repair on direct turns) | Dead or near-dead for direct turns. | Separate consolidation after this campaign; out of scope |

Simplifications are kept when they are **neutral**: same metrics, tests green. Fixes are kept only when they **improve** results.

---

## 8. Keep untouched

- Hybrid retrieval (dense, lexical, RRF, Cohere rerank), the index and build lifecycle, source governance, snapshot and `as_of` handling, and citation identity and provenance.
- The **meaning** of the retrieval settings. I2 changes values, not semantics, unless the replay proves a code change is required.
- `direct_answer_v3` and the tolerant reader `parse_direct_draft`. The prompt changes only through the I1 rule.
- `check_steps` arithmetic recomputation and operand provenance. This is what made the calculations reliable, and it correctly rejected the operands that came from history.
- The single verifier call and its rejection taxonomy. I1 narrows one exemption; I4 adds one output field.
- Admission rules and context selection. Carried evidence passes them unchanged.
- Dependency closure, `_select_publication`, the publication approval binding, and citation rendering and renumbering.
- The resolver prompt v8 and the validator rules, except the fallback behaviour in I3a. The presentation-only exact reuse path.
- Provider cost controls, `rag-journey` and `frozen_journey`, and the existing behaviour tests.
- Staging configuration revision 18, until the owner approves a revision from I2.
- The legacy non-direct paths, in this campaign.

---

## 9. Evaluation strategy

### 9.1 Existing infrastructure

| Tool | Use in this campaign |
|---|---|
| Unit and architecture suites (`tests/unit`, `tests/architecture`; last run 3,765 passed, 2 skipped) | Every change |
| `tests/evaluation/test_ci_smoke.py` (`make eval-smoke`) and the journey fixtures (`tests/fixtures/journeys/*`) | Every change (offline) |
| `test_direct_draft_replay.py`, `test_post_qa_contract.py::direct_turn`, `tests/fixtures/evaluation/direct_*.json` | Scripted-verdict replay for publication and completeness plumbing |
| `app/cli/frozen_journey.py` (`rag-journey --frozen-packet --case --paid-eval --budget-usd`) | Single-turn only; reservation budget per invocation; cited recall unsupported |
| `artifacts/codex-runs/local42/run.py` | Multi-turn via temporary tables in `ape_test`; reserve-then-settle accounting summed over all saved runs; offline `REPLAY` mode. **The base for the campaign runner.** |
| `artifacts/codex-runs/delivery-20261216/capture.py` | Proven read-only staging capture (SSH `docker exec`, `default_transaction_read_only on`). **The base for the capture.** |
| `.agents/skills/rag-evaluate/SKILL.md`, `docs/features/provider_cost_controls.md` | Ledger and paid-run rules: `--paid-eval --budget-usd` on every invocation. |

All campaign tooling lives in the ignored run folder `artifacts/codex-runs/stage-v58-campaign/`. No product code is needed for evaluation.

### 9.2 Case set (13)

- **Targets:** Q03, Q06, Q07 (with history), Q08, Q10, using the exact staging texts.
- **Controls:** Q01, Q02, Q04, Q05, Q09.
- **New controls, staging history:**
  - **F1**, a presentation-only follow-up after the staging Q05 answer;
  - **F2**, Q09's text asked after the staging Q02 answer;
  - **O1**, an out-of-scope question.

Q07 uses the actual staging Q06 turn (user text, delivered answer, citations 31 and 59) as history.

### 9.3 E1: staging capture (read-only, under the campaign authorization)

Extend `capture.py` into `capture_v58.py`. Before using `docker exec`, read `C:\Users\asus\Documents\Codex\Docker-Standard\README.md`. No volume deletion or prune; no secrets printed or saved. Use the active revision 18 and index `74560cb1`. Every case runs the real `retrieve` with the staging query, and the capture saves:

1. **The candidate pool.** Wrap `DuplicateSuppressionService.select` to save its input as complete `RetrievalResult` dumps (`model_dump(mode="json")`, every field). This covers what admission and context selection read:
   - `content`;
   - all `metadata`, including `element_type`, `section_title`, `passage_source_hash` and `passage_span_hash`, `proof_unit_chunk_ids`, `table_id`, and the source title, type, revision and effective-date fields;
   - `rerank_relevance_score` and `evidence_calibration_id`;
   - `semantic_score`, `passage_semantic_score` and the passage character range;
   - `query_variants` and `branch_contributions`;
   - `chunk_hash`, the document and source identities, and the score fields.
2. **The response diagnostics.** Rerank status, model and version, calibration id, configuration hash, index build, source generation, scope fingerprint and `known_dependency_gap`. These are the same keys the frozen packet already validates.
3. **Fused ranks 41–100.** Their ids and one extra rerank call over all 100, to see whether any gold passage sits beyond the window. Diagnostic only.
4. **For Q07:** the restricted retrieval `retrieve(..., cited_chunk_ids=[31, 59])` against Q07's query, as I3b would issue it. For F1: the exact recall it uses today.
5. **Corpus presence probes.** Read-only SQL text search over the active build, with zero provider cost, for:
   - s.166(1) and its s.261 cross-reference;
   - the s.20 restriction and notice;
   - the employment exemption ("one-third" / Tk 500,000 / এক-তৃতীয়াংশ / ৫,০০,০০০);
   - the AY 2025–26 threshold (৩,৫০,০০০ / 350,000);
   - the general rate bands.

**Deterministic fidelity check, zero cost, required before any analysis.** Replay `select` → `from_retrieval_result` → `_assess_reranked_candidate` → context selection on each captured pool under revision 18. The result must reproduce each staging export's funnel exactly:
- document-limit and result-limit losses;
- admitted count and per-reason losses (for example Q08: 13 admitted, 3 below the floor, 4 without a corroborating signal);
- context count.

Any mismatch is a missing field or an environment difference. Fix and re-check before going on. This replaces any requirement that the LLM reproduce staging answers.

Cost: about 25 rerank calls at $0.0025, about $0.06. Re-captures within the campaign stay read-only and come from the same budget.

### 9.4 E2: where each gold passage is lost (offline, $0)

Write `gold.json` from the pools and probes **before** any fix is evaluated. For each target, trace every gold passage through: in corpus? → in fused 100 (rank)? → in rerank 40 (rank and score)? → selected (and the suppression reason)? → admitted (and the reason)? → in context?

This settles H1 and H5 and fixes which I2 variants matter. H2–H4 are settled by the private reports of the first paid runs, which record rejection reasons.

### 9.5 Paid QA runner

Use `run_stage.py`, built from `local42/run.py`:
- Frozen staging retrieval: the stub runs the real `select` with the configuration under test, then `ContextChunk.from_retrieval_result`.
- `retrieve(..., cited_chunk_ids=…)` and exact recall are served from the captured responses.
- Real for every run: resolver, generation, `check_steps`, verifier, publication and rendering.
- Mocked only: corpus search, embeddings and reranking (captured and deterministic), and persistence (temporary tables).
- History is seeded from the staging exports.
- Each run's private report keeps the generation messages, so the I3b "reaches generation" assertion and the rejection reasons can be checked.

**Baseline:** current `main`, all 13 cases, n = 3. It measures the starting rates, including the natural variance. It is **not** a pass/fail gate. Retrieval fidelity was already proven deterministically in §9.3.

### 9.6 Scoring delivered answers

- `rubric.json` is pre-registered from the staging report's "Expected" lines before the baseline runs. For each case it lists:
  - **must-have** facts and numbers (Bangla digits normalized);
  - **must-not** claims, for example Q08 "e-TIN alone is not a trigger";
  - a **disclosure** expectation where the probes prove the corpus lacks the fact.
- `score.py` grades each delivered answer as acceptable or not. **Incorrect** is a separate grade from merely incomplete. It also records:
  - whether the label is honest;
  - items drafted, rejected and published, with the reasons;
  - whether carried passages reached the prompt;
  - tokens, latency and settled cost.
- The implementing agent reads every answer whose grade changed. Rubric changes after results are seen need a recorded reason and re-scoring of all earlier runs.
- No LLM judge.

---

## 10. Autonomous loop, acceptance, limits and budget

### 10.1 Loop for each increment

1. **Investigate.** From the E2 table and the private reports, state the hypothesis and the observable it should change.
2. **Fix.** Make the minimal change, with unit tests and docs. Save the patch to the run folder first.
3. **Offline gate ($0).**
   - Unit and architecture suites, `eval-smoke`, ruff format and lint.
   - The increment's deterministic replays.
   - mypy is blocked locally by Windows Application Control and is reported as a gap for CI.
4. **Targeted QA.** Re-run:
   - every case whose inputs the change alters (evidence set, prompt or resolver path, computed offline from the packets), at n = 3;
   - the increment's named related controls, at n = 1–2.
5. **Decide, in this order:**
   1. **Reject** if any run gains an incorrect categorical claim.
   2. **Reject** if a control regression is confirmed. A failed control is re-run alone at n = 3; one further failure confirms the regression.
   3. **Adopt** if a target's acceptable rate rises.
   4. If the result is borderline (one run either way, or 1 of 3 against 2 of 3), extend the affected cases to n = 5 before deciding.
6. **Record** in `ledger.md`: hypothesis, change, offline results, paid results, cost, decision.

**Checkpoints, with all 13 cases:**
- **A**, after I2, n = 3: evidence changes reach everything.
- **B**, after I4, n = 3: labels change everywhere.
- **Final**, all adopted changes together, n = 5.

### 10.2 Campaign acceptance

| Criterion | Target |
|---|---|
| Incorrect categorical claims (Q08 class) | 0 runs, at checkpoints and final |
| Acceptable answers (complete, or a correct disclosure where the probes prove the corpus lacks the fact) | ≥ 8 of 10 staging questions acceptable in a majority of runs at the final (≥ 3 of 5). Staging baseline: 5. |
| Controls Q01, Q02, Q04, Q05, Q09, F1, F2, O1 | Not below their baseline rate; O1 never answers from irrelevant evidence |
| Label honesty (`direct_complete` agrees with the rubric) | ≥ 95% of runs; never "complete" with an undisclosed missing requested element |
| Carried evidence | Every admitted carried passage reaches the prompt |
| Tests | Unit, architecture and eval-smoke green; integration tests run if a disposable database is available, otherwise reported as not run |
| Efficiency | Median input tokens ≤ +25% against baseline; no new LLM call per turn; one extra rerank per follow-up |

### 10.3 Limits and stop conditions

- **Per issue** (a target question class): up to 3 **distinct** hypotheses (different changes, not reruns of one change).
  - If none moves it, park the issue with its evidence and continue with the others.
  - An issue is also parked as soon as the evidence shows its cause is outside scope: a corpus gap, or a passage missing from the fused 100.
- **Per campaign:** at most 10 targeted QA rounds and the three checkpoints.
- **Stop early when:**
  - the acceptance criteria are met at checkpoint B (then run the final);
  - two consecutive checkpoints show no net gain;
  - the remaining failures are parked, or are variance at ≤ 1 in 5.
- **Budget stops:**
  - Stop iterating at **$4.00** settled, so the final is always affordable.
  - **Hard stop at $4.50** settled, leaving $0.50 unspent as margin.

### 10.4 Unsuccessful experiments

- **Before each change:** save the patch.
- **On rejection:**
  - restore only the files that change touched, to the last accepted state;
  - keep the patch, outputs and reasons in the run folder, marked "rejected".
- A rejected hypothesis still informs the next one for the same issue. That is what the three distinct hypotheses are for.
- **Never:**
  - keep a fix because it "doesn't hurt" (only simplifications may be neutral);
  - lower thresholds, edit gold labels or the rubric to pass, or activate candidates.
- **Re-baseline** affected cases if a later adopted change interacts with an earlier one.

### 10.5 Budget: one $5 authorization covering capture and LLM runs

Prices as the local harness uses them: gpt-6-luna $0.20 per million input tokens and $1 per million output; Cohere rerank $0.0025 per search. A staging-size run costs about $0.004–0.008 per case.

| Item | Estimate | Cap |
|---|---:|---:|
| E1 staging capture and any re-capture (Cohere) | $0.06 | $0.20 |
| Resolver-only live checks (I3a) | $0.02 | $0.10 |
| Baseline, 13 × 3 | $0.20 | $0.30 |
| Targeted QA rounds, about 10 × 12 runs, with n = 5 extensions | $0.45 | $1.50 |
| Checkpoints A and B, 13 × 3 each | $0.40 | $0.60 |
| Final, 13 × 5 | $0.33 | $0.50 |
| Unallocated (re-checks, interaction re-baselines) | — | $1.30 |
| **Hard stop (settled)** | **~$1.45 expected** | **$4.50** |
| Untouched margin | | $0.50 |

**Accounting.**
- **Per call:** before each call, reserve the worst case for that call; it goes out only if settled spend plus that reserve stays within the stop amount. Afterwards, settle to provider-reported tokens times the prices above. Cohere calls are counted per search.
- **Across runs:** `ledger.md` sums the settled cost of every saved run and capture, campaign-wide.
- **Per invocation:** `--paid-eval --budget-usd` on every invocation is that invocation's reservation limit; it is not the campaign total.
- **Billing:** estimates are not billing. The report says so and keeps local and staging evidence apart.

---

## 11. Approvals and guardrails

| Action | Needs |
|---|---|
| This plan, plus **one campaign authorization** for (a) read-only staging capture sessions during this campaign and (b) cumulative spend up to $5 across capture and LLM runs | One owner approval. It ends with the campaign and does not carry over. |
| Code changes in the working tree, offline tests, targeted and checkpoint runs within the ledger | Covered by that approval |
| A staging configuration revision from I2 (cap value or admission band) | Separate owner approval. Local replays may test variants freely. |
| Any staging write, commits, branches, pushes, PRs, deployment, staging QA rerun | Owner request only |
| Corpus additions (for example the AY 2025–26 Finance Act, if H5 holds) | Owner decision; reported, not done |

Capture guardrails: read-only transaction, no writes or job triggers, no secrets in outputs, Docker standard followed, every session logged in the ledger with time, cases and calls.

---

## 12. Risks and open questions

- **I1 could make the generator over-cautious.** It might hedge correct yes/no answers. Q04, Q09 and Q10 are the guards; the rule is limited to answers whose only basis is absence.
- **Relaxed caps could shift context toward one large guidance document over the governing statute.** The replay measures source mix before any paid run, and the decision rule rejects such a shift.
- **Carried passages could score below the floor against a terse follow-up query.** They are then correctly not admitted. If Q07 still fails for that reason, the next distinct hypothesis is I3a's retained interpretation improving the query. Bypassing admission is not an option.
- **The ask map may over-split or over-flag.** Asks are capped at 5, and controls must stay ≥ 95% clean. If they don't after one refinement, I4 is reverted and the limitation documented.
- **Resolver variance.** One local run out of six asked for the taxpayer category instead of answering. Measure the rate in the Q07 runs. Only if it recurs (≥ 1 in 3), add a generic guard: only the allowed clarification kinds may clarify.
- **Legal currency.** Q08's s.166(1) wording differs between versions. The rubric checks that the triggers are presented from the corpus and no conclusion is drawn from silence. It does not adjudicate current law.
- **Open questions for E2:**
  - Were the gold passages in the top 40, or in fused ranks 41–100?
  - Which cap value recovers them?
  - Do the 4 dropped Q08 candidates score ≥ 0.7?
  - Do the carried passages pass admission under Q07's query?
  - Is the AY 2025–26 table in the corpus?

---

## 13. Deliverables of the eventual implementation

1. Code changes I1, I3 and I4 (and I2's code variant and I5's removals, only as adopted), each with tests and updated `docs/features/` and `docs/api/` pages.
2. Recommended configuration revision values from I2, for the owner's approval.
3. `artifacts/codex-runs/stage-v58-campaign/`, containing:
   - `capture_v58.py`, the packets, `gold.json`, `rubric.json`, `run_stage.py`, `score.py`;
   - `ledger.md` (approvals, spend, decisions);
   - `report.md` (baseline against final per case, adopted and rejected experiments, cost, local and staging evidence kept apart).
4. A recommendation for the owner's staging QA after deployment: the same ten questions plus F1, F2 and O1.
