# v61 fusion and rerank-window investigation (2026-12-18)

Status: **investigation and recommendation only.** No product code, configuration, index or corpus was changed. Follows `rag-v60-chunking-qa-results-2026-12-18.md`, where the v60 chunking passed A1, A3 and A5 but missed A2 at the production rerank window (40) and lost one anchor (Q08x).

## 1. Question

1. How much of the v60 retrieval gain comes from the new chunking, and how much from a wider rerank window?
2. Why do relevant dense candidates lose rank during fusion?
3. What is the simplest effective change, given recall, latency and cost, with the final context limit unchanged (quality profile: `retrieval_top_k` 12, `max_context_chunks` 10)?

## 2. Evidence and method

| Evidence | Source |
|---|---|
| Retrieval QA | The existing controlled set (21 questions, 31 anchors; 19 anchors in OCR documents). Old chunking = staging chunks exported for the 11 documents (2,316). New chunking = `chunker_version` 3.5.0 (2,206). Live Cohere embed-v4.0 (1,024 dims) and rerank-v4.0-pro, run in the staging container against in-memory indexes. Staging config hash `a6ab5281…`, unchanged. |
| Production fusion shape | Staging message metadata, read-only: 162 of 164 recent searches fused only `original_dense` (80) and `original_lexical` (80), the same shape as the harness. |
| Latency and cost | Staging message metadata, read-only: 922 production rerank calls at 40 candidates. Plus a probe in this run: 7 OCR questions × windows 40/60/80 × 2 orders. |

**Single paid run, exact offline simulation.** For each question and chunking, one run recorded the dense ranking (top 200) and the BM25 ranking (top 200). It also reranked a wide pool once (fused top 80 ∪ dense top 80 ∪ lexical top 40; 91–120 documents). Cohere relevance scores depend only on the query and document. The same chunk scored within 0.004 at windows 40 and 80 across 568 pairs. So any fusion or window option can be replayed offline, with no further calls. The replay reproduces the earlier measured results exactly (old 53%/63%, new 63%/84% OCR recall at windows 40/80).

Spend for this investigation is about $0.75: 195 rerank search units ≈ $0.49, plus re-embedding the two variants ≈ $0.2–0.3. Cumulative v60/v61 spend is about $2.4 of the $3 QA cap.

## 3. Chunking × window matrix

Anchor recall in the final top 12. Staging's effective `default_top_k` is 20, so the top 20 is the number to read for the live setting. The top 12 and top 10 give the same figures except old chunking at window 80, which is 58% at the top 12 and 63% at the top 20. New-chunking rows are identical at 12 and 20.

| Chunking | Window | OCR (19) | Markdown (5) | Native PDF (7) | All (31) | Questions fully covered | Anchors lost vs old @40 |
|---|---|---|---|---|---|---|---|
| Old | 40 (current) | 53% | 100% | 100% | 71% | 14/21 | — |
| Old | 80 | 58% (top 20: 63%) | 100% | 100% | 74% | 15/21 | none |
| New | 40 | 63% | 100% | 100% | 77% | 16/21 | Q08x #1 |
| New | 80 | **84%** | 100% | 100% | **90%** | 18/21 | none |

Attribution in OCR points:

| Change alone | OCR points |
|---|---|
| Chunking alone | +10 |
| Window alone | +5 |
| Both together | +31 |

The two changes are not additive. The new chunking moves the section 166 and section 165 anchors into dense ranks 17–19; the old chunks were outside the dense top 80. Fusion then holds those anchors just outside the 40-item window. 84% is the ceiling for this pool. The three anchors still missing are not in the dense top 200 at all: the Q06 cross-lingual miss and the H2 table.

## 4. Why dense candidates lose during fusion

The cause is how RRF behaves on this corpus. It is not a defect in the fusion code. RRF with k = 60 and equal weights gives a dense-only chunk at rank r the score 1/(60+r). A chunk at rank 40 in both lists scores 2/100 = 0.020, which beats the dense rank-1 score of 0.0164. So every chunk that appears in both lists, even at middling ranks, outranks the best dense-only chunk.

On this corpus that is the common case:

- **The relevant OCR chunks have no lexical match.** 11 of the 16 OCR anchors that dense retrieval finds have no BM25 hit in the top 80. (The other five are the H-series questions.) The questions are colloquial Bangla or mixed Bangla and English ("e-TIN থাকলেই কি tax return দিতে হবে?"); the statutes use formal language ("রিটার্ন দাখিল করিবেন").
- **A dense rank of 1–4 fuses to ranks 10–15.** A dense rank of 17 fuses to 39, and 19 fuses to 48. The reranker puts those same chunks at ranks 1–3 (scores 0.89–0.95) when it is given them.
- **Lexical-only entries are mostly weak.** The fused top 40 across 21 questions holds 554 both-list entries, 150 dense-only and 136 lexical-only (new chunking). Their mean rerank relevance is 0.66, 0.75 and 0.35 respectively.
- **Lexical retrieval almost never finds a strong chunk that dense retrieval missed.** Of about 250 chunks that the reranker scores at least 0.5 within its own top 12, only 1 (new chunking) or 3 (old chunking) are outside the dense top 80.

The reranker is not the bottleneck. The window is.

## 5. Options (simulated exactly from the same run)

The reach column is label-free, not anchor recall. It is the share of the reranker's own top 12 from the wide pool (score ≥ 0.5) that the option lets through. Lexical top 1 / top 5 is the share of BM25's top hits that stay in the rerank window, which protects exact-term queries.

| Option | Type | New chunking: OCR anchors | Anchors lost | Reach, old / new | Lexical top 1 / top 5 kept | Rerank cost per call | p50 latency (probe) |
|---|---|---|---|---|---|---|---|
| Window 40 (current) | — | 63% | Q08x #1 | 71% / 72% | 100% / 97% | 1.29 units | 734 ms |
| Window 25 (standard profile) | config | 42% | 4 | 56% / 58% | — | — | — |
| **Window 50** | config | 84% | none | 76% / 79% | 100% / 100% | ≈1.6 units (estimate) | ≈790 ms (estimate) |
| **Window 60** | config | **84%** | none | 81% / **84%** | 100% / 100% | 2.00 units | 835 ms |
| Window 80 | config | 84% | none | 90% / 90% | 100% / 100% | 2.29 units | 858 ms |
| Window 40, dense weight 1.5–3 | config | 68% | none | 79–81% / 81–82% | **76% / 72%** | unchanged | unchanged |
| Window 40, `rrf_k` 10 / 120 | config | 68% / 63% | none | — | — | unchanged | unchanged |
| Window 40, keyword depth 20 | config | 84% | none | — / 75% | top 20 only | unchanged | unchanged |
| Window 40, dense top 20 reserved | code | 84% | none | 74% / 75% | 100% / 97% | unchanged | unchanged |
| Window 40, dense 30 + lexical 10 quota | code | 84% | none | 79% / 79% | 100% / 100% | unchanged | unchanged |
| Window 40, dense only | config | 84% | none | 84% / 83% | dropped | unchanged | unchanged |

Markdown and native-PDF anchors stay at 100% under every option.

How the alternatives compare:

- **Raising the dense weight is rejected.** At weight 2, any dense chunk ranked up to about 61 outranks the lexical rank-1 hit. That hit leaves the window in 24% of questions (H11 lexical rank 7, reranker score 0.90, for example), which defeats the purpose of keyword search for identifiers and section numbers.
- **Changing `rrf_k`** gives little: 68% at k 10, 63% at k 120.
- **Cutting keyword depth to 20** reaches the anchor ceiling at no extra cost. It works indirectly, by thinning the both-list entries. It reaches less of what the reranker would pick (75%), and it removes deeper lexical rescues. It is a fallback if cost is capped.
- **Dense reserve or dense/lexical quota** reaches the ceiling at the same cost. It needs a code change in `hybrid_retriever._rerank_candidates`, and it reaches less than window 60 (75–79% against 84%).
- **Window 80** adds reach (90%) but no anchors, at +15% more units than window 60. Keep it as the next step if later QA shows misses at window 60.

## 6. Latency and cost

| Measure | Window 40 (production, staging) | Window 60 (estimate for production) |
|---|---|---|
| Rerank p50 / p90 | 994 / 1,243 ms (922 calls) | p50 about +100 ms (probe: +101 ms, +14%) |
| Search units per call | 1.60 (366 calls at 1 unit, 556 at 2) | about 2.5 (probe ratio 60/40 = 1.55×) |
| Cost per rerank call at $0.0025/unit | $0.0040 | about $0.0062 (+$0.0022) |
| Rerank calls per turn (December) | 1.40 (89 turns with 1, 16 with 2, 17 with 3) | unchanged |
| Added cost | — | about +$0.003 per turn, about +$3 per 1,000 turns |
| Added latency share | Retrieval p50 11.2 s, total p50 18.6 s | below 1% |

Units are counted per 100 Cohere virtual documents, and Bangla chunks often split into two virtual documents. That is why window 40 already bills 2 units 60% of the time.

## 7. Recommendation

**Raise `rerank_candidate_window` from 40 to 60 for this project, together with the 3.5.0 chunking, and change nothing else.**

| Why | Evidence |
|---|---|
| Simplest | One existing project setting (`project.v2.execution.rerank_candidate_window`). No code. Fusion, candidate depth, weights, `default_top_k` 20 and the per-document and per-section caps stay unchanged. |
| Effective | New chunking: OCR anchors 63% → 84% (the pool ceiling), all 77% → 90%, the lost Q08x anchor recovered, nothing lost, controls 100%. Reach of the reranker's picks rises from 72% to 84%. |
| Safe for lexical | All lexical top-1 and top-5 hits stay in the window. |
| Cheap | About +100 ms per rerank call and about +$3 per 1,000 turns. |

Do not raise the window without the chunking change. With old chunking, window 60 gives no anchor gain (53%), and window 80 gives only +5 points.

If the rerank cost must stay flat, use the code-level quota (window 40, dense top 30 plus lexical top 10, then fused) as the fallback. Do not change the weights.

## 7a. Recommended staging project configuration

Read from the staging project's active configuration (hash `a6ab5281…`, read-only). Only one value changes. The change belongs on a new candidate configuration revision, applied together with the candidate build. It takes effect on new resolutions and builds only, so the active revision and existing conversations are untouched.

| Setting (`project.v2.execution.*`) | Current | Recommended | Reason |
|---|---|---|---|
| `rerank_candidate_window` | 40 | **60** | The only change. OCR anchors 63% → 84% with the 3.5.0 chunking; lexical top hits all stay in the window; about +$0.002 and +100 ms per rerank call. |
| `semantic_candidate_top_k`, `keyword_candidate_top_k` | 80, 80 | keep | Staging fuses exactly these two lists. Lowering the keyword depth reaches the same anchors but drops deeper lexical rescues. |
| `semantic_weight`, `keyword_weight`, `rrf_k` | 1.0, 1.0, 60 | keep | A higher dense weight pushes the top keyword hit out of the window in 24% of questions. |
| `rerank_mode`, `rerank_score_threshold` | always, 0.0 | keep | Grounding thresholds are not touched to claim a gain. |
| `default_top_k` (final context limit) | 20 | keep | Required by the brief. |
| `max_chunks_per_document`, `max_chunks_per_section` | 10, 6 | keep | Merged chunks share their parent heading path, so the section cap of 6 still allows several merged chunks from one part. Revisit only if answer QA shows a section crowding out others. |
| `passage_scoring_enabled`, window 512, overlap 64 | on | keep | Not part of this investigation. |
| `hnsw_ef_search` | 160 | keep | Candidate depth is unchanged. |
| Chunking: target 250, max 400, min 50, structure threshold 0.55 | as shown | keep | The 3.5.0 packing uses these. `chunker_version` is code (3.5.0), not a project setting. |
| Cohere budgets and cost caps | existing | keep | Add the rerank estimate (about +$3 per 1,000 turns) to the monthly allocation check. |

## 8. Validation before rollout (each step needs owner approval)

1. Build a staging candidate index with `chunker_version` 3.5.0. Do not activate it.
2. On a candidate project configuration, set window 60 and rerun this retrieval QA against the live Postgres search path. That path uses FTS (`simple`) rather than the in-memory BM25 used here.
3. Rerun the eight-question answer QA. Acceptance: A2 (OCR +15 points, no anchor lost, no group down more than 3 points); A4 (system-answered ≥ 8 of 16, no false completion, no section 177 leak).
4. After activation, monitor rerank `duration_ms` and search units in message `lifecycle.provider_calls`.

## 9. Limits

| Limit | Detail |
|---|---|
| Small sample | 19 OCR anchors; one anchor is about 5 points. The reach metric (about 250 reranker-chosen chunks over 42 searches) supports the direction, not the exact size. |
| Lexical retrieval approximated | Lexical results use the in-memory BM25 implementation, not Postgres FTS. Branch shape and depths match production; term matching may differ. |
| Answer quality not measured | Answer quality at window 60 was not measured; only retrieval was. |
| Some figures estimated | Window 50 units and latency are interpolated. The production units at window 60 are an estimate from the probe ratio. |
| Two branch types not exercised | The related-modifier branch (2 of 164 searches) and cross-language branches were not covered by this QA set. |
| Cross-lingual miss remains | Q06's first anchor is outside the dense top 200, so window changes cannot recover it (deferred item from v60). |
