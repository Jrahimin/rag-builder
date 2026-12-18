# v59 implementation results (2026-12-18)

Plan: `rag-v59-staging-review-2026-12-18.md`. Nothing is committed, pushed or deployed.
Evidence is labelled **local** (unit tests, replays), **staging read-only** (retrieval captures) and **live-provider QA** (the frozen-retrieval harness; real LLM calls against captured staging packets, not a deployed build).

## Changes

1. **Recall and governing context (increment 1).**
   - Read-only staging capture: the Q06/Q08 gold passages are not in the lexical top 200 and sit at dense ranks 80–119. The cause is chunk-boundary dilution (fixed ~1,600-char chunks, no heading metadata; chunk 147 mixes the end of the turnover definitions with Part 9 and s.166(1)). Wider caps were shown not to help. Fixing it needs re-chunking and a reindex, a corpus change, so **no retrieval change was made**.
   - Draft prompt `v60`, rule 7: name a section, schedule, year or period only as the excerpt shows it. An excerpt that starts or ends inside a list does not show which provision it belongs to.
2. **Draft ownership of requested parts (increment 2).** `direct_verdicts_v4` replaces the free-form verifier `asks` with `settled` (part numbers a supported item really answers) and `omitted`. A part counts only when its segment is published and settled. Status and notice are computed once from the surviving publications. Each unanswered part is listed once, in draft order; an omitted request adds one localized sentence. Stored as `published_requirements.unanswered_parts` / `omitted_request`. Without verifier coverage the old published-segment rule applies.
3. **Calculation binding (increment 3).** Cited step ids take precedence. An uncited value binds only when exactly one passing step has it. An operand that matches an earlier result needs a unique match. Equal results without a citation stay unbound. Decimal recompute, units and dependency closure are unchanged.
4. **Found during QA (one repair, kept).** When the resolver's rewrite is rejected, the kept period binding is now put in front of the user's message. Before this Q07's correction searched with no period (`requested_periods` empty) and drew the year-less circular table.
5. **One prompt line.** A subtraction's first operand is the amount taken from (Q07 steps failed with `unattested_operand`/`arithmetic_mismatch` through operand order).

Docs updated: `docs/features/conversation_module.md`, `docs/api/conversation_api.md`, `docs/features/provider_output_contracts.md`.

## Evidence classification

| Question | Finding |
|---|---|
| Q06, Q08 | Pipeline/ingestion-design limit: chunk-boundary dilution, dense rank 80–119, lexical absent. Needs a reindex; out of scope. |
| Q03 | Corpus gap: the AY 2025–26 threshold is not in the corpus. An honest partial is the correct result. |
| Q07 | Period lost in the resolver fallback (fixed) plus model step errors (remaining). |
| Q09 | Coverage: "cannot confirm overlap" counted as an answer (fixed). |

## QA (live-provider, frozen staging retrieval, about $0.44 LLM + ~$0.05 rerank, of $5)

Core questions, two runs each. "Answered" is the system's own terminal outcome; the keyword rubric (`score.py`) is more lenient on partials.

| | Run 1 | Run 2 |
|---|---|---|
| Q01, Q05, Q10 | answered | answered |
| Q03 | partial (corpus gap, honest) | partial (honest) |
| Q06 | verification_failed (verifier returned an id the batch did not contain) | partial (170,000 conditional; Tk 1M/75k parts missing) |
| Q07 | answered, 110,000 − 25,000 = 85,000 | insufficient_evidence (model step error) |
| Q08 | answered; no §177/§166 leak (the "10 crore" turnover is named only as an item in an excerpt that "begins partway through the list") | partial, honest |
| Q09 | partial (overlap part unanswered, listed once) | partial |

- Useful (answered or honest partial): 7/8 and 7/8. Target 8/8 **not met**. System-answered: 5/8 and 3/8; target 6 **not met**. Rubric-complete: 7/8 and 7/8.
- Q03 and Q09 no longer show duplicate or Spanish notices or false completion. Q09 is now an honest partial, as intended.
- Controls once: Q02 answered; Q08 Bangla/Banglish variant partial (no registration trigger stated; no §177 leak; the notice is in Bangla); unrelated control (Malaysian VAT) partial and correct.
- Q07 across the repair runs: 85,000 appeared in about half of runs. Before the fix, 0 of 3 had the period.
- No material correctness error and no false completion was found in the 19 final runs (hand-read of Q08, Q07, Q06, Q09, Q03 answers).

## Checks

- **Local:** `pytest tests/unit tests/architecture` passes (exit 0); Ruff format and lint pass. New tests: part coverage, verifier gets parts, cited-step precedence, equal-result ambiguity, resolver period carry.
- **Not run:** mypy (blocked by Windows Application Control), `make quality` integration/eval-smoke/frontend, CI, Docker, any deploy.

## Remaining limitations

- Q06/Q08 recall depends on chunking: a reindex with heading metadata is the real fix. It needs the owner's approval.
- Verifier occasionally returns an id the batch did not contain, giving `verification_failed` (Q06 run 1). It is a model slip; it was not repaired, to avoid another mechanism.
- Q07 still fails in some runs because the drafter writes wrong operands.
- Q08 variant in Bangla stays partial; the answer is honest but incomplete.
- Evidence is frozen-retrieval QA, not a deployed build.
- Rule 7 effect on Q08 is mixed (an excerpt-only "10 crore" mention appears in 1 of 2 final runs, correctly hedged).
