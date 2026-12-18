# RAG v60 chunking QA results (2026-12-18)

Scope: the approved QA from `rag-v60-chunking-investigation-plan-2026-12-18.md` §8. No product code was changed for v60. The candidate chunker is a prototype in the git-ignored `artifacts/codex-runs/chunking-v60/`. Nothing was written to the live corpus, nothing was reindexed, deployed, committed or pushed.

## Evidence kinds

| Kind | What it covers |
|---|---|
| Staging, read-only | Export of the 11 parsed sidecars and the active build's chunks (read-only transaction, nothing written in the container). Query/chunk embeddings and the 44 rerank calls ran inside the staging backend container against in-memory indexes: the live index was not queried or modified. |
| Local | All chunking, static metrics, heading detection, frozen-packet answer runs (live LLM, frozen retrieval). |
| Not run | `mypy` (blocked by Windows Application Control), CI, Docker, `make quality`, production. Tests were not needed: no product code changed. |

Spend: about $0.65 (answer runs $0.26 measured from the ledger; two embedding passes of about 3.9k chunks and 88 rerank calls estimated from list prices). The approved cap was $3.

## Verdict

Reindexing is justified on the retrieval evidence, with three caveats the prototype must fix first (below). The gain is large on the documents that have the problem and neutral on the ones that do not.

| Check | Result |
|---|---|
| Step 0 (does a clean cut rank better?) | Pass. A cleanly cut §166 unit would rank 14/10 (Q08/Q08x) against 100/80 for the staging chunk. Breadcrumb or title added no embedding gain. |
| A0 baseline reproduces staging | Pass for the 3.4.0 documents (100% hash match on 8 of 8). Companies Act documents were built at 3.3.0 (80% / 17%), expected. The semantic-strategy document was not rerun. |
| A1 heading precision ≥0.90, recall ≥0.80 | **Partly shown.** Hand reading of 60 random detected headings: about 57 plausible (≈95%); flaws are a merged two-title run and a letterhead appended to a label. Recall was not hand-labelled; the proxy on numbered T1 sections is 71%, below 0.80. |
| A2 recall | Pass. See below. |
| A3 context integrity | Mostly. Mid-unit starts on T1 11% (target ≤10%, borderline); units kept whole 59/57/74% → 100%; breadcrumb on 1,329 of 1,420 OCR-document chunks (93.6%); native-PDF median chunk 213 and 209 tokens (target ≥80). Not met: 37 of 2,039 chunks (1.8%) contain a level-1 heading row inside the body (mostly T4 forms, a few real crossings). |
| A4 answer quality | Mixed, see below. No new wrong answer and no false completion. |
| A5 overhead | Pass. Chunks 2,316 → 2,039 (−12%); tokens 375,018 → 383,378 (+2.2%); local chunking time 36.6 s → 32.5 s. Nine chunks exceed 400 tokens (baseline 1). |

## A2 retrieval (21 pre-registered questions, 31 anchors; real embeddings, BM25, RRF, Cohere rerank, window 40, top 20)

| Group | Questions | Anchors in final top 20, baseline | Candidate | MRR |
|---|---|---|---|---|
| OCR documents | 13 | 53% | **79% (+26 pts)** | 0.29 → 0.64 |
| Markdown statute | 4 | 100% | 100% | 0.90 → 0.90 |
| Native PDF | 4 | 100% | 100% | 0.82 → 0.86 |
| All | 21 | 71% | **87% (+16 pts)** | 0.51 → 0.73 |

- Questions with every anchor in the top 20: 14 → 17 of 21.
- Gains: Q08 and Q08x (the §166 question, now rank 1 for all three anchors), H11. Regressions: none in the final run.
- Still missing in the candidate: Q05 anchor, Q06/Q06x first anchor, H2 (not retrievable by dense or lexical search).
- The question set was fixed (sha256 prefix 0889504d…) before any candidate result was seen. Q03 was excluded because the corpus lacks the answer.

### One refinement, and why it was needed

The first candidate lost the Q06 rate-table anchor. Cause: grouping rows into unit paragraphs made the paragraph before a table larger than the table-context budget (`max_tokens // 2`), so 28 table chunks lost their lead-in (`table_context_status` went from `preserved` to `context_exceeds_budget`). Fix: keep the last three rows before a table as separate rows. Result: 0 over-budget tables, Q06 regression gone, OCR recall unchanged at 79%. This was the single refinement allowed by the plan.

## A4 answer quality (frozen retrieval, live LLM, 2 runs per question, 8 core questions, terminal outcome)

| | Baseline retrieval | Candidate retrieval (final) |
|---|---|---|
| System-answered (not partial or insufficient) | 8 of 16 runs | 10 of 16 runs |
| Q06 (salary exemption) | partial ×2 | complete ×2 |
| Q08 / Q08x (e-TIN → return) | Q08 answered ×2, Q08x partial ×2 | partial ×2 / partial ×2 |
| Q09 | partial ×2 | answered ×2 |
| Q01, Q02, Q05, Q10 | unchanged | unchanged |

- The Q08 outcome changed meaning, not just status. With baseline chunks the answer rested on a registration provision and also quoted an unrelated "Tk 10 crore" item (the §177 leak) from a chunk that began mid-list. With the candidate chunks the answer quotes §166(1) triggers and §166(2) exceptions correctly, has no leak, and ends "partial" because it does not settle the yes/no wording. That is a more honest answer but not a higher system label.
- The keyword rubric scored Q08 complete in both variants and Q09 complete in the baseline, so it is not used here; it cannot see that Q08's baseline answer rested on the wrong provision.
- Runs are n=2 per cell with a live model, so single-cell changes (Q09, Q08x) are noise-level. The Q06 and Q08 changes follow the retrieval changes.
- Not run through answer QA: markdown/native controls beyond Q02, Q09, Q10; H-series.

## Remaining defects and limits (fix before implementing)

Follow-up investigation (same day, free, local) traced each defect to its cause; see §2 of the final plan `rag-v60-chunking-investigation-plan-2026-12-18.md`. In short: item 1 is a metric artifact (titles stay inline), items 2 and 4 come from the prototype's row grouping and merge rule, and heading recall is 0.76 over all 335 T1 sections (0.94 with the final title rule).

1. **Breadcrumb loss on merged native-PDF chunks.** Merging sibling sections keeps only the common heading prefix, so 62 of 147 Contract Act chunks lost their section title (baseline 262/262). Retrieval controls did not drop, but this is a regression in context; keep the first section's heading instead.
2. **Level-1 crossings (1.8%)** and nine chunks over 400 tokens (the validator or table splits).
3. **A1 recall unproven.** Needs a hand-labelled sample (100 rows per OCR document) before shipping detection rules.
4. **Source spans.** Grouped unit elements drop exact `bind_parser_elements` spans, which citations use. Must be preserved in product code.
5. **Not tested:** semantic chunking (T5), Postgres full-text search (BM25 was in memory), a second corpus, and the full conversation journey (a single-turn frozen replay only).
6. Part of the gain is the clean cut (P2 and grouping) and part is heading detection (P1); the QA did not ablate them separately.

## Recommendation

Implement P1 + P2 in product code behind the existing chunker version (3.5.0), fixing items 1, 2 and 4, add the hand-labelled heading test, then reindex into a **new build in staging** and rerun the same 21-question set and the 8-question answer QA against it before activating. Do not activate by default. Stop if the live-index rerun does not reproduce at least +15 points on OCR documents.

## Product implementation and offline rerun (same day, after the final plan)

The final plan was implemented in the chunking stage (`chunker_version` 3.5.0): `structure_inference.py` (P1), unit-aware packing, the sibling-merge rule and the header-role fix in `structure_helpers.py`, and the validator guard. Docs: `docs/features/knowledge_module.md`. No index, corpus or staging data was written; nothing was committed or pushed.

Evidence: **local** (the product chunker on the 11 exported sidecars, live Cohere embeddings and rerank in the staging container against in-memory indexes, live-LLM frozen-retrieval answer runs). **Not run:** staging reindex, integration tests, Docker, CI, frontend gate. Extra spend for this phase is about $1.0 (three retrieval reruns, one window diagnostic, two answer reruns); the total across v60 is about $1.6 of the $3 cap.

### Verification

| Check | Result |
|---|---|
| Unit suite (`tests/unit`, `tests/architecture`) | 3,791 passed, 2 skipped (optional PaddleOCR) |
| `format-check`, `lint`, `typecheck`, `eval-smoke` (Windows adapter) | pass |
| `mypy` | one error in `message_execution_runner_service.py` (`_period_keys`, committed code, not v60) fixed with a type annotation |
| `migration-check`, `test-integration`, Docker, frontend | not run (no schema change) |

### Criteria, product implementation

| ID | Result | Evidence |
|---|---|---|
| A0 | Not repeatable now | The previous chunker no longer exists in this checkout. It reproduced the staging chunks at 100% for the eight 3.4.0 documents before the change. |
| A1 | **Met on what was measured** | T1 section-title recall 92% over 335 sequential sections (target 90%). Structural precision 1.00 on 140 sampled headings read by hand (every one a real label or section title); about 80% of them had clean text, the rest folded a short subtitle or letterhead. On documents it was not tuned on (Contract Act, Partnership Act with parser headings removed): precision 1.00 (20 and 36 headings), recall low (12%, 33%), so it errs toward the unchanged fallback. A hand-labelled fixture was not committed (it would need the corpus text); the labels stay in the ignored artifacts folder. |
| A2 | **Not met at production settings** | Rerank window 40: OCR anchors in the final top 20 53% → 63% (+11 pts, target +15); all 71% → 77%. **One baseline anchor is lost** (Q08x second anchor: dense rank 5 → 19, fused rank 35 → 48, just outside the 40-item rerank window). Controls stay at 100%. |
| A2 diagnostic | Window 80 (not production) | OCR 63% → 84% (+21 pts), all 77% → 90%, nothing lost. The chunking gain is real; at window 40 it sits on the fusion cut-off. The same section 166 chunk, with only separator whitespace changed, ranked 8 or 19 between runs. |
| A3 | **Met** | True mid-unit starts (boundary strictly inside a unit of at most 250 tokens): T1 29% → 2%, T3 10% → 3%, T4 33% → 7%, Companies schedules 42% → 2%. Units of 20–400 tokens kept whole: 95–98% (T1 96, T3 97, T4 95, schedules 98). Level-1 heading inside a chunk body: 0. Chunks inside detected structure with governing titles (path or merged-section record): 1,623 of 1,623. Chunks over 400 tokens: 0 (baseline 1). Tables that lose context: 0. |
| A4 | **Mixed** | System-answered 9 of 16 runs against 8 of 16 baseline. Q08 cites section 166(1) with no section 177 leak; Q08x stays partial (the section 166 chunk is outside the window). Q10 (control) lost one detail in both runs (the emergency-authority rule, rubric item): the supporting chunk was ranked 2nd, so this is answer-composition variance, not lost evidence, but it is a measured dip. Q06 stays partial (the cross-lingual miss). No wrong answer found. |
| A5 | **Met** | Chunks 2,316 → 2,206 (−5%; T1 alone +30% because of the longer breadcrumb); embedded tokens +0.6%; the merge step adds no measurable time. |

### Stopping rule

The plan says: if the product rerun does not meet A2, or loses an anchor the baseline found, do not reindex; fix once, then stop and report. Both conditions occurred. The one fix applied (chapter-level breadcrumb) did not change the Q08x result.

**Recommendation: do not reindex yet.** The chunking change is sound (A1, A3, A5 met; gain visible when the rerank window is not the limit), but the production retrieval settings turn a +21-point gain into +11 and lose one anchor. Decide between: (a) reviewing the fusion/rerank window for dense-only candidates first (the deferred item), then rerunning this QA; (b) building a staging candidate index anyway and judging it on the live Postgres search path, which differs from the in-memory BM25 used here.
