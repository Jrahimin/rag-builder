# Retrieval evidence journey: review and fix guide (after v66)

Date: 2026-12-22. Code: `main` at `61c8b04`. Status: **step 1 is active on staging as project revision 20** (results in section 11). **Query translation was tested and is not recommended** (section 12). **A deeper search fixes Q08's evidence but should wait for a formula fix** (section 13). **Two formula wordings were tested; neither should ship yet, so leave the deeper search off** (section 14). No product code, index or corpus was changed.

> **Start with the [final review and fix guide](rag-v67-final-review-and-fix-guide-2026-12-22.md).** It replaces the order in section 9. It also corrects section 14: some of the missing Q07 conclusions came from a code check that runs after the verifier, not from the tested wording.

## 1. Summary

**The evidence for Q06 and Q08 is in the corpus. Retrieval loses it before the model sees anything.** The post-LLM layer does not cause these losses, and no new validation is needed. It does cause a separate Q06 problem, finding 5.

| # | Finding | Status | Fix | Code | Reindex |
|---|---|---|---|---|---|
| 1 | On English questions, over a third of the rerank window goes to irrelevant passages, mostly keyword hits. These push out the Q06 exemption passages. | Confirmed | `keyword_weight` 1.0 → 0.4 **together with** `rerank_candidate_window` 60 → 100 | No | No |
| 2 | The per-document cap drops strong passages and keeps irrelevant ones from other documents | Confirmed | `max_chunks_per_document` 10 → 20 | No | No |
| 3 | One query phrasing is not enough to find some Bangla provisions. Section 261 (Q08) ranks 128 in English and between 9 and 83 in Bangla, depending on the wording. | Confirmed loss. **Translation tested: it does not fix Q08.** | **Deeper search tested: it finds section 261 every time.** Fix finding 5 first (step 2) | Yes, a limit | No |
| 4 | Wrong headings and mixed-topic list chunks hide the governing exemption clauses in both languages | Defect confirmed. Its effect on ranking is a hypothesis. | Stop carrying label headings forward; test one-item list chunks | Yes, small | Yes |
| 5 | When the model writes a formula step badly, the app overwrites its correct figures with wrong ones, and the verifier then removes them | Confirmed in 2 of 97 saved answers with formulas | Two sentences tested: both stop the slip, neither is a clear gain overall | Undecided | No |

**Start with 1 and 2.** They are three existing project settings. In an offline replay of 21 questions they raised evidence coverage from 30 to 32 of 33 groups, and low-relevance passages in the final 20 fell from 42 to 0.

**The paid check confirmed this for Q06.** With the new settings Q06 had the right figures in 2 of 2 runs; with the current settings it failed in 2 of 2. Q08 is still partial. See section 10.

**Staging agrees.** With revision 20 active, the ten questions scored 8 complete and 2 partial, against 6 and 4 for v66. See section 11.

**Translation did not help.** With it on, section 261 was still missing, Q08 stayed partial in 2 of 2 runs, and the ten questions scored 15 of 20 complete runs against 16 of 20 without it, which is no real difference. It also exposed a 54-second database query. See section 12.

**A deeper search did fix Q08's evidence.** Section 261 reached the model, and all four Q08 runs state its rule. But 2 of 8 Q06 runs lost figures, against 0 of 8 with current settings. The cause is finding 5, not missing evidence. See section 13.

**Two added sentences both stopped the Q06 formula slip, but neither is a clear gain.** The first led to one wrong Q07 figure in 10 runs. The second led to one wrong Q06 figure in 14 runs, and more Q07 answers were labelled partial. See section 14.

**The first paid check also made finding 4 more urgent.** One of those two Q06 answers has two source errors: it credits the rule to the wrong example, and it applies a government pay-order notification to salaries in general. The figures are not affected.

## 2. What was checked, and what was not

| Evidence | Used for |
|---|---|
| Saved staging captures of Q01–Q10 on the active build `d16fddaa` (11 documents, 2,206 chunks) | The live funnel: ranks, rerank scores, caps, final passages |
| Saved exact dense ranks for 23 target chunks, English and Bangla | Q06 and Q08 first-stage recall |
| Saved top-200 dense rankings and rerank scores for 21 questions | Replaying settings offline |
| Full text of all 2,206 chunks | Corpus, chunking and heading checks |
| v66 staging report and exports | Current answers and funnel counts |

**The captures predate v66 but still apply.** Commits after them did not change candidate generation, fusion or rerank order. The v66 Q06 winning chunk and suppression counts match the capture.

**Sections 3 to 7 use saved data and offline replays only.** Section 10 adds fresh read-only staging captures and 40 local answers. Section 11 adds a live staging run. Section 12 adds translated captures and 20 more local answers. Section 13 adds deeper-search captures and 34 local answers. Section 14 adds 84 local answers testing two wordings of one added sentence. No tests were run, because no code changed.

**Limits of the replay:**
- The keyword branch was rebuilt offline with the product tokenizer and BM25 formula. It places most live keyword hits within 5 ranks of their live position (33 of 36 for Q06, 30 of 43 for Q08), so it is close but not exact.
- For the recommended settings, 36 of 2,100 window entries have no saved rerank score. They were counted as zero, which can only understate the result.
- The set is small: 21 questions and 33 evidence groups. A group counts as found when an acceptable passage is in the final 20 with a rerank score of at least 0.4.
- For Q06 I accept the worked examples that state the rule as well as the statute clause. Earlier reports accepted only the clause, which is why they said window changes do not move Q06.

## 3. The evidence journey

| Stage | What happens | Where | Loses evidence? |
|---|---|---|---|
| 1. Source and parsing | OCR text becomes paragraphs and tables, with no headings | — | No loss found for Q06 or Q08 |
| 2. Heading inference | Short rows such as "Example 28" become headings | [structure_inference.py:83](../../backend/app/modules/knowledge/services/chunking/structure_inference.py#L83) | **Yes** (finding 4) |
| 3. Chunking | Rows are packed to about 250 tokens, then the heading is added in front | [structure_helpers.py:208](../../backend/app/modules/knowledge/services/chunking/chunk_strategies/structure_helpers.py#L208), [:447](../../backend/app/modules/knowledge/services/chunking/chunk_strategies/structure_helpers.py#L447) | **Yes** (finding 4) |
| 4. Query | The full question text is used as is. Translation exists but is off. | [message_execution_runner_service.py:492](../../backend/app/modules/conversations/services/message_execution_runner_service.py#L492), [translation.py:38](../../backend/app/modules/retrieval/multilingual/translation.py#L38) | **Yes** (finding 3) |
| 5. Dense and keyword search | 80 candidates each | [hybrid_retriever.py:98](../../backend/app/modules/retrieval/retrievers/hybrid_retriever.py#L98) | **Yes** (finding 3) |
| 6. Fusion | Each hit scores `weight / (60 + rank)`. The top 100 are kept. | [rrf_fusion.py:46](../../backend/app/modules/retrieval/retrievers/rrf_fusion.py#L46) | **Yes** (finding 1) |
| 7. Rerank window | Only the first 60 of those 100 are scored; the other 40 are discarded | [hybrid_retriever.py:722](../../backend/app/modules/retrieval/retrievers/hybrid_retriever.py#L722) | **Yes** (finding 1) |
| 8. Diversity caps | At most 10 per document and 6 per section, 20 in total | [duplicate_suppression_service.py:60](../../backend/app/modules/retrieval/services/duplicate_suppression_service.py#L60) | **Yes** (finding 2) |
| 9. Admission | Rerank score of at least 0.4 plus corroboration | [grounding_service.py:424](../../backend/app/modules/conversations/grounding_service.py#L424) | No. In Q06 it removed only junk. |
| 10. Context selection | Duplicates removed, 48,000-character budget | [grounded_context.py:41](../../backend/app/modules/conversations/grounded_context.py#L41) | Minor: 2 passages in Q06, not identified |

### Q06: employment income exemption

Expected: exemption Tk 500,000, taxable Tk 1,000,000, tax Tk 75,000. The v66 answer said the excerpts do not establish an exemption rule.

The rule appears in **11 chunks**. None reached the reranker.

| Passage | Dense rank, English | Dense rank, Bangla | Rerank score | Lost at |
|---|---|---|---|---|
| Guide example, T3 #278 | 55 | 8 | 0.92 | Fusion and window |
| Guide example, T3 #287 | 64 | 1 | 0.92 | Fusion and window |
| Guide example, T3 #257 (names Sixth Schedule Part 1, clause 27) | 65 | 9 | 0.93 | Fusion and window |
| Income Tax Act clause 27, T1 #546 | 94 | 377 | 0.87 | Dense depth (80) |
| Guide exemption list item 17, T3 #229 | 569 | 1,084 | 0.78 | Indexing |
| Six other mentions | 236–576 | 28–175 | 0.76–0.86 | Dense depth |

The three examples would score about the same as the best passage actually used (0.934). The live funnel was 100 fused → 60 reranked → 20 kept → 17 admitted → 15 in context → 3 cited.

### Q08: e-TIN and return filing

The v66 answer itself says the excerpts do not include section 261's wording.

- **Section 261 is a clean, correctly headed chunk** (T1 #337). It was lost at dense search: rank 128 against a depth of 80.
- **Section 166 was found** (rank 2 after rerank), and it cites sections 261 and 264 by number.
- **Six of the 20 final slots** went to Contract Act and Partnership Act passages scoring 0.18–0.26. The cap had dropped 31 passages scoring at least 0.4 from the tax guide.

## 4. Confirmed root causes

### Finding 1: keyword noise takes the rerank window

**Mechanism.** The corpus is mostly Bangla: only 257 of 2,206 chunks are mostly Latin script. An English question can therefore match keywords almost only in the English Contract and Partnership Acts, plus the English user-manual pages.

Common English words also look rare in this collection, so BM25 gives them high weight. For Q06, "the", "and", "is" and "for" supply 60% of the keyword score.

Fusion then gives a keyword-only hit the same value as a dense-only hit at the same rank, whatever its quality.

**Evidence from the live Q06 window of 60:**

| Found by | Passages | Mean rerank score | Scoring at least 0.4 |
|---|---|---|---|
| Dense only | 24 | 0.77 | 24 |
| Both | 11 | 0.61 | 11 |
| Keyword only | 25 | **0.23** | **1** |

The deepest dense-only passage that got in was rank 33. The exemption examples sat at 55, 64 and 65.

**Broader impact.** Across the 12 English questions, 256 of 720 window slots (36%) scored below 0.4. For the 9 Bangla or mixed questions it was 11 of 540 (2%).

**Keyword search is still useful for Bangla.** It alone found strong passages for H5 and H11, so it should be turned down, not removed.

### Finding 2: the per-document cap swaps strong passages for weak ones

**Mechanism.** After 10 passages from one document, further ones are set aside. They return only if slots are left over. Irrelevant passages from other documents fill those slots first, and admission removes them later. The model ends up with fewer passages.

| Live capture | Final slots below 0.4 | Dropped passages at 0.4 or above | Dropped at 0.7 or above |
|---|---|---|---|
| Q06 | 3 | 19 | 5 |
| Q07 (live wording) | 7 | 21 | 13 |
| Q08 | 6 | 31 | 0 |
| Q09 | 1 | 7 | 0 |

**Broader impact.** In the offline replay, lifting the cap alone cut low-relevance passages from 42 to 2 of 420. It recovered no missing evidence group, so it improves context quality rather than recall.

The cap suits a corpus of many similar documents. Here, one guide or one Act often holds the whole answer.

### Finding 3: a single query phrasing misses some provisions

- **Language matters, but less reliably than this table suggests.** It used Bangla wordings saved from earlier analysis, not live translations. For the 23 target chunks, the Bangla version of the question ranked 20 of them better. The median rank went from 368 to 63 for Q06 and from about 497 to 67 for Q08.
- **Wording matters too.** Two English versions of Q08 rank the same section 261 chunk at 38 and at 128. Calling this purely a cross-language problem, as earlier reports did, is too narrow.
- **It is not only Q08.** H2 (late tax refunds) has its answer in section 226, at dense rank 175. No window or weight setting recovers it.

**The available feature is misconfigured.** Translation is off, and its default model `gpt-5-nano` ([config.py:696](../../backend/app/core/config.py#L696)) returned `model_not_found` on staging on 2026-12-18. Switching it on without changing the model would fail and fall back to today's behaviour. With a working model it runs, but it does not fix Q08 (section 12).

### Finding 4: index-time defects

**Label headings run on too long.** A label such as "Example 28" stays in force until the next label. In the tax guide:
- 92 consecutive chunks (#225–#316) are filed under "Example 28". They include the exemption list, other worked examples, the Q&A section and the start of the return form.
- 250 of its 381 chunks carry some "Example N" heading.
- The heading is added to the chunk text, so it is embedded, matched and shown to the model.
- The real Example 28 is about advance tax paid at a car fitness renewal. In the paid check, one Q06 answer said "Example 28" applies the employment exemption. The rule was right and the source label was wrong.

The Paripatra has the same pattern: 61 consecutive chunks under "Table 2".

**Unrelated list items share a chunk.** 197 of 2,206 chunks hold three or more numbered items, 151 of them in the Income Tax Act. Clause 27 is one 79-character line inside a 1,638-character chunk about zero-coupon bonds and educational institutions.

**Heading-only chunks.** 153 chunks (7%) contain almost nothing but a heading. The harm is small: 10 of 1,260 window slots and 1 of 420 final slots.

## 5. Not retrieval problems

| Item | Type |
|---|---|
| Q03, AY 2025–26 threshold | Corpus gap, from earlier reports. Not rechecked here. |
| Q01, partial in v66 | Governing-table attribution in the answer. The offline replay puts its evidence second after rerank. |
| Admission threshold of 0.4 | Working. Do not lower it. |
| Context budget | Not binding. Q06 used about 38,000 bytes. |

## 6. Hypotheses, not confirmed

1. **Mixed-topic chunks cause the poor rank of the exemption clauses.** Short chunks with the same rule rank 55–65 and long mixed ones rank 94–569, but length is not the only difference between them.
2. **Wrong headings lower ranking.** The headings are wrong; the size of the effect is unmeasured.
3. ~~Translation will improve the Q08 answer.~~ **Tested and rejected** (section 12).
4. **Following cited sections would recover section 261.** Section 166 names it. The number of extra lookups varies widely: 6 for Q08 and 15 for Q04.

## 7. Fix guide

Do one step at a time, and stop when the answers are good enough.

### Step 1: three project settings (active on staging, see section 11)

| Setting (`project.v2.execution.*`) | Now | New |
|---|---|---|
| `keyword_weight` | 1.0 | **0.4** |
| `rerank_candidate_window` | 60 | **100** (the maximum) |
| `max_chunks_per_document` | 10 | **20** |

**Change the first two together.** Each one alone falls short:

| Setting | Evidence groups | Top keyword hit kept | Window passages at 0.7 or above |
|---|---|---|---|
| Current | 30 / 33 | 21 / 21 | 454 |
| Window 100 only | 32 / 33 | 21 / 21 | 585 |
| Weight 0.4 only | 31 / 33 | **16 / 21** | 550 |
| **Both** | **32 / 33** | **21 / 21** | **702** |

- **Window alone is not enough for the real Q06 wording.** I estimate the three examples at fused positions of about 100, 118 and 120, so at best one would be scored. With both changes, all three are certain to be scored.
- **Weight alone loses good keyword hits.** The v61 review rejected this kind of change for that reason, at a window of 40. At 100, the top 20 keyword hits all stay in.

**Why 0.4.** With 80 dense candidates, a keyword-only hit stays below all of them when the weight is under 61 / 140 = 0.436. That leaves 80 dense slots and at least 20 for keyword hits. If `semantic_candidate_top_k` changes, recalculate as `61 / (60 + depth)`.

**Replay of all three settings together, 21 questions:**
- Final passages below 0.4: 42 → 0.
- Mean final rerank score rose for every question.
- One evidence passage moved down one place (section 261, third to fourth, in the offline Q08 wording). None was lost.

**Cost, measured.** About one more rerank unit per question ($0.003). Median rerank time rose from 0.80 to 1.07 seconds.

**Rollback.** In the console, open the project's AI configuration and use "Restore by copy" on revision 19. This creates a new revision with the old settings.

### Step 2: formula instruction, then deeper search

**2a. Formula instruction (finding 5): tested twice, not ready.** The drafting instructions ([registry.py:26](../../backend/app/modules/conversations/prompts/registry.py#L26)) never say that a step performs one operation. Two added sentences both stopped the slip, but neither was a clear gain overall (section 14). I do not recommend more wording tests: samples of 10 to 20 runs cannot separate one failure from chance.

**2b. Deeper search and larger rerank window (tested, section 13). Leave off for now.** It fixes Q08, but Q06 answers built from the bare Act clause failed more often.

| Setting | Now | New |
|---|---|---|
| `semantic_candidate_top_k` | 80 | **150** |
| `rerank_candidate_window` | 100 (the maximum) | **200** |

- **It needs a small code change.** The maximum of 100 is set in [config.py:570](../../backend/app/core/config.py#L570) and [project_ai.py:84](../../backend/app/platform/config/project_ai.py#L84), [:211](../../backend/app/platform/config/project_ai.py#L211), and in the console form at [ProjectAISettingsFields.tsx:327](../../frontend/src/features/projects/ProjectAISettingsFields.tsx#L327). This loosens a limit and adds no logic.
- **Measured cost:** 2.2 more rerank units per question ($0.0055). Median rerank time rose from 1.07 to 1.43 seconds.
- **It does not reach everything.** H2's section 226 is at dense rank 175, so it would need a depth of 200.

**Leave query translation off.** If it is ever reconsidered, fix the database statistics first (section 12). Otherwise its search can use up the whole 30 seconds allowed for evidence.

### Step 3: index fixes, as a separate change

Item 1 is worth doing after step 1, because wrong example labels can now reach the answer. Items 2 and 3 matter only if the governing clause itself must be cited; Q06 can already cite a guide example that names clause 27.

1. **Stop carrying label-only headings forward.** Where a document has labels but no titled sections, apply the label only to the chunk where it appears. This removes behaviour and needs no word list. Check the schedule headings in the guide, which are useful context today.
2. **Test one list item per chunk** for long lists, offline first.
3. **Attach heading-only chunks to the next chunk.**

Any of these needs a new chunker version and a full rebuild as a candidate index. Embedding one variant cost roughly $0.10–0.15 in the v61 work.

### Step 4: remove code that is no longer needed

If step 1 holds, consider deleting the per-document and per-section caps and their backfill logic. The section cap currently relies on the wrong headings from finding 4.

### Not recommended

- New validators, thresholds or retries.
- Lowering the 0.4 admission threshold.
- An English stop-word list. Step 1 contains the noise without language-specific rules.
- Rules aimed at Q06 or Q08, or a list of section numbers.
- Turning keyword search off.

## 8. How to verify

### A. Repeat the offline replay (free)

The scripts and their outputs are in the git-ignored folder `artifacts/codex-runs/retrieval-v67/`. From the repository root:

```powershell
backend\venv\Scripts\python.exe -X utf8 artifacts\codex-runs\retrieval-v67\compare_settings.py
```

```powershell
backend\venv\Scripts\python.exe -X utf8 artifacts\codex-runs\retrieval-v67\lexical_safety.py
```

Use `show_pool.py Q06` to list a live capture's candidates, and `cap_losses.py` for the cap table.

### B. Check retrieval on the real corpus (paid; done for step 1)

Use `artifacts/codex-runs/retrieval-v67/paid/capture.py`, which reads staging and applies the new settings in memory only. About $0.01 per question.

| Check | Pass |
|---|---|
| Q06 | At least one of T3 #257, #278, #287 is in the final context |
| Q08, step 1 | No Contract Act or Partnership Act passages in the final 20 |
| Q08, step 2 | T1 #337 (section 261) is in the final context. Translation failed this check. The deeper search passed it. |
| H5, H11 | Their evidence passages are still selected |
| All others | No evidence passage that is found today is lost |

### C. Check the answers (paid; done for step 1)

Use `replay.py` in the same folder. It runs the frozen-packet replay twice per question with old and new settings, and stops at a spending cap. The step 1 run cost about $0.19.

| Check | Pass |
|---|---|
| Q06 | Exemption 500,000, taxable 1,000,000, tax 75,000, with a citation. Use at least 8 runs: two runs missed a 1-in-4 failure. |
| Q07 | Still 110,000 gross tax and 85,000 remaining |
| Q08 | States the section 261 rule (after step 2) |
| Q01, Q02, Q04, Q05, Q09, Q10 | No worse than v66 |
| Whole set | 0 materially incorrect, 0 unanswered |

**If the evidence is in context but Q06 is still wrong,** retrieval is no longer the cause. Look at the draft prompt next, and do not add more retrieval changes.

### D. Local regression (paid, needs approval)

From `backend`. The fixture corpus is synthetic, so this catches regressions but does not prove the Q06 or Q08 fix. I have not estimated its cost.

```powershell
.\venv\Scripts\python.exe -m app.cli rag-journey --set execution.keyword_weight=0.4 --set execution.rerank_candidate_window=100 --set execution.max_chunks_per_document=20
```

### E. Staging

Activate the new project revision, run the same ten questions once in fresh conversations, and compare with v66. Record rerank latency and units. The compact exports have empty candidate lists, so take a capture as in B for any question that is still partial.

## 9. Recommended order

1. Done: activate the three settings on staging and rerun the ten questions.
2. Done: test query translation. Leave it off.
3. Done: test the deeper search (step 2b). Do not activate it yet.
4. Done: test two formula sentences (section 14). Keep the deeper search off until Q06 is reliable with it.
5. Refresh the database statistics for the two search tables, and do so after each index build (section 12).
6. Fix the running label headings as a separate, reindexed change.
7. Consider the remaining index work and the cap removal after that.

## 10. Results of the paid check (step 1)

**Method.** Fresh captures from staging in read-only transactions, with settings changed only inside the capture process. Staging ran the same retrieval and answer code as this checkout. Answers were generated locally from those captures: 10 questions, 2 settings, 2 runs each.

**Baseline.** Q06, Q07 and Q08 were recaptured with current settings. The other seven reuse the saved captures, which have the same questions, configuration hash and build.

**Cost.** About $0.30 of the $0.50 cap. The rerank part is metered, the embedding part is an estimate, and LLM tokens are priced at the higher of the two rates used in this repository.

### Retrieval

| Question | Mean rerank score, final 20 | Below 0.4 | Main change |
|---|---|---|---|
| Q06 | 0.72 → 0.87 | 3 → 0 | All three exemption examples now rank 2, 3 and 4 |
| Q07 | 0.69 → 0.90 | 7 → 0 | Finance Act rate table added |
| Q08 | 0.63 → 0.84 | 6 → 0 | Contract and Partnership Act passages gone; section 262 added; **section 261 still missing** |
| Q09 | 0.67 → 0.76 | 1 → 0 | More Companies Act passages |
| Q02 | 0.41 → 0.43 | 11 → 8 | Little change; its answer is in one passage |
| Q01, Q03, Q04, Q05, Q10 | up 0.01–0.02 | 0 → 0 | Small |

- **Cited evidence:** of the passages the v66 answers cited, all are still selected except one worked example in Q07. Q07 stayed correct.
- **The current window is unstable at its edge.** A passage the live v66 Q06 answer cited (T3 #54) was missing from the fresh capture with the same settings. With the new settings it ranks 8th.

### Answers

I scored these by hand against the v66 rubric.

| Question | Current settings | New settings |
|---|---|---|
| Q06 | 0 / 2 | **2 / 2**: exemption 500,000, taxable 1,000,000, tax 75,000 |
| Q01 | 1 / 2 (one run names the wrong Act) | 2 / 2 |
| Q02, Q04, Q05, Q07, Q09, Q10 | 2 / 2 each | 2 / 2 each |
| Q03 | Partial, corpus gap | Partial, corpus gap |
| Q08 | Partial, no section 261 text | Partial, no section 261 text |
| **Complete runs** | **13 / 20** | **16 / 20** |

No run was unanswered and no wrong figures were found. The Q06 score covers the three figures and a citation; one of those runs has the source errors listed below. The question also asks for the applicable provisions, so a strict reader would score Q06 at 1 / 2 and the total at 15 / 20. The Q01 gain may be chance, since its cited passages did not change.

### Problems to watch

1. **Two source errors in one new Q06 answer.** The figures are right, but:
   - It credits the rule to "Example 28", the wrong example. This comes from finding 4.
   - It says SRO 225 of 13 July 2023 applies to salary income. The guide applies it to staff paid under the government pay order. The cited passage (T3 #53) starts mid-sentence, and the words saying the example is a government employee are in the previous passage (#52).
2. **Q09 lost a detail.** Both runs with current settings mention that a public company's subsidiary needs three directors. Neither run with new settings does. The section 90 passage is supplied at rank 2 in both cases, so this is a drafting difference. It is outside the rubric but worth checking on staging.
3. **Prompts are longer.** Mean input rose from about 18,300 to 20,500 tokens per question. LLM time did not change noticeably.

### Limits

- Two runs per question is a small sample.
- Q07 was replayed as a single question using its resolved text, not as a live follow-up.
- H5 and H11, the questions that depend most on keyword search, were checked offline only.

## 11. Staging results with revision 20

**Change.** Revision 20 was activated through the operator console on 2026-12-21 at 22:09 UTC. A stored-settings comparison shows only the three values differ from revision 19. The active build and source generation (123) are the same.

**Run.** The ten v66 questions, word for word, once each in the Test Lab in Regular mode. Q07 followed Q06; the others had fresh conversations. All ten used revision 20, build `d16fddaa` and prompt v65.

**Score: 8 complete, 2 partial, 0 unanswered.** v66 scored 6 and 4. I scored by hand against the v66 rubric.

| Question | v66 | Revision 20 | Platform says | Note |
|---|---|---|---|---|
| Q01 | Partial | Complete | Complete | Cites the Finance Act table but does not name the Act in the text |
| Q02 | Complete | Complete | Complete | |
| Q03 | Partial | Partial | Partial | Corpus gap for AY 2025–26 |
| Q04 | Complete | Complete | Complete | |
| Q05 | Complete | Complete | Complete | |
| Q06 | Partial | **Complete** | Complete | 500,000 / 1,000,000 / 75,000, citing clause 27 through the guide. No source errors this time. |
| Q07 | Complete | Complete | **Partial** | 110,000 and 85,000 are right; the platform label is wrong |
| Q08 | Partial | Partial | **Complete** | Section 261 text still not retrieved; the platform label is wrong |
| Q09 | Complete | Complete | Complete | Subsidiary exception missing again |
| Q10 | Complete | Complete | Complete | |

| Measure | v66 | Revision 20 |
|---|---|---|
| Median total time | 10.4 s | 12.0 s |
| Median rerank time | 0.81 s | 1.16 s |
| Median LLM time | 6.5 s | 8.6 s |
| Rerank units | 18 | 29 |
| LLM input tokens | 186,891 | 208,249 |
| Estimated cost, ten questions | $0.111 | $0.146 |

Of the slower median, the rerank part is expected. The LLM part may be normal variation: the local replay showed no such increase, and this is one run per question.

### Open points

1. **Q08 now opens the other way, and needs a legal read.** v66 treated an e-TIN as a sign of registration, which triggers filing under section 166(1)(e). Revision 20 says "No, not by itself". Section 166(1)(e) covers anyone registrable under section 261, and section 261 includes anyone willing to file. The model never saw that text, so neither opening is properly supported.
2. **Q09 drops the subsidiary exception.** It was missing in all three runs with the new settings and present in all three with the old ones. Section 90 is retrieved and cited each time. The cause is not known.
3. **Platform completeness labels disagree with my score on Q07 and Q08.** v66 had one such case. This comes from the verifier's judgement, not from retrieval.

Raw answers and settings snapshots are in the git-ignored folder `artifacts/codex-runs/stage-v67-20261222/`.

## 12. Results of the translation test

**Method.** The ten questions were captured from staging in read-only transactions with revision 20 settings. Translation was switched on only inside the capture process, using `gpt-6-luna`. Answers were generated locally, two per question. The comparison is section 10's "new settings" result, which has the same settings without translation. Staging settings and the active build were identical before and after.

**Cost.** About $0.30 of the $0.50 cap, estimated on the high side.

### Retrieval

- **Section 261 did not reach the reranker**, at keyword weight 0.4 or 1.0. The two translations produced in this test rank it 76 and 83. With translation on, a passage found only by the translated search got in down to about rank 50.
- **The translation's wording decides the result.** Four Bangla versions of the question rank section 261 at 9, 21, 76 and 83. Writing "e-TIN" in Bangla script improves 76 and 83 only to 57 and 56.
- **Q08 lost section 262** (T1 #338), which revision 20's answer cites. No other cited passage was lost.
- **Little changed elsewhere.** The mean rerank score moved by 0.01 or less for the other nine questions. Q10's passages were identical.
- **Keyword-only passages almost vanished from the window**: 20 per question without translation, 0 or 1 with it at weight 0.4. Few of them reach the final 20 on these questions, but H5 and H11 depend on them and were not tested here.

### Answers

| Question | Revision 20 settings | With translation |
|---|---|---|
| Q01, Q02, Q04, Q05, Q06, Q07, Q10 | 2 / 2 each | 2 / 2 each |
| Q03 | Partial, corpus gap | Partial, corpus gap |
| Q08 | Partial, no section 261 text | Partial, no section 261 text |
| Q09 | 2 / 2 | 1 / 2 (one run could not confirm that shareholders can also be directors) |
| **Complete runs** | **16 / 20** | **15 / 20** |

- No run was unanswered, and I found no wrong figures.
- **Treat the totals as equal.** The one-run difference on Q09 may be chance. If Q06 is scored strictly, as in section 10, both sides have 15: neither translated Q06 answer has the source errors seen there.
- Q08's opening was more careful: both runs say section 261 was not supplied and leave the point open.
- Both Q09 runs mention the three-director rule for a public company's subsidiary, which revision 20's answers omit. Section 90 is supplied either way, so this is probably drafting variation.

### The slow database query

**What happens.** On Q08 the translated dense search took **54 seconds**; the original one takes about 1. Live requests stop collecting evidence at 30 seconds, so translation would very likely have broken or weakened answers on staging.

**Cause: outdated table statistics.** PostgreSQL's statistics for `chunk_embeddings` and `chunk_keyword_index` date from 2026-09-13. The active build was created on 2026-12-18, so the planner expects 1 row for it instead of 2,206. It then compares every row with every other row, reading the language field from JSON each time.

| Same translated search | Time in the database |
|---|---|
| Active build, as it runs today | about 54 s |
| Active build, with that join method switched off for my connection | 0.09 s |
| An older build of similar size that the statistics know | 0.10 s |

**Why it has not corrected itself.** Automatic statistics run after about 16,900 row changes. Each table is at 15,747. Any new build can have the same problem until the next automatic run.

**Fix.** Run `ANALYZE` on both tables, and run it after each index build. It changes no data. On the older build, PostgreSQL still compared every passage instead of switching to the approximate vector index, so I expect no loss of accuracy. I have not run it: it writes to staging and needs approval.

**Urgency.** Low while translation is off.

### Limits

- To let the captures finish, I switched off the slow join method on my own connection. This changes speed, not results. It also distorted some timings, so I cannot give a reliable end-to-end time for translation. The translation call itself took 1.6–2.9 seconds.
- Keyword weight 1.0 was captured only for Q08 and Q09. I stopped there because it did not fix Q08 either.
- Two runs per question is a small sample.

## 13. Results of the deeper-search test

**Method.** As in section 12, with translation off: revision 20 settings, but 150 dense candidates and a rerank window of 200, set in memory only. Two local answers per question, plus two extra for Q08. I then ran Q06 six more times with each setting, because its first two runs were worse. Staging settings and the active build were identical before and after.

**Cost.** About $0.30 of the $0.50 cap.

### Retrieval

- **Section 261 now ranks 5th for Q08**, with a rerank score of 0.893. It came from dense rank 125, beyond the old depth of 80.
- **Q06 now also gets clause 27 of the Act itself** (T1 #546, dense rank 94). Before, it had only the guide's examples.
- **One passage cited on staging was lost:** section 262 in Q08. All other cited passages are still selected.
- **The mean rerank score rose or stayed level** on all ten questions.
- **Rerank units** went from 29 to 51 for the ten questions.

### Answers

| Question | Revision 20 settings | Deeper search |
|---|---|---|
| Q08 | Partial, 2 of 2 | **States the section 261 rule, 4 of 4** |
| Q06, all three figures | **8 of 8** | 6 of 8 |
| Q01, Q02, Q04, Q05, Q07, Q09, Q10 | 2 of 2 each | 2 of 2 each |
| Q03 | Partial, corpus gap | Partial, corpus gap |

- **No wrong figure was delivered.** The two bad Q06 runs left figures out.
- **The Q06 difference is not statistically certain.** 2 of 8 against 0 of 8 could be chance, but the cause below makes a real effect plausible.
- **A third Q06 run contradicts itself.** It gives the verified tax of 75,000 and then says it could not confirm the tax, because a side sentence was rejected.
- **Two Q06 runs name the wrong schedule** ("Fifth" instead of Sixth). The Act passage they cite is headed only "Part 1" and never names its schedule. This is finding 4 again. With current settings, no run named the wrong schedule.
- **Both Q09 runs mention the three-director exception** that revision 20's answers omit.

### Finding 5: the app overwrites correct figures

In both failing Q06 runs the model's sentences and its own results were right: 500,000, 1,000,000 and 75,000.

1. The model wrote one formula step badly: `minimum(1,500,000, 3, 500,000)`, where it needed a separate step for 1,500,000 ÷ 3.
2. The app recalculated that step as 3 and carried it forward, to 1,499,997 taxable and 169,999 tax.
3. It treats its own result as final ([grounding_service.py:1540](../../backend/app/modules/conversations/grounding_service.py#L1540)) and replaced the correct figures in the model's text ([`_restate_corrected`](../../backend/app/modules/conversations/grounding_service.py#L1560)).
4. The verifier then correctly rejected the wrong figures, and the answer lost them.

**Why the deeper search may trigger it.** With current settings, the model works from the guide's worked example, which shows the one-third step. With the deeper search it cites the Act's clause in every run, which only says "one-third or 5 lakh, whichever is less".

**Do not simply remove the recalculation.** In 34 saved answers with formulas it overruled the model in three. It broke two correct answers (these) and fixed one wrong one: a Q07 run where the model had 130,000 and the right figure is 110,000. That is why step 2a changes the instruction instead.

### Limits

- Q08's direction still needs a legal read. All four runs say an e-TIN alone does not require a return. Section 166(1)(e) covers anyone registrable under section 261, and section 261(1)(d) includes anyone wishing to file. The answers list both rules but do not fully resolve how they interact.
- Apart from Q06 and Q08, two runs per question is a small sample.
- The deeper search has not been run live. H5 and H11 were not retested.

## 14. Results of the formula-instruction test

**Method.** The saved deeper-search captures, replayed locally with one sentence added to the drafting instructions in memory only. No staging access and no code change. The sentence was:

> *"Each step performs exactly one operation, so give an intermediate value such as a fraction of an amount its own step (a division by the denominator) and reference its id."*

Q06 ran 12 times, Q07 4 times and the other eight questions twice. I then ran Q07 six more times with the sentence and six without.

**Cost.** About $0.21 of the $0.25 cap.

### Q06: the slip is gone

| Deeper-search runs | Without the sentence | With it |
|---|---|---|
| Model wrote a division step | 3 of 8 | **12 of 12** |
| App's recalculation disagreed with the model | 2 of 8 | **0 of 12** |
| All three figures delivered | 6 of 8 | 11 of 12 |

The one run without the tax figure had correct formulas. The verifier rejected the sentences carrying the 75,000 result, which is a different issue.

### Q07: a new problem

- **In 1 of 10 runs with the sentence, the model split the tax bands into separate steps** and added them up wrongly (105,000 instead of 110,000). This did not happen in 14 runs without it.
- **A wrong figure was delivered: BDT 80,000 remaining instead of 85,000.** The formulas failed, the verifier removed the 105,000 sentence, but it accepted the sentence giving 80,000.
- **One run in ten is not proof**, but the sentence's "intermediate value in its own step" plausibly invited the split. Do not ship this wording.
- **The verifier gap is older than this test.** When a formula fails, a figure that depends on it can still pass the verifier.

### Everything else

- Q08 states the section 261 rule in both runs.
- Q01, Q02, Q04, Q05, Q09 and Q10 delivered their answers; Q03 stays partial for the corpus gap.
- Some Q07 and Q10 answers are labelled partial because the verifier did not mark the question as settled. In six paired Q07 runs this happened twice with the sentence and twice without.

### Limits

- The second wording, tested after this, is below.
- Small samples: 12 Q06 runs and 10 Q07 runs with the sentence.

### Second wording

Same method, 40 local answers, about $0.19 of a $0.25 cap, with no staging access or code change:

> *"Each step is one operation: compute a fraction such as one-third in its own division step and reference its id. Keep a whole rate table in one ordered_brackets step."*

| Deeper-search captures | No sentence | First | Second |
|---|---|---|---|
| Q06 runs with a division step | 3 of 8 | 12 of 12 | 14 of 14 |
| Q06 all three figures delivered | 6 of 8 | 11 of 12 | 12 of 14 |
| Runs that split the tax bands (Q06 and Q07) | 0 | 1 | 0 |
| Answers delivering a wrong figure | 0 | 1 (Q07) | 1 (Q06) |
| Q07 labelled partial (all captures) | 5 of 14 | 5 of 10 | 12 of 18 |
| Q07 with a rejected sentence (all captures) | 2 of 14 | 1 of 10 | 8 of 18 |

The second wording's Q06 count (14) includes 2 current-settings captures, and its Q07 count (18) includes 4.

- **Both targeted problems are gone:** no formula slip and no split bands.
- **One Q06 answer said the tax is BDT 45,000; it is 75,000.** The model gave the last band's tax as the total. The app computed 75,000, but it does not replace a figure that is also a legitimate part of the sum, and the verifier accepted the sentence. Nothing shows this comes from the wording: the model's own band sums were wrong 3 times with no sentence, 3 with the first and 3 with the second.
- **More Q07 sentences were rejected.** In 5 of 18 drafts a sentence cited only a formula step, which did not happen before; 4 of those answers were labelled partial. This may be chance at this sample size.
- **The other eight questions delivered their answers** (one run each); Q08 states the section 261 rule and Q03 stays partial.

### The app's recalculation is worth keeping

Across 97 saved answers with formulas, the app and the model disagreed in 9:

- **The app was right in 6**, correcting the model's own tax sums.
- **It broke 2 correct answers**, both the Q06 slip.
- **Both were wrong in 1**, where the model split the bands.

### Recommendation

Keep revision 20 as it is and leave the deeper search off. Q08 stays partial. Activating it would trade a partial Q08 for a chance of a wrong or missing tax figure in Q06.
