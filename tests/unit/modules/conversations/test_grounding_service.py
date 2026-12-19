"""Unit tests for evidence sufficiency and claim-to-source mapping."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import replace

import pytest

from app.core.config import ChatConfig
from app.modules.conversations.grounding_service import GroundingService
from app.modules.conversations.ports import ContextChunk
from app.modules.conversations.schemas.message import InsufficientEvidenceReason
from app.modules.retrieval.schemas.search import RetrievalResult
from app.platform.providers.contracts.embedding import (
    BaseEmbeddingProvider,
    EmbeddingBatchResult,
    EmbeddingPurpose,
)

pytestmark = pytest.mark.unit


class _ApprovedAssertionEntailment:
    """Reviewed semantic fixture assertions; embeddings retain only locator role."""

    def __init__(self, assertions):
        self.assertions = set(assertions)

    async def verify(self, inputs):
        return [
            "supported" if item["assertion"] in self.assertions else "unverified" for item in inputs
        ]


def test_repeated_paragraph_heading_retains_source_envelope() -> None:
    chunk = replace(
        _chunk(content="Current period\nEmployment exclusion applies."),
        metadata={"heading_context_status": "preserved"},
        char_start=100,
        char_end=500,
    )
    unit = GroundingService(ChatConfig()).assess("employment exclusion", [chunk]).admitted_units[0]
    assert (unit.char_start, unit.char_end) == (100, 500)


def test_table_passage_cannot_detach_rates_from_their_period() -> None:
    content = "Renewals in 2028 only.\nBand | Rate\nFirst 450000 | 0%\nNext 300000 | 10%"
    chunk = replace(
        _chunk(
            content=content,
            semantic_score=0.9,
            passage_semantic_score=0.99,
            passage_char_start=content.index("Band"),
            passage_char_end=len(content),
        ),
        metadata={"element_type": "table", "table_context": "Renewals in 2028 only."},
        char_start=100,
        char_end=500,
    )
    evidence = GroundingService(ChatConfig()).assess("renewal rates", [chunk])
    assert evidence.admitted_units
    unit = evidence.admitted_units[0]
    assert unit.content == content
    assert unit.char_start == 100
    assert unit.char_end == 500
    assert unit.evidence_span_hash == unit.chunk_hash


def _chunk(
    *,
    content: str,
    score: float = 0.02,
    semantic_score: float | None = 0.9,
    passage_semantic_score: float | None = None,
    passage_char_start: int | None = None,
    passage_char_end: int | None = None,
) -> ContextChunk:
    return ContextChunk(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        chunk_index=2,
        content=content,
        score=score,
        filename="policy.pdf",
        chunk_hash="hash",
        semantic_score=semantic_score,
        passage_semantic_score=passage_semantic_score,
        passage_char_start=passage_char_start,
        passage_char_end=passage_char_end,
        passage_score_method=(
            "bounded_token_max_v1" if passage_semantic_score is not None else None
        ),
        page_number=4,
        char_start=120,
        char_end=120 + len(content),
    )


class _ClusterEmbeddingProvider(BaseEmbeddingProvider):
    """Map clustered texts to nearby vectors so cosine is high only inside a cluster."""

    def __init__(self, clusters: dict[str, str]) -> None:
        self._clusters = clusters

    @property
    def provider_name(self) -> str:
        return "test"

    @property
    def model_name(self) -> str:
        return "cluster"

    @property
    def dimensions(self) -> int:
        return 4

    @property
    def provider_version(self) -> str:
        return "1"

    async def embed_texts(
        self,
        texts: list[str],
        *,
        purpose: EmbeddingPurpose = EmbeddingPurpose.DOCUMENT,
    ) -> EmbeddingBatchResult:
        del purpose
        return EmbeddingBatchResult(
            vectors=[self._vector(text) for text in texts],
            provider=self.provider_name,
            model=self.model_name,
            dimensions=self.dimensions,
            provider_version=self.provider_version,
        )

    def _vector(self, text: str) -> list[float]:
        cluster = self._clusters.get(text)
        if cluster is None:
            for key, name in self._clusters.items():
                if key and (key in text or text in key):
                    cluster = name
                    break
        cluster = cluster or f"unique:{text}"
        known = {
            "table": [1.0, 0.0, 0.0, 0.0],
            "vacation": [0.0, 1.0, 0.0, 0.0],
            "refund": [0.0, 0.0, 1.0, 0.0],
        }
        if cluster in known:
            return known[cluster]
        digest = hashlib.sha256(cluster.encode()).digest()
        values = [byte / 255.0 for byte in digest[:4]]
        norm = sum(value * value for value in values) ** 0.5 or 1.0
        return [value / norm for value in values]


def _cluster_embedder(clusters: dict[str, str]) -> _ClusterEmbeddingProvider:
    return _ClusterEmbeddingProvider(clusters)


def test_no_results_is_an_explicit_insufficient_evidence_outcome() -> None:
    decision = GroundingService(ChatConfig()).assess("unsupported question", [])
    assert decision.sufficient is False
    assert decision.reason is InsufficientEvidenceReason.NO_RETRIEVAL_RESULTS


def test_deprecated_evidence_gate_settings_fail_fast() -> None:
    with pytest.raises(ValueError, match=r"MINIMUM_EVIDENCE_SCORE.*deprecated"):
        ChatConfig(minimum_evidence_score=0.01)


def test_equal_semantic_bar_and_rescue_floor_is_allowed() -> None:
    config = ChatConfig(
        minimum_semantic_evidence_score=0.35,
        lexical_corroboration_floor_score=0.35,
    )
    assert config.lexical_corroboration_floor_score == config.minimum_semantic_evidence_score


def test_default_rescue_floor_is_below_the_semantic_bar() -> None:
    config = ChatConfig()
    assert config.lexical_corroboration_floor_score < config.minimum_semantic_evidence_score
    assert (
        config.cross_language_semantic_evidence_score_threshold
        < config.minimum_semantic_evidence_score
    )
    assert (
        config.cross_language_semantic_evidence_score_threshold
        == config.lexical_corroboration_floor_score
    )


def test_high_overlap_score_just_below_the_bar_is_rescued() -> None:
    """Real Bangla gazette tables scored ~0.34 with ~0.8 query-token coverage."""
    decision = GroundingService(ChatConfig()).assess(
        "উৎসে কর সংগ্রহের খাত কি?",
        [
            _chunk(
                content=(
                    "সারণী আয়ের উৎস/উৎসে কর সংগ্রহের খাত সঞ্চয়পত্র হইতে অর্জিত মুনাফা "
                    "সম্পত্তির অধিগ্রহণ রপ্তানির বিপরীতে প্রাপ্ত নগদ ভর্তুকি"
                ),
                semantic_score=0.340,
            )
        ],
    )
    assert decision.sufficient is True
    assert decision.lexically_corroborated is True
    assert decision.reason is None


def test_rescue_floor_cannot_exceed_semantic_bar() -> None:
    with pytest.raises(ValueError, match="must not exceed"):
        ChatConfig(
            minimum_semantic_evidence_score=0.35,
            lexical_corroboration_floor_score=0.4,
        )


def test_cross_language_semantic_threshold_cannot_exceed_semantic_bar() -> None:
    with pytest.raises(ValueError, match="cross_language_semantic_evidence_score_threshold"):
        ChatConfig(
            minimum_semantic_evidence_score=0.35,
            cross_language_semantic_evidence_score_threshold=0.4,
        )


def test_low_semantic_relevance_declines_unrelated_evidence() -> None:
    service = GroundingService(
        ChatConfig(
            minimum_semantic_evidence_score=0.5,
            lexical_corroboration_floor_score=0.3,
            lexical_corroboration_coverage=0.5,
        )
    )
    decision = service.assess(
        "What is the lunar payroll rule?",
        [
            _chunk(
                content="Customer refunds are available for thirty days.",
                score=0.9,
                semantic_score=0.2,
            )
        ],
    )
    assert decision.sufficient is False
    assert decision.reason is InsufficientEvidenceReason.BELOW_RELEVANCE_THRESHOLD


@pytest.mark.parametrize(
    ("question", "content"),
    [
        ("refund policy", "unrelated vocabulary"),
        ("refund policy", "refund unrelated"),
        ("refund policy", "refund policy"),
        ("refund policy identifier RF-30", "refund policy identifier RF-30 applies"),
    ],
)
def test_lexical_coverage_never_rejects_semantically_relevant_evidence(
    question: str,
    content: str,
) -> None:
    service = GroundingService(ChatConfig(minimum_semantic_evidence_score=0.5))

    decision = service.assess(
        question,
        [_chunk(content=content, score=0.0001, semantic_score=0.8)],
    )

    assert decision.sufficient is True
    assert decision.reason is None


def test_insufficient_evidence_reasons_are_only_emitted_values() -> None:
    service = GroundingService(
        ChatConfig(
            minimum_semantic_evidence_score=0.5,
            lexical_corroboration_floor_score=0.3,
            lexical_corroboration_coverage=0.5,
        )
    )
    decisions = [
        service.assess("unsupported question", []),
        service.assess(
            "refund policy",
            [_chunk(content="refund policy", score=1.0, semantic_score=None)],
        ),
        service.assess(
            "refund policy",
            [_chunk(content="unrelated vocabulary", semantic_score=0.2)],
        ),
        service.assess(
            "refund policy",
            [_chunk(content="refund policy applies", semantic_score=0.4)],
        ),
        service.assess(
            "refund policy",
            [_chunk(content="unrelated vocabulary", semantic_score=0.8)],
        ),
    ]

    allowed = {item.value for item in InsufficientEvidenceReason}
    assert all(
        decision.reason is None or decision.reason.value in allowed for decision in decisions
    )


def test_lexical_corroboration_only_rescues_above_semantic_floor() -> None:
    service = GroundingService(
        ChatConfig(
            minimum_semantic_evidence_score=0.6,
            lexical_corroboration_floor_score=0.3,
            lexical_corroboration_coverage=0.5,
        )
    )

    rescued = service.assess(
        "refund policy",
        [_chunk(content="refund policy applies", semantic_score=0.4)],
    )
    rejected = service.assess(
        "refund policy",
        [_chunk(content="refund policy applies", semantic_score=0.2)],
    )

    assert rescued.sufficient is True
    assert rescued.lexically_corroborated is True
    assert rejected.sufficient is False
    assert rejected.reason is InsufficientEvidenceReason.BELOW_RELEVANCE_THRESHOLD


def test_lexical_rescue_cannot_combine_score_and_tokens_from_different_chunks() -> None:
    service = GroundingService(
        ChatConfig(
            minimum_semantic_evidence_score=0.6,
            lexical_corroboration_floor_score=0.3,
            lexical_corroboration_coverage=1.0,
        )
    )
    high_score = _chunk(content="unrelated material", semantic_score=0.4)
    matching_words = _chunk(content="refund policy", semantic_score=0.2)

    decision = service.assess("refund policy", [high_score, matching_words])

    assert decision.sufficient is False
    assert decision.winning_chunk_id == high_score.chunk_id


def test_no_reranker_uses_whole_chunk_cosine_and_ignores_passage_scores() -> None:
    content = "unrelated preface refund policy applies unrelated appendix"
    start = content.index("refund")
    end = content.index(" unrelated appendix")
    chunk = _chunk(
        content=content,
        semantic_score=0.2,
        passage_semantic_score=0.7,
        passage_char_start=start,
        passage_char_end=end,
    )
    service = GroundingService(ChatConfig(minimum_semantic_evidence_score=0.6))

    decision = service.assess("refund policy", [chunk])

    assert decision.sufficient is False
    assert decision.grounding_path == "no_reranker"
    assert decision.best_score == pytest.approx(0.2)
    assert decision.evidence_score_method == "whole_chunk_cosine"
    assert decision.candidate_assessments[0].span_derivation == "complete_chunk"


def test_missing_semantic_score_never_uses_ranking_score_as_evidence() -> None:
    decision = GroundingService(ChatConfig()).assess(
        "refund policy",
        [_chunk(content="refund policy", score=1.0, semantic_score=None)],
    )

    assert decision.sufficient is False
    assert decision.reason is InsufficientEvidenceReason.BELOW_RELEVANCE_THRESHOLD


def _citation_indexes(segment: str) -> list[int]:
    import re

    return [int(value) for value in re.findall(r"\[(\d+)\]", segment)]


def _saved_agm_passage() -> str:
    return (
        "৮১৷ (১) প্রত্যেক কোম্পানী উহার অন্যান্য সভা ছাড়াও প্রতি ইংরেজী পঞ্জিকা-বত্সরে "
        "ইহার বার্ষিক সাধারণ সভা হিসাবে একটি সাধারণ সভা অনুষ্ঠান করিবে এবং উক্ত সভা "
        "আহ্বানের নোটিশে উহাকে বার্ষিক সাধারণ সভা বলিয়া সুনির্দিষ্টভাবে উল্লেখ করিবে; "
        "এবং কোন কোম্পানীর একটি বার্ষিক সাধারণ সভা অনুষ্ঠানের তারিখ এবং উহার পরবর্তী "
        "বার্ষিক সাধারণ সভা অনুষ্ঠানের তারিখের ব্যবধান পনের মাসের অধিক হইবে না :\n\n"
        "তবে শর্ত থাকে যে, কোন কোম্পানী নিগমিত হওয়ার তারিখ হইতে অনধিক আঠারো মাস "
        "সময়ের মধ্যে উহার প্রথম বার্ষিক সাধারণ সভা অনুষ্ঠান করিতে পারিবে এবং যদি এইরূপ "
        "সাধারণ সভা উক্ত সময়ের মধ্যে অনুষ্ঠিত হয় তাহা হইলে নিগমিত হওয়ার বৎসরে বা উহার "
        "পরবর্তী বত্সরে উক্ত কোম্পানীর অন্য কোন বার্ষিক সাধারণ সভা অনুষ্ঠান করার প্রয়োজন "
        "হইবে না :\n\n"
        "আরও শর্ত থাকে যে, উপরোক্ত বার্ষিক সাধারণ সভা অনুষ্ঠানের জন্য নির্ধারিত সময় "
        "অতিবাহিত হওয়ার তারিখ হইতে ত্রিশ দিনের মধ্যে কোন কোম্পানী রেজিষ্ট্রারের নিকট "
        "আবেদন করিলে, রেজিষ্ট্রার প্রথম বার্ষিক সাধারণ সভার ক্ষেত্র ব্যতীত অন্যান্য "
        "বার্ষিক সাধারণ সভা অনুষ্ঠানের সময় অনধিক নব্বই দিন অথবা যে পঞ্জিকা বৎসরের "
        "জন্য উক্ত সাধারণ সভা অনুষ্ঠিত হওয়ার কথা সেই বত্সরের ৩১শে ডিসেম্বর পর্যন্ত্ম, "
        "এই দুই মেয়াদের যাহা প্রথমে হয় সেই মেয়াদ পর্যন্ত বর্ধিত করিতে পারিবেন।\n\n"
        "(২) কোন কোম্পানী উপ-ধারা (১) এর বিধান পালনে ব্যর্থ হইলে, কোম্পানীর যে কোন "
        "সদস্যের আবেদনক্রমে, আদালত উক্ত কোম্পানীর বার্ষিক সাধারণ সভা আহ্বান করিতে "
        "অথবা আহ্বান করার নির্দেশ দিতে পারিবে এবং আদালত উক্ত সভা আহ্বান অনুষ্ঠান ও "
        "পরিচালনার জন্য যেরূপ সমীচীন বলিয়া বিবেচনা করিবে সেইরূপ অনুবর্তী "
        "(consequential) ও আনুষংগিক (incidental) আদেশ প্রদান করিতে পারিবে।"
    )


def test_applied_reranker_score_is_the_only_learned_evidence_path() -> None:
    from dataclasses import replace

    weak_cosine = replace(
        _chunk(content="nearby VAT chapter", semantic_score=0.9),
        rerank_relevance_score=0.11,
        metadata={"rerank_status": "applied"},
    )
    relevant = replace(
        _chunk(content="উৎসে কর সংগ্রহের খাত সঞ্চয়পত্র", semantic_score=0.32),
        rerank_relevance_score=0.81,
        metadata={"rerank_status": "applied"},
    )
    decision = GroundingService(ChatConfig(minimum_reranker_evidence_score=0.4)).assess(
        "what are the source tax deduction areas?",
        [weak_cosine, relevant],
    )
    assert decision.sufficient is True
    assert decision.evidence_score_method == "reranker_relevance"
    assert decision.winning_chunk_id == relevant.chunk_id


def test_high_cosine_cannot_override_a_low_applied_reranker_score() -> None:
    from dataclasses import replace

    chunk = replace(
        _chunk(content="nearby VAT chapter", semantic_score=0.92),
        rerank_relevance_score=0.12,
        metadata={"rerank_status": "applied"},
    )
    decision = GroundingService(ChatConfig(minimum_reranker_evidence_score=0.4)).assess(
        "what are the source tax deduction areas?",
        [chunk],
    )
    assert decision.sufficient is False
    assert decision.evidence_score_method == "reranker_relevance"


def test_applied_rerank_status_uses_reranker_threshold_without_chunk_metadata() -> None:
    from dataclasses import replace

    chunk = replace(
        _chunk(content="nearby VAT chapter", semantic_score=0.92),
        rerank_relevance_score=0.12,
        metadata={},
    )
    decision = GroundingService(ChatConfig(minimum_reranker_evidence_score=0.4)).assess(
        "what are the source tax deduction areas?",
        [chunk],
        rerank_status="applied",
    )
    assert decision.sufficient is False
    assert decision.evidence_score_method == "reranker_relevance"
    assert decision.best_score == pytest.approx(0.12)


def test_evidence_winner_follows_reranked_order() -> None:
    from dataclasses import replace

    first = replace(
        _chunk(content="উৎসে কর সংগ্রহের খাত সঞ্চয়পত্র", semantic_score=0.32),
        rerank_relevance_score=0.88,
        metadata={"rerank_status": "applied"},
    )
    later = replace(
        _chunk(content="high cosine neighbor", semantic_score=0.97),
        rerank_relevance_score=0.41,
        metadata={"rerank_status": "applied"},
    )
    decision = GroundingService(ChatConfig(minimum_reranker_evidence_score=0.4)).assess(
        "what are the source tax deduction areas?",
        [first, later],
    )
    assert decision.sufficient is True
    assert decision.winning_chunk_id == first.chunk_id
    assert decision.evidence_score_method == "reranker_relevance"


def test_from_retrieval_result_recovers_applied_rerank_score() -> None:
    result = RetrievalResult(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        chunk_index=2,
        content="উৎসে কর সংগ্রহের খাত সঞ্চয়পত্র",
        score=0.8693157,
        semantic_score=0.32,
        filename="gazette.pdf",
        metadata={"rerank_status": "applied"},
    )
    chunk = ContextChunk.from_retrieval_result(result)

    assert chunk.rerank_relevance_score == pytest.approx(0.8693157)
    assert chunk.rank_score == pytest.approx(0.8693157)
    assert chunk.evidence_relevance_score == pytest.approx(0.8693157)
    assert chunk.evidence_score_method == "reranker_relevance"

    decision = GroundingService(ChatConfig(minimum_reranker_evidence_score=0.4)).assess(
        "উৎসে কর সংগ্রহের খাত কি?",
        [chunk],
        rerank_status="applied",
    )
    assert decision.sufficient is True
    assert decision.grounding_path == "candidate_wise"
    assert decision.best_score == pytest.approx(0.8693157)


def test_applied_rerank_without_any_score_does_not_report_zero() -> None:
    from dataclasses import replace

    chunk = replace(
        _chunk(content="nearby VAT chapter", semantic_score=0.32, score=0.0),
        rerank_relevance_score=None,
        metadata={},
    )
    decision = GroundingService(ChatConfig(minimum_reranker_evidence_score=0.4)).assess(
        "what are the source tax deduction areas?",
        [chunk],
        rerank_status="applied",
    )
    assert decision.sufficient is False
    assert decision.best_score is None
    assert decision.evidence_score_method == "reranker_relevance"


def test_applied_rerank_admits_lexical_overlap_when_semantic_score_is_absent() -> None:
    from dataclasses import replace

    chunk = replace(
        _chunk(
            content="Cobalt escalation matrix assigns urgent incidents to Reliability.",
            semantic_score=None,
            score=0.71,
        ),
        rerank_relevance_score=0.71,
        metadata={"rerank_status": "applied"},
    )
    decision = GroundingService(ChatConfig()).assess(
        "cobalt escalation matrix",
        [chunk],
        rerank_status="applied",
    )
    assert decision.sufficient is True
    assert decision.lexically_corroborated is True
    assert decision.winning_semantic_score is None
    assert decision.evidence_score_method == "reranker_relevance"


def test_rerank_unavailable_falls_back_to_cosine_and_lexical_rescue() -> None:
    from dataclasses import replace

    chunk = replace(
        _chunk(
            content="উৎসে কর সংগ্রহের খাত কি সঞ্চয়পত্র হইতে অর্জিত মুনাফা",
            semantic_score=0.34,
        ),
        metadata={"rerank_status": "unavailable"},
    )
    decision = GroundingService(ChatConfig()).assess("উৎসে কর সংগ্রহের খাত কি?", [chunk])
    assert decision.sufficient is True
    assert decision.lexically_corroborated is True
    assert decision.grounding_path == "no_reranker"
    assert decision.evidence_score_method == "whole_chunk_cosine"


def test_observe_mode_records_the_same_refusal_without_changing_assessment() -> None:
    chunk = _chunk(
        content="Employee vacation policy requires manager approval.",
        semantic_score=0.32,
        score=0.018,
    )
    question = "what are the source tax deduction areas?"
    enforce = GroundingService(ChatConfig())
    observe = GroundingService(ChatConfig(evidence_gate_mode="observe"))

    enforced = enforce.assess(question, [chunk])
    observed = observe.assess(question, [chunk])

    assert enforced.sufficient is False
    assert observed.sufficient is False
    assert observed.reason is InsufficientEvidenceReason.BELOW_RELEVANCE_THRESHOLD
    assert observed.best_score == pytest.approx(0.32)
    assert enforce.blocks_generation(enforced) is True
    assert observe.blocks_generation(observed) is False
    diagnostics = observe.diagnostics(
        observed,
        blocked_generation=False,
        generation_ran=True,
    )
    assert diagnostics["mode"] == "observe"
    assert diagnostics["sufficient"] is False
    assert diagnostics["generation_ran"] is True
    assert diagnostics["blocked_generation"] is False
    assert diagnostics["winning_semantic_score"] == pytest.approx(0.32)
    assert diagnostics["reranker_threshold"] == pytest.approx(0.4)


def test_observe_mode_still_blocks_when_nothing_was_retrieved() -> None:
    decision = GroundingService(ChatConfig(evidence_gate_mode="observe")).assess(
        "unsupported question",
        [],
    )
    assert decision.sufficient is False
    assert decision.reason is InsufficientEvidenceReason.NO_RETRIEVAL_RESULTS
    assert GroundingService(ChatConfig(evidence_gate_mode="observe")).blocks_generation(decision)


def test_rrf_rank_score_is_never_the_evidence_score() -> None:
    from dataclasses import replace

    chunk = replace(
        _chunk(content="nearby VAT chapter", semantic_score=0.32, score=0.91),
        rank_score=0.91,
    )
    decision = GroundingService(ChatConfig()).assess(
        "what are the source tax deduction areas?",
        [chunk],
    )
    assert decision.sufficient is False
    assert decision.best_score == pytest.approx(0.32)
    assert decision.winning_semantic_score == pytest.approx(0.32)
    assert decision.winning_rank_score is None


_GAZETTE_TABLE = (
    "সারণী আয়ের উৎস/উৎসে কর সংগ্রহের খাত সঞ্চয়পত্র হইতে অর্জিত মুনাফা "
    "সম্পত্তির অধিগ্রহণ রপ্তানির বিপরীতে প্রাপ্ত নগদ ভর্তুকি"
)
_RATE_ROW = "কোম্পানি প্রাপকের উৎসে করের হার পনেরো শতাংশ।"


def test_no_reranker_admits_cross_language_cosine_at_the_dedicated_bar() -> None:
    decision = GroundingService(ChatConfig()).assess(
        "what are the source tax deduction areas?",
        [_chunk(content=_GAZETTE_TABLE, semantic_score=0.32)],
    )

    assert decision.sufficient is True
    assert decision.grounding_path == "no_reranker"
    assert decision.evidence_score_method == "whole_chunk_cosine"
    assert decision.admitted_units[0].span_derivation == "complete_chunk"
    assert decision.candidate_assessments[0].corroboration_method == "cross_language_semantic"


def test_no_reranker_lexical_only_hit_without_vector_stays_unadmitted() -> None:
    decision = GroundingService(ChatConfig()).assess(
        "refund policy",
        [_chunk(content="refund policy applies", score=8.1, semantic_score=None)],
    )

    assert decision.sufficient is False
    assert decision.grounding_path == "no_reranker"
    assert decision.candidate_assessments[0].terminal_reason == "missing_semantic_score"
    assert decision.admitted_units == ()


def _reranked(
    content: str,
    *,
    rerank: float,
    semantic: float,
) -> ContextChunk:
    from dataclasses import replace

    return replace(
        _chunk(content=content, semantic_score=semantic, score=rerank),
        rerank_relevance_score=rerank,
        metadata={"rerank_status": "applied"},
    )


@pytest.mark.parametrize(
    ("question", "content", "semantic"),
    [
        ("উৎসে কর সংগ্রহের খাত কি?", _GAZETTE_TABLE, 0.323),
        ("what are the source tax deduction areas?", _GAZETTE_TABLE, 0.323),
        ("উৎসে kor collection khat ki?", _GAZETTE_TABLE, 0.323),
    ],
)
def test_applied_rerank_admits_positive_multilingual_cases(
    question: str,
    content: str,
    semantic: float,
) -> None:
    decision = GroundingService(ChatConfig()).assess(
        question,
        [_reranked(content, rerank=0.869, semantic=semantic)],
        rerank_status="applied",
    )
    assert decision.sufficient is True
    assert decision.evidence_score_method == "reranker_relevance"
    assert decision.best_score == pytest.approx(0.869)
    assert decision.winning_semantic_score == pytest.approx(semantic)


def test_applied_rerank_rejects_unrelated_maternity_leave() -> None:
    decision = GroundingService(ChatConfig()).assess(
        "What is the maternity leave policy?",
        [_reranked(_GAZETTE_TABLE, rerank=0.61, semantic=0.18)],
        rerank_status="applied",
    )
    assert decision.sufficient is False
    assert decision.reason is InsufficientEvidenceReason.BELOW_RELEVANCE_THRESHOLD
    assert decision.best_score == pytest.approx(0.61)
    assert decision.winning_semantic_score == pytest.approx(0.18)


def test_applied_rerank_admits_lexical_overlap_without_semantic_score() -> None:
    content = "Cobalt escalation matrix assigns urgent incidents to Reliability."
    chunk = _reranked(content, rerank=0.71, semantic=None)
    decision = GroundingService(ChatConfig()).assess(
        "cobalt escalation matrix",
        [chunk],
        rerank_status="applied",
    )
    assert decision.sufficient is True
    assert decision.lexically_corroborated is True
    assert decision.winning_semantic_score is None
    assert decision.best_score == pytest.approx(0.71)


def test_applied_rerank_still_rejects_unrelated_hits_without_semantic_score() -> None:
    chunk = _reranked(
        "Cobalt escalation matrix assigns urgent incidents to Reliability.",
        rerank=0.71,
        semantic=None,
    )
    decision = GroundingService(ChatConfig()).assess(
        "What is the lunar payroll rule?",
        [chunk],
        rerank_status="applied",
    )
    assert decision.sufficient is False
    assert decision.reason is InsufficientEvidenceReason.BELOW_RELEVANCE_THRESHOLD


def test_category_query_does_not_admit_rate_row_on_rerank_alone() -> None:
    decision = GroundingService(ChatConfig()).assess(
        "উৎসে কর সংগ্রহের খাত কি?",
        [_reranked(_RATE_ROW, rerank=0.72, semantic=0.19)],
        rerank_status="applied",
    )
    assert decision.sufficient is False
    assert decision.reason is InsufficientEvidenceReason.BELOW_RELEVANCE_THRESHOLD


def test_category_query_admits_gazette_table_over_rate_neighbor() -> None:
    rate = _reranked(_RATE_ROW, rerank=0.52, semantic=0.19)
    table = _reranked(_GAZETTE_TABLE, rerank=0.87, semantic=0.323)
    decision = GroundingService(ChatConfig()).assess(
        "what are the source tax deduction areas?",
        [rate, table],
        rerank_status="applied",
    )
    assert decision.sufficient is True
    assert decision.winning_chunk_id == table.chunk_id


class _CountingEmbedder(_ClusterEmbeddingProvider):
    def __init__(self, clusters: dict[str, str]) -> None:
        super().__init__(clusters)
        self.calls = 0

    async def embed_texts(
        self,
        texts: list[str],
        *,
        purpose: EmbeddingPurpose = EmbeddingPurpose.DOCUMENT,
    ) -> EmbeddingBatchResult:
        self.calls += 1
        return await super().embed_texts(texts, purpose=purpose)
