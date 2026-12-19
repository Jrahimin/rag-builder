# Conversation Module

Project-scoped RAG chat: retrieve context → evidence gate → prompt/LLM → grounded claims and
citations, or an explicit insufficient-evidence answer without generation.

## Purpose

Complete the RAG user journey on top of the retrieval pipeline. Conversations are stateful; messages persist with durable citation snapshots and execution diagnostics. Chat uses `RetrievalPort`, so it can consume the configured retrieval strategy without importing retrieval module internals.

## Architecture

Ordinary authoritative questions skip search planning and coverage review. With
admitted indexed evidence and a provider that supports structured answers, the
runner drafts directly and checks the claims together once. A missing reranking
marker does not require a planner. Prose-only providers retain citation checks.
A table continuation can use the preceding indexed passage through filtered
identity recall within the same document version.

Table priority uses the nearest governing heading before the rows. A publication
footer alone cannot establish the requested period. Wrapped year lists need a list
separator between lines. A period-specific amount needs matching cited evidence
even when the year and amount appear in separate sentences. The verifier distinguishes an
ordinary rule from its exceptions and a labeled proposal from an operative answer.
Silence about an outcome is insufficient to disprove it. A counterexample must
show the condition holding without the claimed outcome. Direct-turn completeness and calculations follow the
direct answer contract below.

For QA, score the requested outcome against available evidence. Report a useful
partial separately from full completion when a needed input is absent. Check
material conditions, attribution and arithmetic. Optional detail and exact
phrasing do not determine success. Record citation weaknesses separately unless
they leave a conclusion unsupported or misattribute its source.

General conditional guidance can stand on its own without a blanket denial.
For a resolved correction, retrieval, drafting and verification use the same current
question. It retains the validated identity and period and excludes superseded history.

### Direct answer contract (`direct_answer_v3`, prompt `v60`)

One structured drafting call returns `parts`, `details` and `steps`.

- Each part has an `ask` (a short phrase for one requested outcome), the `segments` that
  answer it and an optional `gap`. The part a segment answers comes from where it sits,
  never from a number the model writes. The answer states its own conditions; a gap marks
  a part the model could not answer. Gap prose is never published, and a part counts as
  answered when one of its segments is published and the verifier finds that it settles the
  part (see the verifier paragraph below).
- `details` holds supporting segments that answer no part.
- A conclusion that rests only on what the excerpts do not mention is stated as a fact about
  the cited provisions. The model must not answer yes or no on that basis alone; it says what
  the excerpts establish and that they do not settle the point.
- A section, schedule, year or period is named only as the excerpt itself shows it. An
  excerpt that starts or ends inside a list or table does not show which provision or year
  it belongs to, so the answer says "an excerpt lists ..." or leaves it out.
- A subtraction's first operand is the amount taken from and its second the amount taken
  away.
- A segment cites excerpt labels (`E1`), step IDs, or both.
- References are hints. A label or step ID that resolves to nothing is ignored, never
  fatal, and links that matter are derived from values (below).
- Each step names an operation, typed operands, bracket `bands` and a numeric `result`, and
  cites at least one excerpt. An operand is either a JSON number `value` (with `percent`
  for a rate) or an earlier `step` ID; when both are given, the step wins. An `ordered_brackets` step has the base as its only
  operand and the table's bands in order as `width` and `rate_percent`; a null width is the
  open last band. A string where a number belongs makes the step invalid.

Code checks every step before verification (`check_steps`):

- Each literal comes from the user's turn, a stipulated fact or the step's cited excerpts,
  or else equals an earlier checked step's result, which makes it a dependency. There are
  no free constants.
- A bare number whose only source occurrence is a rate fails.
- An occurrence explicitly tied to another period, or to another period kind (AY versus
  FY), fails. An undated occurrence binds, and the verifier judges its applicability.
- Rates and plain amounts cannot be mixed in addition, subtraction, minimum or maximum.
- Bracket bands come from one table.
- The result is recomputed with Decimal at the shown precision. When every operand passed
  these checks but the model's figure differs, the code's result stands, the step records
  `corrected_from`, and dependants recompute from it. A segment that states the model's
  figure is restated with the code's value only when one corrected step alone produced it, the
  user's message and the steps' inputs and results do not contain it, and it is written as a
  plain or Western-grouped number with no unit multiplier; otherwise it stays as written and fails
  as before. The verifier then judges the restated text. Corrections are listed in the draft's
  `step_corrections`.
- A step that fails any other check fails its dependants.
- A segment uses the checked steps it cites, plus the one checked step whose result it
  states without citing it. When two steps give the same result, a bare number cannot say
  which one it came from and stays unbound; citing the step settles it. An operand that
  matches an earlier result binds only when exactly one step has that result. Its evidence is its own excerpts plus those of passing steps it uses or cites.
  A segment with no evidence left is rejected. A number from a failed step has no source,
  so a segment stating it fails the number check below.
- A step is published only when a published segment uses it, directly or through a later
  step.

Excerpt labels in brackets or parentheses are removed from segment text. A number in
segment text must equal a quantity in its cited excerpts, or the signed result, an
operand, or a printed band slice or its tax of a step it uses. A quantity bound to an
excerpt must keep the period kind (AY or FY) the user asked for; another year the excerpt
itself covers, named alongside, needs no kind of its own. A signed amount (`−Tk 50,000`) must equal a used
step's signed result. An item stands
only when every step it uses is supported; otherwise it is rejected as `dependency_failed`.

One verifier call (`direct_verdicts_v4`) sees all selected excerpts, every segment and every
passing step. It returns `supported` or `unsupported` with a reason (`contradicts`,
`legal_effect`, `applicability`, `not_in_excerpts` or `silence_as_rule`, which includes a
yes, no or other categorical answer resting only on what the cited provisions do not list,
even when worded about the cited provisions) and may correct
citation labels. A segment in a part whose draft has a gap carries that gap to the verifier
as `drafter_gap`, so a yes or no the drafter itself could not settle is rejected as
`silence_as_rule`; the gap text is still never published. A malformed, missing or duplicate verdict rejects only its own item.
Publication keeps an item only when everything it depends on is published. The same call (`direct_verdicts_v4`) also returns `settled`, the numbers of the drafter's parts that a supported item actually answers, and `omitted`, true when the question asks for a result no part covers. A part counts as answered only when its first segment (the direct answer) is published and the part is settled; a statement that the excerpts cannot decide it does not answer it. The answer is complete only when every part is answered and nothing is omitted. Each unanswered part is listed once, in draft order, in the fixed "I could not confirm from the available sources" line, and an omitted request adds one localized generic sentence. Both are stored in `published_requirements` (`unanswered_parts`, `omitted_request`). When the verifier gives no coverage, the published segments alone decide, as before.

The answer is complete when every part has a published segment.
Dropped supporting detail does not change the status. Unanswered parts are listed after a
fixed localized lead-in. A keyword calculation with no user figures and no comparison
stays on the repair path. Reviewed list markers and punctuation survive publication,
while encoding damage excludes the affected claim. Direct citations are numbered from
the published evidence before rendering. There is no supplementary drafting call, and no
unverified text is streamed.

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
  → incomplete evidence may enter one shared-deadline focused or broad recovery budget
  → response_mode selects indexed-only, conditional web fallback, or combined evidence
  → ordinary authoritative evidence → grounded draft → one verification batch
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
`include_citations`. Bounded recovery is controlled by
`bounded_recovery_enabled` (enabled by default): focused lookup uses 15 seconds and up to two initial queries with no
follow-up; broad coverage/current-rule/calculation work uses 30 seconds, up to four initial and two
follow-up queries, and one follow-up round. These values are configurable through the corresponding
`APE_CHAT__*_RECOVERY_*` variables or the Project AI configuration screen. Disabled retains the legacy recovery limits;
immutable snapshots created before this policy remain disabled when replayed.
The same seven controls are revisioned per Project under canonical V2 execution policy; resolution
records each origin, hashes the effective values, and copies them into the immutable conversation
snapshot. Older snapshots that lack the fields replay with bounded recovery disabled and the
documented default budgets.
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
the original message stays the generation user turn. Request filters remain
per-request and non-sticky. Adopted prior results are scenario inputs, not
proof that the previous answer was correct.

Follow-up-only fields (`followup_mode`, `new_factual_facets`) are ignored unless the relation
is `follow_up`, so they never invalidate a correction. When the resolver fails for any reason
(timeout, provider failure, invalid output) the deterministic recovery still runs: the shared-amount
scenario recovery for corrections, else carrying the one explicit period of the immediately
preceding user turn. The period carries only when the current message marks a continuation
(correction, "what if", "instead", "same scenario/person/year/period"), is not a topic change,
names no period or relative time of its own, the history is complete, and the preceding user turn
names exactly one period; otherwise the turn stays standalone.

If the resolver's output fails only on its rewrite or on individual bindings
(`mutated_effective_question`, `value_not_in_reference`, `excerpt_not_in_message`),
the turn keeps its relation and its valid bindings, retrieval uses the user's own
message, and `turn_resolution.kept_after` records the code and field that were
dropped. A kept period binding is placed in front of the user's message, as the
correction fallback does, so the period still scopes search and the period guard on
unlabeled table continuations still runs. Structural errors, such as an unknown message
id, still fall back to a standalone turn.

A resolved factual follow-up or correction whose requested periods are empty or
match the previous answer's also re-searches the passages that answer cited,
under this turn's query and filters (one extra rerank). The carried passages are
inserted by rerank score next to this turn's own results without displacing any,
and admission and context selection judge them like any other passage.
Presentation-only rewrites, scope conflicts and web-mixed history carry nothing.
`metadata.carried_citations` records `seed_count`, `recalled_count`, `added_ids`
and `in_context_ids`.

When bounded recovery is enabled, one monotonic deadline covers planning, queue waits, retrieval,
structured-output retries, review, and the permitted follow-up. Under legacy execution,
authoritative applicability and comparison turns use a recovery cutoff of 60 seconds from
request start, including initial retrieval. The draft, verification,
and persistence cutoffs move together, preserving their reserves. Discovery leaves 10 seconds
for the first coverage review and 7 for a follow-up review on these turns. Focused planning must
also leave time for its search and review. Deadline expiry can restore an
already validated partial checkpoint, while client cancellation propagates and stops the turn.
When an unscoped, non-calculation turn has no authority-safe indexed passage for a broad compliance
overview, bounded recovery gets its configured opportunity first. If it reaches its deadline
without validated proof, a web-enabled turn may try reviewed web evidence. Web search and review
share the evidence-gathering budget; expiry is reported as `search_timeout` or `review_timeout`.
Unreviewed indexed passages are never promoted. Scoped requests, current-rule applicability checks,
calculations, and provider failures retain their guard. A local recovery deadline without validated
proof is persisted as an `insufficient_evidence` response; a genuine provider timeout remains a
failed execution. If one candidate quote is invalid but another candidate has an independently
verified exact quote, the verified source remains admissible and the nested
`scope_review.status` is `reviewed_partial`; the outer `web_search.status` remains
`evidence_accepted` when evidence was admitted. Web-only compliance overviews use an explicit
partial-coverage notice in both web-enabled modes. The search query includes the resolved question
and reference date, with selected Project scope context when available. Claim verification separates
an "and if" continuation only
when it introduces its own consequent; a second condition on the same assertion remains required.
Diagnostics distinguish deadline expiry, provider failure, no-new-evidence stops, attempted and
unattempted requirements, and actual source provenance. A nested provider timeout retains its
provider identity, error code, and safe context even when a validated partial checkpoint is restored;
it is not reported as expiry of the recovery-owned deadline.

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


### Bounded evidence timing and mixed-source discovery

Local recovery, web search and relevance review run sequentially. Their evidence-phase
ceiling adds their allowances, starting after initial retrieval; search reserves 20 seconds
for source review. Project recovery budgets must include planning, retrieval and coverage
validation, not just one model call. Existing conversations retain their configuration
snapshots, so verify a Project change in a new conversation or explicitly refresh the snapshot.

GPT-6 Luna uses low reasoning for bounded planning, structured retries, coverage/input
review, turn resolution and web relevance review; final answer generation keeps the provider
default. Its web-search evidence call also uses low reasoning. This reduces internal-token
exhaustion without changing quote validation, source scope or claim verification. Other
models keep their existing parameters. See the [model's supported reasoning settings](https://developers.openai.com/api/docs/models/gpt-6-luna).

Discovery language is selected by the relevant source concept; the newest recalled source
does not define the language of every question. Explicit Act/work names may be retained to
avoid retrieving unrelated laws. Draft documents remain excluded; missing or unreviewed
Companies Act material requires reviewed web evidence or a separately verified corpus update.
Web search has its own progress span and timeout wording.


### Compliance QA refinements (2026-09-26)

Broad bounded recovery interleaves central-duty searches with applicability searches before applying the query cap. This prevents a collection of possible exemptions or conditional permits from consuming every search slot. Focused and calculation recovery keep their existing priority order, and all retrieved rules still need validated applicability proof.

The coverage prompt distinguishes an actual potentially applicable exemption from the mere statutory power to issue exemptions. It preserves independently supported general rules with explicit limits. This is not permission to disregard a cited exemption or conflicting amendment. Optional web supplementation of an already reviewed partial answer is capped at 15 seconds; web-only recovery retains its configured timeout. Provider rate limiting remains a possible external failure.

Prompt v19 reinforces citations on opening factual summaries and relevant qualifications on filing deadlines. Currency verification recognizes Bangla numeric spell-outs, complete hundred expressions, and explicit numeric scales (including parenthetical spell-outs). Conflicting spell-outs and truncated components of larger spelled amounts remain rejected; semantic support is still required.

Local corpus maintenance for Income Tax & Budget added full official Bangladesh Laws consolidated statutory-body snapshots for the Companies Act 1994 and Income Tax Act 2023, with original HTML, source URL, retrieval date, and extraction hashes in `artifacts/qa-timeout-repair`. Separate schedules not on the print pages are explicitly excluded. Retrieval date is not commencement, and these current snapshots must not be treated as historical editions. Draft incomplete English company sources were not activated. This is local data maintenance, not seeded production data or a migration.


### Partial review continuity and provision locators

A delta coverage review evaluates only changed or unresolved requirements, but its
partial answer scope spans the whole turn. It can retain previously validated duties
alongside newly proven duties; final handoff still verifies all selected source quotes
and authority dependencies. Interacting calculation dependencies remain inseparable.
Generation copies provision identifiers from the governing heading rather than an
incidental cross-reference. The monetary claim guard excludes explicit section/article
locators, while still checking currency amounts. This does not independently certify
a legal reference; source applicability and claim verification remain required.

For imported statutes, preserve exact provision numbers in source headings so
continuation chunks retain their parent provision. Corrected representations use
new source revisions and normal indexing rather than mutating historical chunks.
Latency depends on the project recovery budget and provider timings; recovery timeouts
are not an end-to-end response SLA.


### Reviewed scope and bounded synthesis

Coverage checks may carry an explicit `answerable_scope`: the precise duty or rule
that the reviewer judges independently useful. The handoff merges these scopes into
the partial-answer IDs, then requires exact source proof for every selected ID.
`supported` alone does not authorize a partial calculation; unresolved governing
continuations cannot authorize a scope. Missing rules and exclusions remain visible.
A validated partial answer is handed off when less than 12 seconds remain in the
recovery budget, instead of beginning retrieval plus another review that is unlikely
to finish. This is a recovery scheduling policy, not a guaranteed request SLA.

`indexed_then_web` falls back when indexed evidence blocks generation; a useful
validated indexed partial answer does not automatically pay for another web review.
`indexed_and_web` retains its explicit combined-source behavior.

For OpenAI GPT-6 Luna, internal JSON review purposes use JSON mode, with application
schema validation and exact-source checks still required. JSON mode guarantees
syntax, not schema correctness. Luna request-scoped reasoning is bounded to low for
internal reviews and final source-based synthesis; requests outside these known
purposes keep provider defaults. Final responses remain ordinary prose/Markdown.
Bengali currency and duration checks recognize complete spelled monetary values,
records/notices/member-list subjects and legal locators without equating fines to
fees or one duty's deadline to another's.

Independent authoritative overviews with six or more requirements split the first
coverage review into two concurrent requirement partitions. Both receive identical
source text, source-version limitations and the original question. Each partition
must use its assigned IDs; unknown or duplicate identities cannot prove a duty.
Missing or ambiguous IDs become explicit unverified gaps, preserving independently
reviewed exact-ID checks instead of reporting a provider outage. The union still
undergoes exact proof and scope validation. Cancellation stops both calls. This reduces serial output latency
at the cost of sending the shared input twice. Calculations, current-applicability
and inherited-scope revalidation retain a single interacting-rule review.

Authoritative compliance answers do not use unreviewed admitted-evidence fallback:
browser QA showed that this could apply a valid rule to the wrong company category.
Only validated complete or independently reviewed partial proof can open that gate.
Streaming propagates the same provider-call purpose as regular requests only while
advancing the provider, without leaking context across transport yields.

Broad recovery budgets focused query results round-robin before unreviewed initial
broad hits, so a duty's second governing passage is not crowded out by generic
context. Existing proof is revalidated against the final evidence packet. Broad
answers prefer individually cited short sentences over compound table rows and
keep reviewed coverage limitations separate from legal assertions.

Batched recovery permits up to four concurrent searches per request (eight searches
in two waves), retaining separate database sessions, pinned snapshot validation,
ordered results, cancellation cleanup and the existing shared process/deployment
limits. This is a latency optimization, not an increase to query or evidence budgets.

For ordinary present-day overviews, review can establish a continuing duty from the
operative text of an active primary official consolidated statute without demanding
a separate commencement date for each unchanged section. Null effective-date metadata
alone is not a temporal conflict. Historical/future questions, period-specific rates,
textual commencement conditions and identified amendments/conflicts still require
applicable temporal proof; source labels never substitute for operative rule text.

Current-rule coverage also applies to direct questions about changing facts such as
rates, limits, thresholds, exemptions, deadlines, fees and penalties, even when the
user does not say “current.” Broad policy summaries do not automatically take this
route. These focused questions use the bounded focused lookup allowance (15 seconds,
up to two initial queries and no follow-up); broader coverage and calculation work
keeps the broad allowance. For a rate or threshold, recovery searches the governing
category and period heading together with the operative rule or table, may try the
source-language terms, and stays within that allowance. A proposed table is not proof
of the operative value.

Turn resolution preserves an explicit historical period's kind and years, including
assessment, fiscal, financial, calendar and named single-year periods. A rewrite may
not drop or substitute the user's explicit period; it outranks conflicting history or
Project defaults. Newly introduced year ranges must be attested by the message, an
active prior binding, or domain instructions. Abbreviated ranges such as `2025-26` are
checked as one period, while ISO dates are not treated as year ranges. Monetary claim
checks recognize South Asian digit grouping and explicit lakh/lac/crore scales in
English and Bangla (for example, `1,25,000`, `2 lakh`, or `৳ 1.5 কোটি`). Bare source
numbers count as money only with a nearby monetary cue; years,
percentages, counts and durations cannot supply a claimed amount.

When indexed evidence leaves authority unresolved, reviewed web evidence cannot
override that unresolved local authority. This remains guarded through recovery and
applies even when a web-enabled Project response mode is configured; other eligible
unscoped, non-calculation turns may still use the documented reviewed web fallback.

Claim locator selection excludes isolated headings identified by the parser's
heading_path when body text exists. The full passage still retains its governing
headings and exact offsets. This prevents a matching document title from displacing
the operative clause. Quantity binding recognizes record/voucher and alternative
storage-location phrases across English and Bengali without changing durations.

Generation includes a compact fixed citation index in supplied passage order. Source
labels in that index remain untrusted data; platform instructions follow it. Models
must not renumber markers by order of appearance or create a competing bibliography.
Citation validation still checks the resulting claims against the actual indexed
passages; prompt instructions do not count as proof of citation correctness.

Evidence-limit statements referring to reviewed provisions are classified as coverage
statements and still require a matching structured coverage verdict. They cannot
establish that a legal duty or sanction does not exist.


### Conditional detail and recovery diagnostics (September 2026)

Authoritative planning treats requested details qualified by "if available" or
"only if supported" as optional corroboration unless an identified exception or
conflict affects the principal rule. Missing optional detail must not block an
independently evidenced answer. Period applicability and actual conflicting
amendments still require proof. Coverage and generation distinguish ordinary due
dates from conditional late-filing windows and category-specific exceptions.
Canonical generation prompt provenance is `v24`; authoritative recovery provenance
is `v28-conditional-facets-and-recovery-progress`.

`metadata.knowledge_repair.requirement_progress.attempts` preserves executed
search attempts even when coverage review times out or a provider fails. The Test
Lab also reads `requirement_attempts` for older saved messages whose progress
summary was incomplete. An executed search is not proof that its result was
reviewed or that the answer is grounded.

Within a paragraph or list item, citations bind backward to the preceding uncited
sentence run, stopping at the previous explicit citation. A later uncited limitation
does not erase that association. Citations do not cross paragraphs or list items,
and each inherited claim still undergoes normal evidence verification. Wording such
as "these passages do not establish" is evaluated against structured coverage gaps;
it is not automatically accepted as a verified factual claim.

Claim verification scopes the negative fallback conditions in the Bangla Companies
Act section 190 filing sentence separately from its positive filing duty. A missing
AGM or listed officer does not by itself contradict a cited filing deadline or
signing requirement. Direct reversals of the duty and an affirmative-officer claim
for the director fallback remain unsupported.
Qualified negative officer conditions (for example, officers being unwilling or
unavailable) remain unverified rather than being equated with having no officers.

Authoritative scope review recognizes an explicit Bangla private-company category
in quoted proof. A generic company rule still does not establish a private-only
rule. If planning supplies no discovery queries but an initial partial answer has
already passed exact quote, source-range and authority validation, recovery hands
off that reviewed partial scope with its unresolved duties visible.
Evidence-limit prose using "the reviewed passage" and a same-paragraph "it also"
continuation is checked against structured coverage gaps. An exemption assertion
is not accepted as such a continuation.

### Fulfillment-aware source review and citation display

Fresh coverage checks report source `supported` separately from `fulfillment`
(`full`, `partial`, or `none`) and list `unresolved_facets`. Exact quotation alone
does not establish that a requested period, company category, ordinary deadline,
conditional filing window, or applicability condition was answered. Complete
coverage requires full fulfillment and valid proof for every required check.
Legacy checks without fulfillment retain an unknown value. Independently useful
partial scopes and their proof IDs reach generation as a reviewed checklist;
unfinished adjacent context and dependent calculations remain blocked.
Partially fulfilled duties keep their cited source available for an answer while
remaining eligible for discovery and visible as unresolved coverage gaps.
The verifier keeps checking partially answered duties in later evidence reviews.
A generic filing interval cannot close a named-year deadline until cited proof
establishes that period and its applicability. Grounding checks factual clauses
that follow verification advice and matches explicit source limitations to
reviewed coverage gaps.
For a focused numeric rate or threshold, a partial answer also requires fully
fulfilled proof for both the central rule and governing category/period. If either
dependency is absent or unresolved, it cannot be presented as a supported partial
value; separate explicit topics may still retain independent partial answers.

Initial recovery searches remove section anchors the user did not supply before
deduplication. Diagnostics retain original and executable queries, ownership,
review-input chunk IDs, branch candidates, and review protocol errors. A malformed
review ID receives the existing bounded format correction; unresolved identities
remain review-incomplete and do not alone trigger more retrieval.

The Test Lab citation preview uses evidence-unit offsets when available. For
reconstructed context, document coordinates are labelled as an envelope; missing
local evidence offsets yield unknown evidence length. Stored coordinates and hashes
are unchanged.


### Temporal evidence and task-scoped recovery (2026-09-29)

Conversation verification now shares a source-preserving quantity model for claim
and evidence money checks. It recognizes money, rates, periods, legal locators,
counts, durations and untyped numbers, retains each original text span, and uses
decimal values for normalized amounts. Periods are classified from surrounding
syntax rather than their numeric value alone, so an explicit `Tk 2026` remains a
money value. This classification supports later claim checks; it does not establish
that a value belongs to the governing rule or period.

Authoritative planning asks for a task kind (`rule_lookup`, `personal_eligibility`,
`calculation`, or `comparison`) and explicit dependencies for each requirement.
Partial-answer validation follows those dependencies transitively. It can retain a
fully proved independent topic while withholding a claim whose own category or
period dependency is unresolved. A general rule lookup does not by itself establish
personal entitlement.

The plan validator rejects unknown or cyclic requirement dependencies before
retrieval. A request to explain which facts determine eligibility remains a rule
lookup unless the user asks for a conclusion about a particular person. Focused
follow-up planning receives canonical missing requirement IDs with descriptions;
unbound queries are still rejected, but explanatory gap text is not treated as an
ID. Test Lab distinguishes a recovery deadline from a completed evidence gap in
its answer inspector. Neither state authorizes an answer without reviewed proof.
For numeric rules, a partial answer retains only fully proved requirements and
their governing category/period dependencies. Generation is instructed to state
only those reviewed rules and to put unresolved eligibility details in one
coverage-limitation sentence. The deterministic claim check remains the final
grounding signal for generated text. If a reviewed partial answer generates an
unverified paragraph, that paragraph is removed and the retained text is checked
again; when no supported answer remains, the response is withheld. Streaming
partial answers are delivered only after this check, so provisional unsupported
text is not shown to the user.
The quantity checker recognizes digit-spelled Bengali decimal amounts in
parentheses (for example, a lakh-denominated cap) and keeps enumerated formula
lines attached to their preceding governing clause without counting footnote
numbers as monetary evidence.
When the active index is dominated by a source language different from the
question language, the recovery planner is instructed to spend one bounded
initial query on the governing rule in that source language. A matching search
hit remains discovery only until normal source and proof checks pass.

Recovery can use existing adjacency retrieval to complete an admitted passage when
source metadata reports that heading or table context exceeded the context budget.
This is a bounded structural attempt, separate from semantic query expansion, and
keeps the original project, document, metadata, period and snapshot scope. A
continuation is still subject to exact source proof and authority review. Current
regression coverage now passes for grouped-decimal arithmetic, rejecting a wrong
calculation result when only its rate is cited, and attempting adjacency after table
context overflow. The follow-up type corrections pass the full backend unit and
architecture suite, Ruff format/lint checks, and mypy. Focused live QA in the
active Income Tax project reached a cited partial answer for the current individual
rebate formula with all three factual claims supported by claim verification.
Eligibility details still depend on separate source proof. No performance improvement or
completion target has been established.

Claim verification now gates every streamed factual answer. Missing citation
markers can be repaired only after an uncited claim maps to the selected source;
the repaired answer is verified again. Any remaining ungrounded answer is
replaced with fully reviewed, cited requirement scopes only when those scopes
pass the same claim verifier; otherwise it is withheld with a distinct
`claim_verification_failed` reason. For a missing
heading or preceding rule, bounded adjacent recovery can inspect a top hit from
a second retrieved document as well as the reviewer's cited document. This
helps when the cited passage is a clipped continuation from a different work;
both routes still pass source policy, relevance admission, and exact proof checks.
For a rate schedule, a reviewed passage whose only matching year is a document
title or page footer cannot establish the operative year. The reviewer can
inspect an earlier retrieved passage from the same work when a heading is
missing, while keeping the same bounded adjacency and source checks.
For a tax-free threshold, claim verification binds the amount to the first
zero-rate row in a cited Bangla or English rate table; later rate bands cannot
validate that amount. Questions asking what a named procedure mentions are
reviewed against its stated steps, documents, and fee references without
assuming an exhaustive document list or an unstated fee amount.
When a later complete source review replaces an inadequate discovery passage,
the earlier passage-only objection no longer forces a partial answer. Other
missing duties remain open until separately proved.


## Shared request and proof contract

Every factual turn carries request.scope.v1 with task, legal periods, exact snapshot date and source restrictions. An assessment/fiscal period never becomes an invented timestamp. Conditions are semantic facets with source quotations. Complete reviewed headings, rows and exceptions survive into citation supporting_spans; authority and evidence support remain separate. Structured answer drafts may reference approved requirement/proof IDs and are rendered before shared POST/SSE/GET verification. Recovery is capped at three targeted queries and two structural batches. The monotonic outer request window is 60 seconds; work stops by 50 seconds and recovery by 30 seconds, preserving generation, verification and persistence reserves. Deadline or incomplete proof yields a precise limitation; latency percentiles require controlled repeated measurements.


### Structured answer and terminal result contract

Reviewed factual evidence now selects one canonical internal AnswerDraft protocol
(answer.draft.v1). Its segments carry text, requirement_ids and immutable chunk
proof_ids. The prompt, provider output intent and parser use the same schema;
the renderer alone creates visible citation numbers. Compatible providers receive
JSON mode, Gemini/Ollama receive their schema parameters, and unknown/legacy
adapters receive a portable JSON schema prompt. Application schema, exact quotation,
semantic entailment, arithmetic and authority checks remain mandatory on every path.

A bare list of draft segments is wrapped locally and validated against the original
proof set. No model call rewrites a malformed draft. Invalid/foreign proof IDs
are rejected without treating retrieved law as missing. Condition facets are always
an array of typed who/action/when/condition/evidence_indexes records. A reviewed
heading may compose with a dependent row only inside the same attested proof
boundary; every contributing original span survives into the proof handoff.

RequestScope distinguishes user scenario stipulations from legal evidence and
personal eligibility tasks. Specified-person rule lookups do not require proving
the user's own membership. AY/FY labels match typed identities; adjacent labels do
not overlap just because their numeric endpoints touch. Explicit legal-period
ranges require period_mode=range. Multi-period requests preserve earlier editions
when a replacement covers only a later requested period.

The standard legacy deadline provides a 60-second outer window. Normal work ends
by 50 seconds and recovery by 30 seconds, with the guarded extension above when needed.
The schedule reserves 10 seconds each for generation, claim verification and deterministic
terminal persistence. Action admission reserves
subsequent validation; query deduplication also includes normalized scope, unresolved
IDs, build/source identity, anchor IDs and evidence hashes. Actions become completed
only after validated completion; cancelled correction remains cancelled.

The additive terminal_outcome (answer.outcome.v1) is persisted in message metadata,
exposed in MessageResponse and sent in the SSE done event. It distinguishes answered,
partial, needs_input, insufficient_evidence, unresolved_authority, verification_failed
and timed_out. HTTP success only establishes message delivery. Internal schema
failure does not ask the user to narrow a valid question. Deterministic nonfactual
terminal templates skip LLM semantic review; factual partial answers still undergo
all checks. lifecycle is the shared diagnostics field on normal and timeout paths;
persistence_completed records successful persistence separately from the timing
snapshot's snapshot_includes_persistence flag.

Operator Test Lab shows typed outcome labels and bounded error paths/counts. Failed
candidate assertions and raw model drafts are excluded from the entire public response,
including metadata and persisted GET serialization. Public draft diagnostics contain only
bounded counts, schema paths and internal error categories. Verified claims and citations
carry approved references; draft bindings are not treated as approved references.
The existing conversation/project authorization and stored-message retention
controls apply to these sanitized diagnostics; this change adds no protected raw
debug capture or longer retention. Index activation, rebuilds and source governance
corrections require a separate authorized scope.

Regression fixtures under tests/fixtures/evaluation/post_qa_* preserve captured
source/build/hash identities. Unknown historical/rent authority labels are excluded
from the positive completion denominator. Completion, safe abstention, protocol and
latency must be reported separately; live positive seeds need three successful
repetitions before acceptance.

Canonical prompt provenance is v25 for the AnswerDraft contract and scope checks.


The finalized terminal projection supplies content, finish reason, legacy reason,
notices and failure stage together. A recovery cutoff uses recovery_deadline_exceeded;
an outer work cutoff uses request_deadline_exceeded; a separate provider timeout
uses provider_timeout. The lifecycle retains the actual 30/50/60-second boundaries.
These outcomes do not imply that the corpus lacks a rule or that an amendment is
unresolved. Request/provider timeout persistence follows the same projection as
Regular and SSE delivery. The legacy clarification funnel label remains clarification,
while terminal_outcome identifies needs_input.

Every declared governing dependency must itself have validated proof and compatible
selected scope. A shared chunk UUID is insufficient: selector ranges must belong to
the same table, category and period; duplicate UUIDs with conflicting provenance are
rejected. Cross-chunk composition requires the same document, project, source revision,
build, generation and attested table, without explicit category/period conflicts.
Questioned category membership remains an eligibility obligation in mixed calculation
or comparison tasks. Only asserted scenario premises can be treated as stipulations.
Selective citation previews include operative AGM timing clauses while the full
original supporting spans remain available.


## Shared message execution and operator diagnostics (2026-10-01)

`MessageExecutionRunner` owns production scope resolution, retrieval/admission,
coverage/recovery, generation, draft validation, claim verification and terminal
finalization. Regular and SSE adapters call the same generation operation; SSE
buffers factual output until final verification. Evaluation uses this runner with
its selected production search profile, request filters and captured provenance.
Authentication, immutable configuration selection, ORM history loading, transaction
release and message persistence remain caller-owned.

Execution artifacts are typed `TurnIntent`, `RequirementGraph`, `EvidenceBundle`,
`AnswerAssertion` and `FinalizationResult`. Exact proof references and source/span
hashes cross the preparation/finalization boundary. Existing public metadata and
provider schemas remain compatibility projections. Verified claims now retain an
optional stable `assertion_id` across transports. The additive `execution` metadata
contains normalized scope, admitted proof identities, verified IDs and terminal
result; attempted/published claim counters are separate.

A failed verifier after partial recovery remains `verification_failed`. Optional
recovery stops are recorded separately and cannot overwrite that final cause. An
actual generation/correction/provider deadline still reports `timed_out` at its
actual stage. Public responses contain verified/published claims and sanitized
answer-draft metadata; operator payloads are never persisted in public metadata.

Apply migration `20261001_0037` before enabling the new runtime. Normal production
turns retain only bounded diagnostic summaries (16 KiB cap). An operator may opt in
to a full capture for one message using `X-APE-Diagnostic-Capture: full` on Regular
or SSE. Organization API keys cannot enable capture, including when an operator
cookie is also present. Full contract-derived payloads are capped at 256 KiB,
exclude arbitrary provider/configuration payloads and hidden model reasoning, and
expire seven days after creation. Oversize payloads retain a hash and explicit
truncation marker. Reads and capture are audited. Project-scoped expiry occurs on
reads/writes; the API lifespan also clears expired payloads every 60 seconds.
Expired payloads are unavailable immediately on read, while the physical sweep
may lag by at most its interval while the API is running. A stopped API cannot
run retention; restart performs a sweep.

The diagnostic endpoint requires an operator session and accessible Project,
conversation and message. Summaries record the runner fingerprint captured when
its module loaded, draft schema hash, prompt/configuration/source/build identity.
These fingerprints attest that process's runner import, not all transitive Python
modules. Historical process code remains unattested until a controlled restart
and a new diagnostic capture.

Deterministic captured-failure and Regular/SSE/evaluation/persisted GET parity
fixtures live in `tests/unit/modules/conversations/test_message_execution_runner.py`.
Diagnostic authorization, bounds, expiry, auditing and public sanitation tests
live in `test_message_diagnostics.py`. Phase 2 adds opt-in adaptive execution and
proof-verifier completion. Corpus certification remains in Phase 3.


The resolved typed TurnIntent owns the routing decisions used by preparation. Requirement
contracts retain optional origin, dependencies and the assigned normalized scope. Finalization
keeps partial-scope limitations, every completed verification/correction attempt, and interrupted
verification records for operator capture. A later timeout preserves already selected evidence
and completed checks while publishing the shared timeout response. EvidenceBundle distinguishes
the original chunk hash and source offsets from the admitted span hash and local offsets.
Streaming buffers provider deltas through the same runner and finalizer, and records cancellation
inside the generation stage when the client disconnects.

The recovery planner and turn-local proof map use the same shared Requirement model as
finalization. Its existing requirement_id/description/depends_on wire fields remain compatible;
assigned scope is fixed from the normalized request before proof execution, and optional origin
determines whether the requirement is mandatory.


## Verified assertion completion and adaptive execution

Answer drafts contain atomic assertions with stable IDs, approved requirement/proof
bindings and optional calculation references. Verification runs before citation
markers are assigned. Ordinary cited passages receive the same semantic check as
reviewed proof; similarity locates evidence but does not establish entailment.
Whole exact source assertions can reuse their approved proof. Table evidence retains
its bounded header, category, period, amount, continuation and footnote context as
one unit; a context budget may omit that unit but cannot truncate it.

Documentary, proposal and unresolved-applicability notices are typed limitations,
separate from factual assertions. Describing a proposal does not assert that it
was never enacted. Rejected assertions retain their IDs, failed dimensions and
bound source identities in protected diagnostics. Public claims contain verified
references; rejected text, provider output and calculation graphs remain protected.

A turn shares one malformed-output correction exchange across planning, coverage,
selector/truncation and answer shape handling, plus one semantic repair. The latter
uses exact approved evidence or retains already verified independent facts.
No further citation, paragraph or fallback repair loop runs. Calculations use a
bounded Decimal graph with addition, subtraction, multiplication, division,
minimum, maximum and ordered brackets. Operands reference supplied user inputs,
verified source quantities or earlier graph nodes. Arithmetic success never
establishes legal applicability; category, period, condition, certificate and
quantity-role entailment remain independently required.

New immutable Project revisions may explicitly select
`execution.execution_policy: adaptive_v1`. Absent selection retains `legacy`.
Existing snapshots are not rewritten. Adaptive simple turns have a 45-second hard
limit and 30-second p95 target; explicit calculations, comparisons and period-bound
amendment/effective-link dependencies use a 120-second hard limit and 90-second p95
target. A simple turn may promote once for a named, required, recoverable dependency,
measured from its original start. Provider slowness and known corpus gaps cannot
promote a turn. Ordinary initial retrieval is separate from the recovery allowance:
an initial recovery batch has at most two searches, with three total recovery
credits for simple turns or six for complex turns. Structural completion has two
separate credits.

Unused coverage, generation, verification and persistence reserves start at 10, 8,
12 and 2 seconds. Completed stages release only their own reserve. At least 20
completed timing samples from the exact immutable configuration and budget class
can raise a reserve to its measured p95. The frozen estimate records its sample
count and a hash of contributing message IDs; overlapping spans are not summed.
One reschedulable outer timer and shared phase deadlines cover provider calls,
search, semaphore waits, database work, corrections and persistence. Existing
provider capacity, concurrency and cost controls remain in effect. A known indexed
corpus gap completes a precise limitation without repeated recovery.

Deterministic Phase 2 acceptance cases are in
`tests/unit/modules/conversations/test_phase2_completion.py`. Captured Budget Speech
candidate topology and exact Q1-Q4 saved API timing observations live under
`tests/fixtures/evaluation/phase2_*`. These are offline replay fixtures; they do not
attest new live answers, achieved p95 latency or a production policy activation.

The publication boundary checks every typed factual segment, including labeled
amounts, headings and table rows. A valid sibling cannot authorize an unchecked
row. Calculation references bind a single canonical expression (operation,
operands and output); deterministic graph rendering never establishes legal
applicability. Rechecking a semantic repair uses the same binding.

Multi-chunk reviewed proof records retain their original chunk identities and
shared proof-unit membership. Context admission keeps headers and continuations
with their rows. Complete period cells bind to their own following amounts; a
number occurring in another row cannot prove a substituted period or quantity role.
A changed coverage check closes only explicitly named resolved_gaps owned by
its requirement, with a validated full witness. Protected proof diagnostics
retain unresolved gap ownership.

The recovery batch preserves completed siblings at its discovery deadline.
Immutable build, generation, configuration and reference-date mismatches remain
fatal. Recoverable independent timeouts may use the remaining discovery window.
Coverage uses its later reserved cutoff, and normal persistence uses the request
ceiling. Promotion requires named recoverable work that cannot fit the remaining
simple discovery window; subsequent decisions use the promoted deadline.

Completed persistence measurements include the acknowledged primary commit.
A bounded supplementary metadata write makes those spans available to later
turns. Measurement failure leaves the committed answer and message identity
authoritative; it cannot publish a replacement or duplicate timeout record.
Chat and evaluation select samples by the same project-scoped immutable
configuration hash and budget class, across conversation snapshots of that hash.
Missing-index dependency signals come from enforced source metadata relationship
decisions scoped to the captured project/build/generation. Search misses do not
establish corpus absence.

The Budget Speech fixture is a bounded SELECT export on Q7's exact immutable
build. It preserves chunks 180/181 (proposal heading and threshold rows), 182
(category exceptions), and 183 (separate rate bands). The original Q7 response
did not contain the full table. Q1–Q4 replay uses saved questions, body hashes and
overlapping stage offsets through production preparation and finalization.
Authored offline cases do not establish live acceptance or achieved p95 targets.

### Blocker extension: verification and clocks

Ordinary assertions receive stable IDs before citation mapping. Only exact whole
source statements or source entailment can support them. A reviewed table's
heading and period/amount rows remain one proof unit; quantity checks inspect the
intact unit and retain deterministic period, category, role and proposal-effect
guards. Literal identity with the complete approved quote avoids interpreting a
faithfully copied multi-row statement as newly calculated quantities.

A deterministic ordinary repair can use only sources already cited by the
rejected draft. An uncited answer cannot acquire all selected sources through
repair. Rejected IDs and verifier dimensions remain in protected diagnostics;
published claims contain supported assertions only.

Recovery schedule admission uses the request's clock, including fake-clock
replays. Provider outage timeouts retain the existing failure record and
service-unavailable behavior. A hard request deadline publishes grounded=false,
retains completed diagnostics and persists its terminal result exactly once.

The disposable integration fixture
tests/integration/test_phase2_known_dependency_gap.py exercises stored MODIFIES
metadata, immutable build membership, production search and chat adapters, and
persisted GET. A missing indexed amendment produces a precise scoped proof
limitation. A search miss alone does not establish absence.

A malformed or unavailable entailment verifier is a failed verification stage.
Semantic repair does not replace that failure with literal copies of approved
quotes. Protected diagnostics retain the verifier failure and rejected assertions.
Web suppression diagnostics report the source policy decision even when a
preparation deadline prevents a web provider request.


## Effective provider provenance and documentary rendering

Message responses optionally expose `provider_provenance` per observed stage and
`citation_coverage_status`. Provenance records the effective provider/model,
reasoning setting, purpose, schema mode/name/hash, credential-free endpoint hash
and capability revision. Persisted GET and transport projections use the same
sanitized fields. Private candidate diagnostics stay in protected diagnostic
storage, absent from public metadata.

Verified draft assertions render once from their approved IDs and bound proofs.
Rejected assertions do not render as facts. Typed documentary/proposal/unresolved
applicability notices constrain scope without claiming a proposal was never
enacted. Documentary facts remain useful even when current applicability is
unresolved. No-fact citation coverage is not applicable.


### Published completion and persistence measurement

Source coverage establishes that proof is available; completion additionally requires
verified published factual assertions for each required requirement and its dependencies.
An omitted or repair-dropped requirement produces partial coverage and an
unfulfilled_requirements notice naming the missing requested part. Regular, SSE,
persisted GET and production evaluation use the same final fulfillment reduction.
When a structured draft mixes segments with valid and invalid proof bindings, the
runner keeps only the valid segments for claim verification. It reports unresolved
required parts as partial coverage; if every segment fails binding, it withholds the
answer. A detectable one-character trailing fragment is also rejected before the
terminal outcome can be marked answered.

The primary committed answer records lifecycle.answer_persisted=true. Final latency
certification additionally requires persistence_completed=true and
complete_turn_measurement_available=true, written after primary persistence completes.
A failed measurement write preserves exactly one acknowledged answer with unavailable
completed timing; its pre-persistence clock cannot certify latency.

### Publication integrity and partial proof

The final renderer retains only supported claims when a sibling fails verification,
including an unavailable verifier. The failure remains in operator diagnostics;
independent supported claims publish as partial with the precise missing proof.
Token-limit termination, a dangling trailing clause (even before a citation), and
replacement-character damage cannot publish as an answered, complete result.
Identical verified segments with identical proof render once.

Citation records include only used sources and use the published claim spans for
preview and locator. Their indexed hashes and local evidence offsets remain available
for replay. A missing or conflicting page locator remains unknown.

Coverage cannot certify a complete procedure from explicitly truncated/partially
extracted evidence, failed Unicode quality, or unbalanced source conditions. Readable
independent proof may survive as partial. These guards do not establish legal truth
or repair otherwise legible OCR errors; damaged sources still require review or reparse.

### Assertion closure and source locators

Completeness is checked per published assertion and per contained text unit before
concatenation. A complete later sentence cannot conceal an unfinished earlier
unit. Corrupt Unicode and broken conditions are rejected. Unpunctuated prose needs
an explicit internal verifier completeness verdict; absence is unknown and that
assertion is withheld. A completeness verdict binds the exact verified assertion text; a later text change cannot reuse that verdict. Independently complete siblings remain partial. Audited
calculations and exact, reviewed table structures use structural closure, preserving
pipe schedules without treating separators as prose corruption. Punctuation alone
is a conservative boundary signal, not proof of grammar, spelling or legal truth.

For reconstructed contexts, claim locators use a uniquely matching, parser-attested
source span. Unsupported chunk-level page numbers are cleared. Multiple attested
locations remain separate span records with an unknown aggregate locator;
`provenance_precision` distinguishes exact, multiple and unknown source locations.
Indexed identities and replay hashes remain unchanged. Existing source spans without
attested page metadata require source review or reparse before a page can be certified.

Newly finalized answers compact only their published citation records. Every numeric
marker and claim evidence index is rewritten together, while selected chunk/document
identity, indexed hashes and source proof hashes remain unchanged. Context counts
continue to describe all selected passages; cited counts describe published sources.
Saved GET responses read the finalized snapshot without rerunning projection, and
historical snapshots retain their stored indexes. Provider labels do not establish
verification or completeness: complete supported output can publish, while incomplete
or unverified output persists a truthful verification failure under the same contract.
Gap notices preserve description punctuation and all distinct material gaps, joining
complete sentences without duplicate terminal punctuation.

## Versioned proof and bounded completion

An initial evidence assessment records requirements, exact proof bindings, missing source
facts and missing personal inputs separately. A complete, schema-valid draft with approved
identities proceeds directly to the ordinary final verifier. Independently proved rule
material survives missing personal eligibility facts and later recovery failures.

The planner assesses the admitted evidence on its first pass. The service checks
each unique requirement and its selectors independently. A malformed or unsupported
check becomes a gap for that requirement and its dependents. A secondary caption
on a damaged passage can be omitted only when its remaining text consists of
extraction placeholders and an intact selection binds the amount and operative year
independently. A damaged operative condition still blocks the result. Partial scopes
and exclusions can be reconstructed from validated requested results and their
unresolved siblings. A review never authorizes publication without claim verification.

An unchanged assessment skips duplicate review when passage, project, corpus,
authority and requirement identities agree. Recovery preserves the verified
checkpoint if a later search or review fails. Separate questions about permission
and duty, and requests for a page or table, remain separate obligations. English
and Bangla duration checks distinguish first events, recurring intervals and
extensions. Bound checks preserve both direction and strictness in translations.

Dependency purpose distinguishes structural table/header continuity from legal definition,
applicability, amendment, exception and calculation operands. Only structural dependencies
require the same table. Independent cross-document applicability statements must
each establish the same typed period, subject, jurisdiction, project, build and
generation. A conflicting relationship between the revisions blocks this combination.
Using an amendment or replacement still requires a reviewed relationship,
trusted typed Project identity, source/build generation (including generation zero) and scope identity. Failed relationship discovery marks each affected governed base unavailable and blocks exact presentation reuse for those proofs; unrelated proof remains eligible. Proof prerequisites need not become separate paragraphs:
published assertions must retain their full proof closure.

The publication selector checks hard dependencies before rendering, checkpointing
and saving. A later approved correction can supply a missing prerequisite. If a
required operand remains unsupported, the equation stays unpublished and its
calculation status cannot be verified. Independent approved rows remain eligible.
The planner separates independently requested results, including textual duties
alongside numbers. When a legacy requirement combines several reviewed sentences,
each must be accounted for by a distinct published, approved assertion. An exact
text match or an unambiguous typed value with compatible event roles can supply
one sentence. A deadline alone earns partial delivery when a requested notice
obligation is missing. Extra sentences in the raw source do not create obligations.

For two-period subtraction the planner supplies ordered operand IDs, an exact
request excerpt and its operator. The request must independently establish the
minuend and subtrahend, each bound to one uniquely identified period. A connector
or a chronological ordering cannot authorize arithmetic. A missing operation
can be recovered for a directly expressed subtraction with unambiguous roles.
A request for the amount of a difference without direction uses
`absolute_difference`. The service subtracts the smaller verified amount from
the larger and labels the result in the response language. A qualitative comparison
leaves the arithmetic out. Conflicting directions, incompatible units or
unresolved operands leave the result pending and retain verified components. Dates and ambiguous accounting parentheses,
including dotted currency markers such as `(Tk. 400,000)`, supply no operands.

Phase 2A recall limits remain. Free-form directional paraphrases and unfamiliar
operators may produce components only. A merged textual result expressed by a
paraphrase may remain partial. An obligation omitted from both the plan and the
reviewed scope, or merged into one indivisible proposition, cannot reliably be
reconstructed from the final answer.

`claim.entailment.v2` requires exact assertion ID, approved proof hashes and canonical-scope
hash for every verdict. Missing, duplicate, unexpected or foreign bindings fail closed;
legacy verdict decoding is diagnostic compatibility only. Arithmetic operands carry role,
unit, period, category and source/user origin. Units distinguish day/month/year/hour and explicit currencies; unspecified currency or unsupported conversion cannot certify arithmetic. Rate-times-money retains the currency regardless of operand order, so later operations check the derived dimension. A local failed arithmetic component does not
invalidate independent components; foreign references remain fatal. Exact approved spans
skip redundant similarity embeddings before the semantic verifier.

Each arithmetic operand binds its period to its own user clause or exact reviewed
source clause/table row. Reviewed quotes retain separate source offsets and hashes;
their period labels are never joined into a union. A clause naming several periods,
an unlabelled table year range, or a periodless value in period-scoped context stays
unresolved. That component and its descendants cannot certify arithmetic, while an
independent component with compatible periods can survive. Final claim scope and
source applicability verification still run before publication.

A whitespace line wrap inside a normalized number-and-scale span (for example,
`1` followed by `lakh` on the next line) retains the complete value, original
quote and offsets. Only the boundary inside that attested quantity is suppressed;
surrounding clauses and table rows keep independent period ownership.

Formula display matching accepts exact decimal value equivalence (for example,
`200` and `200.0`) and then publishes the verified graph's rendering. Operators,
operand order and token boundaries must still match; no rounding or tolerance is
used. Changed values, unsupported syntax and foreign proof references remain
rejected, and final source/scope verification is still required.

The shared bounded schedule and terminal reducer serve POST, SSE and evaluation. An
immutable verified answer checkpoint is written only after verified finalization and binds
text, assertions, proof/citations, scope, completeness and limitations. Timeout may return
that checkpoint with explicit unfinished-work limitations. Chat persistence preserves its claims, citations, evidence summary and optional notices across regular, SSE and saved GET responses. Evidence-only states and drafts
cannot be published as checkpoints. Shape repair is skipped when no immutable assertion
inventory can be recovered.

Web recovery targets missing requirements only. Indexed-only/document restrictions prevail.
An unresolved authority chain cannot be replaced by a snippet: independent recovery first
requires exact reviewed anchors and dependency closure disjoint from affected revisions,
complete discovery, and valid scope/build identity. Official rule admission then requires
exact authority/applicability quotations and canonical scope; final claim verification still
runs. Missing evidence of independence keeps fallback suppressed.

Usage remains purpose-specific through completed persistence. Persistence no longer runs
project-wide diagnostic expiration: the existing application retention task runs every
60 seconds, and read-time expiry remains enforced.

## Original intent and independent answers

The runner records typed quantities and source spans on the original user turn before optional rewriting. An explicit period takes priority over a default. A publication cutoff constrains retrieval independently of the period of the requested rule. Scoped follow-ups preserve hard filters. A linked correction can reuse an unambiguous prior user identity and period while replacing the affected amounts and assumptions. A valid user-linked resolution takes priority over fallback reconstruction. The conservative fallback requires a uniquely linked user scenario and does not adopt previous assistant calculations.

The existing assessment handles complex requests. Each requested result must have admitted proof for its own necessary dependencies. For partial coverage, one blocked result can leave another answerable. Planning, recovery and final checks share the per-result scope. The verifier still checks the assertion against its proof, including units, events and conditions. A user-provided fact supplies context only.

Recovery reserves room for focused results and preserves established proof. A row and its required context must fit together. Where a complex request requires assessment, the assessment identifies proof and missing inputs. Generation owns the wording. The runner does not publish a planner draft or reconstruct omitted answer text from requirement descriptions.
