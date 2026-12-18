# v61 staging candidate QA (2026-12-19)

**Status: closed.** Candidate `d16fddaa-fc0c-4401-9fc1-12aa531919a7` (11 documents, 2,206 chunks, chunker 3.5.0) was QA'd on the live staging path as a validated preview, then activated by the owner on 2026-12-18 at 20:21 UTC. This document records the evidence, the corrected method, the resulting state and the limits. No further implementation, paid QA or index cleanup belongs to this cycle.

The QA itself changed nothing: it did not activate a build or write a configuration revision. The previous active build `74560cb1-3cb3-43df-bf84-9b90b20ad5ba` (2,309 chunks, mixed 3.3.0 / 3.4.0) is now `retained`.

## Evidence and method

| Evidence | Detail |
|---|---|
| **Staging read-only, live path** | The real `retrieve` service in the staging container, in a read-only database transaction. Postgres full-text search, pgvector, Cohere embed-v4.0, Cohere rerank-v4.0-pro, passage scoring, duplicate suppression. The candidate was pinned through the production preview path (`pin_validated_preview`) and the build id was asserted on every case. 8 core cases (Q01, Q02, Q05, Q06, Q08, Q08x, Q09, Q10), final `default_top_k` 20. |
| **Three captures** | Baseline: the earlier live capture (active build, window 40). Active build at window 60: same build, new config. Candidate at window 60. |
| **Answer QA** | Frozen live retrieval from the candidate capture, real generation and verification locally (not a deployed build), 8 cases × 2 repetitions, same harness as the baseline. |
| **Not run** | Browser or Test Lab replay, transport/SSE parity, answer generation for the other 13 questions (their live retrieval is in the section below), CI, Docker. |

Spend this phase is about $0.2 (16 live retrievals at 1–2 rerank units each, about $0.08 of generation). Cumulative v60/v61 spend is about $2.6 of the $3 cap.

## Retrieval on the live path

Rank of each anchor among the 20 delivered chunks (`-` = not delivered).

| Case | Baseline (active, window 40) | Active, window 60 | Candidate, window 60 |
|---|---|---|---|
| Q01 | 2 | 2 | 2 |
| Q02 | 1 | 1 | 1 |
| Q05 | **-** | 14 | **5** |
| Q06 | - 1 | - 1 | - 1 |
| Q08 (s166) | - 5 - | - 6 - | **2 2 2** |
| Q08x (Bangla) | - 2 - | - 3 - | **4 4 4** |
| Q09 | 2 1 | 2 1 | 2 1 |
| Q10 | 1 2 4 | 1 2 5 | 1 2 2 |
| **Anchors delivered** | 10 of 16 | 11 of 16 | **15 of 16** |

- **Window alone** (active build): +1 anchor (Q05).
- **Chunking plus window**: +5 anchors over baseline, and no anchor lost. The Q08x anchor that the offline run lost at window 40 is delivered at rank 4.
- **Groups.** OCR cases (Q01, Q05, Q06, Q08, Q08x): 4 of 10 anchors → 9 of 10. Markdown (Q02, Q09) 3 of 3 and native PDF (Q10) 3 of 3 are unchanged, with Q10's third anchor at rank 2 instead of 4.
- **Still missing:** Q06's first anchor (cross-lingual, deferred since v60).
- **Rerank:** 60 candidates sent on every case. Latency median 727 ms (baseline 705 ms; active build at window 60: 859 ms; a single 2,012 ms outlier on that run). Search units 1 or 2 per call, mean 1.6 against 1.25 at window 40 in this sample.

## Answer QA (8 cases × 2 repetitions, real LLM, frozen live retrieval)

| Measure | Baseline | Candidate |
|---|---|---|
| System-answered | 8 of 16 | **9 of 16** |
| Rubric complete | 10 of 16 | **11 of 16** |
| Section 177 leak in Q08 / Q08x | 0 | 0 |
| False completion or wrong answer found | none | none |

| Case | Baseline | Candidate |
|---|---|---|
| Q01 (tax threshold) | insufficient ×2 | **answer ×2, complete** |
| Q02 (AGM, markdown) | answer ×2 | answer + partial (run 2 omitted one rubric detail; the phrase is not in any delivered chunk in either capture, so this is run variance) |
| Q05 | answer ×2 | answer ×2 |
| Q06 (cross-lingual) | partial ×2 | partial ×2 (missing the same two figures) |
| Q08 (e-TIN, English) | answer ×2, complete | partial ×2 by system outcome, **rubric complete ×2** |
| Q08x (e-TIN, Bangla) | partial ×2, missing s166(1) and (2) | partial ×2 by system outcome, **rubric complete ×2** |
| Q09 | partial ×2 | **answer ×2, complete** |
| Q10 (partnership, control) | answer ×2, complete | answer ×2, **rubric partial ×2: omits the emergency-authority rule** |

Two things to weigh:

- **Q10 detail loss is consistent (2 of 2).** The emergency-authority chunk is retrieved at rank 2 (baseline rank 3), so this is not lost evidence. It is now inside a larger merged chunk (1,220 characters joining seven partnership-Act section titles, from implied authority to effect of notice) and the answer summarises it away. The same omission appeared in the earlier window-40 product run. It is the only measured regression, in a control.
- **Q08 / Q08x system outcome is `partial` while the answer text satisfies the rubric** (cites s166(1) and s166(2), no s177). The earlier baseline Q08 was `answer`. This is the verifier staying conservative; it is not a wrong answer.

## Criteria

| ID | Result | Evidence |
|---|---|---|
| A0 baseline identity | Not repeatable | Previous chunker no longer exists in the checkout; baseline identity was established before the change. |
| A1 heading detection | Met on measured material | See `rag-v60-chunking-qa-results-2026-12-18.md`. Candidate row/chunk counts match local: 2,206 chunks. |
| A2 retrieval | **Met** | Live path: OCR anchors delivered 40% → 90% (4 → 9 of 10), all cases 63% → 94% (10 → 15 of 16), no anchor lost, no group down. Offline matrix agreed (63% → 84% OCR at the final top 20, 77% → 90% all). |
| A3 chunk quality | Met (local) | Mid-unit starts ≤ 7%, units whole 96%, chunks over 400 tokens 0, table context kept. Candidate has 2,206 chunks as built locally. |
| A4 answers | **Met, with one flagged dip** | 9 of 16 against 8 of 16; no §177 leak; no false completion; Q10 loses one detail twice. |
| A5 cost | Met | Chunks −5%; embedded tokens +0.6%; rerank about +$0.002 and about +20 ms median per call in this sample (the offline probe showed +100 ms). |

## Remaining 13 questions on the live path (added 2026-12-19)

> **Read with the caveat below.** In these captures H7–H11 (and H6 in the window-60 active capture) ran with the dense branch skipped, so those rows were keyword-only. Q06x, Q07 and H1–H6 are valid. The post-activation run with dense present reproduced every rank.

Same method, read-only, candidate pinned. A third capture ran the **active build with the rerank window forced to 40 in memory** (no configuration revision written), so the baseline here is a true window-40 baseline on the live path. The candidate and active builds were each asserted per case, and the rerank candidate count (40 or 60) was checked in the diagnostics. Scopes were built from the question text with the Q08 project defaults; Q07 was run as a stand-alone query, not as a follow-up turn. Answers were not generated for these 13.

Rank of the anchor among the 20 delivered chunks (`-` = not delivered):

| Case | Group | Active, window 40 | Active, window 60 | Candidate, window 60 |
|---|---|---|---|---|
| Q06x (cross-lingual) | OCR | - 1 | - 1 | - 1 |
| Q07 | OCR | 4 | 1 | 1 |
| H1 | OCR | 1 | 1 | 1 |
| H2 (table) | OCR | - | - | - |
| H3 | OCR | 2 | 3 | **4** |
| H6 | OCR | 2 | 2 | 2 |
| H10 | OCR | 4 | 4 | 4 |
| H11 | OCR | - | - | **1** |
| H4, H5 | markdown | 1, 1 | 1, 1 | 1, 1 |
| H7 (2 anchors), H8, H9 | native PDF | 1 1, 1, 1 | 1 1, 1, 1 | 1 1, 1, 1 |

| Anchors delivered | Active w40 | Active w60 | Candidate w60 |
|---|---|---|---|
| OCR (9) | 6 | 6 | **7** |
| Markdown (2) | 2 | 2 | 2 |
| Native PDF (4) | 4 | 4 | 4 |
| All (15) | 12 | 12 | **13** |

- **Nothing lost** against the window-40 baseline, and no anchor fell more than three ranks. The only drop is H3, from rank 2 to rank 4 (still delivered, top 5).
- **Gain:** H11 (investment-credit worked example) is newly delivered at rank 1, as the offline run predicted (offline rank 22 dense, fused 19).
- **Still missing, as before:** H2 (table chunk, not in the dense top 200) and the first Q06x anchor (cross-lingual).
- **Controls are unchanged**, as in the offline run (100%).
- **Rerank:** candidate median 846 ms against 914 ms at window 40 (this sample is noisy: network time varies by about ±150 ms between runs). Mean search units 1.92 against 1.54, about +$0.001 per call.

### All 21 questions, live path

| Anchors delivered (31) | Window 40 baseline | Window 60 on active build | Candidate, window 60 |
|---|---|---|---|
| OCR documents (19) | 10 | 11 | **16** (84%) |
| Markdown (5) | 5 | 5 | 5 |
| Native PDF (7) | 7 | 7 | 7 |
| **All** | **22 (71%)** | 23 (74%) | **28 (90%)** |

The live path agrees with the offline simulation (new chunking at window 60 or 80: 90% of anchors; offline baseline 71%). No anchor was lost in any of the 21 questions. Cumulative v60/v61 spend is about $2.8 of the $3 cap.

### Harness caveat found after activation (correction to the 13-question section)

The first 13-question captures ran all cases through one service object, and the request-level embedding phase deadline is shared across them. On the later cases the embedding call timed out and the retriever silently skipped the dense branch (`executed_branches` showed only `original_lexical`). This affected H7–H11 in all three 13-question captures (and H6 in the window-60 active capture), so for those cases the first run measured keyword-only retrieval. Production serves one request at a time and is not affected, but my numbers for those cases were. The 8 core captures were checked: none skipped dense.

What was re-run, with dense present (small batches, read-only): H7–H11 and Q08x on the now-active build. The window-40 baseline for H7–H11 cannot be re-captured now, because the old build is retained, not validated, and cannot be pinned. For those five the baseline rests on the offline simulation (H7–H9 100% in both, H10 and H11 as in the offline matrix). The Q06x, Q07, H1–H6 results above had dense present and stand.

## Post-activation verification (2026-12-19)

Read-only checks after you activated `d16fddaa`:

| Check | Result |
|---|---|
| Build state | `d16fddaa` is `active` (activated 2026-12-18 20:21 UTC); `74560cb1` is `retained`; `f22d1327` is `failed` (an earlier attempt, 0 chunks). |
| Project configuration | Rerank window 60, chunker 3.5.0, hash `0cfd31b9…`. |
| Live retrieval on the active build, all 21 questions, dense branch present on every case | 28 of 31 anchors delivered (90%), the same ranks as the preview on every question; every case used build `d16fddaa` and 60 rerank candidates. |
| Still missing | Q06 and Q06x first anchor, H2 table. |

Cumulative v60/v61 spend is about $2.95 of the $3 cap. No further paid QA is possible under that cap without your approval.

## Corrected evaluation methodology

| Rule | Why |
|---|---|
| **One independent request budget per question.** Fresh process, or fresh service and request-work object, for each question. | Retrieval shares one embedding-phase deadline per request. Looping many questions through one service made later ones time out and silently skip the dense branch (keyword-only retrieval). |
| **Validity guard on every case.** Assert `original_dense` in `executed_branches`, the intended `index_build_id` and the expected rerank candidate count. A case that fails is invalid and is re-run; it never contributes to a score. | A skipped branch still returns plausible chunks. |
| **Capture baselines before activation.** Pin a validated candidate with `pin_validated_preview`. | Once activated, a build cannot be pinned, and a retained build is not reachable through the normal path. |
| **Force settings in memory only** (for example window 40) and verify them in the diagnostics. | The `CONFIG` line printed by the harness shows the stored value, not the override. |
| **Offline simulation for fusion options.** Rerank scores depend only on query and document (same chunk within 0.004 across windows), so one wide rerank pass can replay any window or fusion option. | Avoids repeated paid runs; replay matched the live path. |
| **Label evidence.** Offline simulation, live staging retrieval and frozen-retrieval answer QA are different evidence. | Answer QA ran locally on captured retrieval, not on a deployed build. |

The rule is also in `docs/learning/codex-workflows.md` and `.agents/skills/rag-evaluate/SKILL.md`. The harness (git-ignored, `artifacts/codex-runs/stage-v58-campaign`) now has the guard in `capture_v61.py` and a one-process-per-question driver `run_per_question.py`; neither was run after the change, because this cycle does no further QA.

## Final state

| Item | Value |
|---|---|
| Active build | `d16fddaa-fc0c-4401-9fc1-12aa531919a7`, 11 documents, 2,206 chunks, chunker 3.5.0 |
| Rollback target | `74560cb1-3cb3-43df-bf84-9b90b20ad5ba` (`retained`): point the project back to it. Do not rebuild. |
| Project configuration | hash `0cfd31b9…`; `rerank_candidate_window` 60 (was 40); all other retrieval and chunking settings unchanged (semantic and keyword depth 80, `rrf_k` 60, weights 1.0, rerank always, `default_top_k` 20, per-document 10, per-section 6, passage scoring on, target 250 / max 400 / min 50) |
| Code | commit `400a4ef` carries the 3.5.0 chunker and the v59 changes; `ad5aed5` is the later index fix; window 60 is project configuration, not code |
| Measured effect | live retrieval on 21 questions: 22 of 31 anchors delivered (71%) before, 28 of 31 (90%) after, none lost; OCR documents 10 of 19 → 16 of 19; markdown and native PDF unchanged at 100%. Answer QA (8 cases × 2): 8 → 9 of 16 system-answered, rubric-complete 10 → 11, no section 177 leak, no wrong answer found |
| Cost and latency | rerank about +$0.002 and about +0.3 search units per call; latency within noise (median 727 vs 705 ms live; +100 ms in the offline probe) |
| QA spend | about $2.95 of the $3 cap (v60 and v61 together) |

## Remaining limitations

| Limitation | Detail |
|---|---|
| Q10 detail loss | The partnership answer omits the emergency-authority rule (2 of 2 runs). The chunk is retrieved at rank 2 inside a merged chunk of seven section titles. Possible remedy: a smaller merge cap, which is a chunker change and a new build. Not done. |
| Q08 / Q08x outcome | Answers are rubric-complete, but the system outcome is `partial` (the verifier is conservative). |
| Q06 / Q06x first anchor | Cross-language: not in the dense top 200. Needs query translation or similar; deferred. |
| H2 | Table chunk not retrieved by any option. Needs table-aware retrieval; deferred. |
| H7–H11 baseline | Captured baseline was invalid (dense skipped) and cannot be re-captured. Rests on the offline simulation. |
| Evidence gaps | Answers generated for 8 of 21 questions only. No Test Lab or browser replay, no SSE parity, no acceptance receipt created by this QA. Heading-detection recall on documents the heuristics were not tuned on is low (12% and 33% on two statutes) and precision was checked by hand on a sample only. Integration tests, CI and the Docker build were not run by this work. |
| Owner checks not performed by Claude | Test Lab spot-check of Q10, Q08 and one Bangla question in a fresh conversation, and monitoring of rerank latency and cost after activation. |
| Not cleaned up | Failed build `f22d1327` (0 chunks) and validated preview `d8423d10` remain, by decision. |
