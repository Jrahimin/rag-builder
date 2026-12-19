"""RAG chat orchestration with split transaction boundaries."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from pathlib import Path
from typing import Any, cast

import structlog

from app.core.config import (
    ChatConfig,
    EvidenceGateMode,
    LLMConfig,
    ResponseMode,
    RetrievalConfig,
    WebSearchConfig,
)
from app.core.exceptions import ServiceUnavailableError
from app.models.conversation import Conversation
from app.models.message import Message, MessageRole
from app.modules.conversations import turn_resolution as turn_resolution_mod
from app.modules.conversations.answer_draft import (
    DirectDraft,
    parse_direct_draft,
    public_draft_diagnostics,
)
from app.modules.conversations.citation_snapshots import build_citation_snapshots
from app.modules.conversations.context_builder import (
    ContextBuilder,
    historical_scope_requested,
    reviewed_work_count,
)
from app.modules.conversations.current_authority import cited_authority_summary
from app.modules.conversations.execution_contracts import (
    EvidenceBundle,
    ExecutionResult,
    FinalizationResult,
    RequirementGraph,
    TurnIntent,
    VerifiedAnswerCheckpoint,
    assertion_from_claim,
    build_finalization,
    claim_counts,
    scope_limitations,
)
from app.modules.conversations.grounded_context import (
    assess_and_select_knowledge,
    reconstruct_reused_evidence,
    reused_evidence_decision,
    select_exact_recalled_knowledge,
)
from app.modules.conversations.grounding_service import (
    EvidenceDecision,
    GroundingResult,
    GroundingService,
)
from app.modules.conversations.notices import (
    Notice,
    insufficient_evidence_notice,
    scope_excludes_effective_modifier_notice,
    unresolved_authority_notice,
    verification_failed_notice,
    web_evidence_used_notice,
)
from app.modules.conversations.ports import (
    ContextChunk,
    ContextRetrievalResult,
    EvidenceUnit,
    PrecedingIdentityPort,
    RetrievalPort,
)
from app.modules.conversations.prompt_builder import (
    PromptBuilder,
    PromptHistoryMessage,
    resolve_response_language,
)
from app.modules.conversations.prompts.registry import (
    GROUNDED_PROMPT_VERSION,
    PromptTemplate,
    require_prompt_template,
)
from app.modules.conversations.schemas.message import (
    CitationSourceKind,
    InsufficientEvidenceReason,
    MessageSendRequest,
    SourceProvenance,
    SourceScope,
)
from app.modules.conversations.services.claim_entailment_service import ClaimEntailmentService
from app.modules.conversations.services.rewrite_retrieval import (
    citation_scopes_conflict,
    citations_have_exact_reuse_provenance,
    preceding_assistant,
    request_scope_conflicts,
    retained_rewrite_question,
    retrieve_rewrite_context,
    rewrite_citation_ids,
    rewrite_followup_mode,
    saved_evidence_scope,
    try_presentation_preflight,
    used_citation_items,
    used_citations_include_web,
)
from app.modules.conversations.services.web_evidence_review import (
    review_web_evidence,
    scoped_web_query,
)
from app.modules.conversations.terminal_outcome import (
    missing_input_questions,
    terminal_outcome,
    terminal_projection,
)
from app.modules.conversations.turn_resolution import (
    RESOLUTION_HISTORY_CHAR_BUDGET,
    RESOLUTION_HISTORY_MESSAGE_CAP,
    RESOLUTION_MAX_OUTPUT_TOKENS,
    RESOLUTION_TIMEOUT_SECONDS,
    CitationIdentity,
    FollowupMode,
    HistoryMessage,
    RequestFilters,
    RequestScope,
    TurnOutcome,
    TurnRelation,
    TurnResolutionInput,
    bound_resolution_history,
    comparison_requested,
    compliance_overview_requested,
    normalize_request_scope,
    requires_complex_execution_budget,
)
from app.modules.conversations.turn_resolver import (
    TurnResolver,
    bypass_resolution,
    correction_preflight,
)
from app.platform.domain.content_hash import content_hash
from app.platform.domain.language_detection import detect_language
from app.platform.domain.text_tokenization import tokenize
from app.platform.providers.contracts.embedding import BaseEmbeddingProvider
from app.platform.providers.contracts.llm import (
    BaseLLMProvider,
    ChatCompletionResult,
    ChatMessage,
    ChatUsage,
)
from app.platform.providers.contracts.web_search import (
    BaseWebSearchProvider,
    WebSearchEvidence,
)
from app.platform.providers.errors import ProviderError, ProviderTimeoutError
from app.platform.providers.prompt_budget import prompt_budget
from app.platform.providers.request_work import RequestWork

LOADED_RUNNER_SHA256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()

logger = structlog.get_logger(__name__)

type ShouldCancelFn = Callable[[], Awaitable[bool]]
type LLMProviderResolver = Callable[[Conversation], BaseLLMProvider]

_NOT_FOUND = {"message": "Conversation not found.", "code": "conversation_not_found"}
_DELETED = {"message": "Cannot modify a deleted conversation.", "code": "conversation_deleted"}
_WEB_QUERY_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "do",
    "does",
    "for",
    "from",
    "how",
    "i",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "that",
    "the",
    "this",
    "to",
    "what",
    "when",
    "where",
    "which",
    "who",
    "why",
    "with",
}


@dataclass(frozen=True, slots=True)
class _PreparedTurn:
    """Retrieved context and prompt messages ready for generation."""

    prompt_version: str
    template: PromptTemplate
    selected: list[ContextChunk]
    knowledge_selected: list[ContextChunk]
    chunks: list[ContextChunk]
    history: list[PromptHistoryMessage]
    messages: list[ChatMessage]
    temperature: float | None
    llm: BaseLLMProvider
    retrieval_ms: int
    evidence: EvidenceDecision
    retrieval_diagnostics: dict[str, Any]
    grounding: GroundingService
    source_provenance: SourceProvenance
    web_search_diagnostics: dict[str, Any]
    response_language: str
    web_fallback_used: bool = False
    non_knowledge_response: str | None = None
    clarification_response: str | None = None
    scope_current_authority: dict[str, Any] | None = None
    notices: tuple[Notice, ...] = ()
    turn_resolution: dict[str, Any] | None = None
    resolver_usage: ChatUsage | None = None
    resolver_latency_ms: int = 0
    evidence_scope: dict[str, Any] = field(default_factory=dict)
    originating_assistant_message_id: uuid.UUID | None = None
    response_policy: dict[str, Any] = field(default_factory=dict)
    publication_owner: uuid.UUID = field(default_factory=uuid.uuid4)
    publication_context: str | None = None

    execution_intent: TurnIntent | None = None
    intent: TurnIntent = field(init=False)
    requirements: RequirementGraph = field(init=False)
    bundles: tuple[EvidenceBundle, ...] = field(init=False)

    def __post_init__(self) -> None:
        scope = RequestScope.model_validate(
            self.retrieval_diagnostics.get("normalized_scope") or {}
        )
        object.__setattr__(
            self,
            "intent",
            self.execution_intent
            or TurnIntent.from_scope(
                scope,
                source_policy=str(
                    self.evidence_scope.get("effective_source_scope") or "project_default"
                ),
            ),
        )
        object.__setattr__(
            self,
            "requirements",
            RequirementGraph(),
        )
        object.__setattr__(
            self, "bundles", tuple(EvidenceBundle.from_chunk(c) for c in self.selected)
        )


class ExecutionCancelled(asyncio.CancelledError):
    """The transport disconnected while provider output was being buffered."""


class MessageExecutionRunner:
    """Production execution; caller owns history/config/authentication and transactions."""

    def __init__(
        self,
        project_id: uuid.UUID,
        retrieval: RetrievalPort,
        chat_config: ChatConfig,
        retrieval_config: RetrievalConfig,
        llm_config: LLMConfig,
        *,
        release_read_transaction: Callable[[], Awaitable[None]],
        embedder: BaseEmbeddingProvider | None = None,
        config_snapshot_id: uuid.UUID | None = None,
        config_provenance: dict[str, Any] | None = None,
        domain_instructions: str = "",
        prompt_profile: str = "default",
        web_search: BaseWebSearchProvider | None = None,
        web_search_config: WebSearchConfig | None = None,
        store_candidate_trace: bool | None = None,
        evidence_approach: str = "authoritative",
        translation_enabled: bool | None = None,
        work: RequestWork | None = None,
    ) -> None:
        self._verified_checkpoint: VerifiedAnswerCheckpoint | None = None
        self._approved_claims: list[dict[str, Any]] = []
        self._active_prepared: _PreparedTurn | None = None
        self._attempted_claims: list[dict[str, Any]] = []
        self._correction_attempts: list[dict[str, Any]] = []
        self._generation_content = ""
        self._work = work or RequestWork(project_id)
        self._evidence_approach = evidence_approach
        self._translation_enabled = translation_enabled
        self._release_read_transaction = release_read_transaction
        self._project_id = project_id
        self._retrieval = retrieval
        self._chat_config = chat_config
        self._retrieval_config = retrieval_config
        self._llm_config = llm_config
        self._config_snapshot_id = config_snapshot_id
        self._config_provenance = config_provenance or {}
        self._domain_instructions = domain_instructions
        self._prompt_profile = prompt_profile
        self._web_search = web_search
        self._web_search_config = web_search_config or WebSearchConfig()
        self._store_candidate_trace = (
            store_candidate_trace
            if store_candidate_trace is not None
            else chat_config.store_candidate_trace
        )
        self._context_builder = ContextBuilder(chat_config, evidence_approach=evidence_approach)
        self._prompt_builder = PromptBuilder()
        self._grounding = GroundingService(
            chat_config,
            embedder=self._work.wrap(embedder) if embedder is not None else None,
        )

    async def prepare(
        self,
        *,
        request: MessageSendRequest,
        current_message_id: uuid.UUID,
        initial_scope: RequestScope | None = None,
        generation_history: list[PromptHistoryMessage],
        resolver_source: list[HistoryMessage],
        citation_chunks: dict[uuid.UUID, list[Any]],
        assistant_metadata_by_id: dict[str, dict[str, Any]],
        previous_assistant_metadata: dict[str, Any],
        llm: BaseLLMProvider,
        temperature: float | None,
    ) -> _PreparedTurn:
        self._active_prepared = None
        self._verified_checkpoint = None
        self._approved_claims.clear()
        self._attempted_claims.clear()
        self._correction_attempts.clear()
        preparation_started = time.perf_counter()
        history_limit = self._chat_config.max_history_messages
        current_content = request.content
        non_knowledge_response = _non_knowledge_response(current_content)
        prompt_version = GROUNDED_PROMPT_VERSION
        template = require_prompt_template(
            prompt_version, evidence_approach=self._evidence_approach
        )
        request_filters = RequestFilters(
            document_id=request.document_id,
            metadata_filter=dict(request.metadata_filter or {}),
            as_of=request.as_of,
            source_scope=request.source_scope,
        )
        if request.preview_index_build_id is not None:
            pin_preview = getattr(self._retrieval, "pin_validated_preview", None)
            if not callable(pin_preview):
                raise ServiceUnavailableError(
                    message="Validated build preview is unavailable.",
                    code="preview_build_unavailable",
                )
            await pin_preview(request.preview_index_build_id)
        resolution_started = time.perf_counter()

        bounded_history, history_truncated = bound_resolution_history(
            resolver_source,
            max_messages=min(history_limit, RESOLUTION_HISTORY_MESSAGE_CAP),
            max_chars=RESOLUTION_HISTORY_CHAR_BUDGET,
        )
        reference_time = (
            initial_scope and initial_scope.current_reference_time
        ) or turn_resolution_mod.utc_reference_datetime()
        original = initial_scope or normalize_request_scope(
            current_content,
            reference_time=reference_time,
            request_filters=request_filters,
            project_defaults=self._domain_instructions,
            calendar_policy=self._chat_config.calendar_policy,
            include_inputs=True,
        )
        original = original.model_copy(
            update={
                "stipulated_facts": tuple(
                    fact.model_copy(update={"message_id": current_message_id})
                    if fact.field == "condition"
                    else fact
                    for fact in original.stipulated_facts
                )
            }
        )
        payload = TurnResolutionInput(
            current_message_id=current_message_id,
            current_message=current_content,
            history=bounded_history,
            history_truncated=history_truncated,
            citation_metadata=[
                citation for message in bounded_history for citation in message.citations
            ],
            request_filters=request_filters,
            reference_time=reference_time,
            domain_instructions=self._domain_instructions,
            original_scope=original,
            calendar_policy=self._chat_config.calendar_policy,
        )
        if not self._work.counts["execution_policy_frozen"]:
            self._work.configure_execution(
                self._chat_config.execution_policy,
                complex_question=requires_complex_execution_budget(original),
            )
        preflight = None
        if non_knowledge_response is not None:
            resolved = bypass_resolution(payload, reason="casual_turn")
        elif not bounded_history and not (
            request.as_of is None
            and historical_scope_requested(current_content, self._evidence_approach)
        ):
            resolved = bypass_resolution(payload, reason="no_usable_history")
        else:
            preflight = correction_preflight(payload) or try_presentation_preflight(
                payload,
                citations_by_message=citation_chunks,
            )
            if preflight is not None:
                resolved = preflight
            else:
                self._work.counts["resolver_calls"] += 1
                with self._work.stage("turn_resolution"):
                    resolved = await TurnResolver(
                        llm,
                        timeout_seconds=min(
                            RESOLUTION_TIMEOUT_SECONDS,
                            self._llm_config.request_timeout_seconds,
                        ),
                        max_output_tokens=min(
                            RESOLUTION_MAX_OUTPUT_TOKENS,
                            self._llm_max_tokens(),
                        ),
                    ).resolve(payload)

        normalized_scope = resolved.retrieval.normalized_scope
        corrected = (
            resolved.resolution.relation is TurnRelation.CORRECTION
            and resolved.resolution.outcome is TurnOutcome.RESOLVED
            and bool(resolved.resolution.active_bindings)
        )
        self._work.timings["resolution"] += round((time.perf_counter() - resolution_started) * 1000)
        intent = TurnIntent.from_scope(
            normalized_scope,
            source_policy=resolved.retrieval.effective_source_scope.value,
            comparison_requested=normalized_scope.task_kind == "comparison"
            or comparison_requested(normalized_scope.subject),
            overview_requested=compliance_overview_requested(normalized_scope.subject),
            calculation_requested=normalized_scope.task_kind == "calculation",
            applicability_requested=normalized_scope.eligibility_requested,
        )
        set_scope = getattr(self._retrieval, "set_request_scope", None)
        if callable(set_scope):
            set_scope(normalized_scope.model_dump(mode="json"))
        self._work.evidence_snapshot["normalized_scope"] = normalized_scope.model_dump(mode="json")
        diagnostics = {
            **resolved.diagnostics,
            "normalized_scope": normalized_scope.model_dump(mode="json"),
            "history_truncated": history_truncated,
        }
        clarification_response: str | None = (
            (
                "কোন তারিখ বা সময়কাল ব্যবহার করব?"
                if detect_language(current_content).primary_language == "bn"
                else "Which year or period should I use?"
            )
            if normalized_scope.period_ambiguous
            else None
        )
        if non_knowledge_response is None and resolved.resolution.outcome is TurnOutcome.CLARIFY:
            clarification_response = (
                resolved.resolution.clarification_question
                or resolved.resolution.reason
                or "I need a bit more detail to continue."
            )

        retrieval_query = resolved.retrieval.query
        followup_mode = FollowupMode.NOT_APPLICABLE
        can_exact = False
        reuse_failure: str | None = None
        used_prior_citations: list[dict[str, Any]] = []
        originating_assistant_id: str | None = None
        retrieval_started = time.perf_counter()
        if non_knowledge_response is not None or clarification_response is not None:
            status = (
                "skipped_non_knowledge_turn"
                if non_knowledge_response is not None
                else "skipped_clarification"
            )
            retrieval_result = ContextRetrievalResult(
                chunks=[],
                diagnostics={"status": status},
            )
        else:
            followup_mode = rewrite_followup_mode(
                current_content,
                resolved.resolution.outcome,
                resolved.resolution.relation,
                resolved.resolution.followup_mode,
            )
            retained_question = retained_rewrite_question(bounded_history, assistant_metadata_by_id)
            if followup_mode is FollowupMode.PRESENTATION_ONLY and retained_question is not None:
                # Evidence relevance is evaluated against the retained factual topic,
                # while generation still receives the current presentation request.
                retrieval_query = retained_question
                diagnostics["retained_factual_question"] = retained_question
            previous = preceding_assistant(bounded_history)
            previous_citations = (
                citation_chunks.get(previous.id, []) if previous is not None else []
            )
            used_prior_citations = (
                used_citation_items(previous.content, previous_citations)
                if previous is not None
                else []
            )
            originating_assistant_id = str(previous.id) if previous is not None else None
            # A resolved factual follow-up or correction about the same periods also
            # re-searches the passages the previous answer cited, under this turn's
            # query and filters, next to its own search.
            previous_periods = (
                (assistant_metadata_by_id.get(str(previous.id)) or {})
                .get("normalized_scope", {})
                .get("requested_periods")
                if previous is not None
                else None
            )
            carry_cited = (
                followup_mode is FollowupMode.NOT_APPLICABLE
                and resolved.resolution.outcome is TurnOutcome.RESOLVED
                and resolved.resolution.relation
                in {TurnRelation.FOLLOW_UP, TurnRelation.CORRECTION}
                and (
                    not normalized_scope.requested_periods
                    or _period_keys(normalized_scope.requested_periods)
                    == _period_keys(previous_periods or [])
                )
            )
            seeds = rewrite_citation_ids(
                current_content,
                resolved.resolution.outcome,
                resolved.resolution.relation,
                bounded_history,
                citation_chunks,
                mode=followup_mode,
            )
            carried_seeds = (
                rewrite_citation_ids(
                    current_content,
                    resolved.resolution.outcome,
                    resolved.resolution.relation,
                    bounded_history,
                    citation_chunks,
                    mode=FollowupMode.ADDS_FACTS,
                )
                if carry_cited
                else []
            )
            mixed_web = bool(
                previous is not None
                and used_citations_include_web(previous.content, previous_citations)
            )
            saved_scope = saved_evidence_scope(used_prior_citations)
            scope_conflict = request_scope_conflicts(
                request_filters, saved_scope
            ) or citation_scopes_conflict(used_prior_citations)
            mixed_blocks_indexed_reuse = mixed_web and (
                self._chat_config.response_mode is not ResponseMode.INDEXED_AND_WEB
                or resolved.retrieval.effective_source_scope is SourceScope.INDEXED_ONLY
            )
            provenance_ready = citations_have_exact_reuse_provenance(used_prior_citations)
            if preflight is not None and followup_mode is FollowupMode.PRESENTATION_ONLY:
                if mixed_blocks_indexed_reuse:
                    reuse_failure = "mixed_web"
                elif scope_conflict:
                    reuse_failure = "request_scope_changed"
                elif getattr(self._retrieval, "supports_exact_recall", False) is not True:
                    reuse_failure = "exact_recall_unsupported"
                elif seeds and not provenance_ready:
                    reuse_failure = "missing_provenance"
            if scope_conflict or mixed_web:
                carried_seeds = []
            can_exact = (
                preflight is not None
                and followup_mode is FollowupMode.PRESENTATION_ONLY
                and bool(seeds)
                and getattr(self._retrieval, "supports_exact_recall", False) is True
                and not scope_conflict
                and not mixed_blocks_indexed_reuse
                and provenance_ready
            )
            if seeds:
                self._work.counts["cited_recall_requests"] += 1
            retrieval_stage = "finding_cited_passages" if seeds else "finding_relevant_sources"
            with self._work.stage(retrieval_stage):
                retrieval_result = await retrieve_rewrite_context(
                    self._retrieval,
                    seeds=seeds,
                    mode=followup_mode,
                    prefer_exact=can_exact,
                    request={
                        "query": retrieval_query,
                        "top_k": self._retrieval_config.default_top_k,
                        "document_id": resolved.retrieval.document_id,
                        "metadata_filter": resolved.retrieval.metadata_filter or None,
                        "as_of": resolved.retrieval.as_of,
                    },
                )
            if carried_seeds and getattr(self._retrieval, "supports_cited_retrieval", False):
                with self._work.stage("finding_cited_passages"):
                    carried = await self._retrieval.retrieve(
                        query=retrieval_query,
                        top_k=self._retrieval_config.default_top_k,
                        document_id=resolved.retrieval.document_id,
                        metadata_filter=resolved.retrieval.metadata_filter or None,
                        as_of=resolved.retrieval.as_of,
                        cited_chunk_ids=carried_seeds,
                    )
                retrieval_result = _with_carried(retrieval_result, carried, carried_seeds)
        if reuse_failure:
            retrieval_result.diagnostics["presentation_reuse"] = {
                "status": "fallback",
                "reuse_failure_category": reuse_failure,
                "scope": "scoped_ranked_recall",
                "passage_count": 0,
                "originating_assistant_message_id": originating_assistant_id,
                "routing_origin": "deterministic",
                "new_coverage_review": False,
            }
        build_id = retrieval_result.diagnostics.get("index_build_id")
        if build_id:
            normalized_scope = normalized_scope.model_copy(
                update={"index_build_id": uuid.UUID(str(build_id))}
            )
            intent = intent.model_copy(update={"scope": normalized_scope})
            resolved = replace(
                resolved,
                retrieval=resolved.retrieval.model_copy(
                    update={"normalized_scope": normalized_scope}
                ),
            )
            diagnostics["normalized_scope"] = normalized_scope.model_dump(mode="json")
            self._work.evidence_snapshot["normalized_scope"] = diagnostics["normalized_scope"]
        chunks = retrieval_result.chunks
        retrieval_ms = int((time.perf_counter() - retrieval_started) * 1000)
        self._work.timings["initial_retrieval"] += retrieval_ms
        partial_answer: dict[str, Any] | None = None
        coverage_started = time.perf_counter()
        # These stages run sequentially. Their configured budgets must add up:
        # taking the maximum let local recovery consume the web review allowance
        # and misreported local deadline exhaustion as a web provider outage.
        evidence_deadline = self._work.recovery_deadline
        retrieval_result.diagnostics["normalized_scope"] = diagnostics.get("normalized_scope", {})
        scope_current_authority = _scope_current_authority_status(
            request,
            retrieval_result.diagnostics,
            document_id=resolved.retrieval.document_id,
        )
        query_embedder = getattr(self._retrieval, "query_embedder", None)
        grounding = GroundingService(
            self._chat_config,
            embedder=query_embedder or self._grounding._embedder,
            entailment=ClaimEntailmentService(llm),
        )
        rerank_status = str(retrieval_result.diagnostics.get("rerank_status") or "") or None
        expansion_records = list(
            retrieval_result.diagnostics.get("modifies_expansion_records") or []
        )
        self._work.evidence_snapshot["modifies_expansion_records"] = expansion_records
        context_builder = ContextBuilder(
            self._chat_config,
            evidence_approach=self._evidence_approach,
            question=retrieval_query,
        )
        presentation_reused = False
        presentation_only = followup_mode is FollowupMode.PRESENTATION_ONLY
        knowledge_selected: list[ContextChunk] = []
        evidence = EvidenceDecision(sufficient=False)
        authority_date = (resolved.retrieval.as_of or payload.reference_time).date()
        if can_exact:
            self._work.counts["source_version_checks"] += 1
            with self._work.stage("checking_source_versions"):
                units, reuse_diag = reconstruct_reused_evidence(
                    chunks=chunks,
                    citations=used_prior_citations,
                    expansion_records=expansion_records,
                    context_builder=context_builder,
                    current_configuration_hash=str(
                        retrieval_result.diagnostics.get("configuration_hash") or ""
                    )
                    or None,
                    current_config_snapshot_id=self._config_snapshot_id,
                    reference_date=authority_date,
                )
            if units:
                presentation_reused = True
                knowledge_selected = list[ContextChunk](units)
                evidence = reused_evidence_decision(units)
                retrieval_result.diagnostics["presentation_reuse"] = {
                    **reuse_diag,
                    "status": "reused",
                    "scope": "current_exact_citations",
                    "passage_count": len(units),
                    "originating_assistant_message_id": originating_assistant_id,
                    "routing_origin": "deterministic",
                    "new_coverage_review": False,
                }
                retrieval_result.diagnostics["knowledge_repair"] = {
                    "status": "not_needed",
                    "reason": "presentation_only_reuses_active_cited_evidence",
                    "scope": "current_recalled_passages",
                }
            else:
                with self._work.stage("finding_cited_passages"):
                    fallback = await retrieve_rewrite_context(
                        self._retrieval,
                        seeds=rewrite_citation_ids(
                            current_content,
                            resolved.resolution.outcome,
                            resolved.resolution.relation,
                            bounded_history,
                            citation_chunks,
                            mode=followup_mode,
                        ),
                        mode=followup_mode,
                        prefer_exact=False,
                        request={
                            "query": retrieval_query,
                            "top_k": self._retrieval_config.default_top_k,
                            "document_id": resolved.retrieval.document_id,
                            "metadata_filter": resolved.retrieval.metadata_filter or None,
                            "as_of": resolved.retrieval.as_of,
                        },
                    )
                fallback.diagnostics["presentation_reuse"] = {
                    **reuse_diag,
                    "status": "fallback",
                    "scope": "scoped_ranked_recall",
                    "passage_count": 0,
                    "originating_assistant_message_id": originating_assistant_id,
                    "routing_origin": "deterministic",
                    "new_coverage_review": False,
                }
                retrieval_result = fallback
                chunks = retrieval_result.chunks
                expansion_records = list(
                    retrieval_result.diagnostics.get("modifies_expansion_records") or []
                )
                rerank_status = str(retrieval_result.diagnostics.get("rerank_status") or "") or None
        unresolved_authority_obligation = False
        if not presentation_reused:
            self._work.counts["source_version_checks"] += 1
            with self._work.stage("checking_source_versions"):
                evidence, knowledge_selected = await assess_and_select_knowledge(
                    grounding=grounding,
                    context_builder=context_builder,
                    chat_config=self._chat_config,
                    question=retrieval_query,
                    chunks=chunks,
                    rerank_status=rerank_status,
                    retrieval_config=self._retrieval_config,
                    expansion_records=expansion_records,
                    reference_date=authority_date,
                    direct_scope=normalized_scope,
                    neighbors=cast(PrecedingIdentityPort, self._retrieval)
                    if getattr(self._retrieval, "supports_preceding_ids", False) is True
                    else None,
                    neighbor_filters={
                        "query": retrieval_query,
                        "document_id": resolved.retrieval.document_id,
                        "metadata_filter": resolved.retrieval.metadata_filter or None,
                        "as_of": resolved.retrieval.as_of,
                    },
                    snapshot=retrieval_result.diagnostics,
                )
            if evidence.sufficient:
                originals = {c.chunk_id for c in chunks}
                chunks = [*chunks, *(c for c in knowledge_selected if c.chunk_id not in originals)]
            rewrite_recall = retrieval_result.diagnostics.get("rewrite_recall")
            if (
                presentation_only
                and isinstance(rewrite_recall, dict)
                and rewrite_recall.get("status") == "cited_passages"
                and rewrite_recall.get("missing_seed_count") == 0
            ):
                recalled = select_exact_recalled_knowledge(
                    context_builder=context_builder,
                    chunks=chunks,
                    expansion_records=expansion_records,
                    reference_date=authority_date,
                )
                if recalled:
                    knowledge_selected = recalled
                    evidence = replace(
                        evidence,
                        sufficient=True,
                        reason=None,
                        winning_chunk_id=knowledge_selected[0].chunk_id,
                    )
                    retrieval_result.diagnostics.setdefault(
                        "knowledge_repair",
                        {
                            "status": "not_needed",
                            "reason": "presentation_only_reuses_active_cited_evidence",
                            "scope": "current_recalled_passages",
                        },
                    )
            sealed_empty = retrieval_result.diagnostics.get("indexed_corpus_empty") is True
            missing_amendments = [
                f"Governing amendment for {target}"
                for target in sorted(
                    known_dependency_targets(retrieval_result.diagnostics, self._project_id)
                )
                if mentions_target(retrieval_query, target)
                and grounding.blocks_generation(evidence)
            ]
            if sealed_empty or missing_amendments:
                retrieval_result.diagnostics["knowledge_repair"] = {
                    "status": "coverage_incomplete",
                    "stop_reason": "known_corpus_gap",
                    "coverage": {
                        "complete": False,
                        "missing": missing_amendments or ["The pinned indexed corpus is empty"],
                    },
                }
            unresolved_authority_obligation = intent.applicability_requested or bool(
                expansion_records
            )
        retrieval_ms = int((time.perf_counter() - retrieval_started) * 1000)
        self._work.timings["coverage_and_recovery"] += round(
            (time.perf_counter() - coverage_started) * 1000
        )
        prompt_history = _prompt_history_for_generation(
            outcome=resolved.resolution.outcome,
            relation=resolved.resolution.relation,
            bounded=bounded_history,
            full=generation_history,
        )

        mode = self._chat_config.response_mode
        web_diagnostics: dict[str, Any] = {
            "status": "not_requested",
            "fallback_used": False,
        }
        web_chunks: list[ContextChunk] = []
        web_review_usage: ChatUsage | None = None
        scoped_request = bool(resolved.retrieval.suppress_web)
        web_policy_requested = (
            non_knowledge_response is None
            and clarification_response is None
            and scope_current_authority is None
            and (
                mode is ResponseMode.INDEXED_AND_WEB
                or (mode is ResponseMode.INDEXED_THEN_WEB and grounding.blocks_generation(evidence))
            )
        )
        repair_diagnostics = retrieval_result.diagnostics.get("knowledge_repair") or {}
        web_requested = web_policy_requested
        await self._release_read_transaction()
        if web_policy_requested and scoped_request:
            web_diagnostics = {
                "status": "suppressed_scoped_request",
                "fallback_used": False,
            }
        elif (
            web_policy_requested
            and (not chunks or repair_diagnostics.get("stop_reason") == "known_corpus_gap")
            and unresolved_authority_obligation
        ):
            # Web snippet relevance cannot establish commencement, amendment
            # precedence or all dependencies of a governed calculation. Until
            # web evidence supports that contract, never bypass a failed review.
            web_diagnostics = {
                "status": "suppressed_unresolved_authority",
                "fallback_used": False,
            }
        elif web_requested and self._web_search is None:
            web_diagnostics = {
                "status": "provider_unavailable",
                "fallback_used": False,
                "error_code": "web_search_not_configured",
            }
        elif web_requested:
            try:
                web_search = self._web_search
                if web_search is None:  # Defensive: the branch above handles normal composition.
                    raise ProviderError(
                        "Web search provider is unavailable",
                        provider_name="web_search",
                    )
                web_query = scoped_web_query(
                    retrieval_query,
                    self._domain_instructions,
                    (resolved.retrieval.as_of or payload.reference_time).date(),
                )
                search_budget = min(
                    self._web_search_config.request_timeout_seconds,
                    evidence_deadline - time.perf_counter(),
                )
                if search_budget <= 0:
                    raise TimeoutError
                with self._work.stage("web_search"):
                    async with asyncio.timeout(search_budget):
                        web_result = await web_search.search(
                            web_query,
                            max_results=self._web_search_config.max_results,
                        )
                accepted_evidence, acceptance = _accepted_web_evidence(
                    retrieval_query,
                    web_result.evidence,
                )
                with self._work.stage("web_evidence_review"):
                    scope_review: dict[str, object]
                    review_budget = min(20.0, evidence_deadline - time.perf_counter())
                    if review_budget <= 0:
                        accepted_evidence = []
                        scope_review = {"status": "review_timeout"}
                    else:
                        (
                            accepted_evidence,
                            scope_review,
                            web_review_usage,
                        ) = await review_web_evidence(
                            llm=llm,
                            query=retrieval_query,
                            evidence=accepted_evidence,
                            domain_instructions=self._domain_instructions,
                            reference_date=(
                                resolved.retrieval.as_of or payload.reference_time
                            ).date(),
                            timeout_seconds=review_budget,
                            canonical_scope=normalized_scope.model_dump(mode="json"),
                        )
                web_chunks = _web_context_chunks(accepted_evidence, web_result.provider)
                discovered_source_count = (
                    len(web_result.discovered_sources)
                    or _optional_int(web_result.diagnostics.get("source_count"))
                    or len(web_result.evidence)
                )
                if discovered_source_count == 0:
                    terminal_status = "no_sources"
                elif not web_result.evidence:
                    terminal_status = "sources_found_no_extractable_evidence"
                elif web_chunks:
                    terminal_status = "evidence_accepted"
                elif scope_review.get("status") in {
                    "review_timeout",
                    "review_provider_failed",
                    "review_invalid_response",
                    "review_incomplete",
                    "invalid_proof",
                }:
                    terminal_status = str(scope_review["status"])
                else:
                    terminal_status = "evidence_extracted_irrelevant"
                web_diagnostics = {
                    **web_result.diagnostics,
                    "status": terminal_status,
                    "provider": web_result.provider,
                    "model": web_result.model,
                    "provider_version": web_result.provider_version,
                    "discovered_source_count": discovered_source_count,
                    "extractable_evidence_count": len(web_result.evidence),
                    "acceptance": acceptance,
                    "scope_review": scope_review,
                    "fallback_used": (mode is ResponseMode.INDEXED_THEN_WEB and bool(web_chunks)),
                }
            except TimeoutError:
                web_diagnostics = {
                    "status": "search_timeout",
                    "fallback_used": False,
                    "retryable": True,
                }
            except ProviderError as exc:
                web_diagnostics = {
                    "status": "failed",
                    "fallback_used": False,
                    "provider": exc.provider_name,
                    "error_code": exc.code,
                    "retryable": exc.retryable,
                }

        knowledge_usable = not grounding.blocks_generation(evidence)
        indexed_policy = {
            "sufficient": evidence.sufficient,
            "blocks_generation": not knowledge_usable,
            "reason": evidence.reason.value if evidence.reason is not None else None,
            "knowledge_usable": knowledge_usable,
        }
        if non_knowledge_response is not None or clarification_response is not None:
            selected: list[ContextChunk] = []
        elif mode is ResponseMode.INDEXED_ONLY:
            selected = knowledge_selected if knowledge_usable else []
        elif mode is ResponseMode.INDEXED_THEN_WEB:
            selected = knowledge_selected if knowledge_usable else web_chunks
        else:
            selected = _balanced_evidence(
                knowledge_selected if knowledge_usable else [],
                web_chunks,
                self._context_builder,
                self._chat_config,
            )

        source_provenance = _source_provenance(selected)
        web_fallback_used = bool(
            mode is ResponseMode.INDEXED_THEN_WEB
            and not knowledge_usable
            and source_provenance is SourceProvenance.WEB
        )
        web_only_answer = source_provenance is SourceProvenance.WEB
        web_diagnostics["fallback_used"] = web_fallback_used
        response_language = resolve_response_language(current_content, prompt_history)
        if web_only_answer and intent.overview_requested:
            # Search admission proves relevant cited passages, not that every
            # requested obligation or exception was located.
            partial_answer = _web_overview_partial_answer(response_language)
            retrieval_result.diagnostics["answerable_scope"] = {
                "complete": False,
                "partial": True,
                "unresolved_facets": partial_answer["pending"],
                "missing_inputs": [],
                "supported_requirement_ids": [],
            }

        if corrected:
            prompt_history = []
        with self._work.stage("preparing_answer"):
            context_block = self._prompt_builder.format_context(selected)
            messages = self._prompt_builder.build(
                context_block=context_block,
                template=template,
                context_chunks=selected,
                history=prompt_history,
                user_question=retrieval_query if corrected else current_content,
                domain_instructions=self._domain_instructions,
                prompt_profile=self._prompt_profile,
                interpretation=None if corrected else resolved.interpretation,
                reference_date=(resolved.retrieval.as_of or payload.reference_time).date(),
                partial_answer=partial_answer if knowledge_usable or web_only_answer else None,
                response_language=response_language,
                presentation_only=presentation_only,
            )
        budget = prompt_budget(
            messages,
            model=llm.model_name,
            capacity=self._llm_config.model_context_windows.get(
                llm.model_name, self._llm_config.context_window_tokens
            ),
            reserved_output=self._llm_max_tokens(),
            evidence_text=context_block,
        )
        if not budget["within_budget"] and evidence.sufficient:
            # Preserve the exact admitted proof. Silently truncating it could drop a tax dependency.
            # An earlier refusal already names its cause; do not replace that cause.
            evidence = replace(
                evidence,
                sufficient=False,
                reason=InsufficientEvidenceReason.CONTEXT_SELECTION_EMPTY,
            )
        retrieval_result.diagnostics["prompt_budget"] = budget
        question_language = response_language
        notices: list[Notice] = []
        unresolved_chunks = [
            str(chunk.chunk_id)
            for chunk in knowledge_selected
            if chunk.metadata.get("authority_status") == "unresolved"
        ]
        if unresolved_chunks:
            notices.append(
                unresolved_authority_notice(language=question_language, chunk_ids=unresolved_chunks)
            )
        if scope_current_authority is not None:
            effective_modifiers = _effective_scope_modifier_records(
                retrieval_result.diagnostics.get("modifies_expansion_records") or []
            )
            notices.append(
                scope_excludes_effective_modifier_notice(
                    language=question_language,
                    modifier_records=effective_modifiers,
                )
            )
        if web_fallback_used:
            notices.append(web_evidence_used_notice(language=question_language))

        self._work.timings["preparation"] = round(
            (time.perf_counter() - preparation_started) * 1000
        )
        prepared = _PreparedTurn(
            execution_intent=intent,
            prompt_version=prompt_version,
            template=template,
            selected=selected,
            knowledge_selected=knowledge_selected,
            chunks=chunks,
            history=prompt_history,
            messages=messages,
            temperature=temperature,
            llm=llm,
            retrieval_ms=retrieval_ms,
            evidence=evidence,
            retrieval_diagnostics=retrieval_result.diagnostics,
            grounding=grounding,
            source_provenance=source_provenance,
            web_search_diagnostics=web_diagnostics,
            response_language=response_language,
            web_fallback_used=web_fallback_used,
            non_knowledge_response=non_knowledge_response,
            clarification_response=clarification_response,
            scope_current_authority=scope_current_authority,
            notices=tuple(notices),
            turn_resolution=diagnostics,
            resolver_usage=_combined_auxiliary_usage(
                resolved.usage or ChatUsage(None, None) if resolved.attempted else None,
                web_review_usage,
            ),
            resolver_latency_ms=resolved.latency_ms,
            evidence_scope={
                "document_id": resolved.retrieval.document_id,
                "metadata_filter": dict(resolved.retrieval.metadata_filter or {}),
                "as_of": (
                    resolved.retrieval.as_of.isoformat() if resolved.retrieval.as_of else None
                ),
                "snapshot_origin": (
                    resolved.snapshot.origin.value if resolved.snapshot.origin is not None else None
                ),
                "requested_source_scope": resolved.retrieval.requested_source_scope.value,
                "effective_source_scope": resolved.retrieval.effective_source_scope.value,
                "source_scope_origin": resolved.retrieval.source_scope_origin,
                "source_scope_reason": resolved.retrieval.source_scope_reason,
            },
            originating_assistant_message_id=_optional_uuid_or_none(originating_assistant_id),
            response_policy=_assemble_response_policy(
                mode=mode,
                gate_mode=self._chat_config.evidence_gate_mode,
                indexed_policy=indexed_policy,
                partial_answer=partial_answer if knowledge_usable or web_only_answer else None,
                repair=(
                    None
                    if web_only_answer
                    else retrieval_result.diagnostics.get("knowledge_repair")
                ),
                answerable_scope=retrieval_result.diagnostics.get("answerable_scope"),
                web=web_diagnostics,
                web_requested=web_requested,
                scoped_request=scoped_request,
                unresolved_authority=bool(unresolved_chunks),
                scope_current_authority=scope_current_authority is not None,
            ),
        )
        self._active_prepared = prepared
        return prepared

    def deadline_result(
        self, request: MessageSendRequest, *, reason: str, failure_phase: str | None = None
    ) -> ExecutionResult:
        if self._verified_checkpoint is not None:
            saved = self._verified_checkpoint.restore(
                self._active_prepared.intent.scope if self._active_prepared else None
            )
            if saved.finalization.terminal.outcome == "answered":
                return replace(
                    saved,
                    metadata={
                        **saved.metadata,
                        "lifecycle": self._work.snapshot(),
                        "verified_checkpoint": self._verified_checkpoint.payload_hash,
                    },
                )
            diagnostic = {
                **saved.metadata,
                "failure_stage": failure_phase or "claim_verification",
                "lifecycle": self._work.snapshot(),
            }
            outcome = terminal_outcome(
                reason=reason,
                supported_claims=len(saved.claims),
                partial=True,
                missing_inputs=missing_input_questions(diagnostic),
                diagnostics=diagnostic,
                coverage="partial",
            )
            finalization = saved.finalization.model_copy(
                update={
                    "terminal": outcome,
                    "fatal_event": {"stage": failure_phase, "reason": reason},
                    # Publication remains the immutable checkpoint. Diagnostics
                    # also retain work completed or interrupted after capture.
                    "rejected_attempts": [
                        assertion
                        for i, claim in enumerate(self._attempted_claims)
                        if (
                            assertion := assertion_from_claim(
                                claim, i, list(saved.finalization.evidence)
                            )
                        ).verdict
                        != "supported"
                        or (assertion.id, assertion.text)
                        not in {
                            (item.id, item.text) for item in saved.finalization.verified_assertions
                        }
                    ],
                    "correction_attempts": [dict(item) for item in self._correction_attempts],
                    "limitations": [
                        *saved.finalization.limitations,
                        {"kind": "unfinished_verification", "reason": reason},
                    ],
                }
            )
            return replace(
                saved,
                finish_reason=outcome.reason_code,
                insufficient_evidence_reason=None,
                finalization=finalization,
                metadata={
                    **diagnostic,
                    "terminal_outcome": outcome.model_dump(mode="json"),
                    "execution": finalization.public_projection(),
                    "operator_diagnostic": finalization.model_dump(mode="json"),
                    "verified_checkpoint": self._verified_checkpoint.payload_hash,
                },
            )
        snapshot = self._work.evidence_snapshot
        phases = [
            span["name"]
            for span in self._work.snapshot()["spans"]["items"]
            if span.get("outcome") in {"cancelled", "failed"}
        ]
        phase = failure_phase or (phases[-1] if phases else None) or "coverage"
        outcome = terminal_outcome(
            reason=reason,
            supported_claims=0,
            partial=False,
            missing_inputs=missing_input_questions(snapshot),
            diagnostics={**snapshot, "failure_stage": phase},
            coverage="incomplete",
        )
        scope = RequestScope.model_validate(
            snapshot.get("normalized_scope")
            or normalize_request_scope(
                request.content,
                request_filters=RequestFilters(
                    document_id=request.document_id,
                    metadata_filter=request.metadata_filter,
                    as_of=request.as_of,
                    source_scope=request.source_scope,
                ),
            ).model_dump(mode="json")
        )
        finalization = FinalizationResult(
            intent=self._active_prepared.intent
            if self._active_prepared
            else TurnIntent.from_scope(scope),
            requirements=RequirementGraph(),
            evidence=list(self._active_prepared.bundles) if self._active_prepared else [],
            verified_assertions=[],
            limitations=scope_limitations(self._active_prepared.response_policy)
            if self._active_prepared
            else [],
            rejected_attempts=[
                assertion_from_claim(
                    c, i, list(self._active_prepared.bundles) if self._active_prepared else []
                )
                for i, c in enumerate(self._attempted_claims)
            ],
            correction_attempts=list(self._correction_attempts),
            publication_rejections=self._active_prepared.retrieval_diagnostics.get(
                "publication_rejections", []
            )
            if self._active_prepared
            else [],
            terminal=outcome,
            fatal_event={"stage": outcome.failure_stage, "reason": reason},
            recovery_stop=(snapshot.get("knowledge_repair") or {}).get("stop_reason"),
        )
        language = resolve_response_language(request.content, [])
        content, finish, legacy, notices = terminal_projection(
            outcome,
            language=language,
            content="",
            finish_reason=reason,
            legacy_reason=reason,
            notices=list(snapshot.get("notices") or []),
            missing_inputs=missing_input_questions(snapshot),
        )
        metadata = {
            **snapshot,
            "terminal_outcome": outcome.model_dump(mode="json"),
            "execution": finalization.public_projection(),
            "operator_diagnostic": finalization.model_dump(mode="json"),
            "notices": notices,
            "evidence_summary": {"coverage": "incomplete", "claim_verification": "unverified"},
            "web_search": (
                self._active_prepared.web_search_diagnostics
                if self._active_prepared
                else snapshot.get("web_search")
                or {
                    "status": "not_attempted",
                    "fallback_used": False,
                }
            ),
            "response_policy": (
                self._active_prepared.response_policy
                if self._active_prepared
                else snapshot.get("response_policy")
                or {
                    "answerable_scope": {"complete": False, "partial": False},
                }
            ),
        }
        return ExecutionResult(
            content=content,
            finish_reason=finish,
            input_tokens=None,
            output_tokens=None,
            prompt_version="deadline.terminal.v1",
            provider=self._llm_config.backend.value,
            model=self._llm_config.model,
            metadata=metadata,
            citations=[],
            claims=[],
            grounded=False,
            insufficient_evidence_reason=legacy,
            finalization=finalization,
        )

    async def generate(
        self,
        prepared: _PreparedTurn,
        *,
        streamed: bool = False,
        should_cancel: Callable[[], Awaitable[bool]] | None = None,
    ) -> ChatCompletionResult:
        self._generation_content = ""
        self._work.complete_stage("coverage")
        with self._work.stage("answer_generation"):
            contract = DirectDraft.contract()
            if streamed:
                upstream = prepared.llm.stream(
                    prepared.messages,
                    temperature=prepared.temperature,
                    max_tokens=self._llm_max_tokens(),
                    output_contract=contract,
                )
                usage = ChatUsage(None, None)
                finish = None
                try:
                    async for chunk in upstream:
                        if should_cancel is not None and await should_cancel():
                            raise ExecutionCancelled()
                        self._generation_content += chunk.delta
                        finish = chunk.finish_reason or finish
                        if chunk.usage is not None:
                            usage = chunk.usage
                finally:
                    await upstream.aclose()
                return ChatCompletionResult(
                    content=self._generation_content,
                    provider=prepared.llm.provider_name,
                    model=prepared.llm.model_name,
                    finish_reason=finish,
                    usage=usage,
                    provider_version=prepared.llm.provider_version,
                )
            return await prepared.llm.generate_structured(
                prepared.messages,
                temperature=prepared.temperature,
                max_tokens=self._llm_max_tokens(),
                output_contract=contract,
            )

    async def _verify_claims(
        self, prepared: _PreparedTurn, chunks: list[ContextChunk]
    ) -> GroundingResult:
        kwargs: dict[str, Any] = {}
        kwargs["canonical_scope"] = prepared.intent.scope.model_dump(mode="json")
        context = _publication_context(prepared)
        if prepared.publication_context is None:
            object.__setattr__(prepared, "publication_context", context)
        kwargs["publication_context"] = context
        kwargs["direct_draft"] = prepared.retrieval_diagnostics["answer_draft"]
        kwargs["user_input"] = prepared.messages[-1].content
        attempt = {
            "kind": "verification",
            "status": "started",
            "index": len(self._correction_attempts),
        }
        self._correction_attempts.append(attempt)
        try:
            result = await prepared.grounding.map_claims(chunks, **kwargs)
        except (TimeoutError, ProviderTimeoutError, asyncio.CancelledError):
            attempt["status"] = "timed_out"
            rows = kwargs["direct_draft"].get("segments") or []
            self._attempted_claims.extend(
                {
                    "text": row["text"],
                    "assertion_id": row.get("assertion_id"),
                    "requirement_ids": row.get("requirement_ids", []),
                    "proof_ids": row.get("proof_ids", []),
                    "verification": "unverified",
                    "verification_reason": "verification_interrupted",
                }
                for row in rows
            )
            raise
        attempt["status"] = "completed"
        # Free-form verifier explanations belong only to private attempted claims.
        details = kwargs.get("direct_draft", {}).pop("rejection_details", {})
        for claim in result.claims:
            attempt_claim = dict(claim)
            if detail := details.get(claim.get("assertion_id")):
                attempt_claim["verification_detail"] = detail
            self._attempted_claims.append(attempt_claim)
        return result

    async def finalize(
        self,
        *,
        prepared: _PreparedTurn,
        content: str,
        finish_reason: str | None,
        input_tokens: int | None,
        output_tokens: int | None,
        provider: str,
        model: str,
        generation_ms: int,
        total_ms: int,
        user_content_for_title: str,
        streamed: bool,
        input_tokens_logged: int | None,
        output_tokens_logged: int | None,
        insufficient_reason: object | None = None,
        generation_ran: bool = False,
        non_knowledge_turn: bool = False,
        clarification_turn: bool = False,
    ) -> ExecutionResult:
        notices = list(prepared.notices)
        draft = (
            parse_direct_draft(content, prepared.selected, finish_reason=finish_reason)
            if generation_ran
            else None
        )
        self._work.complete_stage("generation")
        if draft is not None:
            content, draft_metadata = draft
            prepared.retrieval_diagnostics["answer_draft"] = draft_metadata
        verification_started = time.perf_counter()
        reason_value = str(insufficient_reason) if insufficient_reason is not None else None
        if draft is not None and draft[1].get("status") == "failed_verification":
            reason_value = str(InsufficientEvidenceReason.CLAIM_VERIFICATION_FAILED)
            prepared.retrieval_diagnostics["rejected_draft"] = {
                "candidate_count": len(draft[1].get("segments") or []),
                "failed_count": len(draft[1].get("segments") or []),
                "failure_reason_count": 1,
                "reasons": [draft[1].get("reason") or "draft_verification_not_completed"],
            }
        attempted_claims = self._attempted_claims
        verification_repair: dict[str, Any] | None = None
        publication = _publication_fulfillment(prepared, [])
        if (
            clarification_turn
            or non_knowledge_turn
            or not generation_ran
            or reason_value is not None
        ):
            grounding = GroundingResult(
                claims=[],
                grounded=None if clarification_turn else False,
                citation_coverage=0.0,
                claims_status="not_applicable",
            )
        else:
            with self._work.stage("claim_verification"):
                grounding = await self._verify_claims(prepared, prepared.selected)
            content, approved, publication = _select_publication(prepared, grounding.claims)
            if approved:
                grounding = replace(grounding, claims=approved, grounded=True)
            else:
                # Steps without a published answer are not an answer. The rejected items
                # alone decide the cause: a checked rejection is not an internal failure.
                grounding = replace(
                    grounding,
                    claims=[c for c in grounding.claims if not c.get("grounded")],
                    grounded=False,
                )
            self._work.complete_stage("verification")
            if grounding.grounded is False and reason_value is None:
                failed_claims = [
                    claim for claim in grounding.claims if claim.get("verification") != "supported"
                ]
                failed_reasons = sorted(
                    {
                        str(claim.get("verification_reason") or claim.get("verification"))
                        for claim in failed_claims
                    }
                )
                if failed_claims:
                    prepared.retrieval_diagnostics["rejected_draft"] = {
                        "candidate_count": len(grounding.claims),
                        "failed_count": len(failed_claims),
                        "failure_reason_count": len(failed_reasons),
                        "reasons": failed_reasons[:12],
                        "failed_dimensions": sorted(
                            {
                                str(item["dimension"])
                                for claim in failed_claims
                                for item in (claim.get("verifier_failures") or [])
                                if item.get("dimension")
                            }
                        ),
                        "verification_methods": sorted(
                            {
                                str(claim["verification_method"])
                                for claim in failed_claims
                                if claim.get("verification_method")
                            }
                        ),
                    }
                    if any(item.startswith("verifier_") for item in failed_reasons):
                        prepared.retrieval_diagnostics["verification_failure"] = next(
                            item for item in failed_reasons if item.startswith("verifier_")
                        )
                    elif all(
                        claim.get("verification") == "unsupported"
                        or claim.get("verification_reason")
                        in {
                            "unrelated_or_insufficient_evidence",
                            "irrelevant_claim",
                            "insufficient_claim_support",
                            "duration_not_in_evidence",
                            "unverified_amount",
                            "duration_mismatch",
                        }
                        for claim in failed_claims
                    ):
                        prepared.retrieval_diagnostics["verification_failure"] = (
                            "unsupported_by_evidence"
                        )
                    content = "The generated answer could not be verified."
                    reason_value = InsufficientEvidenceReason.CLAIM_VERIFICATION_FAILED.value
                    verification_repair = {
                        "status": "withheld_unverified_answer",
                        "failed_claim_reasons": failed_reasons,
                    }
            if reason_value is not None:
                grounding = type(grounding)(
                    claims=[], grounded=False, citation_coverage=0.0, claims_status="not_applicable"
                )
        verification_ms = round((time.perf_counter() - verification_started) * 1000)
        self._work.timings["generation"] = generation_ms
        total_ms += verification_ms
        if not grounding.grounded:
            publication = _publication_fulfillment(prepared, [])
        metadata = self._build_metadata(
            retrieval_ms=prepared.retrieval_ms,
            generation_ms=generation_ms,
            total_ms=total_ms,
            retrieved_count=len(prepared.chunks),
            selected_count=len(prepared.selected),
            retrieval_diagnostics=prepared.retrieval_diagnostics,
            selected_chunks=prepared.selected,
        )
        if verification_repair is not None:
            metadata["verification_repair"] = verification_repair
        counts = claim_counts(grounding.claims)
        factual_total = counts["factual"]
        supported_claims = counts["supported"]
        coverage_count = len(grounding.claims) - factual_total
        evidence_gate = self._grounding.diagnostics(
            prepared.evidence,
            blocked_generation=reason_value is not None and not generation_ran,
            generation_ran=generation_ran,
        )
        if grounding.claims_status:
            evidence_gate["claims_status"] = grounding.claims_status
        citations = (
            []
            if reason_value is not None
            or non_knowledge_turn
            or clarification_turn
            or (verification_repair or {}).get("status") == "withheld_unverified_answer"
            else self._citations_for(prepared)
        )
        candidate_diagnostics = evidence_gate["candidate_wise"]
        used_markers = {
            e["citation_index"] for claim in grounding.claims for e in claim["evidence"]
        }
        cited_snapshots = [c for i, c in enumerate(citations, 1) if i in used_markers]
        cited_chunks = [
            c
            for i, c in enumerate(prepared.selected, 1)
            if i in used_markers and i <= len(citations)
        ]
        metadata["current_authority"]["cited"] = cited_authority_summary(
            cited_chunks, prepared.retrieval_diagnostics.get("modifies_expansion_records")
        )
        selected_evidence_units = [
            chunk for chunk in prepared.selected if chunk.metadata.get("evidence_unit_id")
        ]
        cited_evidence_units = [
            citation for citation in cited_snapshots if citation.get("evidence_unit_id")
        ]
        candidate_diagnostics.update(
            {
                "retrieved_count": (
                    prepared.retrieval_diagnostics.get("retrieved_candidate_count")
                    if prepared.retrieval_diagnostics.get("retrieved_candidate_count") is not None
                    else len(prepared.chunks)
                ),
                "reranked_count": (
                    prepared.retrieval_diagnostics.get("reranked_candidate_count")
                    if prepared.retrieval_diagnostics.get("reranked_candidate_count") is not None
                    else len(prepared.chunks)
                ),
                "assessed_count": len(prepared.evidence.candidate_assessments)
                or candidate_diagnostics.get("assessed_count", 0),
                # Policy/hydration/dedup removals stay in retrieval diagnostics.
                "removed_count": prepared.retrieval_diagnostics.get("post_rerank_removed_count", 0),
                "context_selected_count": len(selected_evidence_units),
                "cited_count": len(cited_evidence_units),
            }
        )
        candidate_diagnostics["alerts"]["span_hash_mismatch_count"] = sum(
            content_hash(chunk.content) != chunk.metadata.get("evidence_span_hash")
            for chunk in selected_evidence_units
        )
        evidence_funnel = _complete_evidence_funnel(
            prepared.retrieval_diagnostics.get("evidence_funnel"),
            evidence=prepared.evidence,
            retrieved_count=len(prepared.chunks),
            selected_count=len(selected_evidence_units),
            citations=cited_snapshots,
            claims=grounding.claims,
            rerank_status=prepared.retrieval_diagnostics.get("rerank_status"),
            blocked=reason_value is not None,
            generation_ran=generation_ran,
            observe=self._chat_config.evidence_gate_mode is EvidenceGateMode.OBSERVE,
            non_knowledge_turn=non_knowledge_turn,
            clarification_turn=clarification_turn,
        )
        if not self._store_candidate_trace:
            candidate_diagnostics.pop("assessments", None)
        if prepared.retrieval_diagnostics.get("rewrite_recall"):
            metadata["rewrite_recall"] = prepared.retrieval_diagnostics["rewrite_recall"]
        carried = prepared.retrieval_diagnostics.get("carried_citations")
        if carried:
            in_context = {str(chunk.chunk_id) for chunk in prepared.knowledge_selected}
            metadata["carried_citations"] = {
                **carried,
                "in_context_ids": [i for i in carried["added_ids"] if i in in_context],
            }
        if prepared.retrieval_diagnostics.get("presentation_reuse"):
            metadata["presentation_reuse"] = prepared.retrieval_diagnostics["presentation_reuse"]
        metadata.update(
            {
                "response_mode": self._chat_config.response_mode.value,
                "response_policy": prepared.response_policy,
                "source_provenance": (
                    SourceProvenance.NONE.value
                    if clarification_turn
                    else prepared.source_provenance.value
                ),
                "source_scope": {
                    "requested": prepared.evidence_scope.get("requested_source_scope"),
                    "effective": prepared.evidence_scope.get("effective_source_scope"),
                    "origin": prepared.evidence_scope.get("source_scope_origin"),
                    "reason": prepared.evidence_scope.get("source_scope_reason"),
                },
                "verification_version": "claim-verification-v2",
                "web_search": prepared.web_search_diagnostics,
                "non_knowledge_turn": non_knowledge_turn,
                "citation_coverage": grounding.citation_coverage,
                "unverified_claim_rate": grounding.unverified_claim_rate,
                "unsupported_claim_rate": (
                    counts["unsupported"] / factual_total if factual_total else 0.0
                ),
                "attempted_claim_verification_counts": claim_counts(attempted_claims),
                "published_claim_verification_counts": counts,
                "claim_verification_counts": {**counts, "coverage_scope": coverage_count},
                "best_semantic_evidence_score": prepared.evidence.winning_semantic_score,
                "evidence_gate": evidence_gate,
                "evidence_funnel": evidence_funnel,
                "scope_current_authority": prepared.scope_current_authority
                or {"status": "not_applicable"},
                "notices": [
                    n.to_dict()
                    for n in (
                        (
                            *notices,
                            verification_failed_notice(
                                language=detect_language(user_content_for_title).primary_language
                                or "en"
                            ),
                        )
                        if (verification_repair or {}).get("status") == "withheld_unverified_answer"
                        else notices
                        if reason_value is None
                        else (
                            *notices,
                            (
                                insufficient_evidence_notice(
                                    language=detect_language(
                                        user_content_for_title
                                    ).primary_language
                                    or "en"
                                )
                            ),
                        )
                    )
                ],
            }
        )
        if prepared.turn_resolution is not None:
            metadata["turn_resolution"] = prepared.turn_resolution
        metadata["lifecycle"] = self._work.snapshot()
        generation: dict[str, Any] = next(
            (
                call
                for call in reversed(metadata["lifecycle"]["provider_calls"])
                if call.get("kind") == "llm"
                and (call.get("work_purpose") or call.get("purpose")) == "answer_generation"
            ),
            {},
        )
        metadata["prompt_budget"] = {
            **prepared.retrieval_diagnostics.get("prompt_budget", {}),
            "provider_input_tokens": generation.get("input_tokens"),
            "provider_output_tokens": generation.get("output_tokens"),
        }
        metadata["effective_behavior"] = {
            "evidence_approach": self._evidence_approach,
            "translation_enabled": self._translation_enabled,
            "execution_policy": self._chat_config.execution_policy,
            "configuration_hash": prepared.retrieval_diagnostics.get("configuration_hash"),
            "execution_profile_id": self._config_provenance.get("execution_profile_id"),
            "response_language": prepared.response_language,
            "config_snapshot_id": str(self._config_snapshot_id)
            if self._config_snapshot_id
            else None,
            "project_revision": self._config_provenance.get("project_config_revision_number"),
        }
        presentation_reuse = prepared.retrieval_diagnostics.get("presentation_reuse")
        reused_cited_passages = (
            int(presentation_reuse.get("passage_count") or 0)
            if isinstance(presentation_reuse, dict) and presentation_reuse.get("status") == "reused"
            else 0
        )
        ordinarily_admitted_passages = (
            sum(a.passed for a in prepared.evidence.candidate_assessments)
            if prepared.evidence.candidate_assessments
            else len(prepared.evidence.admitted_units)
        )
        partial = (prepared.response_policy.get("answerable_scope") or {}).get("partial") is True
        metadata["evidence_summary"] = {
            "candidates": prepared.retrieval_diagnostics.get("retrieved_candidate_count")
            or len(prepared.chunks),
            "candidate_count_scope": "initial_search_before_reranking",
            "admitted_passages": 0 if reused_cited_passages else ordinarily_admitted_passages,
            "reused_cited_passages": reused_cited_passages,
            "context_passages": len(prepared.selected),
            "cited_passages": len(cited_snapshots),
            "cited_documents": len({c.document_id for c in cited_chunks}),
            "reviewed_works": reviewed_work_count(prepared.selected),
            "coverage": "partial"
            if partial
            else "incomplete"
            if not prepared.evidence.sufficient
            else "not_assessed",
            "coverage_method": "current_exact_citation_recall"
            if reused_cited_passages
            else "direct_verification",
            "claim_verification": "verified"
            if grounding.grounded
            else "unverified"
            if grounding.grounded is False
            else "not_applicable",
            "factual_claims": factual_total,
            "coverage_scope_claims": coverage_count,
            "supported_factual_claims": supported_claims,
            "unverified_factual_claims": counts["unverified"],
            "unsupported_factual_claims": counts["unsupported"],
            "input_provenance": {
                "unresolved_inputs": list(
                    dict.fromkeys(missing_input_questions(prepared.retrieval_diagnostics))
                ),
                "supplied_values": "current_user_message_and_validated_conversation_context",
                "authorized_assumptions": "saved_project_domain_policy",
                "config_snapshot_id": str(self._config_snapshot_id)
                if self._config_snapshot_id
                else None,
                "verification_scope": "Source coverage does not prove personal scenario inputs "
                "or assumed membership.",
            },
        }
        content, citations = _published_citations(
            content, citations, grounding.claims, used_markers
        )
        prepared.retrieval_diagnostics["published_requirements"] = publication
        if grounding.claims:
            content = _render_supported_claims(grounding.claims, prepared)
        metadata["published_requirements"] = publication
        prepared.retrieval_diagnostics["generation_ran"] = generation_ran
        outcome = terminal_outcome(
            reason=reason_value,
            supported_claims=supported_claims,
            partial=partial,
            missing_inputs=metadata["evidence_summary"]["input_provenance"]["unresolved_inputs"],
            diagnostics=prepared.retrieval_diagnostics,
            coverage=metadata["evidence_summary"]["coverage"],
            clarification=clarification_turn,
            non_knowledge=non_knowledge_turn,
        )
        metadata["evidence_summary"]["coverage"] = outcome.coverage
        for citation in citations:
            citation.update(
                coverage_status=outcome.coverage, coverage_partial=outcome.coverage == "partial"
            )
        if verification_repair is not None:
            prepared.retrieval_diagnostics["verification_repair"] = verification_repair
        finalization = build_finalization(prepared, grounding.claims, attempted_claims, outcome)
        finalization = finalization.model_copy(
            update={
                "correction_attempts": list(self._correction_attempts)
                + finalization.correction_attempts,
            }
        )
        metadata["execution"] = finalization.public_projection()
        metadata["citation_coverage_status"] = (
            "applicable" if finalization.verified_assertions else "not_applicable"
        )
        provenance_fields = {
            "provider",
            "model",
            "reasoning",
            "schema_mode",
            "purpose",
            "schema_name",
            "schema_hash",
            "endpoint_hash",
            "capability_revision",
            "capability_source",
            "local_validation",
            "span_id",
            "status",
        }
        metadata["provider_provenance"] = [
            {k: v for k, v in call.items() if k in provenance_fields}
            for call in self._work.calls
            if call.get("kind") == "llm"
        ]
        metadata["operator_diagnostic"] = finalization.model_dump(mode="json")
        metadata["terminal_outcome"] = outcome.model_dump(mode="json")
        metadata["evidence_funnel"]["outcome"] = (
            "clarification" if clarification_turn else outcome.outcome
        )
        if prepared.retrieval_diagnostics.get("rejected_draft"):
            metadata["rejected_draft"] = prepared.retrieval_diagnostics["rejected_draft"]
        if outcome.failure_stage == "draft_schema":
            metadata["rejected_draft"] = {
                **metadata.get("rejected_draft", {}),
                "candidate_count": (prepared.retrieval_diagnostics.get("answer_draft") or {}).get(
                    "candidate_count", 0
                ),
                "issues": (prepared.retrieval_diagnostics.get("answer_draft") or {}).get(
                    "issues", []
                )[:12],
            }
        content, finish_reason, reason_value, metadata["notices"] = terminal_projection(
            outcome,
            language=prepared.response_language,
            content=content,
            finish_reason=finish_reason,
            legacy_reason=reason_value,
            notices=metadata.get("notices") or [],
            missing_inputs=metadata["evidence_summary"]["input_provenance"]["unresolved_inputs"],
        )
        result = ExecutionResult(
            content=content,
            finish_reason=finish_reason,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            prompt_version=prepared.prompt_version,
            provider=provider,
            model=model,
            metadata=metadata,
            citations=citations,
            claims=grounding.claims,
            grounded=grounding.grounded,
            insufficient_evidence_reason=reason_value,
            finalization=finalization,
        )
        if result.grounded and result.finalization.verified_assertions and result.citations:
            self._verified_checkpoint = VerifiedAnswerCheckpoint.capture(result)
        return result

    def _citations_for(self, prepared: _PreparedTurn) -> list[dict]:
        if not self._chat_config.include_citations:
            return []
        return build_citation_snapshots(
            prepared.selected,
            config=self._chat_config,
            project_id=self._project_id,
            config_snapshot_id=self._config_snapshot_id,
            config_provenance=self._config_provenance,
            prompt_version=prepared.prompt_version,
            evidence_scope=prepared.evidence_scope,
            originating_assistant_message_id=prepared.originating_assistant_message_id,
            coverage_origin_message_id=None,
            coverage_status=None,
            coverage_partial=None,
            expansion_records=prepared.retrieval_diagnostics.get("modifies_expansion_records"),
            recalled_chunks=prepared.chunks,
        )

    def _insufficient_content(self, prepared: _PreparedTurn, question: str) -> str:
        status = str(prepared.web_search_diagnostics.get("status") or "")
        bangla = detect_language(question).primary_language == "bn"
        repair = prepared.retrieval_diagnostics.get("knowledge_repair") or {}
        if repair.get("stop_reason") == "known_corpus_gap":
            missing = (repair.get("coverage") or {}).get("missing") or []
            details = _format_user_facing_gap_details(missing)
            prefix = (
                "সক্রিয় সূত্রসমষ্টিতে এই প্রমাণগুলো অনুপস্থিত: "
                if bangla
                else "The active corpus is missing this required proof: "
            )
            return prefix + details
        if status == "search_timeout":
            return (
                ("ওয়েব অনুসন্ধানের সময়সীমা শেষ হয়েছে, তাই যথেষ্ট সূত্র যাচাই করা যায়নি। আবার চেষ্টা করুন।")
                if bangla
                else "Web search reached its time limit before enough sources could be verified. "
                "Please try again."
            )
        if status in {"failed", "provider_unavailable"}:
            if bangla:
                return "উপলব্ধ সূত্র দিয়ে এই উত্তরটি যাচাই করা যায়নি, এবং web search এখন সাময়িকভাবে অনুপলব্ধ।"
            return (
                "I couldn't verify this answer from the available sources, and web search "
                "is temporarily unavailable."
            )
        if status in {
            "review_timeout",
            "review_provider_failed",
            "review_invalid_response",
            "review_incomplete",
            "invalid_proof",
        }:
            return (
                "ওয়েব সূত্র যাচাইয়ের ধাপটি সম্পন্ন হয়নি। অনুগ্রহ করে আবার চেষ্টা করুন।"
                if bangla
                else "Web source verification did not complete. Please try again."
            )
        if status in {
            "no_sources",
            "sources_found_no_extractable_evidence",
            "evidence_extracted_irrelevant",
        }:
            if bangla:
                return (
                    "উপলভ্য knowledge base বা সাম্প্রতিক web সূত্রে যথেষ্ট তথ্য পাইনি, তাই "
                    "আত্মবিশ্বাসের সঙ্গে উত্তর দিতে পারছি না।"
                )
            return (
                "I couldn\u2019t find enough information in the available knowledge base "
                "or current "
                "web sources to answer that confidently."
            )
        if bangla:
            return "উপলভ্য knowledge base-এ আত্মবিশ্বাসের সঙ্গে উত্তর দেওয়ার মতো যথেষ্ট তথ্য পাইনি।"
        return self._chat_config.insufficient_evidence_message

    def _build_metadata(
        self,
        *,
        retrieval_ms: int,
        generation_ms: int,
        total_ms: int,
        retrieved_count: int,
        selected_count: int,
        retrieval_diagnostics: dict[str, Any],
        selected_chunks: list[ContextChunk],
    ) -> dict[str, Any]:
        return {
            "retrieval_time_ms": retrieval_ms,
            "generation_time_ms": generation_ms,
            "total_time_ms": total_ms,
            "retrieval_strategy": self._retrieval_config.strategy.value,
            "retrieval_top_k": self._retrieval_config.default_top_k,
            "retrieved_chunk_count": retrieved_count,
            "selected_chunk_count": selected_count,
            "retrieval_trace": {
                "candidates": (
                    retrieval_diagnostics.get("candidate_trace", [])
                    if self._store_candidate_trace
                    else []
                ),
                "retrieval_selected": (
                    retrieval_diagnostics.get("selected_trace", [])
                    if self._store_candidate_trace
                    else []
                ),
                "context_selected": (
                    [
                        _context_trace_item(index, chunk)
                        for index, chunk in enumerate(selected_chunks, start=1)
                    ]
                    if self._store_candidate_trace
                    else []
                ),
                "suppression": {
                    "input_count": retrieval_diagnostics.get(
                        "duplicate_suppression_input_count", 0
                    ),
                    "removed_count": retrieval_diagnostics.get(
                        "duplicate_suppression_removed_count", 0
                    ),
                    "reasons": retrieval_diagnostics.get("duplicate_suppression_reasons", {}),
                    "diversity_deferred_reasons": retrieval_diagnostics.get(
                        "diversity_deferred_reasons", {}
                    ),
                    "diversity_backfilled_count": retrieval_diagnostics.get(
                        "diversity_backfilled_count", 0
                    ),
                },
                "rerank": {
                    "status": retrieval_diagnostics.get("rerank_status"),
                    "failure_reason": retrieval_diagnostics.get("rerank_failure_reason"),
                    "provider": retrieval_diagnostics.get("reranker_provider"),
                    "model": retrieval_diagnostics.get("reranker_model"),
                    "version": retrieval_diagnostics.get("reranker_version"),
                    "score_scale": retrieval_diagnostics.get("reranker_score_scale"),
                    "latency_ms": retrieval_diagnostics.get("reranker_latency_ms"),
                    "skipped_reason": (
                        retrieval_diagnostics.get("rerank_status")
                        if retrieval_diagnostics.get("rerank_status")
                        in {"skipped_same_language", "unavailable", "disabled", "passthrough"}
                        else None
                    ),
                },
                "rerank_status": retrieval_diagnostics.get("rerank_status"),
                "reranker_score_scale": retrieval_diagnostics.get("reranker_score_scale"),
                "translation": {
                    "status": retrieval_diagnostics.get("translation_status"),
                    "failure_reason": retrieval_diagnostics.get("translation_failure_reason"),
                    "attempts": retrieval_diagnostics.get("translation_attempts"),
                    "validation_reasons": retrieval_diagnostics.get(
                        "translation_validation_reasons"
                    )
                    or [],
                    "finish_reason": retrieval_diagnostics.get("translation_finish_reason"),
                    "skipped_reason": retrieval_diagnostics.get("skipped_reason"),
                    "source_language": retrieval_diagnostics.get("translation_source_language"),
                    "target_language": retrieval_diagnostics.get("translation_target_language"),
                    "query_language_profile": retrieval_diagnostics.get("query_language_profile"),
                    "romanized_or_codeswitched": retrieval_diagnostics.get(
                        "romanized_or_codeswitched", False
                    ),
                    "translated_query": retrieval_diagnostics.get("translated_query"),
                    "provider": retrieval_diagnostics.get("translation_provider"),
                    "model": retrieval_diagnostics.get("translation_model"),
                    "prompt_version": retrieval_diagnostics.get("translation_prompt_version"),
                    "latency_ms": retrieval_diagnostics.get("translation_latency_ms"),
                    "usage": retrieval_diagnostics.get("translation_usage") or {},
                },
                "query_variants": retrieval_diagnostics.get("query_variants") or [],
                "executed_branches": retrieval_diagnostics.get("executed_branches") or [],
                "skipped_branches": retrieval_diagnostics.get("skipped_branches") or [],
                "branch_candidate_counts": retrieval_diagnostics.get("branch_candidate_counts")
                or {},
            },
            "index_build_id": retrieval_diagnostics.get("index_build_id"),
            "embedding_set_version": retrieval_diagnostics.get("embedding_set_version"),
            "embedding": {
                "identity_status": retrieval_diagnostics.get("embedding_identity_status"),
                "provider": retrieval_diagnostics.get("embedding_provider"),
                "model": retrieval_diagnostics.get("embedding_model"),
                "dimensions": retrieval_diagnostics.get("embedding_dimensions"),
                "set_version": retrieval_diagnostics.get("embedding_set_version"),
            },
            "source_metadata_generation": retrieval_diagnostics.get("source_metadata_generation"),
            "knowledge_repair": retrieval_diagnostics.get(
                "knowledge_repair", {"status": "not_needed"}
            ),
            "source_policy": {
                "configured_mode": retrieval_diagnostics.get("source_policy_configured_mode"),
                "effective_mode": retrieval_diagnostics.get("source_policy_effective_mode"),
                "deployment_cap": retrieval_diagnostics.get("source_policy_deployment_cap"),
                "status": retrieval_diagnostics.get("source_policy_status"),
                "exclusion_reasons": retrieval_diagnostics.get(
                    "source_policy_exclusion_reasons", {}
                ),
                "consolidation_reasons": retrieval_diagnostics.get(
                    "source_policy_consolidation_reasons", {}
                ),
            },
            "current_authority": {
                "status": retrieval_diagnostics.get("modifies_expansion_status"),
                "scope": "retrieval_expansion",
                "depth": retrieval_diagnostics.get("modifies_expansion_depth"),
                "records": retrieval_diagnostics.get("modifies_expansion_records") or [],
                "exclusion_reasons": retrieval_diagnostics.get(
                    "modifies_expansion_exclusion_reasons", {}
                ),
                "authority_scope_status": retrieval_diagnostics.get(
                    "modifies_authority_scope_status", "not_applicable"
                ),
                "authority_unscoped_count": retrieval_diagnostics.get(
                    "modifies_authority_unscoped_count", 0
                ),
                "related_source_count": retrieval_diagnostics.get("related_source_count", 0),
                "relationship_candidate_count": retrieval_diagnostics.get(
                    "relationship_candidate_count", 0
                ),
                "reranked_candidate_count": retrieval_diagnostics.get(
                    "reranked_candidate_count", 0
                ),
                "post_rerank_removed_count": retrieval_diagnostics.get(
                    "post_rerank_removed_count", 0
                ),
                "post_rerank_removal_reasons": retrieval_diagnostics.get(
                    "post_rerank_removal_reasons", {}
                ),
                "post_rerank_unfilled_slots": retrieval_diagnostics.get(
                    "post_rerank_unfilled_slots", 0
                ),
                "cited": cited_authority_summary(
                    selected_chunks,
                    retrieval_diagnostics.get("modifies_expansion_records"),
                ),
            },
            "retrieval_reference_date": retrieval_diagnostics.get("reference_date"),
            "retrieval_as_of": retrieval_diagnostics.get("as_of"),
            "normalized_scope": retrieval_diagnostics.get("normalized_scope", {}),
            "answer_draft": public_draft_diagnostics(retrieval_diagnostics.get("answer_draft")),
            "retrieval_configuration_hash": retrieval_diagnostics.get("configuration_hash"),
            "scope_review_fingerprint": self._work.evidence_snapshot.get(
                "scope_review_fingerprint"
            ),
        }

    def _llm_max_tokens(self) -> int:
        return self._llm_config.max_tokens


def _accepted_web_evidence(
    query: str,
    evidence: list[WebSearchEvidence],
) -> tuple[list[WebSearchEvidence], dict[str, int]]:
    """Apply a small fail-closed admission check to provider-normalized web evidence."""
    query_tokens = {
        token for token in tokenize(query, for_query=True) if token not in _WEB_QUERY_STOPWORDS
    }
    query_language = detect_language(query).primary_language
    accepted: list[WebSearchEvidence] = []
    rejected_invalid = 0
    rejected_irrelevant = 0
    for item in evidence:
        valid_source = (
            item.citation_verified
            and item.url.startswith(("http://", "https://"))
            and bool(item.title.strip())
            and bool(item.content.strip())
        )
        if not valid_source:
            rejected_invalid += 1
            continue
        evidence_language = detect_language(f"{item.title}\n{item.content}").primary_language
        evidence_tokens = set(tokenize(f"{item.title}\n{item.content}", for_query=True))
        same_language = query_language is not None and query_language == evidence_language
        # A same-language result must share at least one meaningful query token. For a
        # cross-language source we retain the provider's cited source association instead of
        # pretending a lexical-only check can reliably assess translation relevance.
        if same_language and query_tokens and not (query_tokens & evidence_tokens):
            rejected_irrelevant += 1
            continue
        accepted.append(item)
    return accepted, {
        "accepted_count": len(accepted),
        "rejected_invalid_count": rejected_invalid,
        "rejected_irrelevant_count": rejected_irrelevant,
    }


def _web_context_chunks(
    evidence: list[WebSearchEvidence],
    provider: str,
) -> list[ContextChunk]:
    chunks: list[ContextChunk] = []
    for index, item in enumerate(evidence):
        document_id = uuid.uuid5(uuid.NAMESPACE_URL, item.url)
        chunk_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{item.url}#{item.evidence_id}")
        chunks.append(
            ContextChunk(
                chunk_id=chunk_id,
                document_id=document_id,
                chunk_index=index,
                content=item.content,
                score=0.0,
                filename=item.title or item.url,
                chunk_hash=hashlib.sha256(item.content.encode("utf-8")).hexdigest(),
                char_start=0,
                char_end=len(item.content),
                metadata={
                    "source_kind": CitationSourceKind.WEB.value,
                    "source_title": item.title,
                    "web_title": item.title,
                    "web_url": item.url,
                    "web_retrieved_at": item.retrieved_at.isoformat(),
                    "web_provider": provider,
                },
            )
        )
    return chunks


def _context_trace_item(index: int, chunk: ContextChunk) -> dict[str, Any]:
    """Persist source-appropriate selection diagnostics without leaking synthetic web IDs."""
    if chunk.metadata.get("source_kind") == CitationSourceKind.WEB.value:
        return {
            "rank": index,
            "source_kind": CitationSourceKind.WEB.value,
            "web_url": chunk.metadata.get("web_url"),
            "web_title": chunk.metadata.get("web_title"),
            "web_provider": chunk.metadata.get("web_provider"),
            "web_retrieved_at": chunk.metadata.get("web_retrieved_at"),
        }
    return {
        "rank": index,
        "source_kind": CitationSourceKind.KNOWLEDGE.value,
        "chunk_id": str(chunk.chunk_id),
        "document_id": str(chunk.document_id),
        "chunk_index": chunk.chunk_index,
        "score": chunk.score,
        "rank_score": chunk.rank_score,
        "semantic_score": chunk.semantic_score,
        "rerank_relevance_score": chunk.rerank_relevance_score,
        "passage_semantic_score": chunk.passage_semantic_score,
        "passage_score_method": chunk.passage_score_method,
        "evidence_unit_id": chunk.metadata.get("evidence_unit_id"),
        "evidence_span_hash": chunk.metadata.get("evidence_span_hash"),
        "evidence_chunk_char_start": chunk.metadata.get("evidence_chunk_char_start"),
        "evidence_chunk_char_end": chunk.metadata.get("evidence_chunk_char_end"),
        "evidence_span_derivation": chunk.metadata.get("evidence_span_derivation"),
        "evidence_query_variant_id": chunk.metadata.get("evidence_query_variant_id"),
        "authority_redaction": chunk.metadata.get("authority_redaction"),
        "authority_redacted_provisions": chunk.metadata.get("authority_redacted_provisions") or [],
    }


def _complete_evidence_funnel(
    retrieval_funnel: object,
    *,
    evidence: EvidenceDecision,
    retrieved_count: int,
    selected_count: int,
    citations: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    rerank_status: object,
    blocked: bool,
    generation_ran: bool,
    observe: bool,
    non_knowledge_turn: bool,
    clarification_turn: bool = False,
) -> dict[str, Any]:
    """Complete the compact retrieval funnel with admission and answer stages."""
    funnel = dict(retrieval_funnel) if isinstance(retrieval_funnel, dict) else {}
    for stage in ("fused", "reranked", "policy_survived", "hydrated", "deduped"):
        funnel.setdefault(stage, 0)
    losses = dict(funnel.get("loss_reasons") or {})
    rejected: dict[str, int] = {}
    for assessment in evidence.candidate_assessments:
        if assessment.passed:
            continue
        reason = assessment.terminal_reason or "not_admitted"
        rejected[reason] = rejected.get(reason, 0) + 1
    if rejected:
        losses["admitted"] = rejected
    assessed_count = len(evidence.candidate_assessments) or retrieved_count
    admitted_count = len(evidence.admitted_units)
    if not rejected and assessed_count > admitted_count:
        reason = evidence.reason.value if evidence.reason is not None else "not_admitted"
        losses["admitted"] = {reason: assessed_count - admitted_count}
    if admitted_count > selected_count:
        losses["context_selected"] = {
            "authority_or_context_budget": admitted_count - selected_count
        }
    cited_unit_ids = {
        str(citation.get("evidence_unit_id"))
        for citation in citations
        if citation.get("evidence_unit_id")
    }
    if selected_count > len(cited_unit_ids):
        losses["cited"] = {"not_cited": selected_count - len(cited_unit_ids)}
    supported_claims = sum(bool(claim.get("grounded")) for claim in claims)
    funnel.update(
        {
            "assessed": assessed_count,
            "admitted": admitted_count,
            "context_selected": selected_count,
            "cited": len(cited_unit_ids),
            "supported_claims": supported_claims,
            "rerank_status": str(rerank_status or funnel.get("rerank_status") or "unknown"),
            "grounding_path": evidence.grounding_path,
            "loss_reasons": losses,
            "would_have_blocked": bool(observe and not evidence.sufficient),
            "observe_context": evidence.observe_context,
            "outcome": (
                "clarification"
                if clarification_turn
                else "non_knowledge"
                if non_knowledge_turn
                else "refused"
                if blocked
                else "answered"
                if generation_ran
                else "not_generated"
            ),
        }
    )
    return funnel


def _source_provenance(chunks: list[ContextChunk]) -> SourceProvenance:
    has_web = any(
        chunk.metadata.get("source_kind") == CitationSourceKind.WEB.value for chunk in chunks
    )
    has_knowledge = any(
        chunk.metadata.get("source_kind") != CitationSourceKind.WEB.value for chunk in chunks
    )
    if has_web and has_knowledge:
        return SourceProvenance.KNOWLEDGE_AND_WEB
    if has_web:
        return SourceProvenance.WEB
    if has_knowledge:
        return SourceProvenance.KNOWLEDGE
    return SourceProvenance.NONE


def _balanced_evidence(
    knowledge: list[ContextChunk],
    web: list[ContextChunk],
    builder: ContextBuilder,
    config: ChatConfig,
) -> list[ContextChunk]:
    """Interleave and bound both source families so one cannot crowd out the other."""
    if not knowledge:
        return builder.select(web)
    if not web:
        return builder.select(knowledge)
    ordered: list[ContextChunk] = []
    for index in range(max(len(knowledge), len(web))):
        if index < len(knowledge):
            ordered.append(knowledge[index])
        if index < len(web):
            ordered.append(web[index])
    per_item_budget = max(1, config.context_char_budget // config.max_context_chunks)
    bounded = [
        replace(chunk, content=chunk.content[:per_item_budget])
        if not isinstance(chunk, EvidenceUnit) and len(chunk.content) > per_item_budget
        else chunk
        for chunk in ordered
    ]
    return builder.select(bounded)


def _non_knowledge_response(content: str) -> str | None:
    normalized = " ".join(content.casefold().strip(" .,!?:;\u0964\u0965").split())
    english = {
        "hi": "Hello! How can I help with your knowledge base?",
        "hello": "Hello! How can I help with your knowledge base?",
        "hey": "Hello! How can I help with your knowledge base?",
        "thanks": "You\u2019re welcome.",
        "thank you": "You\u2019re welcome.",
        "got it": "Glad that helped.",
        "okay": "Okay.",
        "ok": "Okay.",
    }
    bangla = {
        "হাই": "হ্যালো! উপলভ্য knowledge base থেকে আমি কীভাবে সাহায্য করতে পারি?",
        "হ্যালো": "হ্যালো! উপলভ্য knowledge base থেকে আমি কীভাবে সাহায্য করতে পারি?",
        "ধন্যবাদ": "স্বাগতম।",
        "বুঝতে পেরেছি": "ভালো লাগল।",
    }
    return english.get(normalized) or bangla.get(normalized)


_EFFECTIVE_MODIFIER_OUTCOMES = frozenset(
    {
        "expanded",
        "already_in_recall",
        "candidate_cap_exceeded",
        "source_cap_exceeded",
    }
)


def _effective_scope_modifier_records(records: object) -> list[dict[str, Any]]:
    """Keep only MODIFIES records that were eligible for this as-of window."""
    if not isinstance(records, list):
        return []
    return [
        record
        for record in records
        if isinstance(record, dict)
        and record.get("relationship_type") == "modifies"
        and record.get("modifier_effective_from")
        and record.get("outcome") in _EFFECTIVE_MODIFIER_OUTCOMES
    ]


def _scope_current_authority_status(
    request: MessageSendRequest,
    diagnostics: dict[str, Any],
    *,
    document_id: uuid.UUID | None = None,
) -> dict[str, Any] | None:
    """Detect when a hard-scope request excludes its effective modifier.

    This is now language-neutral: the English 'current' token guard has been
    removed.  Any document-scoped request where MODIFIES expansion was suppressed
    and at least one effective modifier record exists triggers a structured notice
    (not a refusal); generation proceeds from admitted scoped evidence.
    """
    scoped_document = document_id if document_id is not None else request.document_id
    if scoped_document is None:
        return None
    if diagnostics.get("modifies_expansion_status") != "suppressed_document_scope":
        return None
    records = diagnostics.get("modifies_expansion_records") or []
    effective_modifiers = _effective_scope_modifier_records(records)
    if not effective_modifiers:
        return None
    return {
        "status": "effective_modifier_excluded_by_scope",
        "reason": "effective_modifier_excluded_by_document_scope",
        "scoped_evidence_available": True,
        "excluded_effective_modifier_count": len(effective_modifiers),
    }


# _scope_limited_current_authority_content removed in Phase 3.
# Hard-scope + effective-modifier excluded now answers from admitted scoped
# evidence with a structured notice rather than refusing generation.


def _combined_auxiliary_usage(
    first: ChatUsage | None, second: ChatUsage | None
) -> ChatUsage | None:
    if second is None:
        return first
    if first is None:
        return second
    return ChatUsage(
        input_tokens=None
        if first.input_tokens is None or second.input_tokens is None
        else first.input_tokens + second.input_tokens,
        output_tokens=None
        if first.output_tokens is None or second.output_tokens is None
        else first.output_tokens + second.output_tokens,
    )


_PROGRESS_PRIORITY: tuple[tuple[str, tuple[str, str]], ...] = (
    ("claim_verification", ("verifying_citations", "Verifying citations")),
    ("answer_generation", ("generating_answer", "Preparing your answer")),
    ("preparing_answer", ("generating_answer", "Preparing your answer")),
    ("web_evidence_review", ("checking_source_applicability", "Checking source applicability")),
    ("web_search", ("finding_relevant_sources", "Searching web sources")),
    (
        "checking_source_applicability",
        ("checking_source_applicability", "Checking source applicability"),
    ),
    ("scenario_input_review", ("checking_missing_details", "Checking missing details")),
    ("coverage_review", ("checking_missing_details", "Checking missing details")),
    ("selector_retry", ("checking_missing_details", "Checking missing details")),
    ("structured_response_retry", ("checking_missing_details", "Checking missing details")),
    ("recovery_planning", ("checking_missing_details", "Checking missing details")),
    ("checking_missing_details", ("checking_missing_details", "Checking missing details")),
    ("checking_source_versions", ("checking_source_versions", "Checking source versions")),
    ("finding_cited_passages", ("finding_cited_passages", "Finding cited passages")),
    ("finding_relevant_sources", ("finding_relevant_sources", "Finding relevant sources")),
    ("ranked_retrieval", ("finding_relevant_sources", "Finding relevant sources")),
    ("reranking", ("finding_relevant_sources", "Finding relevant sources")),
    ("retrieval", ("finding_relevant_sources", "Finding relevant sources")),
    ("turn_resolution", ("understanding_request", "Understanding request")),
)


def _preparation_progress(work: RequestWork) -> tuple[str, str]:
    """Describe long preparation work from active phases, not LLM/reranker counts."""
    active = work.active_purposes()
    for purpose, label in _PROGRESS_PRIORITY:
        if purpose in active:
            return label
    if work.counts.get("cited_recall_requests"):
        return "finding_cited_passages", "Finding cited passages"
    return "understanding_request", "Understanding request"


def _combine_token_counts(
    resolver: ChatUsage | None,
    generation_input: int | None,
    generation_output: int | None,
) -> tuple[int | None, int | None]:
    if resolver is None:
        return generation_input, generation_output
    return (
        _sum_known_tokens(resolver.input_tokens, generation_input),
        _sum_known_tokens(resolver.output_tokens, generation_output),
    )


def _sum_known_tokens(left: int | None, right: int | None) -> int | None:
    if left is None or right is None:
        return None
    return left + right


def _is_resolver_history_row(message: Message) -> bool:
    if message.role is MessageRole.SYSTEM:
        return False
    if message.role is MessageRole.ASSISTANT and message.finish_reason == "error":
        return False
    return message.role in {MessageRole.USER, MessageRole.ASSISTANT}


def _history_message_from_orm(message: Message) -> HistoryMessage:
    if message.role is MessageRole.USER:
        return HistoryMessage(
            id=message.id,
            role="user",
            content=message.content,
            citations=_citation_identities_from_message(message),
        )
    return HistoryMessage(
        id=message.id,
        role="assistant",
        content=message.content,
        citations=_citation_identities_from_message(message),
    )


def _citation_identities_from_message(message: Message) -> list[CitationIdentity]:
    identities: list[CitationIdentity] = []
    for item in used_citation_items(message.content, message.citations or []):
        identities.append(
            CitationIdentity(
                message_id=message.id,
                document_id=_optional_uuid_or_none(item.get("document_id")),
                filename=_optional_str(item.get("filename")),
                source_title=_optional_str(item.get("source_title") or item.get("web_title")),
                source_published_date=_optional_date(item.get("source_published_date")),
                source_effective_from=_optional_date(item.get("source_effective_from")),
                source_effective_to=_optional_date(item.get("source_effective_to")),
            )
        )
    return identities


def _prompt_history_for_generation(
    *,
    outcome: TurnOutcome,
    relation: TurnRelation,
    bounded: list[HistoryMessage],
    full: list[PromptHistoryMessage],
) -> list[PromptHistoryMessage]:
    if outcome is TurnOutcome.FALLBACK:
        return full
    if (
        outcome is TurnOutcome.CLARIFY
        or outcome is TurnOutcome.STANDALONE
        or relation is TurnRelation.TOPIC_CHANGE
    ):
        return []
    return [
        PromptHistoryMessage(
            role=MessageRole.USER if item.role == "user" else MessageRole.ASSISTANT,
            content=item.content,
        )
        for item in bounded
    ]


def _compact_resolution_summary(metadata: dict[str, Any]) -> dict[str, Any] | None:
    recorded = metadata.get("turn_resolution")
    if not isinstance(recorded, dict) or not recorded:
        return None
    keys = (
        "version",
        "outcome",
        "relation",
        "followup_mode",
        "new_factual_facets",
        "reason",
        "effective_question",
        "query_changed",
        "filter_changed",
        "failure_code",
        "failure_field",
        "bypass_reason",
        "latency_ms",
        "routing_origin",
        "retained_factual_question",
    )
    return {key: recorded[key] for key in keys if key in recorded}


def _assemble_response_policy(
    *,
    mode: ResponseMode,
    gate_mode: EvidenceGateMode,
    indexed_policy: dict[str, Any],
    partial_answer: dict[str, Any] | None,
    repair: object,
    answerable_scope: object,
    web: dict[str, Any],
    web_requested: bool,
    scoped_request: bool,
    unresolved_authority: bool,
    scope_current_authority: bool,
) -> dict[str, Any]:
    """Separate indexed routing policy from validated answerable scope."""
    repair_payload = repair if isinstance(repair, dict) else {}
    coverage_payload = repair_payload.get("coverage")
    coverage = coverage_payload if isinstance(coverage_payload, dict) else {}
    scope = answerable_scope if isinstance(answerable_scope, dict) else {}
    complete = bool(scope.get("complete"))
    partial = bool(partial_answer) or bool(scope.get("partial"))
    unresolved = list(
        scope.get("unresolved_facets")
        or (partial_answer or {}).get("pending")
        or (partial_answer or {}).get("exclusions")
        or coverage.get("missing")
        or []
    )
    return {
        "response_mode": mode.value,
        "gate_mode": gate_mode.value,
        "indexed_policy": dict(indexed_policy),
        "answerable_scope": {
            "complete": complete,
            "partial": partial and not complete,
            "unresolved_facets": [] if complete else unresolved,
            "missing_inputs": list(scope.get("missing_inputs") or []),
            "supported_requirement_ids": list(
                scope.get("supported_requirement_ids")
                or (partial_answer or {}).get("requirement_ids")
                or []
            ),
        },
        "web": {
            "requested": web_requested,
            "status": web.get("status"),
            "fallback_used": bool(web.get("fallback_used")),
        },
        "scoped_request": scoped_request,
        "unresolved_authority": unresolved_authority,
        "scope_excludes_effective_modifier": scope_current_authority,
    }


def _web_overview_partial_answer(language: str = "en") -> dict[str, Any]:
    if language == "bn":
        scope = "উদ্ধৃত ওয়েব সূত্রে সরাসরি সমর্থিত তথ্য"
        exclusion = "উদ্ধৃত সূত্রে সমর্থনহীন প্রশ্নের অংশ।"
        pending = "প্রশ্নের সব অংশের জন্য সূত্রের পূর্ণতা যাচাই করা হয়নি।"
    else:
        scope = "Facts directly supported by the cited web passages"
        exclusion = "Parts of the question that the cited passages do not establish."
        pending = "Source coverage for every part of the question has not been verified."
    return {
        "scope": scope,
        "requirement_ids": [],
        "exclusions": [exclusion],
        "pending": [pending],
        "gap_kinds": ["source_rule"],
        "supported_proof": [],
    }


def _optional_str(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def _optional_uuid_or_none(value: object) -> uuid.UUID | None:
    if value is None:
        return None
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def _optional_date(value: object) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _optional_uuid(value: object) -> uuid.UUID | None:
    return uuid.UUID(str(value)) if value is not None else None


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise TypeError("Execution measurements must be integer-compatible values")
    return int(value)


def _with_carried(
    searched: ContextRetrievalResult,
    carried: ContextRetrievalResult,
    seeds: list[uuid.UUID],
) -> ContextRetrievalResult:
    """Add the previous answer's re-searched passages to this turn's own results.

    Both lists were reranked against this turn's query, so they merge by that score.
    This turn's own results are never displaced; admission still judges every passage.
    """
    known = {chunk.chunk_id for chunk in searched.chunks}
    added = [chunk for chunk in carried.chunks if chunk.chunk_id not in known]
    # Insert each carried passage before the first own result it outscores; the
    # turn's own results keep their order.
    chunks = list(searched.chunks)
    for chunk in sorted(added, key=lambda c: -(c.rerank_relevance_score or 0.0)):
        score = chunk.rerank_relevance_score or 0.0
        at = next(
            (i for i, own in enumerate(chunks) if (own.rerank_relevance_score or 0.0) < score),
            len(chunks),
        )
        chunks.insert(at, chunk)
    diagnostics = dict(searched.diagnostics)
    diagnostics["carried_citations"] = {
        "seed_count": len(seeds),
        "recalled_count": len(carried.chunks),
        "added_ids": [str(chunk.chunk_id) for chunk in added],
    }
    return ContextRetrievalResult(chunks=chunks, diagnostics=diagnostics)


def _format_user_facing_gap_details(values: list[Any]) -> str:
    """Join complete gap descriptions without removing or duplicating punctuation."""
    return " ".join(
        detail if re.search(r"[.!?\u0964\u0965\u3002\uff01\uff1f]$", detail) else detail + "."
        for detail in _user_facing_gap_details(values)
    )


def _approved_assertions(
    prepared: _PreparedTurn, claims: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Bind and deduplicate before any arithmetic or publication."""
    retained = []
    seen = set()
    identities = set()
    for claim in claims:
        if claim.get("verification") != "supported":
            continue
        if claim.get("grounded") is not True or not claim.get("evidence"):
            continue
        assertion_id = claim.get("assertion_id")
        key = (
            " ".join(str(claim.get("assertion_text") or claim["text"]).split()),
            tuple(
                sorted(
                    (
                        str(e.get("chunk_id")),
                        str(e.get("evidence_span_hash")),
                        str(e.get("web_url")),
                    )
                    for e in claim["evidence"]
                )
            ),
        )
        if key in seen or assertion_id in identities:
            continue
        seen.add(key)
        identities.add(assertion_id)
        retained.append(claim)
    return retained


def _select_publication(
    prepared: _PreparedTurn, claims: list[dict[str, Any]]
) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """Every supported item is published; each stands on its own verdict."""
    visible = [
        {**c, "claim_id": f"claim-{i}"}
        for i, c in enumerate(_approved_assertions(prepared, claims), 1)
    ]
    publication = _publication_fulfillment(prepared, visible)
    complete = publication["direct_complete"]
    prepared.response_policy["answerable_scope"].update(complete=complete, partial=not complete)
    # Render once after the surviving evidence has its final citation numbers.
    return "", visible, publication


def _publication_fulfillment(
    prepared: _PreparedTurn, published: list[dict[str, Any]]
) -> dict[str, Any]:
    """Credit each requested part separately from the sentences that were published."""
    draft = prepared.retrieval_diagnostics.get("answer_draft") or {}
    # A part is answered when one of its own sentences is published, the verifier (when it
    # reported coverage) settled it, and no sentence of it was dropped after the verifier
    # counted it. A step carries no part, so it never answers one.
    policy = prepared.response_policy.get("answerable_scope") or {}
    delivered = {c["assertion_id"] for c in published}
    coverage = draft.get("coverage")
    answered = {
        row["part"]
        for row in draft.get("segments", [])
        if row.get("part") is not None and row["assertion_id"] in delivered
    } - set(draft.get("dropped_parts") or ())
    if coverage is not None:
        answered &= set(coverage["settled"])
    unanswered = [index for index in range(len(draft.get("parts", []))) if index not in answered]
    omitted = bool(coverage and coverage["omitted"])
    complete = bool(
        delivered
        and not unanswered
        and not omitted
        and draft.get("reason") != "draft_truncated"
        and not policy.get("unresolved_facets")
        and not policy.get("missing_inputs")
    )
    return {
        "assessed": True,
        "direct_complete": complete,
        "unanswered_parts": unanswered,
        "omitted_request": omitted,
        "supported_requirement_ids": [],
        "unresolved_requirement_ids": [],
        "omitted_requirements": [],
    }


def _render_supported_claims(claims: list[dict[str, Any]], prepared: _PreparedTurn) -> str:
    """Retain each verified assertion's context and its own evidence markers."""
    bn = prepared.response_language == "bn"
    rendered = "\n\n".join(
        claim["text"].strip()
        + "".join(
            f" [{index}]"
            for index in dict.fromkeys(item["citation_index"] for item in claim.get("evidence", []))
        )
        for claim in claims
        if claim.get("verification") == "supported"
    )
    publication = prepared.retrieval_diagnostics.get("published_requirements") or {}
    parts = (prepared.retrieval_diagnostics.get("answer_draft") or {}).get("parts", [])
    # A fixed lead-in plus each unanswered part's own phrase, once, in draft order; model gap
    # prose is never published. An omitted request with no part gets one generic notice.
    phrases = [
        parts[i].rstrip(" .।") for i in publication.get("unanswered_parts") or [] if i < len(parts)
    ]
    if rendered:
        if phrases:
            rendered += (
                "\n\n"
                + (
                    "উপলব্ধ উৎস থেকে নিশ্চিত করা যায়নি: "
                    if bn
                    else "I could not confirm from the available sources: "
                )
                + "; ".join(phrases)
                + "."
            )
        if publication.get("omitted_request"):
            rendered += "\n\n" + (
                "প্রশ্নের একটি অংশের উত্তর এখানে দেওয়া হয়নি।"
                if bn
                else "Part of the question is not answered above."
            )
    return rendered


def _publication_context(prepared: _PreparedTurn) -> str:
    """Bind private approval to this request, canonical scope and exact source state."""
    return content_hash(
        json.dumps(
            {
                "owner": str(prepared.publication_owner),
                "scope": prepared.intent.scope.model_dump(mode="json"),
                "evidence_scope": prepared.evidence_scope,
                "runtime": {
                    key: prepared.retrieval_diagnostics.get(key)
                    for key in (
                        "index_build_id",
                        "source_metadata_generation",
                        "configuration_hash",
                        "config_snapshot_id",
                    )
                },
                "sources": [
                    {
                        "chunk_id": str(chunk.chunk_id),
                        "project_id": str(chunk.project_id),
                        "document_id": str(chunk.document_id),
                        "content_hash": content_hash(chunk.content),
                        "chunk_hash": chunk.chunk_hash,
                        "metadata": chunk.metadata,
                    }
                    for chunk in prepared.selected
                ],
            },
            sort_keys=True,
            ensure_ascii=False,
            default=str,
        )
    )


def _published_citations(
    content: str,
    citations: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    used: set[int] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Persist only used citation records; bind previews to published claim spans.

    The indexed evidence hashes and local offsets remain intact for replay.
    User locators and previews come from the actual verified claim evidence.
    """
    if used is None:
        used = {int(value) for value in re.findall(r"\[(\d+)\]", content)}
    retained: list[dict[str, Any]] = []
    remap: dict[int, int] = {}
    for old_index, citation in enumerate(citations, 1):
        if old_index not in used:
            continue
        remap[old_index] = len(retained) + 1
        evidence = []
        requirements = set()
        for claim in claims:
            if claim.get("verification") != "supported":
                continue
            for item in claim.get("evidence", []):
                if item.get("citation_index") == old_index:
                    evidence.append(item)
                    requirements.update(claim.get("requirement_ids", []))
        snapshot = dict(citation)
        if evidence:
            excerpts = list(
                dict.fromkeys(str(item["excerpt"]) for item in evidence if item.get("excerpt"))
            )
            snapshot["excerpt"] = " … ".join(excerpts) or None
            snapshot["supporting_spans"] = [
                item
                for item in citation.get("supporting_spans", [])
                if item.get("requirement_id") in requirements
            ]
            locations = {(item.get("char_start"), item.get("char_end")) for item in evidence}
            if len(locations) == 1:
                snapshot["char_start"], snapshot["char_end"] = next(iter(locations))
            else:
                snapshot["char_start"] = snapshot["char_end"] = None
            pages = {item.get("page_number") for item in evidence}
            snapshot["page_number"] = next(iter(pages)) if len(pages) == 1 else None
            snapshot["provenance_precision"] = (
                "exact_source_span"
                if len(locations) == 1 and all(value is not None for value in next(iter(locations)))
                else "multiple_source_spans"
                if any(item.get("char_start") is not None for item in evidence)
                else "unknown_source_locator"
            )
            if len(locations) > 1:
                snapshot["supporting_spans"] += [
                    {
                        "role": "published_claim_span",
                        "excerpt": item.get("excerpt"),
                        "page_number": item.get("page_number"),
                        "char_start": item.get("char_start"),
                        "char_end": item.get("char_end"),
                        "evidence_span_hash": item.get("evidence_span_hash"),
                    }
                    for item in evidence
                ]
        retained.append(snapshot)

    def renumber(text: str) -> str:
        return re.sub(r"\[(\d+)\]", lambda m: f"[{remap.get(int(m[1]), int(m[1]))}]", text)

    # A direct answer is rendered only after citation remapping.
    for claim in claims:
        if content:
            claim["text"] = renumber(str(claim.get("text") or ""))
        for item in claim.get("evidence", []):
            if item.get("citation_index") in remap:
                item["citation_index"] = remap[item["citation_index"]]
    return renumber(content), retained


def _period_keys(periods: Sequence[Any]) -> set[tuple[object, ...]]:
    """Compare requested periods by kind and years, whatever their source text."""
    keys: set[tuple[object, ...]] = set()
    for period in periods:
        item = period if isinstance(period, dict) else period.model_dump(mode="json")
        keys.add((item.get("kind"), item.get("start_year"), item.get("end_year")))
    return keys


def _user_facing_gap_details(values: list[Any]) -> list[str]:
    """Collapse coverage diagnostics into concise, non-identifier user language."""
    clean: list[str] = []
    seen: set[str] = set()
    for raw in values:
        value = re.sub(r"\s+", " ", str(raw)).strip(" ;\t\r\n")
        value = re.sub(r"\bR\d+\s*:\s*", "", value)
        value = re.sub(r"\bunproven governing dependency\s+R\d+\b", "", value, flags=re.I)
        value = re.sub(r"\b(?:requirement|dependency)\s+R\d+\b", "", value, flags=re.I)
        value = re.sub(r"\s+", " ", value).strip(" ;\t\r\n")
        if not value.strip(" .;!?") or re.fullmatch(r"R\d+", value, flags=re.I):
            continue
        key = value.casefold().rstrip(" .;!?")
        if key not in seen:
            seen.add(key)
            clean.append(value[:400])
    return clean or ["the applicable source rule and its period"]


def mentions_target(text: str, target: str) -> bool:
    return bool(re.search(rf"(?<!\w){re.escape(target)}(?!\w)", text, re.IGNORECASE))


def known_dependency_targets(snapshot: dict[str, Any], project: uuid.UUID) -> set[str]:
    """Use only missing modifiers identified by the scoped source metadata reader."""
    binding = snapshot.get("known_corpus_gap_binding") or {}
    if (
        binding.get("producer") != "source_metadata_dependency.v1"
        or binding.get("project_id") != str(project)
        or binding.get("index_build_id") != str(snapshot.get("index_build_id"))
        or binding.get("source_metadata_generation") != snapshot.get("source_metadata_generation")
        or snapshot.get("source_policy_effective_mode") != "enforce"
    ):
        return set()
    relationships = set(binding.get("relationship_ids") or [])
    return {
        str(target)
        for record in snapshot.get("modifies_expansion_records") or []
        if str(record.get("relationship_id")) in relationships
        and record.get("relationship_type") == "modifies"
        and record.get("outcome") == "not_in_active_index"
        for target in record.get("target_provisions") or []
        if target
    }
