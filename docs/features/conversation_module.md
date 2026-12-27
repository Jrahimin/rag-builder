# Conversation Module

Project-scoped RAG chat: retrieve context → evidence gate → prompt/LLM → grounded claims and
citations, or an explicit insufficient-evidence answer without generation.

## Purpose

Complete the RAG user journey on top of the retrieval pipeline. Conversations are stateful; messages persist with durable citation snapshots and execution diagnostics. Chat uses `RetrievalPort`, so it can consume the configured retrieval strategy without importing retrieval module internals.

## Architecture

Every knowledge turn takes one path (v64). Retrieval and evidence admission run as before.
When admitted indexed evidence (or reviewed web evidence) exists, one structured drafting
call returns the `direct_answer_v3` envelope and one verifier call checks it (below). A
provider without structured-output support receives the same contract through constrained
messages, so there is no prose or `answer.draft.v1` publication path. The earlier evidence
repair stage (an LLM coverage review, a planner and supplementary retrieval) and its
structured and prose answer paths were removed after a live comparison: with the same
retrieval, repair-based turns answered fewer questions at higher cost and latency without
fewer wrong answers.

Turns that still stop before drafting: an ambiguous period (one clarification), non-knowledge
turns, a known corpus gap (a notice and no generation, only when no usable evidence remains),
insufficient evidence, and a prompt over the model's context window (admitted proof is never
truncated). Unresolved authority no longer refuses a turn: a passage whose amendment effect
cannot be established stays in context with its `authority_limitations` when admitted and
within budget, independently of other resolved passages. Confirmed supersession is still
redacted before admission. The drafter states the limit beside what it takes from
such a passage, the verifier sees the same limit, and the answer carries the
`unresolved_authority` notice. Web evidence never stands in for an unresolved amendment. Web fallback follows the same admission rules as before and its results
are drafted and verified exactly like indexed evidence.

Table priority uses the nearest governing heading before the rows. A publication footer alone
cannot establish the requested period. A passage that opens with a proviso
("Provided that", "তবে শর্ত থাকে যে") also brings the table immediately before it, on the same page and
revision, whether or not the question names a period. The verifier distinguishes an ordinary rule from its
exceptions and a labeled proposal from an operative answer. Silence about an outcome is
insufficient to disprove it. For a resolved correction with active bindings, retrieval uses
the resolved search query. Drafting and verification answer the original user message.
The draft sees the interpretation as context and excludes superseded history.

For QA, score the requested outcome against available evidence. Report a useful partial
separately from full completion. Check material conditions, attribution and arithmetic.
Optional detail and exact phrasing do not determine success. Record citation weaknesses
separately unless they leave a conclusion unsupported or misattribute its source.

### Direct answer contract (`direct_answer_v3`, prompt `v67`)

One structured drafting call returns `steps`, `parts` and `details`.

- Each part has an `ask` in the resolved output language and the `segments` that answer it.
  Independent claims go in separate segments so each gets its own verdict. State conditions
  and evidence limits with the answer. The unused `gap` field is no longer requested.
- `details` holds supporting segments that answer no part. The parser keeps up to 60
  segments for verification. An over-limit draft retains that bounded portion and can
  only be partial.
- An explicit exception can disprove an unconditional claim. Missing text alone cannot.
  Give supported subtotals when a rule needed for the total is missing. Avoid invented
  illustrative calculations and arithmetic that only restates an input.
- A section, schedule, year or period is named only as the excerpt itself shows it. An
  excerpt that starts or ends inside a list or table does not show which provision or year
  it belongs to, so the answer says "an excerpt lists ..." or leaves it out.
- A subtraction's first operand is the amount taken from and its second the amount taken
  away.
- A segment cites excerpt labels (`E1`), step IDs, or both.
- The model writes `steps` before `parts` and `details`, so it calculates before it states a
  figure. A sentence that gives a calculated result writes the step's ID in braces
  (`Your tax is BDT {tax}`) and code fills in the number, so a sentence and its working line
  cannot disagree. Citations stay in `proof_ids`. A brace that names no valid step drops its segment.
- References are hints. A label or step ID that resolves to nothing is ignored, never
  fatal, and links that matter are derived from values (below).
- Each step names an operation, typed operands, bracket `bands` and a numeric `result`, and
  cites at least one excerpt. An operand is either a JSON number `value` (with `percent`
  for a rate) or an earlier `step` ID; when both are given, the step wins. An `ordered_brackets` step has the base as its only
  operand and the source's whole schedule in order as `width` and `rate_percent`, including
  bands above the base; code applies only those the base reaches. A null width is a band the
  source itself leaves open, not the last one the base reaches. A string where a number belongs makes the step invalid.

A step's label says whose rule it applies, such as the taxpayer category and year, and its
numbers are the ones for that case. Code cannot check that choice.

Code checks every step before verification (`check_steps`):

- Each literal comes from the user's turn, a stipulated fact or the step's cited excerpts,
  or else equals an earlier checked step's result, which makes it a dependency. An operand in a
  follow-up may also be an amount in a calculation line the previous answer published
  (`operands_from` shows `earlier_calculations`, and the verifier receives those lines). A
  correction carries none, because it replaces those inputs.
- The one literal that needs no source is 12, for the months in a year (`operands_from` shows
  `months_in_year`). A step built on it that gives a result other than the model's own fails: the
  model's operands did not describe its calculation, so the verifier judges the model's figure.
  Any other unattested literal fails the step; the verifier did not reliably catch wrong inputs
  when they were computed and shown.
- A bare number whose only source occurrence is a rate fails.
- Rates and plain amounts cannot be mixed in addition, subtraction, minimum or maximum.
  Which period or table a quantity belongs to is the verifier's judgement, not a code gate.
- The result is recomputed with Decimal at the shown precision. When the step is computed but the
  model's figure differs, the working line shows the code's result, the step records
  `corrected_from`, and dependants recompute from it. Braced figures use the code's result, or the
  model's own figure when the step failed its check, which the verifier then judges. A number the
  model wrote out itself is never edited.
- A step that fails a check (a rate used as a plain number, mixed units, invalid brackets or
  arithmetic) is not shown, and fails its dependants. It never changes the text of an answer.
- A segment uses the checked steps it cites, plus a unique checked step with shared proof whose original or recomputed result it
  states without citing it, provided the number is absent from the user's turn and the
  segment's cited excerpts. An operand that matches an earlier result binds only when
  exactly one step has that result. Its evidence is its own excerpts plus those of passing
  steps it uses or cites. A segment with no evidence left is rejected (`missing_citation`).

Ownership of arithmetic: the model owns the wording, code owns calculated figures and working
lines, and the verifier judges whether each sentence and line is
supported and consistent. The verifier is told that only the calculation items were recomputed,
so a figure in a sentence is not presented to it as already checked. Excerpt labels in brackets
or parentheses are removed from segment text. No code check removes or rewrites a figure the model wrote out itself, before or after verification.

One verifier call (`direct_verdicts_v4`) sees all selected excerpts, every segment and every
passing step. It returns `supported` or `unsupported` with a reason (`contradicts`,
`legal_effect`, `applicability`, `not_in_excerpts` or `silence_as_rule`, for a general conclusion based solely on missing evidence, or a total reached by supposing a general exemption or deduction does not apply) and may correct
citation labels. Segments and operand origins reference calculations by the same item IDs
the verifier sees. A malformed, missing or duplicate verdict rejects only its own item.

Every supported item is published and stands on its own verdict: a step is not hidden
because the segment that cited it was rejected, and a segment is not removed because its
step was. `unsupported_step_dependents` in the draft diagnostics counts published segments
whose used step was not itself supported.

The answer text leaves out a calculation line when one published segment already shows all of
its numbers (in any digits) and cites its sources. The line stays in the saved claims and the
calculation diagnostics; when no segment covers it, it is shown.

The same call returns `settled` for requested outcomes fully answered by supported items. A
conditional answer can settle a part when the rule is known and only personal facts vary. The
verifier returns `omitted` when the question asks for a result no part covers. A settled part needs
a published segment or a published calculation linked directly to one of its segments. Grounding
resolves these links once. A calculation reached only through another step does not count on its
own. A statement that the excerpts cannot decide a point leaves it open. The answer is complete only
when every part is answered and nothing is omitted. An unanswered part with no published text of its
own, or with a sentence that was withheld, is listed once, in draft order, in the fixed "I could not
confirm from the available sources" line, so a surviving note is not read as the whole answer. A
part that opens with a calculated figure is unanswered when that sentence and its working were both
withheld, even if the verifier settles it. A part whose complete published text states what the
excerpts leave open keeps the answer `partial` but is not repeated there (staging QA showed the
repeat read as a contradiction). An omitted request adds one localized generic sentence. These are
stored in `published_requirements` (`unanswered_parts`, `silent_parts`, `omitted_request`).
Fulfillment is credited across all supported assertions before equivalent text and proof are
deduplicated for display. Without verifier settlement, verified content remains visible and the
outcome stays partial. Dropped supporting detail does not change the status. Reviewed list markers
and punctuation survive publication. Direct citations are numbered from the published evidence
before rendering. There is no supplementary drafting call, and no unverified text is streamed.

```text
conversations_router ──► ConversationService (CRUD)
                      └──► ChatService ──► RetrievalPort (composition adapter)
                                        ├──► TurnResolver (one bounded interpretation call)
                                        ├──► ContextBuilder
                                        ├──► GroundingService
                                        ├──► PromptBuilder
                                        ├──► BaseLLMProvider (per-conversation resolve)
                                        ├──► BaseWebSearchProvider (policy-selected)
                                        └──► build_citation_snapshots
```

| Component | Role |
| --------- | ---- |
| **ConversationService** | Conversation CRUD, list messages |
| **ChatService** | Tx1 user msg → bounded turn resolution → retrieve → prompt → LLM → Tx2 assistant msg |
| **TurnResolver** | At most one interpretation call; fallback keeps the raw message and original filters |
| **RetrievalPort** | Module-local seam; adapter wraps `SearchService` |
| **ContextBuilder** | Dedupe + budget trim (preserves retrieval order) |
| **PromptBuilder** | Versioned system prompt + separated knowledge/web evidence + history |
| **BaseWebSearchProvider** | Vendor-neutral current-web evidence; never selects the workflow |
| **build_citation_snapshots** | Durable citation JSONB for assistant messages |
| **GroundingService** | Pre-generation evidence decision and post-generation claim/source mapping |

## Data flow

```text
POST /messages
  → validate conversation (active, not deleted)
  → Tx1: persist user message + last_message_at → commit
  → load preceding history (exclusive created_at/id boundary) and capture ORM-safe inputs
  → release the read transaction, then one bounded turn-resolution call when history exists
  → clarification persists/streams with grounded=null and no retrieval
  → retrieve with the effective question and the original filters
  → GroundingService rank-ordered candidate assessment → indivisible EvidenceUnit selection
  → enforce: insufficient score skips LLM and persists stable reason
  → observe: same admission and selected units as enforce; veto disabled
    (zero admissions still generate from ranked candidates)
  → resolve request/message source scope; indexed_only centrally suppresses web and web reuse
  → response_mode selects indexed-only, conditional web fallback, or combined evidence
  → admitted evidence → one direct draft → one verification call
  → publish supported facts and calculations, with a limitation for missing parts
  → Tx2: persist assistant (+ claims, citations, notices, metadata, auto-title) → commit
```

LLM failure after Tx1: user message retained, no assistant row.

## Configuration

| Section | Key vars | Role |
| ------- | -------- | ---- |
| `LLMConfig` | `APE_LLM__*` | Deployment defaults; per-conversation overrides at create/update |
| `ChatConfig` | `APE_CHAT__*` | Response mode, retrieval top-k, context budgets, history, prompt |
| `WebSearchConfig` | `APE_WEB_SEARCH__*` | Optional OpenAI override plus timeout, result, and evidence bounds; connection/model inherit compatible `APE_LLM__*` values when omitted |
| `RetrievalConfig` | `APE_RETRIEVAL__EMBEDDING_SET_VERSION` | Snapshotted on assistant messages |

`response_mode` defaults to `indexed_only` and is a sparse/versioned Project override. The other
values are `indexed_then_web` and `indexed_and_web`. Notable `ChatConfig` keys also include
`citation_excerpt_max_chars`, `minimum_semantic_evidence_score`,
`evidence_gate_mode` (`enforce` or `observe`), `minimum_reranker_evidence_score`,
`high_confidence_reranker_evidence_score` (default `0.70`, must stay above the medium
reranker bar), `grounding_mode` (`strict` default or `balanced`),
`lexical_corroboration_floor_score`, `lexical_corroboration_coverage`,
`cross_language_semantic_evidence_score_threshold`,
`minimum_claim_token_coverage`, `store_candidate_trace` (debug; default off), and
`include_citations`. The former bounded-recovery
settings (`bounded_recovery_enabled` and the `*_recovery_*` budgets) belonged to the removed repair
pipeline. They are still accepted in stored configurations and snapshots and have no effect.
Candidate-wise
admission is the only reranked path; when no
reranker applied, the no-reranker fallback uses whole-chunk cosine plus the
cross-language bar and returns the same per-candidate `EvidenceUnit`s.
`strict` still requires an independent semantic, lexical, or cross-language signal on top of
calibrated reranker relevance. `balanced` uses the same medium band. A high reranker band may
admit a calibrated, safely spanned candidate without that corroboration only when
`high_confidence_band_enabled` is on for the active calibration identity. That flag stays off
until a hard-negative run shows `hard_negative_max` below the identity's high bar with a
positive `observed_margin`. Deployment default remains `strict`. Every candidate that
`strict` would admit remains admitted in `balanced` on the same evidence.

Project revisions may also include a sparse `web_search` section: `enabled`, `model`,
`max_results`, `max_evidence_chars`, `max_output_tokens`, and `request_timeout_seconds`.
Credentials, base URL, and provider backend remain deployment-owned.

## Data model

- `conversations` — config snapshot (`provider`, `model`, `temperature`), nullable `title`, `last_message_at`
- `messages` — no `sequence`; ordered by `created_at`, `id`; assistant `metadata`, `citations`,
  `claims`, `grounded`, and `insufficient_evidence_reason`. `metadata.evidence_gate` records the
  score decision even when `observe` still generates. `observe` uses the same admitted selection
  as `enforce`; when nothing is admitted it generates from ranked candidates and records
  `would_have_blocked` / `observe_context=ranked_candidates`. `metadata.retrieval_trace` includes
  translation status/languages/query/provider and per-candidate branch provenance. Per-candidate
  traces are stored on chat messages only when `APE_CHAT__STORE_CANDIDATE_TRACE=true`. Translated query
  text stays in diagnostics only; citations and evidence excerpts remain original chunk text.
  `source_provenance` and `web_search` record the selected source family, fallback use, provider,
  status, and fail-closed errors. `source_scope` records the requested/effective scope and its
  origin/reason; `verification_version` prevents historical verification results from being silently
  reinterpreted. Structured `notices` (scope caveat, web evidence used,
  insufficient evidence) are system-rendered metadata, never LLM text or citations. Web citations store URL, title, retrieval time, and provider
  separately from Knowledge document/chunk locations.

Authority redaction of superseded provisions runs **before** admission from
`modifies_expansion_records` on retrieval diagnostics. A MODIFIES edge and target provision
identify a relationship and scope, but do not establish whether an amendment replaces the whole
provision. Redaction requires both `provision_effect=replaces` and
`replacement_scope_verified=true`; without that proof, base text is retained and the affected
passage is marked unresolved. Current relationship metadata does not yet produce those fields, so
current-rule answers affected by such edges remain guarded. Hard document scope that excludes an
effective MODIFIES record still answers from admitted scoped evidence and attaches
`scope_excludes_effective_modifier`. There is one canonical grounding prompt; conversation
create/update no longer select a prompt version. `grounded` may be `null` when generation ran
on admitted evidence but the answer had no verifiable claims (for example polarity-only `Yes.`),
or when the turn is a clarification (`finish_reason=clarification`, no retrieval).

Every candidate presented to grounding receives exactly one assessment. Candidates removed
earlier by policy, hydration, or dedup do not need grounding assessments; those removals stay
visible in retrieval diagnostics (`retrieved_count`, `reranked_count`, `removed_count`,
`post_rerank_removed_count`).

An admitted `EvidenceUnit` records deterministic offsets, span derivation, query-variant identity,
and a content hash; context budgeting may omit the whole unit but cannot truncate it. The unit ID
and span hash remain attached to prompt evidence, citations, and claim verification. Retrieved
candidates, admitted evidence, generation context, grounded claims, and user-visible citations stay
separate: not every admitted chunk is a citation. Quality evaluation uses the same
candidate-wise lifecycle through composition.

After the first candidate-wise assessment, high-confidence reranker candidates that only narrowly
miss corroboration may receive a bounded passage-scoring rescue and a reassessment. Rescue cannot
drop a candidate that already passed. Always-on
`retrieval.passage_scoring_enabled` still scores the fused window for evaluation and debugging;
adaptive rescue skips candidates that already have a passage score. Query-token coverage treats
conservative Bangla interrogative/copula scaffolding like English stopwords; it does not stem and
does not encode domain vocabulary.

Authority redaction runs after admission. If the highest-ranked admitted span is removed, selection
continues with the next valid admitted/current unit. Empty context after a non-empty admission is
`failure_stage=context_selection` (`authority_context_empty` or `context_selection_empty`), not an
admission failure.

Soft-deleting a conversation sets `deleted_at` on the conversation only; messages remain for audit.

## API

Prefix: `/api/v1/projects/{project_id}/conversations`

See [conversation API reference](../api/conversation_api.md).

## Design decisions

| Decision | Rationale |
| -------- | --------- |
| Per-conversation LLM snapshot | Reproducible turns; provider resolved per conversation at chat time. Super Admins refresh future messages with `POST .../conversations/{id}/config` after evidence-mode or threshold changes. |
| Tx1/Tx2 split | Avoid holding DB transactions during retrieval/LLM (ADR-008) |
| Retrieval through port | Chat stays decoupled from retrieval internals while supporting hybrid search |
| Messages kept on soft-delete | Audit/history without hard-delete cascade |

## Production note

Chat uses the configured retrieval strategy through `RetrievalPort`. Hybrid retrieval (original
dense + original lexical, optional one translated pair, RRF, optional reranker) is the production
path; semantic search remains available as an explicit rollback or comparison strategy. When rerank
is applied, the evidence gate uses calibrated reranker relevance; otherwise it keeps whole-chunk
cosine plus lexical rescue. Reranker provider failure stays fail-open to fused order with
`rerank_status=unavailable` and a sanitized `failure_reason` (`timeout` / `rate_limit` /
`connection` / `provider_unavailable` / `unavailable`). The default Cohere rerank timeout is 10
seconds. `APE_CHAT__EVIDENCE_GATE_MODE=enforce` blocks generation on a failed score. `observe`
records that decision without blocking. Empty retrieval still refuses.

Web-enabled modes never search for document-, metadata-, `as_of`-, or corpus-only scoped requests.
The message request can explicitly set `source_scope=indexed_only`; clear English/Bangla corpus-only
wording has the same one-turn effect. Provider
timeouts, failures, and empty results do not permit model-memory fallback. Clear social turns are
handled without an awkward knowledge refusal. Referential follow-ups run one
bounded turn-resolution step first; retrieval uses the effective question while
the original message stays the generation user turn. Every turn with history goes through that
step: no word list or shortcut decides beforehand what a message means or changes the mode it
returns. Request filters remain per-request and non-sticky, except that a presentation-only turn
keeps the document, metadata and as-of filters of the answer it reformats. Adopted prior results are scenario inputs, not
proof that the previous answer was correct.

Follow-up-only fields are ignored rather than rejected: `followup_mode` unless the relation
is `follow_up`, so it never invalidates a correction, and
`new_factual_facets` unless the mode is `adds_facts`. When the resolver fails for any reason
(timeout, provider failure, invalid output) the deterministic recovery still runs: the shared-amount
scenario recovery for corrections, else carrying the one explicit period of the immediately
preceding user turn. The period carries only when the current message marks a continuation
(correction, "what if", "instead", "same scenario/person/year/period"), is not a topic change,
names no period or relative time of its own, the history is complete, and the preceding user turn
names exactly one period; otherwise the turn stays standalone.

The rewrite is the model's to word. It only steers search, while the original message, filters and
source scope stay authoritative, so code does not compare its wording, amounts or operations with
the conversation. It is replaced by the user's own message (led by any kept period) only when it
names a year, period or ISO date that neither the conversation nor the Project instructions mention,
or swaps out a year the current message names. A binding that fails its reference check (unknown
message id, role, excerpt or value) is dropped on its own. `turn_resolution.kept_after` records the
code and field of whichever was dropped.

Scenario amounts that the user stated or adopted in earlier turns, and that the resolver bound, are
added to this turn's stipulated user facts, so the step check and the verifier can attest them. The
resolver leaves out amounts and dates that a correction or topic change replaces; code does not
drop any it kept.

A presentation-only turn restates the previous answer, so it keeps what that answer was
built from: every passage it was drafted from (`metadata.execution.admitted_proof`), cited
or not, under its own filters, and the user amounts in its `normalized_scope`, whether or
not the resolver repeats them. It searches only when a cited passage is no longer in the
active index. A recalled passage with an unresolved amendment stays with its stated
limitation. Citation numbers such as `[1]` are removed from earlier answers in the drafting
history, because they are not this turn's excerpt labels. Any other follow-up or correction searches, then also fetches the prior
citations its search missed when it adds facts to the previous answer, or when its
requested periods do not differ from the previous answer's: either side names none, or
they match. A year written without a label, such as "2026-27", matches any label for that
year. So a first question with no year passes its citations to a follow-up that names any
year, including another one; those passages are ranked against the new question. The carried passages are
inserted by rerank score next to this turn's own results without displacing any,
and admission and context selection judge them like any other passage.
Amendment and source-version rules apply to fetched passages as to any search result.
`metadata.carried_citations` records `seed_count`, `recalled_count`, `added_ids`
and `in_context_ids`.

One monotonic request deadline covers retrieval, web search and review, drafting and
verification; draft, verification and persistence reserves move together. Deadline expiry
reports `timed_out` at the stage that expired, and client cancellation stops the turn. Web
search and review share the evidence-gathering budget; expiry is reported as `search_timeout`
or `review_timeout`. Unreviewed indexed passages are never promoted. Scoped requests,
current-rule applicability checks and provider failures never fall back to model memory. If one
candidate web quote is invalid but another has an independently verified exact quote, the
verified source remains admissible and the nested `scope_review.status` is `reviewed_partial`.
Web-only compliance overviews use an explicit partial-coverage notice in both web-enabled modes.
The search query includes the resolved question and reference date, with selected Project scope
context when available. A nested provider timeout retains its provider identity, error code and
safe context.

The OpenAI adapter requests both Responses web result objects and consulted source URLs. It treats
consulted URLs as discovery only and admits text exclusively from a result object conservatively
associated by provider ID or canonical HTTP(S) URL. Assistant summaries, URL annotations, malformed
URLs, and URL-only results cannot become evidence. Every completed fallback reports one of
`no_sources`, `sources_found_no_extractable_evidence`, `evidence_extracted_irrelevant`, or
`evidence_accepted`; the provider layer performs no fetching, crawling, or page extraction.

## Testing strategy

- Unit: `ChatService` (Tx1/Tx2, refusal, observe/enforce gate, provider resolve, errors, stream cancel,
  combined MODIFIES → grounding → generation → no-web authority path, bounded turn resolution,
  clarification `grounded=null`),
  `TurnResolver` / `turn_resolution` contracts, `GroundingService`, candidate-wise grounding, strict vs balanced modes, adaptive passage rescue,
  captured EN→BN production fail-closed replay, `ConversationService`, context/prompt builders,
  citation snapshots, retrieval adapter
- Provider contract: echo LLM + factory overrides
- Integration: `test_conversations_api` (when stack available)

## Future improvements

- Auth/RBAC and rate limiting
- Token accounting on streamed turns
- Langfuse tracing

## Related

- [Retrieval](./retrieval_module.md)
- [ADR-008](../architecture/adr/008-chat-on-semantic-baseline.md)
- [ADR-014](../architecture/adr/014-evidence-quality-and-grounded-answers.md)
- [ADR-019](../architecture/adr/019-grounded-response-modes.md)
- [ADR-020](../architecture/adr/020-authority-notices-canonical-prompt.md)
- [Implementation plan](../plans/conversation_module_plan.md)
- [RAG journey (learning)](../learning/conversation_rag_journey.md)
- [Test RAG journey](./test_rag_journey.md) (`tax_v1` and `business_conversation_v1` fixtures)


## Operator diagnostics and metadata (current)

`MessageExecutionRunner` owns scope resolution, retrieval and admission, drafting, verification
and terminal finalization; Regular and SSE adapters call the same operation and SSE buffers
factual output until final verification. Evaluation uses the same runner.

- `metadata.knowledge_repair` is deprecated and kept for one release. It is `{"status":
  "not_needed"}` except when a known corpus gap stops the turn (`coverage_incomplete`,
  `stop_reason: known_corpus_gap`, with the missing targets under `coverage`). Clients should
  read `terminal_outcome`, `published_requirements` and `answer_draft` instead.
- `metadata.published_requirements` records `unanswered_parts` and `omitted_request`.
  `metadata.response_policy.answerable_scope` carries `complete` and `partial`; `needs_input`
  is set only by the ambiguous-period clarification.
- `metadata.answer_draft` holds sanitized draft diagnostics (`segments`, `steps`,
  `step_failures`, `unsupported_step_dependents`). Messages stored before prompt `v66` may also
  carry `step_corrections`, `dropped_parts` or the `unverified_amount` reason.
- Normal turns retain only bounded diagnostic summaries (16 KiB cap). An operator may opt in
  to a full capture for one message with `X-APE-Diagnostic-Capture: full` on Regular or SSE;
  organization API keys cannot enable it. Full payloads are capped at 256 KiB, exclude
  provider/configuration payloads and hidden reasoning, expire after seven days, and every
  read and capture is audited. The diagnostic endpoint requires an operator session. Summaries
  record the runner fingerprint, draft schema hash and prompt/configuration/source/build
  identity.
- Message responses expose `provider_provenance` per observed stage and
  `citation_coverage_status`. Verified assertions render once from their approved IDs and
  bound proofs; rejected assertions never render as facts. Typed documentary, proposal and
  unresolved-applicability notices constrain scope without claiming a proposal was never
  enacted.
- Deterministic Regular/SSE/evaluation/persisted-GET parity fixtures live in
  `tests/unit/modules/conversations/test_message_execution_runner.py`; diagnostic
  authorization, bounds, expiry and sanitation tests are in `test_message_diagnostics.py`.

Earlier sections of this document (reviewed scope and bounded synthesis, coverage review and
recovery diagnostics, structured `answer.draft.v1` publication, assertion closure and proof
completion) described the evidence repair stage and the non-direct answer paths. They were
removed with that code in v64 and are available in git history before that change.
