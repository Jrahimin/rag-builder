"""Failure behavior for hybrid reranking."""

from __future__ import annotations

import uuid
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.core.config import RerankMode, RetrievalStrategy
from app.core.exceptions import ServiceUnavailableError
from app.modules.retrieval.language_scope import LanguageScope
from app.modules.retrieval.multilingual.planner import (
    BRANCH_ORIGINAL_DENSE,
    BRANCH_ORIGINAL_LEXICAL,
    BRANCH_TRANSLATED_DENSE,
    BRANCH_TRANSLATED_LEXICAL,
    LanguageInventory,
    MultilingualRetrievalPlan,
    RetrievalBranch,
    plan_original_branches,
    plan_translated_branches,
)
from app.modules.retrieval.retrievers.hybrid_retriever import (
    SEARCH_PLACES,
    HybridRetriever,
    _interleave,
    _rerank_skip_reason,
)
from app.modules.retrieval.retrievers.models import (
    CandidateHit,
    CandidateSource,
    RetrievalContext,
    RetrievalFilters,
)
from app.modules.retrieval.retrievers.semantic_retriever import SemanticRetrievalBatch
from app.platform.domain.evidence_contracts import QueryVariant, QueryVariantKind
from app.platform.domain.language_detection import detect_query_language_profile
from app.platform.providers.contracts.embedding import EmbeddingBatchResult
from app.platform.providers.contracts.reranker import RerankResponse, RerankResult, RerankScoreScale
from app.platform.providers.errors import (
    ProviderError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from app.platform.providers.implementations.noop_reranker import NoopRerankerProvider
from app.platform.providers.request_work import RequestWork

pytestmark = pytest.mark.unit


def _context(*, rerank_enabled: bool = False) -> RetrievalContext:
    return RetrievalContext(
        project_id=uuid.uuid4(),
        query="refund policy",
        embedding_set_version=2,
        filters=RetrievalFilters(),
        top_k=5,
        strategy=RetrievalStrategy.HYBRID,
        semantic_candidate_top_k=10,
        keyword_candidate_top_k=10,
        rrf_k=60,
        semantic_weight=1.0,
        keyword_weight=1.0,
        rerank_mode=RerankMode.ALWAYS if rerank_enabled else RerankMode.OFF,
        rerank_candidate_window=5,
        rerank_score_threshold=None,
        score_threshold=None,
        filterable_metadata_keys=(),
        index_build_id=uuid.uuid4(),
    )


async def test_keyword_only_candidate_gets_batch_semantic_score_backfill() -> None:
    semantic_id = uuid.uuid4()
    keyword_id = uuid.uuid4()
    retriever = HybridRetriever.__new__(HybridRetriever)
    retriever._semantic = AsyncMock()
    retriever._semantic.retrieve_batch.return_value = SemanticRetrievalBatch(
        hits=[
            CandidateHit(
                semantic_id,
                0.8,
                CandidateSource.SEMANTIC,
                semantic_score=0.8,
            )
        ],
        query_vector=[0.1, 0.2],
        provider="provider",
        model="model",
    )
    retriever._semantic.score_chunk_ids.return_value = {keyword_id: 0.65}
    retriever._keyword = AsyncMock()
    retriever._keyword.retrieve.return_value = [
        CandidateHit(keyword_id, 9.0, CandidateSource.KEYWORD)
    ]

    results = await retriever.retrieve(_context())

    by_id = {result.chunk_id: result for result in results}
    assert by_id[semantic_id].semantic_score == 0.8
    assert by_id[keyword_id].semantic_score == 0.65
    retriever._semantic.score_chunk_ids.assert_awaited_once()


async def test_keyword_only_candidate_without_a_vector_is_logged_as_missing_evidence() -> None:
    keyword_id = uuid.uuid4()
    retriever = HybridRetriever.__new__(HybridRetriever)
    retriever._semantic = AsyncMock()
    retriever._semantic.retrieve_batch.return_value = SemanticRetrievalBatch(
        hits=[],
        query_vector=[0.1, 0.2],
        provider="provider",
        model="model",
    )
    retriever._semantic.score_chunk_ids.return_value = {}
    retriever._keyword = AsyncMock()
    retriever._keyword.retrieve.return_value = [
        CandidateHit(keyword_id, 9.0, CandidateSource.KEYWORD)
    ]

    with patch("app.modules.retrieval.retrievers.hybrid_retriever.logger") as logger:
        results = await retriever.retrieve(_context())

    assert results[0].semantic_score is None
    logger.warning.assert_called_once()
    assert logger.warning.call_args.args[0] == "semantic_score_backfill_missing_vectors"


async def test_passthrough_reranker_skips_content_load_and_keeps_fused_source() -> None:
    chunk_id = uuid.uuid4()
    retriever = HybridRetriever.__new__(HybridRetriever)
    retriever._semantic = AsyncMock()
    retriever._semantic.retrieve_batch.return_value = SemanticRetrievalBatch(
        hits=[CandidateHit(chunk_id, 0.8, CandidateSource.SEMANTIC, semantic_score=0.8)],
        query_vector=[0.1, 0.2],
        provider="provider",
        model="model",
    )
    retriever._keyword = AsyncMock()
    retriever._keyword.retrieve.return_value = []
    retriever._content_loader = AsyncMock()
    retriever._reranker = NoopRerankerProvider()

    results = await retriever.retrieve(_context(rerank_enabled=True))

    retriever._content_loader.load_texts.assert_not_called()
    assert results[0].source is CandidateSource.HYBRID
    assert results[0].metadata["rerank_status"] == "passthrough"
    assert results[0].metadata["reranker_score_scale"] == "reciprocal_rank_fusion"


async def test_reranker_unavailable_preserves_fused_order_and_marks_fallback() -> None:
    chunk_id = uuid.uuid4()
    retriever = HybridRetriever.__new__(HybridRetriever)
    retriever._content_loader = AsyncMock()
    retriever._content_loader.load_texts.return_value = {chunk_id: "refund policy"}
    retriever._reranker = AsyncMock()
    retriever._reranker.rerank.side_effect = ProviderError(
        "offline",
        provider_name="learned-reranker",
    )
    context = _context(rerank_enabled=True)
    fused = [CandidateHit(chunk_id, 0.03, CandidateSource.HYBRID)]

    result = await retriever._rerank_candidates(context, fused)

    assert [item.chunk_id for item in result] == [chunk_id]
    assert result[0].metadata["rerank_status"] == "unavailable"
    assert result[0].metadata["rerank_failure_reason"] == "unavailable"
    assert result[0].metadata["reranker_provider"] == "learned-reranker"


@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        (ProviderTimeoutError("slow", provider_name="learned-reranker"), "timeout"),
        (ProviderRateLimitError("busy", provider_name="learned-reranker"), "rate_limit"),
    ],
)
async def test_reranker_fail_open_records_sanitized_failure_reason(
    exc: ProviderError,
    reason: str,
) -> None:
    chunk_id = uuid.uuid4()
    retriever = HybridRetriever.__new__(HybridRetriever)
    retriever._content_loader = AsyncMock()
    retriever._content_loader.load_texts.return_value = {chunk_id: "refund policy"}
    retriever._reranker = AsyncMock()
    retriever._reranker.rerank.side_effect = exc
    fused = [CandidateHit(chunk_id, 0.03, CandidateSource.HYBRID)]

    result = await retriever._rerank_candidates(_context(rerank_enabled=True), fused)

    assert [item.chunk_id for item in result] == [chunk_id]
    assert result[0].metadata["rerank_status"] == "unavailable"
    assert result[0].metadata["rerank_failure_reason"] == reason


async def test_applied_rerank_copies_relevance_onto_evidence_fields() -> None:
    chunk_id = uuid.uuid4()
    retriever = HybridRetriever.__new__(HybridRetriever)
    retriever._content_loader = AsyncMock()
    retriever._content_loader.load_texts.return_value = {chunk_id: "উৎসে কর সংগ্রহের খাত"}
    retriever._reranker = AsyncMock()
    retriever._reranker.rerank.return_value = RerankResponse(
        results=[RerankResult(chunk_id=chunk_id, score=0.81)],
        provider="cohere",
        model="rerank-v4.0-pro",
        provider_version="1",
        score_scale=RerankScoreScale.MODEL_RELEVANCE,
        latency_ms=12,
    )
    fused = [
        CandidateHit(chunk_id, 0.03, CandidateSource.HYBRID, semantic_score=0.22),
    ]

    result = await retriever._rerank_candidates(_context(rerank_enabled=True), fused)

    assert result[0].rerank_relevance_score == pytest.approx(0.81)
    assert result[0].evidence_relevance_score == pytest.approx(0.81)
    assert result[0].evidence_score_method == "reranker_relevance"
    assert result[0].metadata["rerank_status"] == "applied"
    retriever._reranker.rerank.assert_awaited_once()


async def test_rerank_provider_work_is_recorded_once() -> None:
    chunk_id = uuid.uuid4()
    work = RequestWork(uuid.uuid4())
    retriever = HybridRetriever.__new__(HybridRetriever)
    retriever._embedder = SimpleNamespace(work=work)
    retriever._content_loader = AsyncMock()
    retriever._content_loader.load_texts.return_value = {chunk_id: "refund policy"}
    retriever._reranker = AsyncMock()
    retriever._reranker.provider_name = "cohere"
    retriever._reranker.model_name = "rerank-v4.0-pro"
    retriever._reranker.rerank.return_value = RerankResponse(
        results=[RerankResult(chunk_id=chunk_id, score=0.81)],
        provider="cohere",
        model="rerank-v4.0-pro",
        provider_version="1",
        score_scale=RerankScoreScale.MODEL_RELEVANCE,
        latency_ms=12,
    )
    fused = [CandidateHit(chunk_id, 0.03, CandidateSource.HYBRID, semantic_score=0.22)]

    with work.stage("reranking"):
        await retriever._rerank_candidates(_context(rerank_enabled=True), fused)

    snapshot = work.snapshot()
    rerank_calls = [call for call in snapshot["provider_calls"] if call["kind"] == "rerank"]
    assert len(rerank_calls) == 1
    assert snapshot["counts"]["rerank_calls"] == 1
    assert snapshot["calls_by_purpose"]["reranking"] == 1
    assert any(span.get("provider_call_indexes") == [0] for span in snapshot["spans"]["items"])


async def test_reranker_receives_and_returns_the_full_bounded_window() -> None:
    chunk_ids = [uuid.uuid4() for _ in range(7)]
    retriever = HybridRetriever.__new__(HybridRetriever)
    retriever._content_loader = AsyncMock()
    retriever._content_loader.load_texts.return_value = {
        chunk_id: f"candidate-{index}" for index, chunk_id in enumerate(chunk_ids)
    }
    retriever._reranker = AsyncMock()
    retriever._reranker.rerank.return_value = RerankResponse(
        results=[
            RerankResult(chunk_id=chunk_id, score=0.9 - index / 100)
            for index, chunk_id in enumerate(chunk_ids[:5])
        ],
        provider="cohere",
        model="rerank-v4.0-pro",
        provider_version="1",
        score_scale=RerankScoreScale.MODEL_RELEVANCE,
        latency_ms=12,
    )
    fused = [
        CandidateHit(chunk_id, 0.1 - index / 100, CandidateSource.HYBRID)
        for index, chunk_id in enumerate(chunk_ids)
    ]

    result = await retriever._rerank_candidates(_context(rerank_enabled=True), fused)

    request = retriever._reranker.rerank.await_args.args[0]
    assert len(request.candidates) == 5
    assert request.top_n == 5
    assert [item.chunk_id for item in result] == chunk_ids[:5]


async def test_passage_scoring_keeps_raw_cosine_and_winning_offsets() -> None:
    chunk_id = uuid.uuid4()
    retriever = HybridRetriever.__new__(HybridRetriever)
    retriever._content_loader = AsyncMock()
    retriever._content_loader.load_raw_texts.return_value = {
        chunk_id: " ".join(f"token-{index}" for index in range(40))
    }
    retriever._embedder = AsyncMock()
    retriever._embedder.embed_texts.return_value = EmbeddingBatchResult(
        vectors=[[0.8, 0.6], [0.2, 0.98]],
        provider="test",
        model="test",
        dimensions=2,
        provider_version="1",
    )
    context = _context()
    context = replace(
        context,
        passage_window_tokens=24,
        passage_overlap_tokens=8,
        passage_min_tokens=8,
    )

    results = await retriever._score_passage_evidence(
        context,
        [CandidateHit(chunk_id, 0.03, CandidateSource.HYBRID, semantic_score=0.2)],
        query_vector=[1.0, 0.0],
    )

    assert results[0].metadata["passage_semantic_score"] == pytest.approx(0.8)
    assert results[0].metadata["passage_char_start"] == 0
    assert results[0].metadata["passage_char_end"] > 0
    assert results[0].semantic_score == 0.2


async def test_translated_plan_runs_target_language_dense_and_lexical() -> None:
    original_id = uuid.uuid4()
    translated_id = uuid.uuid4()
    translated_query = "উৎসে কর সংগ্রহের খাত"
    scope = LanguageScope.translated_target("bn")
    profile = detect_query_language_profile("what are the source tax deduction areas?")
    plan = MultilingualRetrievalPlan(
        query_profile=profile,
        inventory=LanguageInventory(
            schema_version="2026-08-18.v1",
            chunk_language_counts={"bn": 8},
            document_language_counts={"bn": 1},
            is_legacy=False,
        ),
        translation_status="applied",
        target_language="bn",
        translated_query=translated_query,
        branches=(
            RetrievalBranch(
                branch_id=BRANCH_ORIGINAL_DENSE,
                family=BRANCH_ORIGINAL_DENSE,
                query="what are the source tax deduction areas?",
                language_scope=None,
            ),
            RetrievalBranch(
                branch_id=BRANCH_ORIGINAL_LEXICAL,
                family=BRANCH_ORIGINAL_LEXICAL,
                query="what are the source tax deduction areas?",
                language_scope=None,
            ),
            RetrievalBranch(
                branch_id=f"{BRANCH_TRANSLATED_DENSE}:bn",
                family=BRANCH_TRANSLATED_DENSE,
                query=translated_query,
                language_scope=scope,
                target_language="bn",
                record_semantic_score=False,
            ),
            RetrievalBranch(
                branch_id=f"{BRANCH_TRANSLATED_LEXICAL}:bn",
                family=BRANCH_TRANSLATED_LEXICAL,
                query=translated_query,
                language_scope=scope,
                target_language="bn",
            ),
        ),
        skipped_branches=(),
        diagnostics={"translation_status": "applied"},
    )
    retriever = HybridRetriever.__new__(HybridRetriever)
    retriever._semantic = AsyncMock()
    retriever._semantic.retrieve_batch.side_effect = [
        SemanticRetrievalBatch(
            hits=[
                CandidateHit(
                    original_id,
                    0.21,
                    CandidateSource.SEMANTIC,
                    semantic_score=0.21,
                )
            ],
            query_vector=[0.1, 0.2],
            provider="provider",
            model="model",
        ),
        SemanticRetrievalBatch(
            hits=[
                CandidateHit(
                    translated_id,
                    0.71,
                    CandidateSource.SEMANTIC,
                    metadata={"translated_dense_score": 0.71},
                )
            ],
            query_vector=[0.3, 0.4],
            provider="provider",
            model="model",
        ),
    ]
    retriever._semantic.score_chunk_ids.return_value = {translated_id: 0.18}
    retriever._keyword = AsyncMock()
    retriever._keyword.retrieve.side_effect = [
        [],
        [CandidateHit(translated_id, 12.4, CandidateSource.KEYWORD)],
    ]
    retriever._reranker = NoopRerankerProvider()

    results = await retriever.retrieve(
        replace(
            _context(),
            multilingual_plan=plan,
            query="what are the source tax deduction areas?",
        )
    )

    dense_calls = retriever._semantic.retrieve_batch.await_args_list
    lexical_calls = retriever._keyword.retrieve.await_args_list
    assert dense_calls[0].kwargs["query"] == "what are the source tax deduction areas?"
    assert dense_calls[1].kwargs["query"] == translated_query
    assert dense_calls[1].kwargs["language_scope"] is scope
    assert lexical_calls[0].kwargs["query"] == "what are the source tax deduction areas?"
    assert lexical_calls[1].kwargs["query"] == translated_query
    assert lexical_calls[1].kwargs["language_scope"] is scope
    by_id = {result.chunk_id: result for result in results}
    translated = by_id[translated_id]
    contributions = {item["branch_id"]: item for item in translated.metadata["rrf_contributions"]}
    assert f"{BRANCH_TRANSLATED_DENSE}:bn" in contributions
    assert f"{BRANCH_TRANSLATED_LEXICAL}:bn" in contributions
    assert "translated_query" not in translated.metadata
    assert translated.metadata["translation_status"] == "applied"


def test_cross_language_rerank_skips_when_inventory_matches_query() -> None:
    context = replace(_context(rerank_enabled=True), rerank_mode=RerankMode.CROSS_LANGUAGE)
    assert _rerank_skip_reason(context) == "skipped_same_language"

    plan = MultilingualRetrievalPlan(
        query_profile=detect_query_language_profile("source tax"),
        inventory=LanguageInventory(
            schema_version="2026-08-18.v1",
            chunk_language_counts={"bn": 8},
            document_language_counts={"bn": 1},
            is_legacy=False,
        ),
        translation_status="disabled",
        target_language=None,
        translated_query=None,
        branches=(),
        skipped_branches=(),
        diagnostics={},
        cross_language_target="bn",
    )
    assert (
        _rerank_skip_reason(
            replace(
                _context(rerank_enabled=True),
                rerank_mode=RerankMode.CROSS_LANGUAGE,
                multilingual_plan=plan,
            )
        )
        is None
    )
    assert (
        _rerank_skip_reason(replace(_context(rerank_enabled=True), rerank_mode=RerankMode.OFF))
        == "disabled"
    )


def test_funnel_counts_only_observed_rerank_threshold_losses():
    from app.modules.retrieval.services.search_service import _retrieval_evidence_funnel

    stages = {"windowed": 10, "text_loaded": 8, "sent": 8, "returned": 7, "below_score_floor": 2}
    funnel = _retrieval_evidence_funnel(
        fused_count=30,
        reranked_count=5,
        policy_count=5,
        hydrated_count=5,
        deduped_count=4,
        rerank_status="applied",
        policy_reasons={},
        hydration_removed=0,
        suppression_reasons={"result_limit": 1},
        rerank_stages=stages,
        top_k=4,
    )
    assert funnel["loss_reasons"]["reranked"] == {"below_rerank_score_threshold": 2}
    assert funnel["top_k_excluded"] == 1 and funnel["rerank_stages"] == stages


class _QueryReranker:
    """Scores each candidate per query, as a cross-encoder would."""

    provider_name = "cohere"
    model_name = "rerank-test"
    provider_version = "1"
    is_passthrough = False

    def __init__(self, scores: dict[str, dict[uuid.UUID, float]], failing: str = "") -> None:
        self._scores = scores
        self._failing = failing

    async def rerank(self, request: object) -> RerankResponse:
        if request.query == self._failing:
            raise ProviderError("down", provider_name="cohere")
        scored = self._scores[request.query]
        results = [
            RerankResult(chunk_id=item.chunk_id, score=scored.get(item.chunk_id, 0.05))
            for item in request.candidates
        ]
        return RerankResponse(
            results=sorted(results, key=lambda item: -item.score),
            provider="cohere",
            model="rerank-test",
            provider_version="1",
            score_scale=RerankScoreScale.MODEL_RELEVANCE,
            latency_ms=1,
        )


async def _search_with_rule_plan(*, failing: str = "") -> tuple[list[CandidateHit], uuid.UUID]:
    """Ten rate tables look like the question; only the planned search finds the exemption."""
    rates = [uuid.uuid4() for _ in range(10)]
    exemption = uuid.uuid4()
    question, search = "How much tax on my salary?", "exempt part of salary income"
    variants = (
        QueryVariant("original", QueryVariantKind.ORIGINAL, "en", question),
        QueryVariant("search:1", QueryVariantKind.TRANSLATED, "en", search),
    )
    plan = MultilingualRetrievalPlan(
        query_profile=detect_query_language_profile(question),
        inventory=LanguageInventory("v1", {"en": 11}, {"en": 1}, is_legacy=False),
        translation_status="applied",
        target_language=None,
        translated_query=None,
        branches=(
            *plan_original_branches(question, detect_query_language_profile(question)),
            *plan_translated_branches(search, "en", "search:1"),
        ),
        skipped_branches=(),
        query_variants=variants,
    )
    retriever = HybridRetriever.__new__(HybridRetriever)
    retriever._embedder = SimpleNamespace(work=None)
    retriever._semantic = AsyncMock()
    retriever._semantic.score_chunk_ids.return_value = {}
    retriever._semantic.retrieve_batch.side_effect = [
        SemanticRetrievalBatch(
            hits=[CandidateHit(key, 0.5, CandidateSource.SEMANTIC) for key in keys],
            query_vector=[0.1],
            provider="provider",
            model="model",
        )
        for keys in (rates, [rates[0], exemption])
    ]
    retriever._keyword = AsyncMock()
    retriever._keyword.retrieve.return_value = []
    retriever._content_loader = AsyncMock()
    retriever._content_loader.load_texts.side_effect = lambda ids: dict.fromkeys(ids, "text")
    retriever._reranker = _QueryReranker(
        {
            question: {key: 0.9 - index / 100 for index, key in enumerate(rates)},
            search: {exemption: 0.95},
        },
        failing=failing,
    )
    results = await retriever.retrieve(
        replace(_context(rerank_enabled=True), query=question, multilingual_plan=plan)
    )
    return results, exemption


async def test_rule_search_keeps_a_passage_the_question_would_rank_last() -> None:
    results, exemption = await _search_with_rule_plan()

    assert len(results) == 5
    assert results[1].chunk_id == exemption
    assert results[1].rerank_relevance_score == pytest.approx(0.95)
    assert len({hit.chunk_id for hit in results}) == 5


async def test_failed_rule_search_ranking_keeps_the_question_ranking() -> None:
    results, exemption = await _search_with_rule_plan(failing="exempt part of salary income")

    assert len(results) == 5
    assert results[-1].chunk_id == exemption
    assert all(hit.metadata["rerank_status"] == "applied" for hit in results)


def test_three_rule_searches_leave_most_places_to_the_question() -> None:
    def ranking(size: int) -> list[CandidateHit]:
        return [CandidateHit(uuid.uuid4(), 0.9, CandidateSource.RERANK) for _ in range(size)]

    question = ranking(20)
    context = _interleave([question, *(ranking(SEARCH_PLACES) for _ in range(3))])[:20]

    kept = [hit for hit in context if hit in question]
    assert kept == question[:14]


async def _search_with_embedding_failures(failures: list[bool]) -> list[CandidateHit]:
    """One dense and one lexical branch per query; `failures` marks the dense calls that fail."""
    profile = detect_query_language_profile("refund policy")
    plan = MultilingualRetrievalPlan(
        query_profile=profile,
        inventory=LanguageInventory(
            schema_version="2026-08-18.v1",
            chunk_language_counts={"bn": 8},
            document_language_counts={"bn": 1},
            is_legacy=False,
        ),
        translation_status="applied",
        target_language="bn",
        translated_query="ফেরত নীতি",
        branches=plan_original_branches("refund policy", profile)
        + plan_translated_branches("ফেরত নীতি", "bn"),
        skipped_branches=(),
        diagnostics={},
    )
    retriever = HybridRetriever.__new__(HybridRetriever)
    retriever._semantic = AsyncMock()
    retriever._semantic.retrieve_batch.side_effect = [
        ProviderError("embed failed", provider_name="cohere")
        if failed
        else SemanticRetrievalBatch(hits=[], query_vector=[0.1], provider="p", model="m")
        for failed in failures
    ]
    retriever._semantic.score_chunk_ids.return_value = {}
    retriever._keyword = AsyncMock()
    retriever._keyword.retrieve.return_value = [
        CandidateHit(uuid.uuid4(), 9.0, CandidateSource.KEYWORD)
    ]
    retriever._reranker = NoopRerankerProvider()
    return await retriever.retrieve(replace(_context(), multilingual_plan=plan))


async def test_search_is_unavailable_when_every_vector_search_fails() -> None:
    with pytest.raises(ServiceUnavailableError) as caught:
        await _search_with_embedding_failures([True, True])

    assert caught.value.code == "search_unavailable"


async def test_one_failed_vector_search_keeps_the_others() -> None:
    assert await _search_with_embedding_failures([True, False])
