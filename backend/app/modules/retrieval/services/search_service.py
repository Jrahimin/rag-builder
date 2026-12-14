"""HTTP-facing search orchestration."""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import (
    AIConfigPolicy,
    ModifiesExpansionMode,
    QueryTranslationConfig,
    RerankMode,
    RetrievalConfig,
    RetrievalStrategy,
)
from app.core.exceptions import BadRequestError, ServiceUnavailableError
from app.models.index_build import IndexBuild
from app.modules.retrieval.embedding_identity import (
    EmbeddingIdentity,
    QueryEmbedderFactory,
    identity_from_manifest,
    identity_from_vector_rows,
    incompatible_identity_error,
    unlabeled_identity_error,
)
from app.modules.retrieval.multilingual.translation import resolve_multilingual_plan
from app.modules.retrieval.repositories.chunk_embedding_repository import (
    ChunkEmbeddingRepository,
)
from app.modules.retrieval.repositories.index_build_repository import IndexBuildRepository
from app.modules.retrieval.repositories.retrieval_chunk_repository import RetrievalChunkRepository
from app.modules.retrieval.retrievers.base_retriever import BaseRetriever
from app.modules.retrieval.retrievers.hybrid_retriever import HybridRetriever
from app.modules.retrieval.retrievers.models import (
    CandidateHit,
    CandidateSource,
    RetrievalContext,
    RetrievalFilters,
)
from app.modules.retrieval.retrievers.result_hydrator import ResultHydrator
from app.modules.retrieval.retrievers.semantic_retriever import SemanticRetriever
from app.modules.retrieval.schemas.search import (
    RetrievalResult,
    SearchDiagnostics,
    SearchRequest,
    SearchResponse,
)
from app.modules.retrieval.services.duplicate_suppression_service import (
    DuplicateSuppressionService,
)
from app.modules.retrieval.source_policy import (
    ModifierExpansionOutcome,
    ModifierExpansionRecord,
    SourceMetadataReadPort,
    SourceMetadataScope,
    add_retrieval_provenance,
    apply_source_policy,
)
from app.platform.config.project_ai import SourcePolicyMode, cap_source_policy_mode
from app.platform.domain.content_hash import content_hash
from app.platform.domain.evidence_contracts import public_query_variant
from app.platform.domain.language_detection import detect_query_language_profile
from app.platform.domain.request_scope import RequestScope
from app.platform.providers.contracts.embedding import BaseEmbeddingProvider
from app.platform.providers.contracts.query_translation import BaseQueryTranslationProvider
from app.platform.providers.contracts.reranker import BaseRerankerProvider
from app.platform.providers.embedding_similarity import score_best_passages
from app.platform.providers.errors import ProviderError
from app.platform.providers.request_work import RequestWork, observe_stage

logger = structlog.get_logger(__name__)


class SearchService:
    """Project-scoped search entry point with semantic and hybrid strategies."""

    def __init__(
        self,
        session: AsyncSession,
        project_id: uuid.UUID,
        embedder: BaseEmbeddingProvider,
        reranker: BaseRerankerProvider,
        retrieval_config: RetrievalConfig,
        ai_policy: AIConfigPolicy | None = None,
        source_metadata: SourceMetadataReadPort | None = None,
        configured_source_policy_mode: SourcePolicyMode = SourcePolicyMode.OFF,
        configuration_hash: str | None = None,
        config_provenance: dict[str, Any] | None = None,
        pinned_source_metadata_generation: int | None = None,
        pinned_index_build_id: uuid.UUID | None = None,
        query_translator: BaseQueryTranslationProvider | None = None,
        query_translation_config: QueryTranslationConfig | None = None,
        persist_translation_text: bool = False,
        query_embedder_factory: QueryEmbedderFactory | None = None,
        work: RequestWork | None = None,
        pinned_reference_date: str | None = None,
        normalized_scope: dict[str, Any] | None = None,
    ) -> None:
        self._request_scope = dict(normalized_scope or {})
        self._session = session
        self._work = work
        self._pinned_reference_date = pinned_reference_date
        self._project_id = project_id
        self._embedder = embedder
        self._query_embedder_factory = query_embedder_factory
        self._reranker = reranker
        self._config = retrieval_config
        self._ai_policy = ai_policy or AIConfigPolicy()
        self._source_metadata = source_metadata
        self._configured_source_policy_mode = configured_source_policy_mode
        self._configuration_hash = configuration_hash
        self._config_provenance = config_provenance or {}
        self._pinned_source_metadata_generation = pinned_source_metadata_generation
        self._pinned_index_build_id = pinned_index_build_id
        self._query_translator = query_translator
        self._query_translation_config = query_translation_config or QueryTranslationConfig()
        self._persist_translation_text = persist_translation_text
        self._hydrator = ResultHydrator(session, project_id)
        self._builds = IndexBuildRepository(session, project_id)
        self._embeddings = ChunkEmbeddingRepository(session, project_id)
        self._duplicate_suppression = DuplicateSuppressionService(retrieval_config)
        self.resolved_query_embedder: BaseEmbeddingProvider | None = None

    @observe_stage("passage_scoring")
    async def _score_raw_passages(
        self, results: list[RetrievalResult], query: str, embedder: BaseEmbeddingProvider
    ) -> list[RetrievalResult]:
        """Score immutable final source text; tables remain indivisible proof units."""
        from app.platform.providers.contracts.embedding import EmbeddingPurpose

        try:
            vector = await embedder.embed_texts([query], purpose=EmbeddingPurpose.QUERY)
            best = await score_best_passages(
                embedder=embedder,
                query_vector=vector.vectors[0],
                texts={
                    row.chunk_id: row.content
                    for row in results
                    if row.metadata.get("element_type") != "table"
                },
                window_tokens=self._config.passage_window_tokens,
                overlap_tokens=self._config.passage_overlap_tokens,
                minimum_tokens=self._config.passage_min_tokens,
            )
        except ProviderError:
            return results
        output = []
        for row in results:
            winner = best.get(row.chunk_id)
            if winner is None:
                output.append(row)
                continue
            score, passage = winner
            output.append(
                row.model_copy(
                    update={
                        "passage_semantic_score": score,
                        "passage_char_start": passage.char_start,
                        "passage_char_end": passage.char_end,
                        "passage_score_method": "raw_span_v2",
                        "metadata": {
                            **row.metadata,
                            "passage_source_hash": content_hash(row.content),
                            "passage_span_hash": content_hash(passage.text),
                        },
                    }
                )
            )
        return output

    def set_request_scope(self, scope: dict[str, Any]) -> None:
        self._request_scope = dict(scope)

    async def pin_validated_preview(self, build_id: uuid.UUID) -> None:
        """Use a sealed Project build for acceptance without changing activation."""
        build = await self._builds.get_by_id(build_id)
        if build is None or str(build.state) != "validated" or build.validated_at is None:
            raise ServiceUnavailableError(
                message="Preview requires a validated Project index build.",
                code="preview_build_unavailable",
            )
        from app.modules.retrieval.structural_contract import verify_structural_build
        from app.platform.jobs.errors import PermanentJobError

        try:
            await verify_structural_build(self._session, self._project_id, build)
        except PermanentJobError as error:
            raise ServiceUnavailableError(
                message="Preview build failed structural validation.",
                code="preview_build_unavailable",
            ) from error
        self._pinned_index_build_id = build.id

    @observe_stage("retrieval")
    async def search(
        self,
        request: SearchRequest,
        *,
        for_public_response: bool = False,
        adjacent_to: list[uuid.UUID] | None = None,
        cited_chunk_ids: list[uuid.UUID] | None = None,
    ) -> SearchResponse:
        started = time.perf_counter()
        top_k = min(
            request.top_k or self._config.default_top_k,
            self._ai_policy.max_request_top_k,
        )
        diagnostics: list[str] = []
        request_strategy = getattr(request, "strategy", None)
        request_rerank = request.__dict__.get("rerank")
        if request_strategy is not None:
            diagnostics.append("strategy")
        if request_rerank is not None:
            diagnostics.append("rerank")
        if diagnostics:
            raise BadRequestError(
                message="The request contains Project-owned AI policy overrides.",
                code="request_policy_override_forbidden",
                context={"fields": diagnostics},
            )
        strategy = request_strategy or self._config.strategy
        if strategy not in self._ai_policy.enabled_retrieval_strategies:
            raise BadRequestError(
                message="The requested retrieval strategy is not enabled.",
                code="retrieval_strategy_not_enabled",
            )
        rerank_active = self._config.rerank_mode is not RerankMode.OFF
        active_build = (
            await self._builds.get_by_id(self._pinned_index_build_id)
            if self._pinned_index_build_id is not None
            else await self._builds.get_active()
        )
        if active_build is not None:
            self._request_scope = {**self._request_scope, "index_build_id": str(active_build.id)}
        source_scope, source_policy_status = await self._capture_source_scope(
            request.as_of,
            scoped_document_id=request.document_id,
            query=request.query,
        )
        if active_build is None:
            return self._empty_search_response(
                request,
                top_k=top_k,
                strategy=strategy,
                started=started,
                diagnostics=diagnostics,
                source_scope=source_scope,
                source_policy_status=source_policy_status,
                rerank_status="empty_corpus",
                embedding_identity_status="empty_corpus",
            )

        identity, query_embedder = await self._resolve_query_embedder(active_build)
        if (
            active_build.validated_at is not None
            and active_build.chunk_count
            == active_build.keyword_count
            == active_build.vector_count
            == 0
            and (active_build.manifest or {}).get("documents") == []
        ):
            return self._empty_search_response(
                request,
                top_k=top_k,
                strategy=strategy,
                started=started,
                diagnostics=diagnostics,
                source_scope=source_scope,
                source_policy_status=source_policy_status,
                rerank_status="empty_corpus",
                embedding_identity_status="matched",
                identity=identity,
                index_build_id=active_build.id,
                indexed_corpus_empty=True,
            )
        if self._work is not None:
            self._work.evidence_snapshot.update(
                {
                    "index_build_id": str(active_build.id),
                    "source_metadata_generation": source_scope.generation,
                    "embedding_set_version": active_build.embedding_set_version,
                    "normalized_scope": dict(self._request_scope),
                    "retrieval_as_of": source_scope.explicit_as_of.isoformat()
                    if source_scope.explicit_as_of
                    else None,
                    "retrieval_reference_date": source_scope.reference_date,
                    "retrieval_configuration_hash": self._configuration_hash,
                }
            )
        if self._work is not None:
            query_embedder = self._work.wrap(query_embedder)
        self.resolved_query_embedder = query_embedder
        adjacent_ids = (
            await RetrievalChunkRepository(self._session, self._project_id).adjacent_ids(
                adjacent_to, index_build_id=active_build.id
            )
            if adjacent_to is not None
            else None
        )
        if adjacent_to is not None and not adjacent_ids:
            # An empty neighbour set is a restriction, never an unrestricted corpus search.
            return self._empty_search_response(
                request,
                top_k=top_k,
                strategy=strategy,
                started=started,
                diagnostics=diagnostics,
                source_scope=source_scope,
                source_policy_status=source_policy_status,
                rerank_status="skipped",
                skipped_reason="empty_adjacent_restriction",
                embedding_identity_status="ok",
                identity=identity,
                index_build_id=active_build.id,
            )

        if cited_chunk_ids is not None:
            if adjacent_to is not None:
                raise ValueError("Choose cited passages or adjacent passages, not both")
            # A recall constraint only. The normal current-build, project, source
            # lifecycle, metadata and temporal filters still apply in retrieval.
            adjacent_ids = tuple(dict.fromkeys(cited_chunk_ids))[:24]

        candidate_top_k = min(max(top_k * 2, top_k + 5), 100)
        if source_scope.effective_mode is SourcePolicyMode.ENFORCE:
            # Consolidation happens after ranking. Pull the full bounded
            # candidate window so lower-ranked distinct source groups can fill
            # the requested result count when higher ranks contain revisions
            # from the same logical source.
            candidate_top_k = 100
        multilingual_plan = None
        translation_started = time.perf_counter()
        if strategy is RetrievalStrategy.HYBRID:
            mixed_retry = bool(
                self._work is not None
                and self._work.counts["ranked_retrieval_calls"] > 1
                and not self._work.counts["mixed_rewrite_attempts"]
                and detect_query_language_profile(request.query).is_mixed
            )
            if mixed_retry and self._work is not None:
                self._work.counts["mixed_rewrite_attempts"] += 1
            multilingual_plan = await resolve_multilingual_plan(
                request.query,
                manifest=active_build.manifest,
                translation_config=self._query_translation_config,
                translator=self._query_translator,
                persist_translation_text=self._persist_translation_text,
                document_id=request.document_id,
                allow_mixed_rewrite=mixed_retry,
            )
        if self._work is not None:
            self._work.timings["translation"] += round(
                (time.perf_counter() - translation_started) * 1000
            )
        context = RetrievalContext(
            project_id=self._project_id,
            query=request.query,
            index_build_id=active_build.id,
            embedding_set_version=active_build.embedding_set_version,
            filters=RetrievalFilters(
                document_id=request.document_id,
                metadata=dict(request.metadata_filter),
                chunk_ids=adjacent_ids,
            ),
            top_k=candidate_top_k,
            strategy=strategy,
            semantic_candidate_top_k=self._config.semantic_candidate_top_k,
            keyword_candidate_top_k=self._config.keyword_candidate_top_k,
            rrf_k=self._config.rrf_k,
            semantic_weight=self._config.semantic_weight,
            keyword_weight=self._config.keyword_weight,
            rerank_mode=self._config.rerank_mode,
            rerank_candidate_window=self._config.rerank_candidate_window,
            rerank_score_threshold=self._config.rerank_score_threshold,
            score_threshold=self._config.score_threshold,
            filterable_metadata_keys=tuple(self._config.filterable_metadata_keys),
            fts_regconfig=self._config.fts_regconfig,
            min_ocr_confidence=self._config.min_ocr_confidence,
            hnsw_ef_search=self._config.hnsw_ef_search,
            passage_scoring_enabled=False,  # Score only the final policy-selected raw results.
            passage_window_tokens=self._config.passage_window_tokens,
            passage_overlap_tokens=self._config.passage_overlap_tokens,
            passage_min_tokens=self._config.passage_min_tokens,
            metadata={"request_strategy": strategy.value},
            source_scope=source_scope,
            request_scope=RequestScope.model_validate(self._request_scope),
            multilingual_plan=multilingual_plan,
            persist_translation_text=self._persist_translation_text,
            modifies_expansion_mode=self._config.modifies_expansion_mode,
            max_related_sources=self._config.max_related_sources,
            max_relationship_candidates=self._config.max_relationship_candidates,
            source_metadata_reader=(
                self._source_metadata if source_scope.selectable is not None else None
            ),
        )

        retriever = self._build_retriever(strategy, query_embedder)
        reranked_candidates = await retriever.retrieve(context)
        # Hybrid retrieval carries request-level expansion records on its first
        # candidate. Capture them before policy, hydration or deduplication can
        # remove that carrier or choose a different first result.
        expansion_records = next(
            (
                _dict_list(candidate.metadata["modifies_expansion_records"])
                for candidate in reranked_candidates
                if "modifies_expansion_records" in candidate.metadata
            ),
            [],
        )
        reranked_candidate_count = len(reranked_candidates)
        policy = apply_source_policy(
            reranked_candidates,
            mode=source_scope.effective_mode,
            scoped_document_id=request.document_id,
        )
        candidates = add_retrieval_provenance(
            policy.candidates,
            index_build_id=active_build.id,
            source_scope=source_scope,
            configuration_hash=self._configuration_hash,
            config_provenance=self._config_provenance,
        )
        hydrated_results = await self._hydrator.hydrate(
            candidates, index_build_id=active_build.id, source_generation=source_scope.generation
        )
        candidate_trace = [
            _result_trace(result, rank=index)
            for index, result in enumerate(hydrated_results, start=1)
        ]
        suppression = self._duplicate_suppression.select(hydrated_results, limit=top_k)
        results = suppression.results
        if self._config.passage_scoring_enabled and results:
            results = await self._score_raw_passages(results, request.query, query_embedder)
            scored = {result.chunk_id: result for result in results}
            candidate_trace = [
                _result_trace(scored.get(result.chunk_id, result), rank=index)
                for index, result in enumerate(hydrated_results, 1)
            ]
        post_rerank_removal_reasons = (
            {
                **policy.observed_exclusion_counts,
                **policy.consolidation_counts,
            }
            if source_scope.effective_mode is SourcePolicyMode.ENFORCE
            else {}
        )
        hydration_removed = len(policy.candidates) - len(hydrated_results)
        if hydration_removed:
            post_rerank_removal_reasons["hydration_missing"] = hydration_removed
        for reason, count in suppression.suppressed_by_reason.items():
            post_rerank_removal_reasons[reason] = post_rerank_removal_reasons.get(reason, 0) + count

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.info(
            "search_complete",
            project_id=str(self._project_id),
            duration_ms=elapsed_ms,
            hit_count=len(results),
            top_k=top_k,
            strategy=strategy.value,
            rerank_active=rerank_active,
            duplicate_suppression_removed=suppression.suppressed_count,
            duplicate_suppression_reasons=suppression.suppressed_by_reason,
            diversity_deferred_reasons=suppression.deferred_by_reason,
            diversity_backfilled_count=suppression.backfilled_count,
        )
        rerank_metadata = (
            results[0].metadata
            if results
            else (
                policy.candidates[0].metadata
                if policy.candidates
                else (reranked_candidates[0].metadata if reranked_candidates else {})
            )
        )
        plan_diagnostics = dict(multilingual_plan.diagnostics) if multilingual_plan else {}
        if self._work is not None and plan_diagnostics.get("translation_attempts"):
            self._work.counts["translation_calls"] += int(plan_diagnostics["translation_attempts"])
            self._work.calls.append(
                {
                    "kind": "translation",
                    "provider": plan_diagnostics.get("translation_provider"),
                    "model": plan_diagnostics.get("translation_model"),
                    "attempts": plan_diagnostics["translation_attempts"],
                    "status": plan_diagnostics.get("translation_status"),
                    "duration_ms": plan_diagnostics.get("translation_latency_ms"),
                    "usage": plan_diagnostics.get("translation_usage"),
                    "provider_internal_retries": None,
                }
            )
        translation_meta = {**plan_diagnostics, **rerank_metadata}
        rerank_status = str(
            rerank_metadata.get(
                "rerank_status",
                (
                    "disabled"
                    if not rerank_active or strategy is not RetrievalStrategy.HYBRID
                    else "empty"
                ),
            )
        )
        planned_branches = (
            [branch.branch_id for branch in multilingual_plan.branches]
            if multilingual_plan is not None
            else []
        )
        public_results = (
            [_redact_translated_query_text(result) for result in results]
            if for_public_response and not self._persist_translation_text
            else results
        )
        return SearchResponse(
            results=public_results,
            query=request.query,
            top_k=top_k,
            diagnostics=SearchDiagnostics(
                strategy=strategy,
                duration_ms=elapsed_ms,
                rerank_requested=rerank_active and strategy is RetrievalStrategy.HYBRID,
                rerank_status=rerank_status,
                rerank_failure_reason=_optional_string(
                    rerank_metadata.get("rerank_failure_reason")
                ),
                reranker_provider=_optional_string(rerank_metadata.get("reranker_provider")),
                reranker_model=_optional_string(rerank_metadata.get("reranker_model")),
                reranker_version=_optional_string(rerank_metadata.get("reranker_version")),
                reranker_score_scale=_optional_string(rerank_metadata.get("reranker_score_scale")),
                best_semantic_score=max(
                    (
                        result.semantic_score
                        for result in results
                        if result.semantic_score is not None
                    ),
                    default=None,
                ),
                best_passage_semantic_score=max(
                    (
                        result.passage_semantic_score
                        for result in results
                        if result.passage_semantic_score is not None
                    ),
                    default=None,
                ),
                passage_score_method=next(
                    (
                        result.passage_score_method
                        for result in results
                        if result.passage_score_method is not None
                    ),
                    None,
                ),
                duplicate_suppression_input_count=suppression.input_count,
                duplicate_suppression_removed_count=suppression.suppressed_count,
                duplicate_suppression_reasons=suppression.suppressed_by_reason,
                diversity_deferred_reasons=suppression.deferred_by_reason,
                diversity_backfilled_count=suppression.backfilled_count,
                candidate_trace=[] if for_public_response else candidate_trace,
                selected_trace=(
                    []
                    if for_public_response
                    else [
                        _result_trace(result, rank=index)
                        for index, result in enumerate(results, start=1)
                    ]
                ),
                compatibility_diagnostics=diagnostics,
                as_of=request.as_of,
                source_policy_consolidation_reasons=policy.consolidation_counts,
                query_language_profile=_optional_string(
                    translation_meta.get("query_language_profile")
                ),
                corpus_language_inventory=_int_dict(
                    multilingual_plan.inventory.chunk_language_counts if multilingual_plan else {}
                ),
                translation_status=_optional_string(translation_meta.get("translation_status")),
                skipped_reason=_optional_string(translation_meta.get("skipped_reason")),
                translation_source_language=_optional_string(
                    translation_meta.get("translation_source_language")
                    or (
                        (
                            multilingual_plan.query_profile.exact_primary
                            or multilingual_plan.query_profile.profile
                        )
                        if multilingual_plan is not None
                        else None
                    )
                ),
                translation_provider=_optional_string(translation_meta.get("translation_provider")),
                translation_model=_optional_string(translation_meta.get("translation_model")),
                translation_prompt_version=_optional_string(
                    translation_meta.get("translation_prompt_version")
                ),
                translation_latency_ms=_optional_int(
                    translation_meta.get("translation_latency_ms")
                ),
                translation_usage=_any_dict(translation_meta.get("translation_usage")),
                translation_target_language=_optional_string(
                    translation_meta.get("translation_target_language")
                    or (multilingual_plan.target_language if multilingual_plan else None)
                ),
                translation_failure_reason=_optional_string(
                    translation_meta.get("translation_failure_reason")
                ),
                translation_attempts=_optional_int(translation_meta.get("translation_attempts")),
                translation_validation_reasons=_string_list(
                    translation_meta.get("translation_validation_reasons")
                ),
                translation_finish_reason=_optional_string(
                    translation_meta.get("translation_finish_reason")
                ),
                translated_query=(
                    multilingual_plan.translated_query
                    if multilingual_plan is not None
                    and (self._persist_translation_text or not for_public_response)
                    else None
                ),
                executed_branches=_string_list(translation_meta.get("executed_branches"))
                or planned_branches,
                skipped_branches=_string_list(translation_meta.get("skipped_branches"))
                or (
                    list(multilingual_plan.skipped_branches)
                    if multilingual_plan is not None
                    else []
                ),
                branch_candidate_counts=_int_dict(translation_meta.get("branch_candidate_counts")),
                query_variants=[
                    _query_variant_trace(
                        variant,
                        include_text=self._persist_translation_text
                        or variant.variant_id == "original",
                    )
                    for variant in (multilingual_plan.query_variants if multilingual_plan else ())
                ],
                language_routing_status=_optional_string(
                    translation_meta.get("language_routing_status")
                ),
                romanized_or_codeswitched=bool(
                    translation_meta.get("romanized_or_codeswitched", False)
                ),
                embedding_identity_status="matched",
                embedding_provider=identity.provider,
                embedding_model=identity.model,
                embedding_dimensions=identity.dimensions,
                embedding_set_version=identity.embedding_set_version,
                reranker_latency_ms=_optional_int(rerank_metadata.get("reranker_latency_ms")),
                reranker_usage=_any_dict(rerank_metadata.get("reranker_usage")),
                modifies_expansion_status=str(
                    rerank_metadata.get(
                        "modifies_expansion_status",
                        (
                            "disabled"
                            if self._config.modifies_expansion_mode is ModifiesExpansionMode.OFF
                            else "no_candidates"
                        ),
                    )
                ),
                modifies_expansion_depth=int(rerank_metadata.get("modifies_expansion_depth", 0)),
                relationship_discovery_status=str(
                    rerank_metadata.get("relationship_discovery_status", "not_assessed")
                ),
                unresolved_frontier_ids=list(rerank_metadata.get("unresolved_frontier_ids", [])),
                modifies_expansion_records=expansion_records,
                modifies_expansion_exclusion_reasons=_int_dict(
                    rerank_metadata.get("modifies_expansion_exclusion_reasons")
                ),
                modifies_authority_scope_status=str(
                    rerank_metadata.get("modifies_authority_scope_status", "not_applicable")
                ),
                modifies_authority_unscoped_count=_optional_int(
                    rerank_metadata.get("modifies_authority_unscoped_count")
                )
                or 0,
                related_source_count=_optional_int(rerank_metadata.get("related_source_count"))
                or 0,
                relationship_candidate_count=_optional_int(
                    rerank_metadata.get("relationship_candidate_count")
                )
                or 0,
                retrieved_candidate_count=(
                    _optional_int(rerank_metadata.get("retrieved_candidate_count"))
                    or reranked_candidate_count
                ),
                reranked_candidate_count=(
                    _optional_int(rerank_metadata.get("reranked_candidate_count"))
                    or reranked_candidate_count
                ),
                post_rerank_removed_count=sum(post_rerank_removal_reasons.values()),
                post_rerank_removal_reasons=post_rerank_removal_reasons,
                post_rerank_unfilled_slots=max(0, top_k - len(results)),
                evidence_funnel=_retrieval_evidence_funnel(
                    fused_count=(
                        _optional_int(rerank_metadata.get("retrieved_candidate_count"))
                        or reranked_candidate_count
                    ),
                    reranked_count=reranked_candidate_count,
                    policy_count=len(policy.candidates),
                    hydrated_count=len(hydrated_results),
                    deduped_count=len(results),
                    rerank_status=rerank_status,
                    policy_reasons=(
                        {
                            **policy.observed_exclusion_counts,
                            **policy.consolidation_counts,
                        }
                        if source_scope.effective_mode is SourcePolicyMode.ENFORCE
                        else {}
                    ),
                    hydration_removed=hydration_removed,
                    suppression_reasons=suppression.suppressed_by_reason,
                    rerank_stages=rerank_metadata.get("rerank_stages"),
                    top_k=top_k,
                ),
                **self._source_diagnostics(
                    source_scope,
                    index_build_id=active_build.id,
                    status=source_policy_status,
                ),
            ),
        )

    @observe_stage("exact_identity_recall")
    async def recall_indexed_identities(
        self,
        *,
        chunk_ids: list[uuid.UUID],
        query: str,
        document_id: uuid.UUID | None = None,
        metadata_filter: dict[str, str] | None = None,
        as_of: datetime | None = None,
    ) -> SearchResponse:
        """Hydrate bounded indexed identities without ranked retrieval."""
        started = time.perf_counter()
        strategy = self._config.strategy
        active_build = (
            await self._builds.get_by_id(self._pinned_index_build_id)
            if self._pinned_index_build_id is not None
            else await self._builds.get_active()
        )
        if active_build is not None:
            self._request_scope = {**self._request_scope, "index_build_id": str(active_build.id)}
        source_scope, source_policy_status = await self._capture_source_scope(
            as_of,
            scoped_document_id=document_id,
            query=query,
        )
        identities = list(dict.fromkeys(chunk_ids))[:24]
        if not identities:
            return self._identity_recall_response(
                query=query,
                as_of=as_of,
                started=started,
                strategy=strategy,
                results=[],
                source_scope=source_scope,
                source_policy_status=source_policy_status,
                identity_recall_status="empty_restriction",
                skipped_reason="empty_identity_restriction",
                rerank_status="skipped",
            )
        if active_build is None:
            return self._identity_recall_response(
                query=query,
                as_of=as_of,
                started=started,
                strategy=strategy,
                results=[],
                source_scope=source_scope,
                source_policy_status=source_policy_status,
                identity_recall_status="empty_corpus",
                skipped_reason="empty_corpus",
                rerank_status="empty_corpus",
            )
        allowed_keys = tuple(self._config.filterable_metadata_keys)
        sanitized_filter = {
            key: value for key, value in dict(metadata_filter or {}).items() if key in allowed_keys
        }
        membership = await RetrievalChunkRepository(
            self._session, self._project_id
        ).map_indexed_identities(
            identities,
            index_build_id=active_build.id,
            document_id=document_id,
            metadata_filter=sanitized_filter or None,
            source_scope=source_scope,
        )
        threshold = self._config.min_ocr_confidence
        candidates: list[CandidateHit] = []
        for index, chunk_id in enumerate(identities):
            metadata = membership.get(chunk_id)
            if metadata is None:
                continue
            if threshold is not None and not _passes_ocr_threshold(metadata, threshold):
                continue
            candidates.append(
                CandidateHit(
                    chunk_id=chunk_id,
                    score=1.0 - (index * 1e-6),
                    source=CandidateSource.EXACT_RECALL,
                    metadata=metadata,
                )
            )
        policy = apply_source_policy(
            candidates,
            mode=source_scope.effective_mode,
            scoped_document_id=document_id,
        )
        provenanced = add_retrieval_provenance(
            policy.candidates,
            index_build_id=active_build.id,
            source_scope=source_scope,
            configuration_hash=self._configuration_hash,
            config_provenance=self._config_provenance,
        )
        hydrated_results = await self._hydrator.hydrate(
            provenanced, index_build_id=active_build.id, source_generation=source_scope.generation
        )
        by_id = {result.chunk_id: result for result in hydrated_results}
        results = [by_id[item.chunk_id] for item in provenanced if item.chunk_id in by_id]
        (
            expansion_records,
            expansion_status,
            expansion_exclusions,
        ) = await self._identity_modifier_diagnostics(
            results,
            source_scope=source_scope,
            index_build_id=active_build.id,
            as_of=as_of,
            document_id=document_id,
        )
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        hydration_removed = len(provenanced) - len(hydrated_results)
        post_rerank_removal_reasons = (
            {
                **policy.observed_exclusion_counts,
                **policy.consolidation_counts,
            }
            if source_scope.effective_mode is SourcePolicyMode.ENFORCE
            else {}
        )
        if hydration_removed:
            post_rerank_removal_reasons["hydration_missing"] = hydration_removed
        return SearchResponse(
            results=results,
            query=query,
            top_k=max(len(identities), 1),
            diagnostics=SearchDiagnostics(
                strategy=strategy,
                duration_ms=elapsed_ms,
                rerank_requested=False,
                rerank_status="skipped",
                skipped_reason="exact_identity_recall",
                as_of=as_of,
                retrieved_candidate_count=len(results),
                reranked_candidate_count=0,
                post_rerank_removed_count=sum(post_rerank_removal_reasons.values()),
                post_rerank_removal_reasons=post_rerank_removal_reasons,
                identity_recall_status="exact",
                embedding_identity_status="not_required",
                modifies_expansion_status=expansion_status,
                modifies_expansion_records=expansion_records,
                modifies_expansion_exclusion_reasons=expansion_exclusions,
                **self._source_diagnostics(
                    source_scope,
                    index_build_id=active_build.id,
                    status=source_policy_status,
                ),
            ),
        )

    def _identity_recall_response(
        self,
        *,
        query: str,
        as_of: datetime | None,
        started: float,
        strategy: RetrievalStrategy,
        results: list[RetrievalResult],
        source_scope: SourceMetadataScope,
        source_policy_status: str,
        identity_recall_status: str,
        skipped_reason: str,
        rerank_status: str,
        index_build_id: uuid.UUID | None = None,
    ) -> SearchResponse:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return SearchResponse(
            results=results,
            query=query,
            top_k=1,
            diagnostics=SearchDiagnostics(
                strategy=strategy,
                duration_ms=elapsed_ms,
                rerank_requested=False,
                rerank_status=rerank_status,
                skipped_reason=skipped_reason,
                as_of=as_of,
                identity_recall_status=identity_recall_status,
                embedding_identity_status=(
                    "empty_corpus" if identity_recall_status == "empty_corpus" else "not_required"
                ),
                **self._source_diagnostics(
                    source_scope,
                    index_build_id=index_build_id,
                    status=source_policy_status,
                ),
            ),
        )

    async def _capture_source_scope(
        self,
        as_of: datetime | None,
        *,
        scoped_document_id: uuid.UUID | None = None,
        query: str = "",
    ) -> tuple[SourceMetadataScope, str]:
        if (
            as_of is None
            and self._pinned_reference_date is not None
            and datetime.now(UTC).date().isoformat() != self._pinned_reference_date
        ):
            # Do not turn implicit-current selection into historical activation semantics.
            # A midnight-crossing repair must restart instead of mixing reference dates.
            raise ProviderError(
                "Retrieval reference date changed",
                provider_name="retrieval",
                context={"reason": "reference_date_changed"},
            )
        deployment_cap = self._ai_policy.source_policy_deployment_cap
        effective_mode = cap_source_policy_mode(
            self._configured_source_policy_mode,
            deployment_cap,
        )
        if effective_mode is SourcePolicyMode.OFF and (
            self._config.modifies_expansion_mode is ModifiesExpansionMode.OFF
        ):
            return (
                SourceMetadataScope(
                    selectable=None,
                    generation=self._pinned_source_metadata_generation or 0,
                    configured_mode=self._configured_source_policy_mode,
                    effective_mode=SourcePolicyMode.OFF,
                    deployment_cap=deployment_cap.value,
                    reference_date=(as_of or datetime.now(UTC)).date().isoformat(),
                    explicit_as_of=as_of,
                ),
                "off",
            )
        if self._source_metadata is None:
            return (
                SourceMetadataScope(
                    selectable=None,
                    generation=self._pinned_source_metadata_generation or 0,
                    configured_mode=self._configured_source_policy_mode,
                    effective_mode=SourcePolicyMode.OFF,
                    deployment_cap=deployment_cap.value,
                    reference_date=(as_of or datetime.now(UTC)).date().isoformat(),
                    explicit_as_of=as_of,
                ),
                "unavailable_fallback_off",
            )
        try:
            scope = await self._source_metadata.capture(
                project_id=self._project_id,
                configured_mode=self._configured_source_policy_mode,
                deployment_cap=deployment_cap.value,
                as_of=as_of,
                generation=self._pinned_source_metadata_generation,
                scoped_document_id=scoped_document_id,
                **(
                    {"request_scope": self._request_scope}
                    if getattr(self._source_metadata, "supports_period_scope", False)
                    else {}
                ),
            )
        except SQLAlchemyError as exc:
            if effective_mode is SourcePolicyMode.ENFORCE:
                raise ServiceUnavailableError(
                    message="Source-aware retrieval is temporarily unavailable.",
                    code="source_policy_unavailable",
                ) from exc
            logger.warning(
                "source_policy_read_failed_falling_back",
                project_id=str(self._project_id),
                configured_mode=self._configured_source_policy_mode.value,
                effective_mode=effective_mode.value,
                error_type=type(exc).__name__,
            )
            return (
                SourceMetadataScope(
                    selectable=None,
                    generation=self._pinned_source_metadata_generation or 0,
                    configured_mode=self._configured_source_policy_mode,
                    effective_mode=SourcePolicyMode.OFF,
                    deployment_cap=deployment_cap.value,
                    reference_date=(as_of or datetime.now(UTC)).date().isoformat(),
                    explicit_as_of=as_of,
                ),
                "read_failed_fallback_off",
            )
        status = {
            SourcePolicyMode.OFF: "off",
            SourcePolicyMode.OBSERVE: "observed",
            SourcePolicyMode.ENFORCE: "enforced",
        }[scope.effective_mode]
        return scope, status

    def _source_diagnostics(
        self,
        scope: SourceMetadataScope,
        *,
        index_build_id: uuid.UUID | None,
        status: str,
    ) -> dict[str, Any]:
        return {
            "normalized_scope": dict(self._request_scope),
            "reference_date": scope.reference_date,
            "index_build_id": index_build_id,
            "source_metadata_generation": scope.generation,
            "source_policy_configured_mode": scope.configured_mode.value,
            "source_policy_effective_mode": scope.effective_mode.value,
            "source_policy_deployment_cap": scope.deployment_cap,
            "source_policy_status": status,
            "source_policy_exclusion_reasons": scope.exclusion_counts,
            "configuration_hash": self._configuration_hash,
            "config_provenance": dict(self._config_provenance),
        }

    async def _identity_modifier_diagnostics(
        self,
        results: list[RetrievalResult],
        *,
        source_scope: SourceMetadataScope,
        index_build_id: uuid.UUID,
        as_of: datetime | None,
        document_id: uuid.UUID | None = None,
    ) -> tuple[list[dict[str, Any]], str, dict[str, int]]:
        """Read current incoming modifiers without retrieving related chunks."""
        if self._source_metadata is None or not results:
            status = "disabled" if self._source_metadata is None else "no_retrieved_governed_bases"
            return [], status, {}
        base_revision_ids = tuple(
            dict.fromkeys(
                revision
                for result in results
                if (revision := _uuid_value(result.metadata.get("source_revision_id"))) is not None
            )
        )
        if not base_revision_ids:
            return [], "no_retrieved_governed_bases", {}
        try:
            records = await self._source_metadata.incoming_modifiers(
                project_id=self._project_id,
                base_revision_ids=base_revision_ids,
                generation=source_scope.generation,
                as_of=source_scope.explicit_as_of or as_of,
                index_build_id=index_build_id,
                **(
                    {"request_scope": self._request_scope}
                    if getattr(self._source_metadata, "supports_period_scope", False)
                    else {}
                ),
            )
        except Exception:
            logger.warning(
                "identity_modifies_expansion_read_failed",
                project_id=str(self._project_id),
            )
            unavailable = [
                ModifierExpansionRecord(
                    relationship_id=uuid.uuid5(revision, "discovery_unavailable"),
                    base_revision_id=revision,
                    base_document_id=next(
                        result.document_id
                        for result in results
                        if _uuid_value(result.metadata.get("source_revision_id")) == revision
                    ),
                    modifier_revision_id=uuid.UUID(int=0),
                    modifier_document_id=uuid.UUID(int=0),
                    modifier_effective_from=None,
                    modifier_published_date=None,
                    modifier_revision_number=None,
                    outcome=ModifierExpansionOutcome.DISCOVERY_UNAVAILABLE,
                ).diagnostic()
                for revision in base_revision_ids
            ]
            return unavailable, "unavailable", {"discovery_unavailable": len(unavailable)}
        exclusions: dict[str, int] = {}
        diagnostics = [item.diagnostic() for item in records]
        for item in records:
            if item.outcome.value == "expanded":
                continue
            exclusions[item.outcome.value] = exclusions.get(item.outcome.value, 0) + 1
        if document_id is not None:
            return diagnostics, "suppressed_document_scope", exclusions
        if not records:
            return [], "no_relationships", {}
        return diagnostics, "observe", exclusions

    def _empty_search_response(
        self,
        request: SearchRequest,
        *,
        top_k: int,
        strategy: RetrievalStrategy,
        started: float,
        diagnostics: list[str],
        source_scope: SourceMetadataScope,
        source_policy_status: str,
        rerank_status: str,
        embedding_identity_status: str,
        skipped_reason: str | None = None,
        identity: EmbeddingIdentity | None = None,
        index_build_id: uuid.UUID | None = None,
        indexed_corpus_empty: bool = False,
    ) -> SearchResponse:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return SearchResponse(
            results=[],
            query=request.query,
            top_k=top_k,
            diagnostics=SearchDiagnostics(
                strategy=strategy,
                duration_ms=elapsed_ms,
                rerank_requested=False,
                rerank_status=rerank_status,
                skipped_reason=skipped_reason,
                indexed_corpus_empty=indexed_corpus_empty,
                reranker_provider=None,
                reranker_model=None,
                reranker_version=None,
                compatibility_diagnostics=diagnostics,
                as_of=request.as_of,
                embedding_identity_status=embedding_identity_status,
                embedding_provider=None if identity is None else identity.provider,
                embedding_model=None if identity is None else identity.model,
                embedding_dimensions=None if identity is None else identity.dimensions,
                embedding_set_version=None if identity is None else identity.embedding_set_version,
                **self._source_diagnostics(
                    source_scope,
                    index_build_id=index_build_id,
                    status=source_policy_status,
                ),
            ),
        )

    async def _resolve_query_embedder(
        self, active_build: IndexBuild
    ) -> tuple[EmbeddingIdentity, BaseEmbeddingProvider]:
        identity = identity_from_manifest(active_build)
        if identity is None:
            rows = await self._embeddings.list_distinct_identities(active_build.id)
            identity = identity_from_vector_rows(active_build, rows)
        if identity is None:
            raise unlabeled_identity_error(index_build_id=getattr(active_build, "id", None))
        if self._query_embedder_factory is not None:
            try:
                embedder = self._query_embedder_factory(identity)
            except ProviderError as exc:
                raise ServiceUnavailableError(
                    "The active index build requires an embedding provider that is not "
                    "available. Keep the previous provider credentials until rollback is "
                    "no longer needed, or rebuild and activate a new index.",
                    code="embedding_provider_unavailable",
                    context={
                        "provider": identity.provider,
                        "model": identity.model,
                        "dimensions": identity.dimensions,
                        "embedding_set_version": identity.embedding_set_version,
                        "provider_error": str(exc),
                    },
                ) from exc
        else:
            embedder = self._embedder
        if not identity.matches(embedder):
            raise incompatible_identity_error(identity)
        return identity, embedder

    def _build_retriever(
        self,
        strategy: RetrievalStrategy,
        embedder: BaseEmbeddingProvider,
    ) -> BaseRetriever:
        if strategy is RetrievalStrategy.HYBRID:
            return HybridRetriever(
                self._session,
                self._project_id,
                embedder,
                self._reranker,
                fts_regconfig=self._config.fts_regconfig,
            )
        return SemanticRetriever(
            self._session,
            self._project_id,
            embedder,
        )


def _optional_string(value: object) -> str | None:
    return str(value) if value is not None else None


def _optional_int(value: object) -> int | None:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value]


def _int_dict(value: object) -> dict[str, int]:
    if not isinstance(value, dict):
        return {}
    output: dict[str, int] = {}
    for key, item in value.items():
        if isinstance(item, (int, float)) and not isinstance(item, bool):
            output[str(key)] = int(item)
    return output


def _any_dict(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _dict_list(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, dict)]


def _result_trace(result: RetrievalResult, *, rank: int) -> dict[str, Any]:
    """Return stable, sanitized retrieval facts without content or vectors."""
    branch_provenance = _branch_provenance(result.metadata)
    return {
        "rank": rank,
        "chunk_id": str(result.chunk_id),
        "document_id": str(result.document_id),
        "chunk_index": result.chunk_index,
        "retrieval_source": result.metadata.get("retrieval_source"),
        "score": result.score,
        "score_scale": result.metadata.get(
            "reranker_score_scale",
            "reciprocal_rank_fusion",
        ),
        "semantic_score": result.semantic_score,
        "rank_score": result.rank_score,
        "rerank_relevance_score": result.rerank_relevance_score,
        "passage_semantic_score": result.passage_semantic_score,
        "passage_score_method": result.passage_score_method,
        "passage_char_start": result.passage_char_start,
        "passage_char_end": result.passage_char_end,
        "rerank_status": result.metadata.get("rerank_status"),
        "rrf_rank": rank,
        "rrf_score": _fused_rrf_score(branch_provenance, result),
        "branch_provenance": branch_provenance,
        "original_dense": branch_provenance.get("original_dense"),
        "original_lexical": branch_provenance.get("original_lexical"),
        "translated_dense": _first_prefixed(branch_provenance, "translated_dense:"),
        "translated_lexical": _first_prefixed(branch_provenance, "translated_lexical:"),
    }


def _branch_provenance(metadata: dict[str, Any]) -> dict[str, dict[str, Any]]:
    contributions = metadata.get("rrf_contributions")
    if not isinstance(contributions, list):
        return {}
    provenance: dict[str, dict[str, Any]] = {}
    for item in contributions:
        if not isinstance(item, dict) or item.get("branch_id") is None:
            continue
        branch_id = str(item["branch_id"])
        provenance[branch_id] = {
            "rank": item.get("rank"),
            "score": item.get("raw_score"),
            "rrf": item.get("rrf"),
            "family": item.get("family"),
            "query_variant_id": item.get("query_variant_id"),
            "target_language": item.get("target_language"),
            "score_type": item.get("score_type"),
        }
    return provenance


def _fused_rrf_score(
    provenance: dict[str, dict[str, Any]],
    result: RetrievalResult,
) -> float:
    contributions = [
        float(item["rrf"])
        for item in provenance.values()
        if isinstance(item.get("rrf"), (int, float)) and not isinstance(item.get("rrf"), bool)
    ]
    if contributions:
        return sum(contributions)
    if result.rank_score is not None:
        return result.rank_score
    return result.score


def _first_prefixed(
    provenance: dict[str, dict[str, Any]],
    prefix: str,
) -> dict[str, Any] | None:
    for branch_id, payload in provenance.items():
        if branch_id.startswith(prefix):
            return {"branch_id": branch_id, **payload}
    return None


def _retrieval_evidence_funnel(
    *,
    fused_count: int,
    reranked_count: int,
    policy_count: int,
    hydrated_count: int,
    deduped_count: int,
    rerank_status: str,
    policy_reasons: dict[str, int],
    hydration_removed: int,
    suppression_reasons: dict[str, int],
    rerank_stages: dict[str, int | None] | None = None,
    top_k: int | None = None,
) -> dict[str, Any]:
    """Build the compact, stage-level retrieval portion of the evidence funnel."""
    loss_reasons: dict[str, dict[str, int]] = {}
    rerank_removed = (rerank_stages or {}).get("below_score_floor")
    if rerank_removed and rerank_status == "applied":
        loss_reasons["reranked"] = {"below_rerank_score_threshold": rerank_removed}
    if policy_reasons:
        loss_reasons["policy_survived"] = dict(policy_reasons)
    if hydration_removed:
        loss_reasons["hydrated"] = {"missing_chunk": hydration_removed}
    if suppression_reasons:
        loss_reasons["deduped"] = dict(suppression_reasons)
    return {
        "fused": fused_count,
        "rerank_stages": rerank_stages,
        "rerank_fallback": rerank_status in {"empty", "unavailable"},
        "top_k": top_k,
        "top_k_excluded": suppression_reasons.get("result_limit", 0),
        "reranked": reranked_count,
        "policy_survived": policy_count,
        "hydrated": hydrated_count,
        "deduped": deduped_count,
        "assessed": 0,
        "admitted": 0,
        "context_selected": 0,
        "cited": 0,
        "supported_claims": 0,
        "rerank_status": rerank_status,
        "grounding_path": None,
        "loss_reasons": loss_reasons,
        "would_have_blocked": False,
        "outcome": "retrieved",
    }


def _redact_translated_query_text(result: RetrievalResult) -> RetrievalResult:
    return result.model_copy(
        update={
            "query_variants": tuple(
                public_query_variant(variant, include_text=False)
                for variant in result.query_variants
            )
        }
    )


def _query_variant_trace(variant: object, *, include_text: bool) -> dict[str, Any]:
    """Return provenance while respecting translated-query persistence policy."""
    kind = getattr(variant, "kind", None)
    return {
        "variant_id": str(getattr(variant, "variant_id", "")),
        "kind": getattr(kind, "value", str(kind) if kind is not None else None),
        "language": str(getattr(variant, "language", "und")),
        "text": str(getattr(variant, "text", "")) if include_text else None,
        "source_variant_id": getattr(variant, "source_variant_id", None),
        "translation_provider": getattr(variant, "translation_provider", None),
        "translation_model": getattr(variant, "translation_model", None),
        "translation_prompt_version": getattr(variant, "translation_prompt_version", None),
    }


def _passes_ocr_threshold(metadata: dict[str, Any], threshold: float) -> bool:
    raw = metadata.get("ocr_confidence")
    if raw is None:
        return True
    try:
        return float(raw) >= threshold
    except (TypeError, ValueError):
        return True


def _uuid_value(value: object) -> uuid.UUID | None:
    if value is None or value == "":
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None
