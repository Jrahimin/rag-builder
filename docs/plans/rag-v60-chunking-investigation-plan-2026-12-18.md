# Chunking and indexing plan (v60, final, revised after QA, 2026-12-18)

Status: **implemented in the chunking stage (3.5.0), not reindexed.** Offline rerun result and the stopping-rule outcome are in `rag-v60-chunking-qa-results-2026-12-18.md` (last section). Design notes below were revised during implementation: unit titles are level 3 under an optional level-2 group heading, a wrapped-text guard and page-counter detection were added, and sequence detection is local.
Evidence labels: **code** (this checkout), **staging read-only** (read-only transactions and stored parsed sidecars; no writes), **local QA** (prototype on the exported sidecars, real Cohere embeddings and rerank, live-LLM answer runs). QA results: `rag-v60-chunking-qa-results-2026-12-18.md`. Scripts and raw output: `artifacts/codex-runs/chunking-v60/` (ignored).

The intent, the approach (P1 headings from text shape, P2 pack by unit and merge small siblings, P3 in reserve) and the size settings are unchanged. What changed after QA is *how* P1 and P2 are built: the prototype's shortcuts caused every defect the QA found, and the original plan's simpler design avoids them.

## 1. What is now established

| Question | Answer | Evidence |
|---|---|---|
| Are OCR documents missing their headings? | Yes, all 6 (1,347 chunks, 0 with a heading path). | code, staging read-only |
| Does a clean unit cut rank better? | Yes. The §166 unit ranks 14/10 against 100/80 for the staging chunk. Adding a breadcrumb or title gave no further embedding gain. | local QA, step 0 |
| Does P1 + P2 improve retrieval? | Yes. Anchors in the final top 20: OCR documents 53% → 79% (+26 pts); Markdown and native PDF stay at 100%; all 71% → 87%. No anchor lost in the final run. | local QA, 21 pre-registered questions |
| Does it improve answers? | Modestly. System-answered 8 → 10 of 16 runs; Q06 partial → answered; Q08 now cites the correct §166(1)/(2) with no §177 leak. No false completion. | local QA, frozen retrieval |
| Overhead | Chunks −12%, embedded tokens +2.2%, chunking time not higher. | local QA |

## 2. QA defects, traced to their cause

| QA finding | Cause | Kind | Resolution in this plan |
|---|---|---|---|
| Table chunks lost their lead-in (28), Q06 anchor lost before refinement | The prototype merged rows into one "unit" element, so the paragraph before a table exceeded the table-context budget (`max_tokens // 2`). | Prototype shortcut | Do not merge elements. Mark unit starts and pack by unit (P2). Table context code stays as it is. |
| Exact source spans dropped on grouped units | `bind_parser_elements` binds a span only when the element text equals the source slice; joined rows never match. Spans feed grounding, evidence coverage, scope facts and source reconciliation. | Prototype shortcut | Same as above. Inferred heading text must be the exact source slice, so headings bind with role `heading`. |
| 14 chunks in T1 cross a Part heading | The prototype merged a section whenever its level was the document's deepest, which crosses Parts. | Prototype rule | Merge only siblings with the same parent path, and never into a level-1 heading (the original plan's rule). |
| 20 chunks in single-level documents join two schedules | Same rule; all P1 label headings are level 1. | Prototype rule | Covered by "never into a level-1 heading". |
| 3 "crossings" are label text inside tables | Not a crossing. | Measurement | Measure crossings by heading elements, not text. |
| 62 of 147 Contract Act chunks have no `heading_path` | Merged siblings keep the common parent path, which is empty in a flat document. Each section title stays inline in the content. | Metric, not a loss | Keep the parent path (scope safety); measure "governing titles present in prefix or inline". |
| 9 chunks over 400 tokens (baseline 1) | The validator's tiny-chunk merge has a last-resort branch that merges even when neither direction fits `max_tokens`. Oversized units leave more tiny tails. Five more chunks lost their breadcrumb because the chunk was already near `max_tokens`. | Existing code gap, made worse | Validator never merges past `max_tokens`; P2 packs to `max_tokens` minus the breadcrumb size. |
| Heading recall 71% (proxy on 38 sections) | The proxy stopped tracking after section 39. Over all 335 sequential T1 sections, recall is 76%. Misses: titles over 8 tokens (53), one-word titles such as `সংজ্ঞা` (13), amendment brackets `374 [ … ]` (6). | Rule too tight | Title row 1–14 tokens, amendment markers stripped before the shape test: recall **94%** on the same 335 sections. |
| Body text absorbed into label headings when the title rule is relaxed (T4 `উদাহরণ ২৬ …`) | The prototype folds every following title-like row into a label. | Prototype rule | Fold at most one following title row (the original plan's rule). |
| Repeated running header rows | Genuine: 2 keys in the Companies schedules, 1 each in T3 and T4 (document title + page number). | Confirmed | Mark them role `header` instead of deleting them. **Gap found:** the whole-section path in `chunk_by_sections` does not skip header roles (only `pack_elements` does); fix it there. |

Conclusion: no QA finding argues against the approach. Every defect came from a prototype shortcut, a too-tight rule, or a small existing gap. The original design is simpler and fixes them.

## 3. Final changes (minimal, generic)

All changes are in the chunking stage. Parsers, the embedding model, the reranker, retrieval and the size settings (target 250, max 400, min 50) do not change. Bump `chunker_version` to 3.5.0.

**P1. Structure from text shape, only when the parser gave no headings.** One function over `ParsedElement`s, called in `ChunkingService.split_document` **before** `bind_parser_elements` and the analyzer, so spans bind and strategy selection sees the headings.
- *Label row* (level 1): a row of at most 3 tokens ending in an ordinal (any script's decimal digits, or Roman numerals), e.g. `অংশ ৯`, `তফসিল -২`, `Part IX`. At most one following short title row is folded in.
- *Unit title* (level 2): the row directly before a sequential numbered unit start (number 1, or up to +3 after the previous one). 1–14 tokens, no closing punctuation, after stripping amendment markers (`N [`, `]`).
- *Per-document gate*: keep unit titles only if they precede at least 35% of sequential unit starts. Guidance documents with numbered lists and tables fall below this and keep only label headings (QA: T3, T4, Companies schedules).
- *Unit start*: a row starting with an ordinal followed by `।`, `.` or `)`. It is marked in metadata only (`unit_start`). Rows are **not** merged.
- *Running header*: a short row repeated, after digit normalisation, on at least max(5, 30% of pages) pages gets role `header`.
- Heading text is the exact source slice of its rows. No vocabulary, no document or domain words.
- *Thresholds are heuristics.* The 1–14 token title limit, the +3 sequence step and the 35% gate were tuned on this corpus only. They are validated on documents P1 was not tuned on (§5) and are defined in one place.
- *Fallback kept.* When structure is ambiguous (no label rows and the gate fails), P1 returns the document unchanged, so the existing analyzer, selector and strategies run as today (T5 stays on the semantic strategy).

**P2. Pack by unit, merge small siblings** (inside `chunk_by_sections` / `pack_elements`, plus one validator guard).
- In `pack_elements`, a unit (from one unit start to the next) is added whole when it fits. Otherwise the buffer is flushed first. A unit larger than the budget splits at its sub-clause starts (`( ১ )`, `(a)`), and only then by rows.
- Consecutive small sections merge up to `target_tokens` only when they share the same parent heading path, the next one is not a level-1 heading, and their applicability does not differ. A shared parent does not prove the same applicability: if both sections carry period facts (from the existing `extract_scope_facts` over each section's spans) and the facts differ, they stay separate. Merging two sections with different periods would also drop the chunk's single `applicable_period_candidate`.
- Section identity survives a merge. The merged chunk keeps the parent path, each section's title stays inline, every element's exact source spans are carried (as `_merge_drafts` already does), and `merged_sections` records each section's title, heading path and character range.
- The packing budget is `max_tokens` minus the breadcrumb tokens, so the existing heading prefix always fits.
- `chunk_by_sections` skips header roles in its whole-section path, as `pack_elements` already does.
- `ChunkValidationService._merge_tiny_chunks` never produces a chunk over `max_tokens`; a tiny chunk that cannot merge stays.

**P3 (reserve, not needed now).** Add the document title to the prefix. Step 0 showed no embedding gain from extra prefix text, and A2 was met without it.

**Not proposed:** model change, size sweep, LLM-written chunk context, late chunking, a new strategy class, translation, element regrouping, or any domain-specific rule.

## 4. Deferred: areas outside chunking

After the change, the misses left in the 21-question set are not chunking problems. They are recorded here for later and are not part of this implementation.

| Area | Evidence | Suggested next step |
|---|---|---|
| English or Banglish questions over Bangla text | Bangla questions on OCR documents: 8/9 anchors found. English: 7/10. All 3 English misses (Q06/Q06x "one-third" rule, H2) are outside dense top 80 and have no lexical match in either chunking. | Separate cross-lingual retrieval investigation. Translation stays off until there is evidence. |
| Dense-only hits outside the rerank window | Q05 anchor at dense rank 12 but fused rank 49, because it has no lexical match; the rerank window is 40. | Review fusion/window for dense-only candidates in the retrieval plan. |
| Yes/no settling in answers | With the correct §166 evidence, Q08 is still "partial" because the draft does not settle the yes/no wording. | Answer-layer follow-up (v59 area). |
| Native PDF structure | The parser gives every heading level 2, including chapters and wrapped title lines. Sibling merging fixes the fragmentation; chapter scope stays flat. | Accept for now. |

## 5. Implementation verification (required before any reindex)

1. **Threshold validation on documents P1 was not tuned on:** take the documents that already have parser headings (Contract Act, Partnership Act, the Markdown Companies Act statute, B5, B6), drop their heading elements, run P1, and compare against the parser's headings (precision ≥ 0.90; no false heading in prose). Add one or two unrelated public documents (an English act, a guidance note). If the thresholds fail there, tighten them toward the fallback rather than adding rules.
2. **Unit tests:** P1 on small fixtures cut from the exported sidecars and on synthetic English statute/guidance text (generality), span binding of inferred headings, unit packing, the sibling-merge rule (including the different-period case and the `merged_sections` record), the header role in both paths, and the validator guard.
3. **Hand-labelled heading set:** 100 rows per OCR document (T1, T3, T4, Companies schedules), stored as a test fixture.
4. **Offline rerun:** run the product `ChunkingService` on the 11 sidecars and repeat the local QA unchanged: same 21 questions (sha256 `0889504d…`), same retrieval settings, the in-memory harness inside the staging container (read-only), and the 8-question answer runs. Cost is about $0.5. This replaces the planned disposable database, which the QA showed is not needed.
5. Repository gate: `make quality` (or the Windows adapter), docs in `docs/features/` for chunking.

## 6. Acceptance criteria (product implementation, not the prototype)

| ID | Criterion | Prototype result |
|---|---|---|
| A0 | Baseline reproduces the staging chunks for 3.4.0 documents (≥ 99% hash match) | Met (100%) |
| A1 | Heading precision ≥ 0.90 on the labelled set; T1 section-title recall ≥ 0.90 over all sequential sections; precision ≥ 0.90 on the untuned documents (§5.1) | Precision ≈ 0.95 (60-row read, not labelled); recall 0.94 with the final rule; untuned documents not yet run |
| A2 | OCR-document anchors in final top 20 up ≥ 15 pts; no group drops > 3 pts; no anchor found by the baseline is lost | Met (+26 pts, none lost) |
| A3 | Merged chunks keep every section's source spans and a `merged_sections` record; no merge joins sections with different period facts; T1 mid-unit chunk starts ≤ 10%; units of 20–400 tokens kept whole ≥ 95%; 0 chunks contain a level-1 heading element in the body; ≥ 95% of chunks inside detected structure carry their governing titles (prefix or inline); 0 new chunks over `max_tokens`; 0 tables lose context against the baseline | **Not met** (11%, 100%, 14 crossings, 9 over-long). §3 addresses each cause, but this stays open until the product implementation is measured. |
| A4 | System-answered ≥ baseline on the 8 core questions × 2; no false completion; no new wrong answer; no §177 leak in Q08 | Met (10 vs 8 of 16) |
| A5 | Chunks within −20% to +30%; embedded tokens ≤ +20%; chunking time ≤ +30% | Met (−12%, +2.2%, not higher) |

Prototype results show the approach works; they do not close any criterion. Every criterion is re-measured on the product implementation.

Stopping rule: if the offline rerun of the product code does not meet A2, or loses an anchor the baseline found, do not reindex. Fix once, then stop and report.

## 7. Rollout

1. Owner approval to implement §3 and §5 (code, tests, docs). Nothing is deployed.
2. With separate approval: reprocess staging into a **new candidate build**. The active build stays untouched. This also normalises the mixed 3.3.0 / 3.4.0 build.
3. Read-only comparison of the candidate build with the same questions (live index, Postgres full-text search, not the in-memory BM25).
4. Activation is the owner's decision. Rollback means pointing back to the previous build.
