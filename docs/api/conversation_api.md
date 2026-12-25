# Conversation API

RAG chat and conversation management. Hybrid search over `status=ready` documents is the production
path for grounded answers.

**Prefix:** `/api/v1/projects/{project_id}/conversations`

An ordinary indexed answer can contain just the independently verified parts with
their citations and a limitation. A missing comparison input can leave a single cited
value without a difference. A requested numerical difference across periods or
categories remains partial until the verified result is published. Explicit subtraction
uses the requested operand order. An undated price comparison can include a
grounded difference. Missing requested facts can leave the answer partial even
when individual facts are supported. A conditional
answer may carry a partial outcome without a generic failure sentence. Clients
should read the terminal outcome independently of individual claim support.
Excluding an unrelated draft detail alone does not make an answer partial.
A missing verifier settlement or an over-limit draft keeps a verified answer partial.
Equivalent assertions that cover several requested parts appear once with their citations.
Private generation drafts and verifier responses are never API fields.

For direct answers, display inline links only for citation markers appended to
a verified claim using its ordered, distinct `evidence[].citation_index` values.
Brackets inside `claim.text` are literal. A nonempty draft with no usable proof
bindings reports `draft_segments_invalid`. Its issue list identifies missing proof.
Calculated results cite the underlying excerpts. Internal operand references are
never public citation numbers.

## POST `/`

Create a conversation (`title` optional; auto-set after first answer). Returns **201**.

Conversation creation resolves deployment defaults plus active Project policy and stores an
immutable, secret-free configuration snapshot. Messages reference the active snapshot, so later
deployment or Project changes do not alter prior conversation behavior. `provider`, `model`,
and `temperature` remain deprecated compatibility fields; strict policy
rejects them with `request_policy_override_forbidden`. Prompt version is not selectable;
chat always uses the canonical grounding prompt (`GROUNDED_PROMPT_VERSION`, currently `v67`).
The response schema is unchanged. Monetary lookups can include a computed result
based on an approved cited amount. A rejected premise or failed step blocks dependent
results. When a requested part cannot be confirmed, the answer is `partial`. A part with no
published text of its own is named in a fixed closing sentence; a part whose published text
already says the sources leave it open is not repeated there.

Super Admins can explicitly refresh future messages with
`POST /api/v1/projects/{project_id}/conversations/{conversation_id}/config`, supplying the expected
active snapshot ID and an audit reason. The operation appends a snapshot rather than mutating one.

**Request:**

```json
{
  "title": null,
  "provider": null,
  "model": null,
  "temperature": null
}
```

**Errors:** `unsupported_llm_provider`

## GET `/`

List conversations (paginated). Ordered by `last_message_at` desc.

**Query:** `limit` (default 20, max 100), `offset`, `include_deleted`, `is_active`

## GET `/{conversation_id}`

Get conversation by id.

## PATCH `/{conversation_id}`

Update title or config snapshot. At least one field required; `title: null` is rejected.

**Errors:** `empty_update`, `unsupported_llm_provider`

## PATCH `/{conversation_id}/status`

Toggle `is_active` (no body).

## DELETE `/{conversation_id}`

Soft-delete conversation. Messages remain in storage for audit; the conversation is hidden from default list/get paths.

## GET `/{conversation_id}/messages`

List messages (ordered by `created_at`, `id`).

**Query:** `limit` (default 50, max 200), `offset`

## POST `/{conversation_id}/messages`

Send a user message; returns grounded assistant answer + citations. Returns **200**.

**Request:**

```json
{
  "content": "What is the refund policy?",
  "document_id": null,
  "metadata_filter": {},
  "source_scope": "project_default"
}
```

`metadata_filter` values must be strings. `document_id`, `metadata_filter`, and
`as_of` are per-request. `source_scope` is `project_default` (the compatible
default) or `indexed_only`. Omitted filters and one-turn source restrictions are
not inherited from earlier turns.

When the conversation has usable history, chat may run one bounded turn-resolution
call before retrieval. The original `content` remains the stored user message and
the generation user turn. Retrieval uses the effective question when resolution
succeeds; original request filters are unchanged. Compact diagnostics are stored
on `assistant_message.metadata.turn_resolution` (`version`, `outcome`, `relation`,
`effective_question`, bindings/provenance, query/filter-change flags, latency,
sanitized `failure_code`). Timeout, malformed JSON, invalid references, and
provider failure fall back to the raw message. When only the rewrite or individual
bindings are invalid, the turn keeps its relation and valid bindings, retrieval
uses the raw message, and `turn_resolution.kept_after` (`code`, `field`) names what
was dropped. A resolved follow-up or correction that re-searched the previous
answer's cited passages stores `metadata.carried_citations` (`seed_count`,
`recalled_count`, `added_ids`, `in_context_ids`). For direct answers, `metadata.published_requirements.unanswered_parts` lists the requested parts
with no published, settled answer. A published calculation linked to the part can satisfy it
when the verifier settles that part, even if its accompanying prose is rejected.
`omitted_request` is true when a requested result matches no part. Either an unanswered part
or an omitted request makes the answer partial. Casual turns and turns without
usable history bypass the resolver.

If the turn needs a disambiguating question, the assistant returns
`finish_reason=clarification`, `source_provenance=none`, empty claims/citations,
`grounded=null`, and `evidence_gate.claims_status=not_applicable`. This is
distinct from polarity-only `no_verifiable_claims` and from insufficient
evidence.

**Response `data`:**

```json
{
  "user_message": { "role": "user", "content": "..." },
  "assistant_message": {
    "role": "assistant",
    "content": "...",
    "source_provenance": "knowledge",
    "notices": [],
    "citations": [
      {
        "source_kind": "knowledge",
        "chunk_id": "...",
        "document_id": "...",
        "filename": "policy.txt",
        "chunk_index": 0,
        "page_number": null,
        "char_start": 0,
        "char_end": 120,
        "score": 0.87,
        "chunk_hash": "...",
        "excerpt": "..."
      }
    ],
    "claims": [
      {
        "claim_id": "claim-1",
        "text": "Refunds are accepted within thirty days.",
        "grounded": true,
        "evidence": [
          {
            "citation_index": 1,
            "chunk_id": "...",
            "document_id": "...",
            "filename": "policy.txt",
            "chunk_index": 0,
            "page_number": null,
            "char_start": 0,
            "char_end": 120,
            "excerpt": "..."
          }
        ]
      }
    ],
    "grounded": true,
    "insufficient_evidence_reason": null,
    "metadata": {
      "response_mode": "indexed_only",
      "source_provenance": "knowledge",
      "source_scope": {
        "requested": "project_default",
        "effective": "project_default",
        "origin": "project_default",
        "reason": "project_response_mode"
      },
      "verification_version": "claim-verification-v2",
      "web_search": {"status": "not_requested", "fallback_used": false},
      "retrieval_time_ms": 120,
      "generation_time_ms": 800,
      "total_time_ms": 950,
      "retrieval_strategy": "hybrid",
      "retrieval_top_k": 10,
      "retrieved_chunk_count": 5,
      "selected_chunk_count": 3
    }
  }
}
```

If retrieval evidence is insufficient, `enforce` mode skips generation and persists a deterministic
answer with `grounded=false`, empty `claims`/`citations`, `finish_reason=insufficient_evidence`, and
one of: `no_retrieval_results`, `below_relevance_threshold`,
`authority_context_empty`, `context_selection_empty`, or
`low_query_evidence_coverage`. Admission failures stay on `below_relevance_threshold`.
Claim verification compares the main filing duty separately from the negative AGM
and officer fallback conditions in Bangla Companies Act section 190; those conditions
do not alone make a positive filing claim unsupported. The response fields and
verification reason vocabulary are unchanged.
Qualified officer-absence conditions outside the bounded comparison grammar retain
`unverified` status; matching negative words alone does not establish the fallback.
Authoritative coverage review accepts a quoted Bangla private-company category as
category proof. If a plan has no discovery queries, an already validated partial
checkpoint can still produce a cited partial answer with unresolved requirements
reported in existing coverage diagnostics; an unvalidated plan remains blocked.
The verifier treats explicit reviewed-passage limitations and their bounded
same-paragraph continuations as coverage claims, validating them against the
recorded gaps rather than requiring a legal citation for the absence statement.
When evidence was admitted but none remained after authority redaction or context
budgeting, the reason is `authority_context_empty` or `context_selection_empty`
and `metadata.evidence_gate.failure_stage` is `context_selection`. `observe` mode still records that assessment on
`metadata.evidence_gate` but continues generation from the already-selected context unless retrieval
returned no chunks.

Resolved Project `response_mode` semantics:

- `indexed_only`: current strict RAG behavior; insufficient evidence returns a friendly no-answer.
- `indexed_then_web`: the same evidence gate runs first. Sufficient Project evidence is used alone;
  otherwise a configured external provider retrieves current web evidence.
- `indexed_and_web`: both paths run and the v5 source-aware prompt receives separately labeled
  evidence. Conflicts must be exposed and cited from both sides.

Web access is suppressed whenever `document_id`, `metadata_filter`, `as_of`, or an effective
`indexed_only` source scope restricts the request. Clear corpus-only wording in English or Bangla
is resolved deterministically for that turn; negated wording does not create a restriction, and an
API `indexed_only` restriction cannot be relaxed by message text. Prior web citations are not reused
as indexed evidence.
Provider failure or empty web results fail closed. When indexed evidence is not usable, an unscoped,
non-calculation turn in a web-enabled mode may use reviewed web evidence. Scoped requests,
calculations, and current-rule applicability checks remain guarded. A local deadline with
no validated proof completes as a persisted `insufficient_evidence` response; a genuine provider
failure remains a failed execution and may return 503. The web search query includes the resolved question and
reference date, with selected Project scope context when available. Search and review budget expiry
are reported as `search_timeout` and `review_timeout`. Search and review have bounded allowances.
Search itself is capped at its configured timeout. A search timeout is described as a time limit, not provider unavailability;
web review failures yield an insufficient-evidence response that identifies the verification failure.
If some candidate quotes are invalid but another is verified exactly, only independently
verified sources are admitted; `web_search.scope_review.status` is `reviewed_partial` while the
outer `web_search.status` is `evidence_accepted` when at least one source is admitted. An incoming MODIFIES
relationship does not by itself prove whole-provision replacement: affected base text remains
unresolved unless diagnostics contain both `provision_effect=replaces` and
`replacement_scope_verified=true`.
Indexed authority that remains unresolved also remains guarded from web fallback,
including in web-enabled response modes. Direct questions about changing facts (such as rates,
limits, thresholds, exemptions, deadlines, fees, or penalties) receive current-rule applicability
review by default and use the focused lookup allowance (15 seconds, up to two initial queries,
no follow-up); broad coverage and calculation work keeps the broad allowance. Recovery pairs the
governing category and period heading with the operative rule or table, may search source-language
terms, and does not treat a proposed table as proof. For a focused numeric rate or threshold,
partial answers require fully fulfilled central-rule and category/period proof; if either is
missing or unresolved, the value stays blocked. Separate explicit topics can retain independent
partial answers.

Turn resolution preserves the kind and years of an explicit historical period (assessment, fiscal,
financial, calendar, or named single year); the user's period outranks conflicting history or
Project defaults. Newly introduced ranges need support from the message, an active prior binding, or
domain instructions. Abbreviated ranges such as `2025-26` are parsed as one period; ISO dates are
excluded. Claim checks recognize South Asian digit grouping and English/Bangla lakh, lac, and crore
scales. Bare source numbers count as monetary evidence only when nearby text contains a
money cue; years, percentages, counts, and durations cannot be reused as amounts. These checks do
not change the request or response schema.
Broad web-only overviews in either web-enabled mode carry an explicit partial-coverage notice because
relevant cited passages do not establish that every requested obligation was found.
`source_provenance` is always one of
`knowledge`, `web`, `knowledge_and_web`, or `none`. Web citations use `source_kind=web` and provide
`web_url`, `web_title`, `web_retrieved_at`, and `web_provider`; Knowledge location fields are null.

**Errors:** `conversation_not_found`, `conversation_deleted`, `conversation_inactive`, `llm_provider_unavailable` (503), `search_unavailable` (503: every
vector search failed, so no answer is attempted from documents or the web)

## POST `/{conversation_id}/messages/stream`

SSE stream (`text/event-stream`). Events:

```json
{"event": "token", "delta": "partial text"}
{"event": "done", "assistant_message_id": "...", "citations": [], "claims": [], "grounded": false, "insufficient_evidence_reason": "no_retrieval_results", "response_mode": "indexed_only", "source_provenance": "none", "web_search": {"status": "not_requested"}, "finish_reason": "insufficient_evidence", "turn_resolution": {"outcome": "standalone", "query_changed": false, "filter_changed": false}}
{"event": "error", "message": "The language model provider is temporarily unavailable."}
```

`done` includes `finish_reason` and a compact `turn_resolution` summary when
resolution diagnostics were recorded (`outcome`, `effective_question`,
`query_changed`, `filter_changed`, `failure_code` / `bypass_reason` when present).
Clarification streams the same `done` shape with `finish_reason=clarification`
and `grounded=null`.

Client disconnect cancels generation best-effort; user message from Tx1 is retained. No assistant row is written when the client disconnects before completion.


Operational note (2026-09-26): reviewed partial answers allow at most 15 seconds for optional web supplementation. `lifecycle.stages_ms.web_search` and the matching span expose its time separately. A failed supplement preserves the independently reviewed local answer and its missing coverage; it does not promote unreviewed snippets. Broad recovery balances central duties and applicability checks within the existing configurable query count. No response-schema fields were added.


### One answer pipeline (v64)

Every knowledge turn is drafted once (`direct_answer_v3`) and verified once
(`direct_verdicts_v4`); there is no evidence repair stage, planner, coverage review or
supplementary retrieval. Retrieval, evidence admission, web fallback and the period clarification
are unchanged. Supported items are published; each requested part that has no published, settled
answer is listed in `metadata.published_requirements.unanswered_parts`, and
`omitted_request` is true when a requested result matches no part.

- `metadata.knowledge_repair` is **deprecated** and kept for one release. It is
  `{"status": "not_needed"}`, except that a known corpus gap reports `coverage_incomplete`
  with `stop_reason: known_corpus_gap` and the missing targets under `coverage.missing`.
  The earlier keys (`partial_answer`, `requirements`, `coverage.checks`, `answerable_scope`,
  `requirement_progress`, `recovery_actions`, `phase`, `fallback_route`,
  `discovery_query_normalization` and the rest) are no longer produced. Read `terminal_outcome`,
  `published_requirements` and `answer_draft` instead.
- `metadata.response_policy.answerable_scope` carries `complete` and `partial` only.
  `needs_input` is reported only by the ambiguous-period clarification.
- Coverage-method value `ordinary_admission` is no longer produced; `direct_verification` is
  reported, or `current_exact_citation_recall` for a presentation rewrite that reused the
  passages the previous answer was drafted from.


## Additive evidence diagnostics

Existing v1 envelopes remain unchanged. CitationSnapshot adds optional supporting_spans, structural_context and provenance_precision; AnswerClaim adds requirement_ids. Message metadata adds normalized_scope and answer_draft. supporting_spans carry reviewed requirement IDs and exact quotations. Character locations remain null when reconstructed content lacks a reliable contiguous offset mapping. POST, buffered SSE final and persisted GET use the same verified stored assistant message.

A verified answer is checkpointed once verification completes. A later timeout preserves that checkpoint's content, claims and citations; private finalization diagnostics also retain subsequent completed or interrupted verification attempts. Only items the verifier supported become public content. Message request and response schemas are unchanged.

Validated private-build replay: optional preview_index_build_id on message POST/SSE selects only a sealed validated build belonging to this Project. It does not activate the build or change the active/previous pointers. Invalid, cross-Project and unsealed builds are rejected. Recovery pins the same build and generation.

Request scope distinguishes legal assessment/fiscal periods from instrument title years. Known-at dates carry an inclusive flag: “known before” excludes publication on the cutoff date; “available on” includes that date. A deadline terminal retains request-local preview/build/source generation/scope and measured latencies for POST, SSE and persisted GET diagnostics. request_deadline_exceeded identifies the outer work cutoff, recovery_deadline_exceeded identifies the recovery cutoff, and provider_timeout identifies a separate provider timeout. The selected cause also supplies finish_reason, notices and terminal_outcome.failure_stage.


### Additive terminal answer outcome

Regular message POST, persisted message GET and SSE done use the same optional
terminal_outcome object. Existing content, claims, citations, grounded,
insufficient_evidence_reason and response envelope stay compatible. Older messages
may have terminal_outcome=null.

Use `terminal_outcome.outcome` for delivery. A factual answer is complete when
it is answered, coverage is complete and no required results remain pending.
Grounding is independent and requires `grounded=true` with citations.
A partial answer may have supported claims. Ordinary grounded prose without
a requirement graph can have `coverage=not_assessed`. Unknown original source
offsets remain null. Indexed chunk IDs, local offsets and hashes remain usable.
If a valid verifier response rejects all assertions for lack of support,
the outcome is `insufficient_evidence` with reason `unsupported_by_evidence`. This
includes a direct answer whose working steps pass but whose every answer segment is
rejected; checked working without an answer is not published.
Malformed and unavailable verification remain separate failures under
`verification_failed`. The legacy `insufficient_evidence_reason` can still
read `claim_verification_failed` in all three cases.

A supported quotation can answer a question about a particular document while
its wider applicability remains open. When `unresolved_applicability` affects a
requested rule, delivery stays partial even with supported citations.
`terminal_outcome.requested_scope.applicability_requested` distinguishes a
material warning from one outside the requested scope when present. Treat older
contradictory records conservatively.

Attempt counts describe the original verifier verdicts. A rejected publication
does not create a second verification attempt. The operator diagnostic summary
can include up to 12 `publication_rejections` with an assertion ID, reason,
binding and scope hashes, and whether a fresh rendering is eligible for review.
These records contain no rejected prose.

`metadata.lifecycle.all_llm_usage` contains observed LLM `calls`, `input_tokens`,
`output_tokens` and `complete` across planning, generation, retries and verification.
An unavailable count makes the corresponding total null and completeness false.
This measures usage only. Billing remains separate. Existing message-level token
fields retain their historical generation and auxiliary-work semantics.
`metadata.prompt_budget.provider_input_tokens` and `provider_output_tokens` describe
the last answer-generation attempt and stay null when a draft was reused.

Example: {"version":"answer.outcome.v1","outcome":"verification_failed",
"reason_code":"answer_draft_invalid","failure_stage":"draft_schema",
"requested_scope":{"requested_periods":[]},"coverage":"complete","retryable":true,
"next_action":"retry","supported_requirement_ids":["R1","R2"],
"unresolved_requirement_ids":[]}.

outcome: answered | partial | needs_input | insufficient_evidence |
unresolved_authority | verification_failed | timed_out. (`unresolved_authority` is kept in the
enum for saved messages and acceptance sets; since v64 an unresolved amendment is answered with
its stated limit and the `unresolved_authority` notice instead of ending the turn.)
failure_stage: retrieval | coverage | draft_schema | claim_verification | persistence
or null. next_action: retry | supply_input | review_source | contact_operator | none.
A successful HTTP response can carry a failed answer outcome. Schema/verifier
protocol failures differ from genuine absence of selected evidence. For a structured
draft with a mix of valid and invalid proof bindings, valid segments are verified and
published independently; rejected segments remain excluded and unresolved required
parts produce the ordinary partial outcome. If no segment is independently provable,
the answer is withheld. A response that ends with a detectable cut-off fragment is
also withheld rather than marked answered. Public supported claims never include a
rejected factual draft.

`MessageResponse.notices` carries structured user-facing limitations (`kind`, `text`,
`language`, optional `source`) independently of answer content. Test Lab displays the
text for immediate responses and persisted GET messages, deduplicating only identical
text; diagnostic `source` fields are not displayed as answer prose. Existing response
schemas, content, citations and terminal outcomes are unchanged. Comparison recovery
retains each explicit requirement period and exact proof checks; canonical scope is
shared losslessly inside the coverage request instead of copied per requirement.
Period-specific amounts must be grounded in the operative schedule. Publication
labels do not establish a table's period. A comparison uses separately verified
operands from the same project, index build and source metadata generation.
Each annual claim can cite its own evidence. A period-specific figure needs
a governing period in that evidence, even when the answer states the year separately. A derived difference must cite
the reviewed evidence for both operands. An explicit subtraction remains a
required deliverable if the planner returns only the two annual amount
requirements. Coverage verifies the operands and the calculation graph verifies
the subtraction. If the requested order cannot be validated, the service can
return both cited amounts with `partial` coverage and no signed equation.
An explicit request for the amount of a difference without direction uses
`absolute_difference` and displays a localized magnitude label. The same
operand, period, unit and citation checks apply. On the direct path, the user’s
requested direction controls the calculation. The order of two verified amounts
in a draft cannot turn an unsigned gap into a signed result. A plain comparison or a
negated request does not authorize a calculation.

Direct calculations can return individual cited steps in the existing answer and claims.
The answer text omits a step line when one published claim already shows all its numbers and sources; the step stays in `claims`.
A step relying on a named restatement of a supplied amount retains that claim and its citations as dependencies.
Verified subtotals can survive a failed dependent step. When a requested result is
missing, the response can be partial. A rejected claim explicitly marked relevant
prevents complete status. Independent supported claims remain visible.
A missing required rate never shifts later rates onto earlier bands. Prompt provenance
for this behavior is v48. Ordinary answers use only cited text segments internally. Reviewed list formatting is preserved. An independently
supported subtotal can be returned when a requested balance cannot be established.
A conditional balance is subject to the assumptions in the accompanying text.
Internal calculation instructions and verifier payloads remain private.
When a reviewed requirement includes both a numeric answer and a separate
textual obligation, both must appear in approved claims for complete coverage.
For numeric comparisons across assessment years, an indexed preceding page can
exclude a table continuation from the wrong year. Exact citation proof still
comes from the admitted source passages.

Authoritative recovery sends the planner original numbered evidence lines. A selector
retry can use structured line records with the same line numbers. A typed coverage
review sees the same evidence and exact normalized scope without search instructions
or query-route lists. Repeated authority records that differ only in retrieval hit
counts are sent once; every authority fact and the original diagnostics remain
available to the service. The response schema and deadlines are unchanged.

Each review check is validated against its own source selections. Missing or
invalid checks leave a requirement unresolved. An unusable optional partial
summary can be rebuilt from independently validated checks and exclusions.
When only some requested results survive, the regular response, SSE final
event and persisted message report partial coverage and cite only approved
claims. This includes requests with an unresolved table or page designation.
Recovery diagnostics record whether initial coverage was omitted, malformed or
rejected. They also distinguish skipped unchanged evidence from selector failure
and budget refusal. Validation details retain known requirement IDs, source
identities and line numbers. Schema error paths retain declared field names and
list indexes. The public initial assessment omits candidate drafts and unverified
quote bindings.

Message metadata.lifecycle uses the same timing/action schema on normal and deadline
paths. persistence_completed is separate from whether that snapshot includes
persistence timing. SSE done additionally includes terminal_outcome and lifecycle;
the persisted MessageResponse remains the source of durable content/claims/citations.
Only sanitized bounded schema paths, error categories and candidate counts are
retained for operator diagnosis; raw failed assertions and secrets are excluded.


Public metadata.answer_draft is a bounded diagnostic summary, not the AnswerDraft
generation payload. It never includes segments or their text; this also applies
when serializing earlier stored messages that contain draft payloads. No stored
row is rewritten by GET. Verified claims and citations provide approved references.
The existing non-null metadata dictionary contract is unchanged.

The typed insufficient_evidence_reason enum adds recovery_deadline_exceeded and
provider_timeout. timed_out notices use recovery_timeout, request_timeout or
provider_timeout consistently with the actual cutoff. A deterministic nonfactual
terminal skips semantic verification; any factual partial claim retains full
verification. Language resolution supplies the same EN/BN content to Regular,
SSE and persisted GET.


### Operator message diagnostics

`GET /api/v1/projects/{project_id}/conversations/{conversation_id}/messages/{message_id}/diagnostic`

Requires an operator session and Project access. The message must belong to the
requested Project and conversation. Reads are audited. Returns bounded summary
metadata and an optional full payload. Full payloads expire after seven days and
are returned as `null` when expired; summaries remain available.

```json
{"success":true,"data":{"message_id":"00000000-0000-0000-0000-000000000001","project_id":"00000000-0000-0000-0000-000000000002","summary":{"version":"message.diagnostic.v1"},"payload":null,"expires_at":null,"expired":false}}
```

For opt-in QA, send `X-APE-Diagnostic-Capture: full` on the existing Regular or SSE
message POST. This requires operator authorization and the existing CSRF policy.
Organization API keys cannot request capture. The public Message contract remains
compatible: `claims[].assertion_id` is optional and `metadata.execution` is additive.
Full diagnostic payloads and rejected assertion text do not appear in public
Regular/SSE/GET responses. Attempted and published verification counts appear
separately in message metadata.


Full diagnostic artifacts may include original/source and local/admitted offsets, optional
requirement origins and assigned scopes, partial limitations, and completed/interrupted attempts.
These private records remain subject to operator/project access and seven-day payload expiry;
public responses contain only the execution summary and verified claims/citations. The finer
terminal cause does not remove the existing insufficient_evidence_reason compatibility field.



Sections that described the Phase 2 assertion contract, blocker extensions, publication
correlation, bounded proof compatibility and partial calculation diagnostics covered the
retired repair, structured-draft and prose publication paths and were removed in v64.
The terminal outcome and diagnostics sections above remain the contract for
`terminal_outcome`, `execution` and operator diagnostics; any paragraph there that mentions
coverage review, planning or recovery describes behavior that is no longer produced.
