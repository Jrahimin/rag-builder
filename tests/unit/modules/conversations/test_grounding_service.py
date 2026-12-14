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


def test_indic_grouping_and_scaled_amounts_have_one_numeric_value() -> None:
    from app.modules.conversations.grounding_service import _amount_set, _currency_amounts

    expected = {750000.0}
    assert _amount_set("BDT 750,000") == expected
    assert _amount_set("৳\u09ed,\u09eb\u09e6,\u09e6\u09e6\u09e6") == expected
    assert _amount_set("7.50 lakh") == expected
    assert _amount_set("7.50 lac") == expected
    assert _amount_set("\u09ed.\u09eb\u09e6 লক্ষ") == expected
    assert _currency_amounts("৳\u09ed,\u09eb\u09e6,\u09e6\u09e6\u09e6") == expected
    assert _currency_amounts("Tk 7.50 lac") == expected
    assert _currency_amounts("Tk 7.50lac") == expected


@pytest.mark.parametrize(
    ("claim_amount", "expected"),
    [("7.50 lac", "supported"), ("8.50 lac", "unsupported")],
)
async def test_scaled_currency_claim_checks_grouped_source_amount(
    claim_amount: str, expected: str
) -> None:
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        f"The rebate cap is Tk {claim_amount}. [1]",
        [_chunk(content="The rebate cap is Tk \u09ed,\u09eb\u09e6,\u09e6\u09e6\u09e6.")],
    )
    assert result.claims[0]["verification"] == expected


async def test_citation_range_separator_is_not_a_factual_claim() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "[1]\u2013[2]", [_chunk(content="First source."), _chunk(content="Second source.")]
    )
    assert not result.claims


def test_bangla_penalty_inflections_retain_currency_without_accepting_filing_fee():
    from app.modules.conversations.grounding_service import (
        _currency_amounts,
        _quantity_aligned_evidence,
    )

    evidence = ["প্রতিদিনের জন্য অনধিক একশত টাকা অর্থদণ্ডে দণ্ডনীয় হইবে।"]
    fine = "The fine is Tk 100 per day."
    assert _currency_amounts(" ".join(_quantity_aligned_evidence(fine, evidence))) == {100.0}
    assert not _quantity_aligned_evidence("The filing fee is Tk 100.", evidence)


@pytest.mark.parametrize(
    "source", ["একশত টাকা", "এক শত টাকা", "১০০ টাকা", "one hundred taka", "100 taka", "Tk 100"]
)
def test_currency_spellings_match_complete_amount(source: str) -> None:
    from app.modules.conversations.grounding_service import _currency_amounts

    assert _currency_amounts(source) == {100.0}


@pytest.mark.parametrize(
    "source",
    [
        "one hundred fifty taka",
        "one hundred and fifty taka",
        "one thousand one hundred taka",
    ],
)
def test_currency_spellings_do_not_truncate_compound_amounts(source: str) -> None:
    from app.modules.conversations.grounding_service import _currency_amounts

    assert not _currency_amounts(source)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("১ (এক) হাজার টাকা", {1000.0}),
        ("৫০ (পঞ্চাশ) টাকা", {50.0}),
        ("৫০ (পঞ্চাশ) হাজার টাকা", {50000.0}),
        ("৫০০ (পাঁচশত) টাকা", {500.0}),
        ("Tk 1 thousand", {1000.0}),
        ("৫০ (ষাট) টাকা", set()),
        ("৭.৫০ (সাত দশমিক পাঁচ শূন্য) লক্ষ টাকা", {750000.0}),  # noqa: RUF001
        ("৭.৫০ (সাত দশমিক ছয় শূন্য) লক্ষ টাকা", set()),  # noqa: RUF001
    ],
)
def test_numeric_currency_scale_and_parenthetical_spellout(source, expected):
    from app.modules.conversations.grounding_service import _currency_amounts

    assert _currency_amounts(source) == expected


def test_enumerated_bengali_rebate_cap_remains_bound_to_rebate_rule() -> None:
    from app.modules.conversations.grounding_service import (
        _evidence_money_amounts,
        _quantity_aligned_evidence,
    )

    source = (
        "Section ৭৮ - সাধারণ কর রেয়াত\n"
        "নিবাসী স্বাভাবিক ব্যক্তি করদাতা কর রেয়াত প্রাপ্য হইবেন-\n"
        "(ক) ০.০৩ × ‘ক’; বা\n"  # noqa: RUF001
        "(খ) [footnote 205][০.১০] × ‘খ’; বা\n"  # noqa: RUF001
        "(গ) [footnote 206][৭.৫০ (সাত দশমিক পাঁচ শূন্য)] লক্ষ টাকা,"  # noqa: RUF001
    )
    claim = "The rebate is the lowest of 3%, 10%, or Tk 7.5 lakh."
    aligned = _quantity_aligned_evidence(claim, [source])

    assert _evidence_money_amounts(" ".join(aligned), claim=claim) == {750000}


@pytest.mark.parametrize("amount", [100, 200])
async def test_currency_translation_does_not_accept_changed_fine(amount: int) -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        f"The fine is Tk {amount} per day. [1]",
        [_chunk(content="The fine is one hundred taka per day.")],
    )
    assert result.claims[0]["verification"] == ("supported" if amount == 100 else "unsupported")


@pytest.mark.parametrize("marker", ["[1, page 7]", "[1, p. 7]", "[১, পৃষ্ঠা ৭]"])  # noqa: RUF001
async def test_page_qualified_citation_requires_matching_indexed_page(marker: str) -> None:
    chunk = replace(_chunk(content="The filing deadline is 21 days."), page_number=7)
    result = await GroundingService(ChatConfig()).map_claims(
        f"The filing deadline is 21 days. {marker}", [chunk]
    )
    assert len(result.claims) == 1
    assert result.claims[0]["verification"] == "supported"


@pytest.mark.parametrize("page", [None, 8])
async def test_wrong_or_unknown_page_is_not_discarded_to_make_citation_valid(page) -> None:
    chunk = replace(_chunk(content="The filing deadline is 21 days."), page_number=page)
    result = await GroundingService(ChatConfig()).map_claims(
        "The filing deadline is 21 days [1, page 7]", [chunk]
    )
    assert result.claims[0]["verification"] == "unsupported"


async def test_page_qualified_citation_does_not_bypass_claim_verification() -> None:
    chunk = replace(_chunk(content="The filing deadline is 21 days."), page_number=7)
    result = await GroundingService(ChatConfig()).map_claims(
        "Shareholders are exempt from all income taxes [1, page 7]", [chunk]
    )
    assert result.claims[0]["verification"] != "supported"


@pytest.mark.parametrize("marker", ["[1]", "[1, page 7]"])
async def test_similar_wording_cannot_verify_a_changed_deadline(marker: str) -> None:
    chunk = replace(_chunk(content="The filing deadline is 21 days."), page_number=7)
    result = await GroundingService(ChatConfig()).map_claims(
        f"The filing deadline is 90 days {marker}", [chunk]
    )
    assert result.claims[0]["verification"] == "unsupported"
    assert result.claims[0]["verification_reason"] == "duration_mismatch"


def test_duration_quantities_align_bangla_and_english_without_converting_units() -> None:
    from app.modules.conversations.grounding_service import _duration_quantities

    assert _duration_quantities("২১ দিন ১৫ মাস ১ বছর") == _duration_quantities(
        "21 days 15 months 1 year"
    )
    assert _duration_quantities("30 days") != _duration_quantities("1 month")


@pytest.mark.parametrize(
    "source",
    [
        "পনের মাস আঠারো মাস ত্রিশ দিনের নব্বই দিন একুশ দিনের",
        "পনেরমাস আঠারোমাস ত্রিশদিনের নব্বইদিন একুশদিনের",
        "fifteen months eighteen months thirty days ninety days twenty-one days",
    ],
)
def test_statutory_word_durations_match_numeric_answers(source: str) -> None:
    from app.modules.conversations.grounding_service import _duration_quantities

    assert _duration_quantities(source) == _duration_quantities("১৫ মাস ১৮ মাস ৩০ দিন ৯০ দিন ২১ দিন")


async def test_spelled_deadline_is_not_rejected_but_changed_deadline_still_is() -> None:
    chunk = _chunk(content="The filing deadline is twenty-one days.")
    valid = await GroundingService(ChatConfig()).map_claims(
        "The filing deadline is 21 days [1]", [chunk]
    )
    assert valid.claims[0]["verification"] == "supported"
    invalid = await GroundingService(ChatConfig()).map_claims(
        "The filing deadline is 90 days [1]", [chunk]
    )
    assert invalid.claims[0]["verification"] == "unsupported"


@pytest.mark.parametrize(
    ("claim", "source"),
    [
        (
            "দুই সভার ব্যবধান ১৫ মাসের বেশি হতে পারবে না।",
            "দুই সভার ব্যবধান পনের মাসের বেশি হতে পারবে না।",
        ),
        (
            "একমাত্র AGM-এর ২১ দিনের মধ্যে বার্ষিক তালিকা দাখিল করতে হবে।",
            "একমাত্র AGM-এর একুশ দিনের মধ্যে বার্ষিক তালিকা দাখিল করতে হবে।",
        ),
    ],
)
async def test_bangla_comparisons_respect_word_boundaries_and_spelled_durations(
    claim: str, source: str
) -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        claim + " [1]", [_chunk(content=source)]
    )
    assert result.claims[0]["verification"] == "supported"


async def test_changed_bangla_comparison_duration_is_still_unverified() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "দুই সভার ব্যবধান ২০ মাসের বেশি হতে পারবে না। [1]",
        [_chunk(content="দুই সভার ব্যবধান পনের মাসের বেশি হতে পারবে না।")],
    )
    assert result.claims[0]["verification"] == "unsupported"


@pytest.mark.parametrize("number", ["50", "৫০", "51", "৫১"])
async def test_member_count_comparison_normalizes_words_without_accepting_changed_count(number):
    result = await GroundingService(ChatConfig()).map_claims(
        f"সদস্যসংখ্যা {number}-এর বেশি হলে প্রত্যয়ন দিতে হবে। [1]",
        [_chunk(content="সদস্যসংখ্যা পঞ্চাশের বেশি হলে প্রত্যয়ন দিতে হবে।")],
    )
    assert result.claims[0]["verification"] == (
        "supported" if number in {"50", "৫০"} else "unverified"
    )


@pytest.mark.parametrize(
    "source", ["one hundred fifty members", "one hundred and fifty members", "দুইশত পঞ্চাশ সদস্য"]
)
def test_count_word_normalization_does_not_extract_fifty_from_larger_numbers(source):
    from app.modules.conversations.grounding_service import _spelled_number_values

    assert 50 not in _spelled_number_values(source)
    assert 12 not in _spelled_number_values("বার বার আবেদন")


def test_grouped_page_citations_are_all_or_nothing_and_never_cite_page_as_source() -> None:
    from app.modules.conversations.grounding_service import _normalize_page_citations

    chunks = [replace(_chunk(content="Evidence."), page_number=p) for p in (1, 198)]
    assert _normalize_page_citations("[1, পৃষ্ঠা ১; 2, পৃষ্ঠা ১৯৮]", chunks) == "[1] [2]"
    for marker in ("[1, page 1; 2, page 99]", "[3, page 1]", "[1, 198]", "[1]", "[1, page 1-2]"):
        assert _normalize_page_citations(marker, chunks) == marker


def test_statutory_year_spellings_preserve_duration_checks() -> None:
    from app.modules.conversations.grounding_service import _duration_quantities

    assert _duration_quantities("বার বৎসর এক বৎসরের পাঁচ বৎসর") == {
        (12, "year"),
        (1, "year"),
        (5, "year"),
    }
    assert _duration_quantities("১২ বত্সর") == _duration_quantities("twelve years")
    assert _duration_quantities("বার বার আবেদন") == set()
    assert _duration_quantities("বার বৎসর") != _duration_quantities("15 years")


async def test_numbered_markdown_heading_does_not_become_a_factual_claim() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "### 1. Tax breakdown\n\nThe rebate rate is 10%. [1]",
        [_chunk(content="The rebate rate is 10%.")],
    )
    assert len(result.claims) == 1
    assert result.claims[0]["text"] == "The rebate rate is 10%."


async def test_table_header_is_structural_but_data_rows_are_still_checked() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "| Income portion | Rate | Tax |\n|---:|---:|---:|\n| BDT 500,000 | 15% | BDT 75,000 | [1]",
        [_chunk(content="Next 400,000 | 15%")],
    )
    assert len(result.claims) == 1
    assert "500,000" in result.claims[0]["text"]
    assert result.claims[0]["verification"] == "unsupported"


def test_bengali_first_zero_rate_row_binds_english_tax_free_amount() -> None:
    from decimal import Decimal

    from app.modules.conversations.grounding_service import (
        _evidence_money_amounts,
        _quantity_aligned_evidence,
    )

    source = "মোট আয় | করহার\nপ্রথম ৪,০০,০০০ টাকা পর্যন্ত | শূন্য\nপরবর্তী ৩,০০,০০০ টাকা পর্যন্ত | ১০ %"  # noqa: RUF001
    claim = "The tax-free income limit is Tk 400,000: the first band is taxed at 0%."
    aligned = _quantity_aligned_evidence(claim, [source])
    assert _evidence_money_amounts(" ".join(aligned), claim=claim) == {Decimal(400000)}


@pytest.mark.parametrize(
    "source",
    ["Next 400,000 | 15%", "পরবর্তী ৪,০০,০০০ টাকা পর্যন্ত | ১৫ %"],  # noqa: RUF001
)
async def test_correct_arithmetic_cannot_overrun_a_cited_progressive_band(source) -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "BDT 500,000 \u00d7 15% = BDT 75,000. [1]", [_chunk(content=source)]
    )
    assert result.claims[0]["verification"] == "unsupported"
    valid = await GroundingService(ChatConfig()).map_claims(
        "BDT 400,000 \u00d7 15% = BDT 60,000. [1]", [_chunk(content=source)]
    )
    assert valid.claims[0]["verification"] == "supported"


async def test_second_equation_in_one_claim_cannot_hide_behind_first_correct_equation() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "300,000 \u00d7 10% = 30,000 and 500,000 \u00d7 15% = 75,000. [1]",
        [_chunk(content="Next 300,000 | 10%\nNext 400,000 | 15%")],
    )
    assert result.claims[0]["verification"] == "unsupported"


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


async def test_claims_link_to_cited_page_and_offsets() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    chunk = _chunk(content="Customer refunds are available for thirty days.")
    result = await service.map_claims("Refunds are available for thirty days. [1]", [chunk])
    assert result.grounded is True
    assert result.claims[0]["verification"] == "supported"
    assert result.citation_coverage == 1.0
    evidence = result.claims[0]["evidence"][0]
    assert evidence["chunk_id"] == str(chunk.chunk_id)
    assert evidence["page_number"] == 4
    assert evidence["char_start"] == 120
    assert evidence["char_end"] == 120 + len(chunk.content)


async def test_uncited_factual_claim_is_unsupported() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    chunk = _chunk(content="Customer refunds are available for thirty days.")

    result = await service.map_claims("Refunds are available for thirty days.", [chunk])

    assert result.grounded is False
    assert result.claims[0]["verification"] == "unsupported"
    assert result.citation_coverage == 0.0
    assert result.claims[0]["evidence"] == []


async def test_evaluation_claim_mapping_binds_retrieved_evidence_without_citations() -> None:
    chunk = _chunk(content="Cobalt escalation matrix assigns urgent incidents to Reliability.")
    service = GroundingService(ChatConfig())

    production = await service.map_claims("[echo] cobalt escalation matrix", [chunk])
    evaluation = await service.map_claims(
        "[echo] cobalt escalation matrix",
        [chunk],
        require_citations=False,
    )

    assert production.grounded is False
    assert production.citation_coverage == 0.0
    assert production.claims[0]["evidence"] == []
    assert evaluation.grounded is True
    assert evaluation.citation_coverage == 0.0
    assert evaluation.claims[0]["evidence"][0]["chunk_id"] == str(chunk.chunk_id)
    assert evaluation.claims[0]["verification"] == "supported"


async def test_markdown_scaffolding_is_not_treated_as_unsupported_claims() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    chunk = _chunk(content="Refunds are available for thirty days.")

    result = await service.map_claims(
        "### Refund policy\n\n1. Refunds are available for thirty days. [1]\n\n|---|---:|",
        [chunk],
    )

    assert [claim["text"] for claim in result.claims] == ["Refunds are available for thirty days."]
    assert result.grounded is True
    assert result.citation_coverage == 1.0


async def test_list_preamble_is_not_a_claim() -> None:
    table = "সঞ্চয়পত্র হইতে অর্জিত মুনাফা সম্পত্তির অধিগ্রহণ রপ্তানির বিপরীতে মোটরযান"
    claim = "Source tax categories include savings certificates and property acquisition."
    service = GroundingService(
        entailment=_ApprovedAssertionEntailment(
            {
                claim,
                "The source tax deduction/collection areas are: " + claim,
            }
        ),
        config=ChatConfig(minimum_claim_token_coverage=0.3),
        embedder=_cluster_embedder({claim: "table", table: "table"}),
    )

    result = await service.map_claims(
        f"The source tax deduction/collection areas are: [1]\n\n{claim} [1]",
        [_chunk(content=table)],
    )

    assert [item["text"] for item in result.claims] == [claim]
    assert result.claims[0]["verification"] == "supported"
    assert result.grounded is True


async def test_insufficiency_statement_is_not_an_unsupported_claim() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    chunk = _chunk(content="সঞ্চয়পত্র হইতে অর্জিত মুনাফা সম্পত্তির অধিগ্রহণ")

    result = await service.map_claims(
        "There is not enough indexed evidence to confirm a 15% company recipient rate. "
        "সঞ্চয়পত্র হইতে অর্জিত মুনাফা সম্পত্তির অধিগ্রহণ আছে। [1]",
        [chunk],
    )

    assert [item["verification"] for item in result.claims] == ["supported"]
    assert "not enough indexed evidence" not in result.claims[0]["text"].casefold()
    assert result.grounded is True


async def test_trailing_citations_stay_with_each_sentence() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    chunks = [
        _chunk(content="Refunds are available for thirty days."),
        _chunk(content="Credentials rotate every ninety days."),
    ]

    result = await service.map_claims(
        "Refunds are available for thirty days. [1] Credentials rotate every ninety days. [2]",
        chunks,
    )

    assert len(result.claims) == 2
    assert [claim["evidence"][0]["citation_index"] for claim in result.claims] == [1, 2]
    assert result.citation_coverage == 1.0


async def test_paragraph_final_citation_is_inherited_but_each_claim_is_verified() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    chunk = _chunk(
        content=(
            "The current investment rebate is 10% of eligible investment. "
            "For BDT 60,000 the rebate is BDT 6,000."
        )
    )
    result = await service.map_claims(
        "The current investment rebate is 10% of eligible investment. "
        "For BDT 60,000 the rebate is BDT 6,000. [1]",
        [chunk],
    )
    assert len(result.claims) == 2
    assert all(claim["verification"] == "supported" for claim in result.claims)
    assert result.citation_coverage == 1.0
    assert result.grounded is True


def test_trailing_bullet_citation_stays_inside_its_list_item() -> None:
    from app.modules.conversations.grounding_service import _answer_segments

    segments = _answer_segments(
        "- The board appoints the first auditor within one month. "
        "The auditor remains in office until the first AGM. [4]\n"
        "- At every AGM, the company appoints the next auditor. [4]\n"
        "- Accounts are filed within 30 days. [5]"
    )

    first_auditor = next(segment for segment in segments if "first auditor" in segment)
    first_term = next(segment for segment in segments if "remains in office" in segment)
    accounts = next(segment for segment in segments if "Accounts are filed" in segment)
    assert _citation_indexes(first_auditor) == [4]
    assert _citation_indexes(first_term) == [4]
    assert _citation_indexes(accounts) == [5]


def test_supplied_answer_keeps_first_auditor_and_daily_fine_citations() -> None:
    from app.modules.conversations.grounding_service import _answer_segments

    answer = (
        "## 3. Audit and appointment of auditors\n\n"
        "- The board must appoint the company's first auditor or auditors within one month "
        "of the company's registration. The auditor remains in office until the first AGM. [4]\n"
        "- At every AGM, the company must appoint one or more auditors to hold office until "
        "the end of the next AGM. [4]\n\n"
        "## 5. Consequences of non-compliance\n\n"
        "- Failure by the company to comply with the annual accounts filing requirement may "
        "result in a fine of up to Tk 100 for each day the default continues. An officer who "
        "knowingly and intentionally authorises the default may also face the same daily "
        "fine. [5]\n"
        "- A director who fails to take all reasonable steps may be liable to a fine of up to "
        "Tk 5,000 for each offence. [1]"
    )

    segments = _answer_segments(answer)

    first_auditor = next(segment for segment in segments if "first auditor" in segment)
    daily_fine = next(segment for segment in segments if "Tk 100" in segment)
    officer_fine = next(segment for segment in segments if "same daily fine" in segment)
    assert _citation_indexes(first_auditor) == [4]
    assert _citation_indexes(daily_fine) == [5]
    assert _citation_indexes(officer_fine) == [5]


def test_list_preamble_context_is_carried_to_sentence_fragments() -> None:
    from app.modules.conversations.grounding_service import (
        _answer_segments,
        _contextualized_assertion,
        _verification_context,
    )

    segments = _answer_segments(
        "At every AGM, the board must present:\n"
        "- a balance sheet; and\n"
        "- a profit-and-loss account. [1]"
    )
    balance_index = next(index for index, item in enumerate(segments) if "balance sheet" in item)
    assertion = _contextualized_assertion(
        segments[balance_index], _verification_context(segments, balance_index)
    )

    assert "At every AGM, the board must present:" in assertion
    assert "a balance sheet" in assertion


def _citation_indexes(segment: str) -> list[int]:
    import re

    return [int(value) for value in re.findall(r"\[(\d+)\]", segment)]


async def test_polarity_only_answer_has_no_verifiable_claims() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    result = await service.map_claims(
        "Yes.",
        [_chunk(content="Refunds are available for thirty days.")],
    )
    assert result.claims == []
    assert result.grounded is None
    assert result.claims_status == "no_verifiable_claims"


async def test_table_citations_stay_with_their_own_row() -> None:
    from app.modules.conversations.grounding_service import _answer_segments

    answer = (
        "| Item | Rule |\n| --- | --- |\n"
        "| AGM | Meetings occur every 15 months. First meeting within 18 months. [1] |\n"
        "| Accounts | Accounts must be filed within 30 days. [2] |"
    )
    segments = _answer_segments(answer)
    cited = next(segment for segment in segments if "[1]" in segment)
    assert "[2]" not in cited
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        answer,
        [
            _chunk(content="AGM meetings occur every 15 months. First meeting within 18 months."),
            _chunk(content="Accounts must be filed within 30 days."),
        ],
    )
    assert result.grounded is True
    assert all("| Item |" not in claim["text"] for claim in result.claims)
    assert all(claim["verification"] == "supported" for claim in result.claims)


def test_multisentence_table_row_remains_one_contextualized_claim() -> None:
    from app.modules.conversations.grounding_service import _answer_segments

    segments = _answer_segments(
        "| Duty | Authority |\n| --- | --- |\n"
        "| Hold an AGM. File the return afterward. | Registrar | [1]"
    )
    factual = [segment for segment in segments if "Hold an AGM" in segment]
    assert factual == ["| Hold an AGM. File the return afterward. | Registrar | [1]"]


def test_uncited_table_row_does_not_borrow_next_rows_citation() -> None:
    from app.modules.conversations.grounding_service import _answer_segments

    segments = _answer_segments(
        "| Item | Rule |\n| --- | --- |\n"
        "| AGM | Meetings occur every 15 months. |\n"
        "| Accounts | Accounts must be filed within 30 days. [2] |"
    )
    agm = next(segment for segment in segments if "AGM" in segment)
    assert "[2]" not in agm


async def test_inherited_citation_does_not_ground_an_unrelated_preceding_claim() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    result = await service.map_claims(
        "Employees receive free housing. Refunds are available for thirty days. [1]",
        [_chunk(content="Customer refunds are available for thirty days.")],
    )
    assert [claim["verification"] for claim in result.claims] == ["unverified", "supported"]
    assert result.grounded is False


async def test_bounded_citations_support_a_displayed_calculation_block() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    result = await service.map_claims(
        "The investment rebate rate is 10%. [1]\n\n"
        "For BDT 60,000:\n\n"
        "**BDT 60,000 \u00d7 10% = BDT 6,000**\n\n"
        "Therefore, the rebate is BDT 6,000. [1]",
        [
            _chunk(
                content=(
                    "The investment rebate rate is 10%. For BDT 60,000, the rebate is BDT 6,000."
                )
            )
        ],
        user_input="BDT 60,000 eligible investment",
    )

    calculation = next(claim for claim in result.claims if "6,000**" in claim["text"])
    assert calculation["verification"] == "supported"
    assert calculation["evidence"][0]["citation_index"] == 1
    assert result.grounded is True


async def test_bounded_citations_do_not_cross_an_uncited_factual_block() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    result = await service.map_claims(
        "The investment rebate rate is 10%. [1]\n\n"
        "**BDT 60,000 \u00d7 10% = BDT 6,000**\n\n"
        "Employees receive free housing.\n\n"
        "Therefore, the rebate is BDT 6,000. [1]",
        [
            _chunk(
                content=(
                    "The investment rebate rate is 10%. For BDT 60,000, the rebate is BDT 6,000."
                )
            )
        ],
    )

    calculation = next(claim for claim in result.claims if "6,000**" in claim["text"])
    assert calculation["verification"] == "unsupported"
    assert result.grounded is False


async def test_contiguous_uncited_list_block_inherits_neighbor_citations() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    result = await service.map_claims(
        "The investment rebate rate is 10%. [1]\n\n"
        "Calculation:\n\n"
        "- Eligible investment: BDT 60,000\n"
        "- Rebate: 60,000 \u00d7 10% = **BDT 6,000**\n\n"
        "Therefore, the rebate is BDT 6,000. [1]",
        [_chunk(content="The investment rebate rate is 10%. The rebate is BDT 6,000.")],
        user_input="BDT 60,000 eligible investment",
    )

    texts = [claim["text"] for claim in result.claims]
    assert all("Eligible investment" not in text for text in texts)
    calculation = next(claim for claim in result.claims if "\u00d7" in claim["text"])
    assert calculation["verification"] == "supported"
    assert result.grounded is True


async def test_uncited_calculation_inherits_from_cited_rate() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.9))
    result = await service.map_claims(
        "The current investment rebate is 10% of eligible investment. [1]\n\n"
        "Eligible investment: BDT 60,000\n\n"
        "60,000 \u00d7 10% = BDT 6,000.",
        [_chunk(content="The current investment rebate is 10% of eligible investment.")],
        user_input="BDT 60,000 eligible investment",
    )

    calculation = next(claim for claim in result.claims if "\u00d7" in claim["text"])
    assert calculation["verification"] == "supported"
    assert result.grounded is True


async def test_rate_first_calculation_is_arithmetically_verified() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.9))
    result = await service.map_claims(
        "10% of BDT 90,000 = BDT 9,000. [1]",
        [_chunk(content="The current investment rebate is 10% of eligible investment.")],
        user_input="BDT 90,000 eligible investment",
    )

    assert result.claims[0]["verification"] == "supported"
    assert result.grounded is True


async def test_conclusion_uses_setup_base_with_cited_rate() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.9))
    result = await service.map_claims(
        "The current investment rebate is 10% of eligible investment. [1]\n\n"
        "Eligible investment: BDT 75,000\n\n"
        "Therefore, the rebate is BDT 7,500.",
        [_chunk(content="The current investment rebate is 10% of eligible investment.")],
        user_input="BDT 75,000 eligible investment",
    )

    conclusion = next(claim for claim in result.claims if "7,500" in claim["text"])
    assert conclusion["verification"] == "supported"
    assert result.grounded is True


async def test_using_your_investment_restatement_is_setup() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    result = await service.map_claims(
        "Using your eligible investment of BDT 75,000.\n\n75,000 \u00d7 10% = BDT 7,500. [1]",
        [_chunk(content="The current investment rebate is 10% of eligible investment.")],
        user_input="BDT 75,000 eligible investment",
    )

    assert all("Using your eligible investment" not in claim["text"] for claim in result.claims)
    assert result.grounded is True


async def test_cited_labeled_threshold_remains_a_verifiable_factual_claim() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    threshold_chunk = _chunk(
        content="From 1 July 2026, the individual tax-free threshold is BDT 400,000."
    )
    rate_chunk = _chunk(content="The investment rebate rate is 12% of eligible investment.")
    result = await service.map_claims(
        "On 1 August 2027:\n\n"
        "- **Investment rebate rate:** **12% of eligible investment**. [1]\n"
        "- **Individual tax-free threshold:** **BDT 400,000**. [2]",
        [rate_chunk, threshold_chunk],
    )

    threshold = next(claim for claim in result.claims if "400,000" in claim["text"])
    assert "Eligible investment" not in threshold["text"]
    assert threshold["verification"] == "supported"
    assert threshold["grounded"] is True


async def test_currency_prefixed_result_is_arithmetically_verified() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.9))
    result = await service.map_claims(
        "60,000 \u00d7 10% = BDT 6,000. [1]",
        [_chunk(content="The current investment rebate is 10% of eligible investment.")],
        user_input="BDT 60,000 eligible investment",
    )

    assert result.claims[0]["verification"] == "supported"
    assert result.grounded is True


async def test_bangla_conclusion_inherits_from_adjacent_cited_calculation() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.9))
    result = await service.map_claims(
        "বর্তমান নিয়মে ৬০,০০০ টাকা যোগ্য বিনিয়োগের রিবেট **৬,০০০ টাকা**।\n\n"  # noqa: RUF001
        "হিসাব: ৬০,০০০ \u00d7 ১০% = **৬,০০০ টাকা**। [1]",  # noqa: RUF001
        [_chunk(content="The current investment rebate is 10% of eligible investment.")],
        user_input="BDT 60,000 eligible investment",
    )

    assert len(result.claims) == 2
    assert all(claim["verification"] == "supported" for claim in result.claims)
    assert result.grounded is True


async def test_one_shared_amount_does_not_inherit_from_adjacent_calculation() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    result = await service.map_claims(
        "Employees receive housing worth BDT 60,000.\n\n60,000 \u00d7 10% = BDT 6,000. [1]",
        [_chunk(content="The investment rebate rate is 10%. The rebate is BDT 6,000.")],
    )

    housing = next(claim for claim in result.claims if "housing" in claim["text"].casefold())
    assert housing["verification"] == "unsupported"
    assert result.grounded is False


async def test_result_only_conclusion_inherits_from_adjacent_cited_calculation() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.9))
    result = await service.map_claims(
        "- Rebate: ৭৫,০০০ \u00d7 ১০% = **৭,৫০০ টাকা** [1]\n\n"  # noqa: RUF001
        "অতএব, আপনার rebate হবে **৭,৫০০ টাকা**।",  # noqa: RUF001
        [_chunk(content="The current investment rebate is 10% of eligible investment.")],
        user_input="BDT 75,000 eligible investment",
    )

    conclusion = next(claim for claim in result.claims if "অতএব" in claim["text"])
    assert conclusion["verification"] == "supported"
    assert result.grounded is True


async def test_rate_only_lead_does_not_inherit_from_adjacent_calculation() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    result = await service.map_claims(
        "On 1 August 2027, the applicable investment rebate is **12%**.\n\n"
        "**BDT 60,000 \u00d7 12% = BDT 7,200**. [1]",
        [_chunk(content="From 1 July 2027 the investment rebate rate is 12%.")],
    )

    lead = next(
        claim for claim in result.claims if "12%" in claim["text"] and "\u00d7" not in claim["text"]
    )
    assert lead["verification"] == "unsupported"
    assert result.grounded is False


async def test_bangla_digit_calculation_is_supported_against_english_rate() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.9))
    result = await service.map_claims(
        "গণনা: **৭৫,০০০ \u00d7 ১০% = ৭,৫০০ টাকা** [1]",  # noqa: RUF001
        [_chunk(content="The current investment rebate is 10% of eligible investment.")],
        user_input="BDT 75,000 eligible investment",
    )

    assert result.claims[0]["verification"] == "supported"
    assert result.grounded is True


async def test_incorrect_arithmetic_is_unsupported_even_when_cited() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    result = await service.map_claims(
        "60,000 \u00d7 10% = BDT 9,000. [1]",
        [_chunk(content="The investment rebate rate is 10%.")],
    )

    assert result.claims[0]["verification"] == "unsupported"
    assert result.grounded is False


async def test_small_arithmetic_error_is_not_accepted_as_percentage_tolerance() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    result = await service.map_claims(
        "60,000 \u00d7 10% = BDT 6,025. [1]",
        [_chunk(content="The investment rebate rate is 10%.")],
    )
    assert result.claims[0]["verification"] == "unsupported"


async def test_partial_rate_match_cannot_certify_unsupported_composite_arithmetic() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    result = await service.map_claims(
        "60,000 \u00d7 10% = 6,000 + 500 = 6,501. [1]",
        [_chunk(content="The investment rebate rate is 10%.")],
    )
    # The simple second equation is explicitly false even though the first
    # percentage product is correct; this is stronger than unknown support.
    assert result.claims[0]["verification"] == "unsupported"
    assert result.grounded is False


async def test_short_meta_stance_does_not_make_a_grounded_correction_fail() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    result = await service.map_claims(
        "The claim is incorrect. The current investment rebate is 10%. [1]",
        [_chunk(content="The current investment rebate is 10%.")],
    )
    assert [claim["text"] for claim in result.claims] == ["The current investment rebate is 10%."]
    assert result.grounded is True


async def test_valid_citation_without_semantic_support_is_unverified() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    chunk = _chunk(content="রিফান্ড ত্রিশ দিনের মধ্যে পাওয়া যায়।")

    result = await service.map_claims("Refunds are available for thirty days. [1]", [chunk])

    assert result.grounded is False
    assert result.claims[0]["verification"] == "unverified"
    assert result.claims[0]["grounded"] is False
    assert result.unverified_claim_rate == 1.0
    assert result.citation_coverage == 1.0


async def test_bn_claim_to_bn_evidence_is_supported() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))
    chunk = _chunk(content="সঞ্চয়পত্র হইতে অর্জিত মুনাফা সম্পত্তির অধিগ্রহণ রপ্তানির বিপরীতে মোটরযান")

    result = await service.map_claims(
        "উৎসে কর খাতের মধ্যে সঞ্চয়পত্র, সম্পত্তির অধিগ্রহণ, রপ্তানি ও মোটরযান আছে। [1]",
        [chunk],
    )

    assert result.claims[0]["verification"] == "supported"
    assert result.grounded is True


async def test_en_claim_to_matching_bn_evidence_is_supported() -> None:
    table = "সঞ্চয়পত্র হইতে অর্জিত মুনাফা সম্পত্তির অধিগ্রহণ রপ্তানির বিপরীতে মোটরযান"
    claim = (
        "Source tax categories include savings certificates, property acquisition, "
        "exports, and vehicles."
    )
    service = GroundingService(
        entailment=_ApprovedAssertionEntailment({claim}),
        config=ChatConfig(minimum_claim_token_coverage=0.3),
        embedder=_cluster_embedder({claim: "table", table: "table"}),
    )

    result = await service.map_claims(f"{claim} [1]", [_chunk(content=table)])

    assert result.claims[0]["verification"] == "supported"
    assert result.grounded is True


async def test_en_unrelated_claim_to_bn_evidence_is_unsupported() -> None:
    table = "সঞ্চয়পত্র হইতে অর্জিত মুনাফা সম্পত্তির অধিগ্রহণ রপ্তানির বিপরীতে মোটরযান"
    claim = "Employees receive twenty days of paid vacation each year."
    service = GroundingService(
        ChatConfig(minimum_claim_token_coverage=0.3),
        embedder=_cluster_embedder({claim: "vacation", table: "table"}),
    )

    result = await service.map_claims(f"{claim} [1]", [_chunk(content=table)])

    assert result.claims[0]["verification"] == "unsupported"
    assert result.grounded is False
    assert result.claims[0]["verification_reason"] == "unrelated_or_insufficient_evidence"


async def test_english_purchases_claim_is_supported_by_bangla_span() -> None:
    evidence = (
        "১৮১৷ (১) প্রত্যেক কোম্পানী নিম্নলিখিত বিষয়াদি সম্পর্কে যথাযথ হিসাব-বহি রক্ষণ করিবে, যথা :- "
        "(ক) কোম্পানী কর্তৃক জমাকৃত এবং ব্যয়কৃত সকল অর্থ; "
        "(খ) সকল পণ্যের ক্রয় ও বিক্রয়; "
        "(গ) সকল পরিসম্পদ ও দায়-দেনা।"
    )
    purchases = "Companies must keep records of purchases and sales."
    assets = "Companies must keep records of assets and liabilities."
    service = GroundingService(
        entailment=_ApprovedAssertionEntailment({purchases, assets}),
        config=ChatConfig(minimum_claim_token_coverage=0.3),
        embedder=_cluster_embedder(
            {
                purchases: "records",
                assets: "records",
                "(খ) সকল পণ্যের ক্রয় ও বিক্রয়": "records",
                "(গ) সকল পরিসম্পদ ও দায়-দেনা।": "records",
                evidence: "records",
            }
        ),
    )
    result = await service.map_claims(
        f"{purchases} [1]\n\n{assets} [1]",
        [_chunk(content=evidence)],
    )
    assert [claim["verification"] for claim in result.claims] == ["supported", "supported"]
    assert all(claim["evidence"][0]["excerpt"] for claim in result.claims)


async def test_short_authority_label_keeps_table_row_context() -> None:
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.2)).map_claims(
        "| Duty | Authority |\n| --- | --- |\n| File the annual return | Registrar | [1]",
        [_chunk(content="The annual return is filed with the Registrar.")],
    )
    claim = next(item for item in result.claims if "Registrar" in item["text"])
    assert "File the annual return" in (claim.get("assertion_text") or claim["text"])
    assert "Duty" in (claim.get("assertion_text") or "")
    assert claim["verification"] == "supported"


async def test_missing_evidence_bullets_are_coverage_scope_not_legal_duties() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "The available materials do not establish:\n"
        "- Annual return filing duty\n"
        "- Auditor appointment",
        [_chunk(content="Private companies must hold an annual general meeting.")],
        coverage={
            "complete": False,
            "missing": ["Annual return filing duty", "Auditor appointment"],
            "partial_answer": {
                "exclusions": ["Annual return filing duty", "Auditor appointment"],
            },
        },
    )
    assert {claim["claim_kind"] for claim in result.claims} == {"coverage_scope"}
    assert all(claim["verification"] == "supported" for claim in result.claims)
    assert result.grounded is None
    assert result.claims_status == "no_verifiable_claims"


async def test_available_provisions_scope_preamble_scopes_its_bullets() -> None:
    missing = ["Annual return deadlines", "Non-compliance penalties"]
    result = await GroundingService(ChatConfig()).map_claims(
        "The available provisions do not establish the requirements, forms, deadlines or "
        "penalties for:\n- Annual return deadlines\n- Non-compliance penalties",
        [_chunk(content="Private companies must hold an annual general meeting.")],
        coverage={
            "coverage": {"missing": missing, "partial_scope_validated": True},
            "partial_answer": {"exclusions": missing},
        },
    )
    assert len(result.claims) == 2
    assert all(claim["claim_kind"] == "coverage_scope" for claim in result.claims)
    assert all(claim["verification"] == "supported" for claim in result.claims)


async def test_live_bangla_missing_evidence_preamble_scopes_all_bullets() -> None:
    missing = [
        "বার্ষিক রিটার্ন দাখিলের বাধ্যবাধকতা",
        "বার্ষিক রিটার্ন দাখিলের সময়সীমা",
        "নিরীক্ষক নিয়োগ",
        "হিসাব-বহি সংরক্ষণ",
        "ন্যূনতম কর প্রযোজ্যতা",
        "ভ্যাট রিটার্ন দাখিল",
    ]
    result = await GroundingService(ChatConfig()).map_claims(
        "উপলভ্য উদ্ধৃতিগুলো থেকে নিচের বিষয়গুলো নিশ্চিতভাবে বলা যায় না:\n"
        + "\n".join(f"- {item}" for item in missing),
        [_chunk(content="কোম্পানী বার্ষিক সাধারণ সভা করিবে।")],
        coverage={
            "coverage": {
                "missing": missing,
                "partial_scope_validated": True,
            },
            "partial_answer": {"exclusions": missing},
        },
    )
    assert len(result.claims) == len(missing)
    assert {claim["claim_kind"] for claim in result.claims} == {"coverage_scope"}
    assert all(claim["verification"] == "supported" for claim in result.claims)


@pytest.mark.parametrize("facet", ["deadline", "filing duty"])
async def test_coverage_scope_does_not_match_same_subject_unrelated_fee(facet: str) -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        f"The available sources do not establish the annual return {facet}.",
        [_chunk(content="Private companies must hold an annual general meeting.")],
        coverage={
            "coverage": {
                "missing": ["Annual return electronic filing fees"],
                "partial_scope_validated": True,
            }
        },
    )
    assert result.claims[0]["claim_kind"] == "coverage_scope"
    assert result.claims[0]["verification"] == "unverified"
    assert result.claims[0]["verification_reason"] == "coverage_topic_not_matched"


async def test_whole_corpus_absence_claim_is_not_exempted_after_partial_search() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "The corpus contains no annual-return provision.",
        [_chunk(content="Private companies must hold an annual general meeting.")],
        coverage={
            "complete": False,
            "missing": ["Annual return filing duty"],
            "partial_answer": {"exclusions": ["Annual return filing duty"]},
        },
    )
    assert result.claims[0]["claim_kind"] == "coverage_scope"
    assert result.claims[0]["verification"] == "unsupported"
    assert result.claims[0]["verification_reason"] == "whole_corpus_absence_unproven"
    assert result.grounded is False


async def test_eleven_year_retention_is_not_supported_by_twelve_year_source() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "Accounting records must be retained for 11 years. [1]",
        [_chunk(content="প্রত্যেক কোম্পানী অব্যবহিত পূর্বের অন্যুন বার বৎসর সময়কালের হিসাব-বহি সংরক্ষণ করিবে।")],
    )
    assert result.claims[0]["verification"] == "unsupported"
    assert result.claims[0]["verification_reason"] == "duration_mismatch"


async def test_caveat_legal_conclusion_still_requires_source_support() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "The available materials do not establish some filing forms.\n"
        "Inactivity does not eliminate obligations.",
        [_chunk(content="Private companies must hold an annual general meeting.")],
        coverage={"complete": False, "missing": ["filing forms"]},
    )
    conclusion = next(claim for claim in result.claims if "Inactivity" in claim["text"])
    assert conclusion["claim_kind"] == "source_assertion"
    assert conclusion["verification"] != "supported"


async def test_coverage_uses_knowledge_repair_envelope_not_only_flat_missing() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "The available materials do not establish:\n"
        "- Annual return filing duty\n"
        "- Auditor appointment",
        [_chunk(content="Private companies must hold an annual general meeting.")],
        coverage={
            "status": "coverage_incomplete",
            "coverage": {
                "missing": ["Annual return filing duty", "Auditor appointment"],
                "partial_scope_validated": True,
            },
            "partial_answer": {
                "exclusions": ["Annual return filing duty", "Auditor appointment"],
            },
        },
    )
    assert {claim["claim_kind"] for claim in result.claims} == {"coverage_scope"}
    assert all(claim["verification"] == "supported" for claim in result.claims)


async def test_unrelated_coverage_bullet_is_not_auto_supported() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "The available materials do not establish auditor appointment.",
        [_chunk(content="Private companies must hold an annual general meeting.")],
        coverage={"complete": False, "missing": ["Annual return filing duty"]},
    )
    claim = result.claims[0]
    assert claim["claim_kind"] == "coverage_scope"
    assert claim["verification"] == "unverified"
    assert claim["verification_reason"] == "coverage_topic_not_matched"


@pytest.mark.parametrize("validated", [True, False])
async def test_supplied_source_limitation_uses_validated_scope_not_citation_similarity(validated):
    result = await GroundingService(ChatConfig()).map_claims(
        "The supplied source does not provide separate RJSC procedural guidance. [1]",
        [_chunk(content="The annual return must be filed within 21 days.")],
        coverage={
            "coverage": {
                "missing": ["Official RJSC procedural guidance"],
                "partial_scope_validated": validated,
            }
        },
    )
    claim = result.claims[0]
    assert claim["claim_kind"] == "coverage_scope"
    assert claim["verification_method"] == "coverage_verdict"
    assert claim["verification"] == ("supported" if validated else "unverified")


async def test_live_partial_answer_limitation_paragraph_uses_coverage_verdict() -> None:
    answer = (
        "The supplied provisions do not establish whether Bangladesh law gives a dormant "
        "company a separate compliance status or exempts it from the obligations above. "
        "They also do not establish the requirements or deadlines for RJSC annual returns, "
        "income-tax returns, or VAT/BIN returns. Therefore, this is a supported baseline "
        "overview, not a complete dormant-company compliance checklist."
    )
    result = await GroundingService(ChatConfig()).map_claims(
        answer,
        [_chunk(content="Private companies must hold an annual general meeting.")],
        coverage={
            "coverage": {
                "missing": [
                    "dormant company separate legal status or exemption",
                    "RJSC annual return requirements and deadlines",
                    "income-tax return requirements and deadlines",
                    "VAT/BIN return requirements and deadlines",
                ],
                "partial_scope_validated": True,
                "full_coverage_validated": False,
            }
        },
    )

    assert len(result.claims) == 3
    assert {claim["claim_kind"] for claim in result.claims} == {"coverage_scope"}
    assert all(claim["verification"] == "supported" for claim in result.claims)


async def test_reviewed_passage_and_it_continuation_use_matching_coverage_gaps() -> None:
    answer = (
        "The reviewed passage does not establish whether this company is required to file "
        "a tax return or the ordinary filing deadline. "
        "It also does not establish VAT/BIN registration conditions or trade-licence "
        "requirements."
    )
    result = await GroundingService(ChatConfig()).map_claims(
        answer,
        [_chunk(content="A company must keep accounting records.")],
        coverage={
            "coverage": {
                "missing": [
                    "Company tax-return applicability and ordinary filing deadline",
                    "VAT/BIN registration conditions and trade-licence requirements",
                ],
                "partial_scope_validated": True,
            }
        },
    )
    assert len(result.claims) == 2
    assert {claim["claim_kind"] for claim in result.claims} == {"coverage_scope"}
    assert all(claim["verification"] == "supported" for claim in result.claims)


async def test_it_continuation_does_not_certify_an_exemption() -> None:
    answer = (
        "The reviewed evidence does not establish annual-return filing procedures. "
        "It also does not establish that companies are exempt from annual returns."
    )
    result = await GroundingService(ChatConfig()).map_claims(
        answer,
        [_chunk(content="Companies must file an annual return.")],
        coverage={
            "coverage": {
                "missing": ["Annual-return filing procedures"],
                "partial_scope_validated": True,
            }
        },
    )
    assert result.claims[0]["claim_kind"] == "coverage_scope"
    assert result.claims[1]["claim_kind"] == "source_assertion"
    assert result.claims[1]["verification"] != "supported"


async def test_coverage_pronoun_in_new_paragraph_is_not_exempted() -> None:
    answer = (
        "The supplied provisions do not establish annual return filing procedures.\n\n"
        "They also do not establish that companies are exempt from annual returns."
    )
    result = await GroundingService(ChatConfig()).map_claims(
        answer,
        [_chunk(content="Companies must file an annual return.")],
        coverage={
            "coverage": {
                "missing": ["annual return filing procedures"],
                "partial_scope_validated": True,
            }
        },
    )

    assert result.claims[0]["claim_kind"] == "coverage_scope"
    assert result.claims[1]["claim_kind"] == "source_assertion"
    assert result.claims[1]["verification"] != "supported"


async def test_equivalent_week_and_day_durations_are_not_contradictions() -> None:
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        "Notice must be given within 21 days. [1]",
        [_chunk(content="Notice must be given within three weeks.")],
    )
    assert result.claims[0]["verification"] == "supported"
    assert result.claims[0]["verification_reason"] != "duration_mismatch"


def test_quantity_subjects_use_token_boundaries_for_bangla_tax() -> None:
    from app.modules.conversations.grounding_service import _quantity_subjects

    assert "tax" not in _quantity_subjects("কোম্পানী সভা করিবে")
    assert "tax" in _quantity_subjects("কোম্পানী আয়কর রিটার্ন দাখিল করিবে")


def test_cross_language_agm_duration_selects_the_bound_clause() -> None:
    from app.modules.conversations.grounding_service import _quantity_aligned_evidence

    evidence = (
        "প্রথম বার্ষিক সাধারণ সভা আঠারো মাসের মধ্যে করিতে হইবে। পরবর্তী দুই সভার ব্যবধান পনের মাসের বেশি হইবে না।"
    )
    first = _quantity_aligned_evidence(
        "The first annual general meeting must be held within 18 months.", [evidence]
    )
    successive = _quantity_aligned_evidence(
        "No more than 15 months may pass between successive annual general meetings.",
        [evidence],
    )

    assert first and all("আঠারো" in clause for clause in first)
    assert successive and all("পনের" in clause for clause in successive)


async def test_user_question_cannot_authenticate_a_statutory_fine() -> None:
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.2)).map_claims(
        "Failure attracts a daily fine of Tk 200. [1]",
        [_chunk(content="Failure may result in a daily fine.")],
        user_input="Is the statutory fine Tk 200?",
    )

    assert result.claims[0]["verification"] == "unsupported"
    assert result.claims[0]["verification_reason"] == "unverified_amount"


async def test_nearby_but_changed_day_deadline_is_rejected() -> None:
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        "The filing deadline is 22 days. [1]",
        [_chunk(content="The filing deadline is 21 days.")],
    )
    assert result.claims[0]["verification"] == "unsupported"
    assert result.claims[0]["verification_reason"] == "duration_mismatch"


async def test_cross_language_similarity_cannot_reverse_negation() -> None:
    claim = "The company is not required to file an annual return."
    evidence = "কোম্পানীকে বার্ষিক রিটার্ন দাখিল করিতে হইবে।"
    result = await GroundingService(
        ChatConfig(minimum_claim_semantic_score=0.7),
        embedder=_cluster_embedder({claim: "annual-return", evidence: "annual-return"}),
    ).map_claims(f"{claim} [1]", [_chunk(content=evidence)])
    assert result.claims[0]["verification"] == "unsupported"
    assert result.claims[0]["verification_method"] == "bounded_entailment"


@pytest.mark.parametrize(
    ("claim", "expected"),
    [
        (
            "The company must file its balance sheet and profit-and-loss account with "
            "the Registrar within 30 days after they are presented at the AGM.",
            None,
        ),
        (
            "The copies must be signed by the managing director, managing agent, "
            "manager, or secretary; if the company has none of those officers, "
            "a director must sign.",
            None,
        ),
        (
            "If no AGM is held, the 30 days run from the latest date by which "
            "the AGM should have been held.",
            None,
        ),
        (
            "The company is not required to file its balance sheet with the Registrar.",
            "unsupported",
        ),
        ("A director must sign if the company has those officers.", "unsupported"),
        (
            "A director must sign if the company has no officers willing to sign.",
            "unverified",
        ),
        (
            "If no officers are available, a director must sign.",
            "unverified",
        ),
        ("If the listed officers are unwilling, a director must sign.", "unverified"),
        ("A director must sign if the listed officers are unavailable.", "unverified"),
        ("If no AGM is held, the company does not need to file its balance sheet.", "unsupported"),
    ],
)
def test_section_190_fallback_negation_does_not_reverse_filing_duty(
    claim: str, expected: str | None
) -> None:
    from app.modules.conversations.grounding_service import _bounded_entailment_guard

    section_190 = (
        "১৯০৷ (১) কোন কোম্পানীর ব্যালান্স শীট এবং লাভ-ক্ষতি বা আয়-ব্যয়ের হিসাব উহার "
        "বার্ষিক সাধারণ সভায় যে তারিখে উপস্থাপিত হয় সেই তারিখ হইতে ত্রিশদিনের মধ্যে, "
        "অথবা যেক্ষেত্রে কোন বৎসরে কোম্পানীর বার্ষিক সাধারণ সভা অনুষ্ঠিত হয় নাই, "
        "সেক্ষেত্রে উক্ত সভার সর্বশেষ নির্ধারিত তারিখ হইতে পরবর্তী ত্রিশদিনের মধ্যে, "
        "কোম্পানীর ব্যবস্থাপনা পরিচালক, ম্যানেজিং এজেন্ট, ম্যানেজার বা সচিব অথবা, "
        "যদি কোম্পানীতে এইরূপ পদধারী কেহ না থাকেন, তদবস্থায়, কোম্পানীর একজন "
        "পরিচালক কর্তৃক স্বাক্ষরিত ব্যালান্স শীট এবং লাভ-ক্ষতির হিসাব এবং সংযুক্ত "
        "দলিলের তিনটি করিয়া অনুলিপি রেজিষ্ট্রারের নিকট দাখিল করিতে হইবে।"
    )
    assert _bounded_entailment_guard(claim, section_190) == expected


async def test_negative_exception_in_another_clause_does_not_reverse_positive_rule() -> None:
    claim = "A company must hold its first annual general meeting within eighteen months."
    evidence = (
        "A company must hold its first annual general meeting within eighteen months. "
        "The registrar does not grant an extension for later annual meetings."
    )
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        f"{claim} [1]", [_chunk(content=evidence)]
    )
    assert result.claims[0]["verification"] == "supported"


async def test_conditional_exception_in_same_sentence_does_not_reverse_agm_deadline() -> None:
    claim = "The first annual general meeting may be held within 18 months of incorporation."
    evidence = (
        "The first annual general meeting of a company may be held within a period of "
        "18 months from the date of its incorporation and if such general meeting is held "
        "within that period, it shall not be necessary to hold another meeting that year."
    )
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        f"{claim} [1]", [_chunk(content=evidence)]
    )
    assert result.claims[0]["verification"] == "supported"


def test_saved_bangla_agm_permission_and_separate_consequence_align_independently() -> None:
    from app.modules.conversations.grounding_service import (
        _aligned_entailment_clause,
        _bounded_entailment_guard,
    )

    passage = (
        "তবে শর্ত থাকে যে, কোন কোম্পানী নিগমিত হওয়ার তারিখ হইতে অনধিক আঠারো মাস "
        "সময়ের মধ্যে উহার প্রথম বার্ষিক সাধারণ সভা অনুষ্ঠান করিতে পারিবে এবং যদি "
        "এইরূপ সাধারণ সভা উক্ত সময়ের মধ্যে অনুষ্ঠিত হয় তাহা হইলে নিগমিত হওয়ার "
        "বৎসর বা পরবর্তী বৎসরে আর কোন সভা অনুষ্ঠান করিতে হইবে না।"
    )
    claim = "The first annual general meeting may be held within 18 months of incorporation."
    aligned = _aligned_entailment_clause(claim.casefold(), passage.casefold())
    # Cross-language lexical alignment is uncertain, so polarity abstains.
    assert aligned == ""
    bangla_aligned = _aligned_entailment_clause(
        "প্রথম বার্ষিক সাধারণ সভা আঠারো মাসের মধ্যে অনুষ্ঠান করিতে পারিবে।", passage
    )
    assert "পারিবে" in bangla_aligned and "হইবে না" not in bangla_aligned
    assert _bounded_entailment_guard(claim, passage) is None


def test_agm_extension_exclusion_is_scope_not_duration_negation() -> None:
    from app.modules.conversations.grounding_service import _bounded_entailment_guard

    passage = (
        "আরও শর্ত থাকে যে, নির্ধারিত সময় অতিবাহিত হওয়ার তারিখ হইতে ত্রিশ দিনের "
        "মধ্যে কোন কোম্পানী রেজিষ্ট্রারের নিকট আবেদন করিলে, রেজিষ্ট্রার প্রথম "
        "বার্ষিক সাধারণ সভা ব্যতীত অন্যান্য বার্ষিক সাধারণ সভার জন্য অনধিক নব্বই "
        "দিন পর্যন্ত সময় বৃদ্ধি করিতে পারিবে।"
    )
    assert _bounded_entailment_guard("The extension may be up to 90 days.", passage) is None
    assert (
        _bounded_entailment_guard("The first AGM may receive the extension.", passage)
        == "unsupported"
    )


def test_extension_continuation_inherits_only_same_paragraph_factual_context() -> None:
    from app.modules.conversations.grounding_service import (
        _answer_segments,
        _preceding_continuation_context,
    )

    span = "The extension may last 90 days."
    preceding = "For later AGMs, the Registrar may extend the meeting time."
    same = _answer_segments(f"{preceding} {span}")
    assert _preceding_continuation_context(same, 1) == preceding
    for answer in (f"{preceding}\n\n{span}", f"{preceding}\n- {span}"):
        separate = _answer_segments(answer)
        assert _preceding_continuation_context(separate, 1) == ""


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


def test_saved_agm_passage_excludes_first_extension_but_keeps_ordinary_duration() -> None:
    from app.modules.conversations.grounding_service import (
        _bounded_entailment_guard,
        _missing_duration,
    )

    passage = _saved_agm_passage()
    assert (
        _bounded_entailment_guard("The first AGM may receive the extension.", passage)
        == "unsupported"
    )
    assert _bounded_entailment_guard("The extension may be up to 90 days.", passage) is None
    assert (
        _bounded_entailment_guard(
            "The extension may last up to 90 days or until 31 December, whichever comes first.",
            passage,
        )
        is None
    )
    assert not _missing_duration("The extension may last up to 90 days.", passage)
    assert _missing_duration("The extension may last up to 120 days.", passage)


@pytest.mark.parametrize(
    "claim",
    [
        "The first AGM is excluded from this extension power.",
        "The extension does not apply to the first AGM.",
        "The first AGM cannot receive an extension.",
    ],
)
async def test_saved_agm_exclusion_claim_is_not_reversed_by_guard(claim: str) -> None:
    source = _saved_agm_passage()
    result = await GroundingService(
        ChatConfig(minimum_claim_semantic_score=0.7),
        embedder=_cluster_embedder({claim: "agm-exclusion", source: "agm-exclusion"}),
    ).map_claims(f"{claim} [1]", [_chunk(content=source)])
    assert len(result.claims) == 1
    assert result.claims[0]["verification"] != "unsupported"


async def test_saved_agm_first_meeting_permission_remains_unsupported() -> None:
    claim = "The first AGM may receive the extension."
    source = _saved_agm_passage()
    result = await GroundingService(
        ChatConfig(minimum_claim_semantic_score=0.7),
        embedder=_cluster_embedder({claim: "agm-extension", source: "agm-extension"}),
    ).map_claims(f"{claim} [1]", [_chunk(content=source)])
    assert result.claims[0]["verification"] == "unsupported"


async def test_extension_continuation_uses_answer_antecedent_without_changing_display() -> None:
    source = _chunk(
        content="For later AGMs, the Registrar may extend the meeting time up to 90 days."
    )
    answer = (
        "For later AGMs, the Registrar may extend the meeting time. "
        "The extension may last up to 90 days. [1]"
    )
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        answer, [source]
    )
    continuation = next(
        claim for claim in result.claims if claim["text"].startswith("The extension")
    )
    assert continuation["text"] == "The extension may last up to 90 days."
    assert continuation["assertion_text"].startswith("For later AGMs, the Registrar")
    assert len(continuation["evidence"]) == 1


@pytest.mark.parametrize(
    ("claim", "evidence"),
    [
        ("The company must file a return.", "The company must not file a return."),
        ("The extension lasts at most 60 days.", "The extension lasts at most 90 days."),
        ("The return is valid if signed.", "The return is valid if signed and if filed on time."),
    ],
)
def test_bounded_guard_retains_reversals_durations_and_joint_conditions(
    claim: str, evidence: str
) -> None:
    from app.modules.conversations.grounding_service import _bounded_entailment_guard

    assert _bounded_entailment_guard(claim, evidence) is not None


async def test_and_if_continuation_keeps_its_second_condition_required() -> None:
    evidence = "The return is accepted if the signature is valid and if the filing is not overdue."
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        "The return is accepted if the signature is valid. [1]", [_chunk(content=evidence)]
    )
    assert result.claims[0]["verification"] != "supported"


@pytest.mark.parametrize(
    "claim",
    [
        "The return is accepted if the signature is valid. [1]",
        "The return is accepted if the filing is timely. [1]",
    ],
)
async def test_and_if_shared_consequent_requires_both_conditions(claim: str) -> None:
    evidence = "The return is accepted if the signature is valid and if the filing is timely."
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        claim, [_chunk(content=evidence)]
    )
    assert result.claims[0]["verification"] != "supported"


async def test_and_if_shared_consequent_accepts_both_conditions() -> None:
    evidence = "The return is accepted if the signature is valid and if the filing is timely."
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        "The return is accepted if the signature is valid and the filing is timely. [1]",
        [_chunk(content=evidence)],
    )
    assert result.claims[0]["verification"] == "supported"


async def test_and_if_continuation_preserves_bangla_condition() -> None:
    evidence = "স্বাক্ষর বৈধ এবং দাখিল বিলম্বিত না হলে রিটার্ন গ্রহণ করা হবে।"
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        "স্বাক্ষর বৈধ হলে রিটার্ন গ্রহণ করা হবে। [1]", [_chunk(content=evidence)]
    )
    assert result.claims[0]["verification"] != "supported"


async def test_semantic_similarity_cannot_change_comparative_member_count() -> None:
    claim = "The certificate is required when membership exceeds 51."
    evidence = "সদস্য সংখ্যা পঞ্চাশের অধিক হইলে সার্টিফিকেট সংযুক্ত করিতে হইবে।"
    result = await GroundingService(
        ChatConfig(minimum_claim_semantic_score=0.7),
        embedder=_cluster_embedder({claim: "member-count", evidence: "member-count"}),
    ).map_claims(f"{claim} [1]", [_chunk(content=evidence)])
    assert result.claims[0]["verification"] == "unsupported"
    assert result.claims[0]["verification_method"] == "bounded_entailment"


async def test_unrelated_duration_evidence_keeps_unrelated_reason_precedence() -> None:
    claim = "Employees receive 20 days of paid vacation each year."
    evidence = "Customers may request a refund within 30 days."
    service = GroundingService(
        ChatConfig(minimum_claim_token_coverage=0.3),
        embedder=_cluster_embedder({claim: "vacation", evidence: "refund"}),
    )
    result = await service.map_claims(f"{claim} [1]", [_chunk(content=evidence)])
    assert result.claims[0]["verification"] == "unsupported"
    assert result.claims[0]["verification_reason"] == ("unrelated_or_insufficient_evidence")


async def test_headerless_table_does_not_drop_first_factual_row() -> None:
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        "| Filing is never required | [1] |\n| Records last 12 years | [1] |",
        [_chunk(content="Records last 12 years.")],
    )
    assert len(result.claims) == 2
    assert result.claims[0]["verification"] != "supported"
    assert result.grounded is False


async def test_short_factual_table_row_is_not_discarded_as_a_label() -> None:
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.2)).map_claims(
        "| Duty | Authority |\n| --- | --- |\n| Annual return | Registrar | [1]",
        [_chunk(content="The annual return is filed with the Registrar.")],
    )
    assert len(result.claims) == 1
    assert "Registrar" in result.claims[0]["text"]


async def test_coverage_limitation_does_not_exempt_joined_legal_conclusion() -> None:
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        "The available materials do not establish filing forms, "
        "so companies need not file annual returns.",
        [_chunk(content="Private companies must hold an annual general meeting.")],
        coverage={
            "coverage": {
                "missing": ["filing forms"],
                "partial_scope_validated": True,
            }
        },
    )
    conclusion = next(claim for claim in result.claims if "need not file" in claim["text"])
    assert conclusion["claim_kind"] == "source_assertion"
    assert conclusion["verification"] != "supported"


async def test_unvalidated_coverage_envelope_cannot_support_scope_statement() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "The available materials do not establish annual return filing duty.",
        [_chunk(content="Annual returns are required.")],
        coverage={
            "coverage": {
                "missing": ["annual return filing duty"],
                "partial_scope_validated": False,
                "full_coverage_validated": False,
            }
        },
    )
    assert result.claims[0]["verification"] == "unverified"
    assert result.claims[0]["verification_reason"] == "coverage_verdict_unavailable"


async def test_bangla_scope_bullets_match_validated_english_requirements() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "পর্যালোচিত প্রমাণ থেকে প্রতিষ্ঠিত হয় না:\n- বার্ষিক রিটার্ন দাখিল\n- নিরীক্ষক নিয়োগ",
        [_chunk(content="কোম্পানী সভা করিবে।")],
        coverage={
            "coverage": {
                "missing": ["Annual return filing duty", "Auditor appointment"],
                "partial_scope_validated": True,
            }
        },
    )
    assert len(result.claims) == 2
    assert all(claim["verification"] == "supported" for claim in result.claims)


async def test_supported_facts_are_not_ungrounded_by_an_invalid_corpus_absence() -> None:
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        "Private companies must hold an annual general meeting. [1]\n"
        "The corpus contains no annual-return provision.",
        [_chunk(content="Private companies must hold an annual general meeting.")],
        coverage={
            "complete": False,
            "missing": ["Annual return filing duty"],
            "partial_answer": {"exclusions": ["Annual return filing duty"]},
        },
    )
    kinds = {claim["claim_kind"]: claim for claim in result.claims}
    assert kinds["source_assertion"]["verification"] == "supported"
    assert kinds["coverage_scope"]["verification"] == "unsupported"
    assert result.grounded is True
    assert result.claims_status == "invalid_coverage_statement"


async def test_late_sentence_in_a_long_chunk_can_support_a_short_english_claim() -> None:
    filler = " ".join(f"Unrelated sentence number {index}." for index in range(12))
    target = "(খ) সকল পণ্যের ক্রয় ও বিক্রয়।"
    evidence = f"{filler} {target}"
    claim = "Companies must keep records of purchases and sales."
    service = GroundingService(
        entailment=_ApprovedAssertionEntailment({claim}),
        config=ChatConfig(minimum_claim_token_coverage=0.3),
        embedder=_cluster_embedder({claim: "table", target: "table"}),
    )
    result = await service.map_claims(f"{claim} [1]", [_chunk(content=evidence)])
    assert result.claims[0]["verification"] == "supported"
    excerpt = result.claims[0]["evidence"][0]["excerpt"]
    assert excerpt
    assert "পণ্যের" in excerpt or "ক্রয়" in excerpt


async def test_embedding_provider_failure_is_unverified_with_reason() -> None:
    from app.platform.providers.errors import ProviderError

    class _FailingEmbedder(_ClusterEmbeddingProvider):
        async def embed_texts(
            self,
            texts: list[str],
            *,
            purpose: EmbeddingPurpose = EmbeddingPurpose.DOCUMENT,
        ) -> EmbeddingBatchResult:
            raise ProviderError("embedder unavailable", provider_name="test")

    claim = "Source tax categories include savings certificates."
    table = "সঞ্চয়পত্র হইতে অর্জিত মুনাফা"
    service = GroundingService(
        ChatConfig(minimum_claim_token_coverage=0.3),
        embedder=_FailingEmbedder({claim: "table", table: "table"}),
    )
    result = await service.map_claims(f"{claim} [1]", [_chunk(content=table)])
    assert result.claims[0]["verification"] == "unverified"
    assert result.claims[0]["verification_reason"] == "embedding_unavailable"


async def test_zero_overlap_without_a_valid_citation_is_unsupported() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.3))

    result = await service.map_claims(
        "Refunds are available for thirty days.",
        [_chunk(content="রিফান্ড ত্রিশ দিনের মধ্যে পাওয়া যায়।")],
    )

    assert result.grounded is False
    assert result.claims[0]["verification"] == "unsupported"
    assert result.unverified_claim_rate == 0.0


async def test_partial_but_insufficient_overlap_is_unsupported() -> None:
    service = GroundingService(ChatConfig(minimum_claim_token_coverage=0.75))

    result = await service.map_claims(
        "Refunds require manager approval and identity verification. [1]",
        [_chunk(content="Refunds are available for thirty days.")],
    )

    assert result.grounded is False
    assert result.claims[0]["verification"] == "unsupported"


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


async def test_english_paraphrase_of_cited_english_evidence_is_supported() -> None:
    evidence = "Customer refunds are available for thirty days after purchase."
    claim = "Buyers can get their money back within a month of buying."
    service = GroundingService(
        entailment=_ApprovedAssertionEntailment({claim}),
        config=ChatConfig(minimum_claim_token_coverage=0.35),
        embedder=_cluster_embedder({claim: "refund", evidence: "refund"}),
    )

    result = await service.map_claims(f"{claim} [1]", [_chunk(content=evidence)])

    assert result.claims[0]["verification"] == "supported"
    assert result.grounded is True
    assert result.citation_coverage == 1.0


async def test_semantic_similarity_cannot_certify_consensus_across_accounts() -> None:
    evidence = "Vale attributes the harbor closure to a storm. Marsh attributes it to a strike."
    claim = "All reviewed accounts agree that a storm caused the harbor closure."
    service = GroundingService(
        ChatConfig(), embedder=_cluster_embedder({claim: "closure", evidence: "closure"})
    )
    result = await service.map_claims(f"{claim} [1]", [_chunk(content=evidence)])
    assert result.claims[0]["verification"] == "unverified"
    assert not result.grounded


async def test_similarity_cannot_verify_an_uncomputed_runtime_difference() -> None:
    evidence = "Lantern Harbor runs 96 minutes. Winter Letters runs 112 minutes."
    claim = "Winter Letters is 18 minutes longer than Lantern Harbor."
    service = GroundingService(
        ChatConfig(), embedder=_cluster_embedder({claim: "runtime", evidence: "runtime"})
    )
    result = await service.map_claims(f"{claim} [1]", [_chunk(content=evidence)])
    assert result.claims[0]["verification"] == "unverified"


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


async def test_scope_heading_does_not_exempt_statutory_duty_bullet() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "The available materials do not establish:\n- Private companies must file an annual return",
        [_chunk(content="Private companies must hold an annual general meeting.")],
        coverage={
            "coverage": {
                "missing": ["Annual return filing duty"],
                "partial_scope_validated": True,
            }
        },
    )
    duty = next(claim for claim in result.claims if "must file" in claim["text"])
    assert duty["claim_kind"] == "source_assertion"
    assert duty["verification"] != "supported"


async def test_selected_evidence_therefore_conclusion_stays_ordinary_verification() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "The selected evidence did not establish the filing rule, therefore no filing is required.",
        [_chunk(content="Private companies must hold an annual general meeting.")],
        coverage={
            "coverage": {
                "missing": ["filing rule"],
                "partial_scope_validated": True,
            }
        },
    )
    conclusion = next(claim for claim in result.claims if "no filing is required" in claim["text"])
    assert conclusion["claim_kind"] == "source_assertion"
    assert conclusion["verification"] != "supported"
    limitation = next(claim for claim in result.claims if claim["claim_kind"] == "coverage_scope")
    assert limitation["verification"] == "supported"


@pytest.mark.parametrize(
    "coverage",
    [
        {
            "missing": ["Whether there is tax liability without operations or income"],
            "partial_scope_validated": True,
        },
        {"missing": ["Unrelated AGM timing"], "partial_scope_validated": True},
        None,
    ],
)
async def test_saved_tax_liability_limitation_requires_matching_gap(coverage: dict | None) -> None:
    answer = (
        "That provision makes company status a filing trigger. "
        "It does not, by itself, establish that tax is payable or that the company "
        "has no taxable income."
    )
    result = await GroundingService(ChatConfig()).map_claims(
        answer,
        [_chunk(content="A company must file an income-tax return.")],
        coverage=coverage,
    )
    limitation = next(claim for claim in result.claims if claim["text"].startswith("It does not"))
    assert limitation["claim_kind"] == "coverage_scope"
    assert (limitation["verification"] == "supported") == bool(
        coverage and "tax liability" in coverage["missing"][0]
    )


async def test_tax_limitation_pronoun_cannot_cross_paragraph_and_advice_is_skipped() -> None:
    coverage = {
        "missing": ["tax liability without operations or income"],
        "partial_scope_validated": True,
    }
    answer = (
        "That provision makes company status a filing trigger.\n\n"
        "It does not, by itself, establish that tax is payable. "
        "Those matters need to be checked against the applicable provisions or "
        "official guidance before setting a calendar."
    )
    result = await GroundingService(ChatConfig()).map_claims(
        answer,
        [_chunk(content="A company must file an income-tax return.")],
        coverage=coverage,
    )
    pronoun = next(claim for claim in result.claims if claim["text"].startswith("It does not"))
    assert pronoun["claim_kind"] == "source_assertion"
    assert all("need to be checked" not in claim["text"] for claim in result.claims)


async def test_limitation_cannot_exempt_appended_legal_conclusion() -> None:
    answer = (
        "That provision does not establish tax liability, therefore registration is unnecessary."
    )
    result = await GroundingService(ChatConfig()).map_claims(
        answer,
        [_chunk(content="A company must file an income-tax return.")],
        coverage={"missing": ["tax liability"], "partial_scope_validated": True},
    )
    assert any(
        claim["claim_kind"] == "source_assertion" and claim["verification"] != "supported"
        for claim in result.claims
    )


async def test_operational_advice_cannot_hide_appended_registration_conclusion() -> None:
    answer = (
        "Those matters need to be checked against official guidance, therefore "
        "registration is unnecessary."
    )
    result = await GroundingService(ChatConfig()).map_claims(
        answer,
        [_chunk(content="A company must file an income-tax return.")],
        coverage={"missing": ["registration duty"], "partial_scope_validated": True},
    )
    assert result.claims
    assert any(claim["verification"] != "supported" for claim in result.claims)


@pytest.mark.parametrize(
    "connector",
    ["because", "and", ", therefore"],
)
async def test_operational_advice_cannot_hide_appended_filing_exemption(connector: str) -> None:
    answer = (
        "Those matters need to be checked against official guidance "
        f"{connector} companies without income are exempt from filing returns."
    )
    result = await GroundingService(ChatConfig()).map_claims(
        answer, [_chunk(content="A company must file an income-tax return.")]
    )
    assert len(result.claims) == 1
    assert "exempt from filing" in result.claims[0]["text"]
    assert result.claims[0]["verification"] != "supported"


@pytest.mark.parametrize("connector", ["and", ":", "since"])
async def test_advice_cannot_hide_appended_deadline_assertion(connector: str) -> None:
    answer = (
        "Those matters need to be checked against official guidance "
        f"{connector} the deadline is 30 June."
    )
    result = await GroundingService(ChatConfig()).map_claims(
        answer, [_chunk(content="A company must file an income-tax return.")]
    )
    assert len(result.claims) == 1
    assert "deadline is 30 June" in result.claims[0]["text"]
    assert result.claims[0]["verification"] != "supported"


async def test_cited_provision_deadline_limit_matches_reviewed_gap() -> None:
    coverage = {"missing": ["applicable filing deadline"], "partial_scope_validated": True}
    result = await GroundingService(ChatConfig()).map_claims(
        "The cited provision does not establish the applicable filing deadline.",
        [_chunk(content="A company must file an income-tax return.")],
        coverage=coverage,
    )
    assert result.claims[0]["claim_kind"] == "coverage_scope"
    assert result.claims[0]["verification"] == "supported"


async def test_same_block_tax_limit_matches_reviewed_gap_only() -> None:
    coverage = {"missing": ["whether tax is payable"], "partial_scope_validated": True}
    answer = "This provision requires filing. It does not establish whether tax is payable."
    source = _chunk(content="This provision requires filing.")
    same = await GroundingService(ChatConfig()).map_claims(answer, [source], coverage=coverage)
    limitation = next(claim for claim in same.claims if claim["text"].startswith("It does not"))
    assert limitation["claim_kind"] == "coverage_scope"
    assert limitation["verification"] == "supported"
    separate = await GroundingService(ChatConfig()).map_claims(
        answer.replace(". It", ".\n\nIt"), [source], coverage=coverage
    )
    other = next(claim for claim in separate.claims if claim["text"].startswith("It does not"))
    assert other["claim_kind"] == "source_assertion"


async def test_did_not_establish_limitation_matches_validated_coverage() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "The selected evidence did not establish the filing rule.",
        [_chunk(content="Private companies must hold an annual general meeting.")],
        coverage={
            "coverage": {
                "missing": ["filing rule"],
                "partial_scope_validated": True,
            }
        },
    )
    assert result.claims[0]["claim_kind"] == "coverage_scope"
    assert result.claims[0]["verification"] == "supported"


async def test_supplied_pure_limitations_are_not_misclassified_as_legal_denials() -> None:
    answer = (
        "The materials reviewed do not establish the current requirements for RJSC annual "
        "returns, AGM minutes and record retention, accounting-book retention, corporate "
        "income-tax returns for a non-operating company, VAT/BIN registration or returns, "
        "trade licences, premises permissions, sector-specific licences, or the full penalty "
        "and enforcement rules for those matters. "
        "Therefore, I cannot responsibly state from these materials that those obligations "
        "are either required or not required. "
        "Those points should be verified with the Registrar of Joint Stock Companies and "
        "Firms (RJSC), the National Board of Revenue, and the relevant local or sector authority."
    )
    result = await GroundingService(ChatConfig()).map_claims(
        answer,
        [_chunk(content="Private companies must hold an annual general meeting.")],
        coverage={
            "coverage": {
                "missing": [
                    "RJSC annual returns, AGM minutes and record retention",
                    "VAT/BIN registration or returns and licensing requirements",
                ],
                "partial_scope_validated": True,
            }
        },
    )

    assert result.claims
    assert {claim["claim_kind"] for claim in result.claims} == {"coverage_scope"}
    assert all(claim["verification"] == "supported" for claim in result.claims)


async def test_mixed_limitation_does_not_hide_fabricated_amount_or_duty() -> None:
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        "The materials reviewed do not establish the filing fee, but the filing fee is "
        "Tk 10,000 and the company must pay it. [1]",
        [_chunk(content="The filing fee is Tk 5,000.")],
        coverage={
            "coverage": {
                "missing": ["filing fee"],
                "partial_scope_validated": True,
            }
        },
    )

    limitation = next(claim for claim in result.claims if claim["claim_kind"] == "coverage_scope")
    factual = next(claim for claim in result.claims if "10,000" in claim["text"])
    assert limitation["verification"] == "supported"
    assert factual["claim_kind"] == "source_assertion"
    assert factual["verification"] == "unsupported"


@pytest.mark.parametrize(
    "answer",
    [
        (
            "The materials reviewed do not establish the filing fee but the company must pay "
            "Tk 10,000. [1]"
        ),
        (
            "The materials reviewed do not establish the filing fee, and the company must pay "
            "Tk 10,000. [1]"
        ),
    ],
)
async def test_unpunctuated_and_and_joined_limitations_keep_factual_obligation(answer: str) -> None:
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        answer,
        [_chunk(content="The filing fee is Tk 5,000.")],
        coverage={"missing": ["filing fee"], "partial_scope_validated": True},
    )

    assert any(claim["claim_kind"] == "coverage_scope" for claim in result.claims)
    obligation = next(claim for claim in result.claims if "10,000" in claim["text"])
    assert obligation["claim_kind"] == "source_assertion"
    assert obligation["verification"] == "unsupported"


async def test_bangla_mixed_limitation_keeps_factual_obligation() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "পর্যালোচিত প্রমাণে দাখিল ফি প্রতিষ্ঠিত হয় না কিন্তু কোম্পানিকে ১০,০০০ টাকা পরিশোধ করিতে হইবে। [1]",  # noqa: RUF001
        [_chunk(content="দাখিল ফি ৫,০০০ টাকা।")],  # noqa: RUF001
        coverage={"missing": ["দাখিল ফি"], "partial_scope_validated": True},
    )

    limitation = next(claim for claim in result.claims if claim["claim_kind"] == "coverage_scope")
    obligation = next(
        claim
        for claim in result.claims
        if "১০,০০০" in claim["text"]  # noqa: RUF001
    )
    assert limitation["verification"] == "supported"
    assert obligation["claim_kind"] == "source_assertion"
    assert obligation["verification"] != "supported"


async def test_factual_obligation_plus_verification_advice_is_not_discarded() -> None:
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        "The company must file the annual return within 21 days [1], and those points should "
        "be verified with RJSC.",
        [_chunk(content="The company must file the annual return within 21 days.")],
    )

    assert result.claims
    assert any("must file" in claim["text"] for claim in result.claims)


@pytest.mark.parametrize(
    ("claim", "evidence", "expected"),
    [
        (
            "The filing fee is Tk 5,000. [1]",
            "The filing fee is Tk 1,000, and the daily fine is Tk 5,000.",
            "unsupported",
        ),
        (
            "The filing fee is Tk 1,000. [1]",
            "The filing fee is Tk 1,000, and the daily fine is Tk 5,000.",
            "supported",
        ),
        (
            "The filing deadline is 90 days. [1]",
            "The filing deadline is 30 days, and the appeal deadline is 90 days.",
            "unsupported",
        ),
        (
            "The filing deadline is 30 days. [1]",
            "The filing deadline is 30 days, and the appeal deadline is 90 days.",
            "supported",
        ),
    ],
)
async def test_quantities_are_bound_to_the_relevant_duty_clause(
    claim: str, evidence: str, expected: str
) -> None:
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        claim, [_chunk(content=evidence)]
    )

    assert result.claims[0]["verification"] == expected


@pytest.mark.parametrize(("days", "expected"), [(30, "supported"), (90, "unsupported")])
async def test_bilingual_duration_is_bound_to_filing_not_appeal(days: int, expected: str) -> None:
    claim = f"The filing deadline is {days} days."
    evidence = "রিটার্ন ৩০ দিনের মধ্যে দাখিল করতে হবে এবং আপিলের সময়সীমা ৯০ দিন।"
    result = await GroundingService(
        entailment=_ApprovedAssertionEntailment({"The filing deadline is 30 days."}),
        config=ChatConfig(minimum_claim_semantic_score=0.7),
        embedder=_cluster_embedder({claim: "filing", evidence: "filing"}),
    ).map_claims(f"{claim} [1]", [_chunk(content=evidence)])

    assert result.claims[0]["verification"] == expected


def test_markdown_ownership_keeps_wrapped_nested_and_numbered_items_isolated() -> None:
    from app.modules.conversations.grounding_service import _answer_segments

    segments = _answer_segments(
        "1. First duty wraps onto\n   its continuation. [1]\n"
        "   - Nested uncited duty\n"
        "2) Second duty. [2]\n\n"
        "Ordinary uncited paragraph.\n\n"
        "| Item | Rule |\n| --- | --- |\n| Filing | Required. [3] |"
    )

    first = next(item for item in segments if "First duty" in item)
    nested = next(item for item in segments if "Nested uncited" in item)
    second = next(item for item in segments if "Second duty" in item)
    paragraph = next(item for item in segments if "Ordinary uncited" in item)
    assert "continuation" in first and _citation_indexes(first) == [1]
    assert _citation_indexes(nested) == []
    assert _citation_indexes(second) == [2]
    assert _citation_indexes(paragraph) == []


async def test_comparative_week_and_day_durations_are_not_contradictions() -> None:
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        "Notice must be given in more than 21 days. [1]",
        [_chunk(content="Notice must be given in more than three weeks.")],
    )
    assert result.claims[0]["verification"] == "supported"
    assert result.claims[0]["verification_method"] != "bounded_entailment"


async def test_calendar_month_is_not_equated_with_fixed_days() -> None:
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        "The records must be kept for 30 days. [1]",
        [_chunk(content="The records must be kept for one month.")],
    )
    assert result.claims[0]["verification"] == "unsupported"
    assert result.claims[0]["verification_reason"] == "duration_mismatch"


async def test_calendar_days_are_not_equated_with_business_days() -> None:
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        "Notice must be given within 21 calendar days. [1]",
        [_chunk(content="Notice must be given within 21 business days.")],
    )
    assert result.claims[0]["verification"] == "unsupported"
    assert result.claims[0]["verification_reason"] == "duration_mismatch"


async def test_section_number_does_not_contradict_equivalent_notice_duration() -> None:
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        "The notice period is more than 21 days. [1]",
        [
            _chunk(
                content=(
                    "Chapter 12 sets the board size. The notice period is more than three weeks."
                )
            )
        ],
    )
    assert result.claims[0]["verification"] == "supported"
    assert result.claims[0]["verification_method"] != "bounded_entailment"


async def test_necessary_condition_paraphrase_is_not_a_negation_contradiction() -> None:
    claim = "The certificate is valid only if the prescribed fee is paid."
    evidence = "The certificate is not valid unless the prescribed fee is paid."
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        f"{claim} [1]", [_chunk(content=evidence)]
    )
    assert result.claims[0]["verification"] == "supported"
    assert result.claims[0]["verification_method"] != "bounded_entailment"


@pytest.mark.parametrize(
    "claim",
    [
        "The certificate is valid only if the prescribed fee is not paid.",
        "The certificate is not valid only if the prescribed fee is paid.",
        "The certificate is not valid only if the prescribed fee is not paid.",
    ],
)
async def test_necessary_condition_compares_main_and_condition_polarity(claim: str) -> None:
    evidence = "The certificate is not valid unless the prescribed fee is paid."
    result = await GroundingService(
        ChatConfig(minimum_claim_token_coverage=0.3),
        embedder=_cluster_embedder({claim: "certificate", evidence: "certificate"}),
    ).map_claims(f"{claim} [1]", [_chunk(content=evidence)])
    assert result.claims[0]["verification"] == "unsupported"
    assert result.claims[0]["verification_method"] == "bounded_entailment"


async def test_required_for_validity_paraphrase_is_not_a_negation_contradiction() -> None:
    claim = "Payment of the fee is required for the certificate to be valid."
    evidence = "The certificate is not valid unless the fee is paid."
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        f"{claim} [1]", [_chunk(content=evidence)]
    )
    assert result.claims[0]["verification"] == "supported"
    assert result.claims[0]["verification_method"] != "bounded_entailment"


async def test_negated_required_for_validity_is_not_supported_by_positive_requirement() -> None:
    claim = "Payment of the fee is not required for the certificate to be valid."
    evidence = "Payment of the fee is required for the certificate to be valid."
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        f"{claim} [1]", [_chunk(content=evidence)]
    )
    assert result.claims[0]["verification"] != "supported"
    assert result.claims[0]["verification_method"] == "bounded_entailment"


async def test_compound_condition_tracks_which_predicate_is_negated() -> None:
    claim = "The certificate is valid only if the fee is not paid and the form is signed."
    evidence = "The certificate is valid only if the fee is paid and the form is not signed."
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        f"{claim} [1]", [_chunk(content=evidence)]
    )
    assert result.claims[0]["verification"] != "supported"
    assert result.claims[0]["verification_method"] == "bounded_entailment"


async def test_faithful_without_modifier_is_not_a_false_contradiction() -> None:
    statement = "The certificate is valid only if the fee is paid without delay."
    result = await GroundingService(ChatConfig(minimum_claim_token_coverage=0.3)).map_claims(
        f"{statement} [1]", [_chunk(content=statement)]
    )
    assert result.claims[0]["verification"] == "supported"


async def test_unless_clause_does_not_establish_that_the_condition_alone_suffices() -> None:
    claim = "The certificate is valid if the prescribed fee is paid."
    evidence = "The certificate is not valid unless the prescribed fee is paid."
    result = await GroundingService(
        ChatConfig(minimum_claim_token_coverage=0.3),
        embedder=_cluster_embedder({claim: "certificate", evidence: "certificate"}),
    ).map_claims(f"{claim} [1]", [_chunk(content=evidence)])
    assert result.claims[0]["verification"] != "supported"


async def test_equivalent_duration_does_not_skip_conflicting_amount() -> None:
    claim = "The late filing surcharge exceeds 21 days and 5000 taka."
    evidence = "The late filing surcharge exceeds three weeks and 8000 taka."
    result = await GroundingService(
        ChatConfig(minimum_claim_token_coverage=0.3),
        embedder=_cluster_embedder({claim: "penalty", evidence: "penalty"}),
    ).map_claims(f"{claim} [1]", [_chunk(content=evidence)])
    assert result.claims[0]["verification"] == "unsupported"
    assert result.claims[0]["verification_method"] == "bounded_entailment"


async def test_necessary_condition_does_not_allow_direct_obligation_reversal() -> None:
    claim = "Filing is required only when turnover exceeds 3 crore."
    evidence = "Filing is not required when turnover exceeds 3 crore."
    result = await GroundingService(
        ChatConfig(minimum_claim_token_coverage=0.3),
        embedder=_cluster_embedder({claim: "filing-turnover", evidence: "filing-turnover"}),
    ).map_claims(f"{claim} [1]", [_chunk(content=evidence)])
    assert result.claims[0]["verification"] == "unsupported"
    assert result.claims[0]["verification_method"] == "bounded_entailment"


async def test_bangla_direct_obligation_reversal_stays_unsupported() -> None:
    claim = "বার্ষিক রিটার্ন দাখিল করিতে হইবে।"
    evidence = "বার্ষিক রিটার্ন দাখিল করিতে হইবে না।"
    result = await GroundingService(
        ChatConfig(minimum_claim_semantic_score=0.7),
        embedder=_cluster_embedder({claim: "annual-return", evidence: "annual-return"}),
    ).map_claims(f"{claim} [1]", [_chunk(content=evidence)])
    assert result.claims[0]["verification"] == "unsupported"


async def test_stage3_lexical_paraphrases_do_not_add_provider_calls() -> None:
    embedder = _CountingEmbedder({})
    result = await GroundingService(
        ChatConfig(minimum_claim_token_coverage=0.3),
        embedder=embedder,
    ).map_claims(
        "Notice must be given within 21 days. [1]",
        [_chunk(content="Notice must be given within three weeks.")],
    )
    assert result.claims[0]["verification"] == "supported"
    assert embedder.calls == 2


@pytest.mark.parametrize(
    "claim,expected",
    [
        ("The certificate is valid without the prescribed fee being paid.", "unsupported"),
        ("The certificate is always valid.", "unsupported"),
        ("Paying the prescribed fee guarantees the certificate is valid.", "unverified"),
        ("The certificate is valid only if the prescribed fee is paid.", "supported"),
    ],
)
async def test_necessary_condition_does_not_support_reversed_or_sufficient_claims(
    claim, expected
) -> None:
    evidence = "The certificate is not valid unless the prescribed fee is paid."
    result = await GroundingService(
        ChatConfig(minimum_claim_token_coverage=0.3),
        embedder=_cluster_embedder({claim: "certificate", evidence: "certificate"}),
    ).map_claims(f"{claim} [1]", [_chunk(content=evidence)])
    assert result.claims[0]["verification"] == expected


def test_provision_identifiers_are_not_monetary_amounts() -> None:
    from app.modules.conversations.grounding_service import _money_amounts

    assert _money_amounts("Section 170(2): file after nine months.") == set()
    assert _money_amounts("ধারা ১৭০(২): জরিমানা Tk 1,000.") == {1000}
    assert _money_amounts("Section 266: fine payable Tk 500.") == {500}


@pytest.mark.parametrize(
    ("source", "amounts"),
    [
        ("পাঁচ হাজার টাকা অর্থদণ্ডে", {5000}),
        ("দুইশত পঞ্চাশ টাকা অর্থদণ্ডে", {250}),
        ("দশ হাজার টাকা", {10000}),
        ("এক হাজার পাঁচশত টাকা", set()),
    ],
)
def test_bengali_complete_currency_expressions(source, amounts) -> None:
    from app.modules.conversations.grounding_service import _currency_amounts

    assert _currency_amounts(source) == amounts


def test_cross_language_quantity_alignment_retains_unknown_subject_evidence() -> None:
    from app.modules.conversations.grounding_service import _quantity_aligned_evidence

    evidence = ["আটাশ দিনের মধ্যে অবস্থান সম্পর্কে নোটিশ প্রদান করিবে।"]
    assert _quantity_aligned_evidence("Notify its address within 28 days.", evidence) == evidence


def test_bengali_daily_fine_alignment_keeps_the_penalty_clause() -> None:
    from app.modules.conversations.grounding_service import _quantity_aligned_evidence

    evidence = ["প্রত্যেক দিনের জন্য দুইশত টাকা অর্থদণ্ডে দণ্ডনীয় হইবে।"]
    assert _quantity_aligned_evidence("It may be fined Tk 200 for each day.", evidence)


def test_record_and_annual_list_durations_keep_bangla_subject_clauses():
    from app.modules.conversations.grounding_service import (
        _duration_quantities,
        _quantity_aligned_evidence,
    )

    records = (
        "হিসাব-বহি অন্য স্থানে অনধিক ছয় মাসের জন্য রাখা যাইবে এবং সিদ্ধান্তের সাত দিনের মধ্যে নোটিশ দাখিল করিবে।"
    )
    aligned = _quantity_aligned_evidence(
        "Keep accounting books elsewhere for six months and notify within seven days.", [records]
    )
    assert {(6, "month"), (7, "day")} <= _duration_quantities(" ".join(aligned))
    annual = "নিগমিত হওয়ার আঠার মাসের মধ্যে একটি তালিকা প্রণয়ন করিবে।"
    assert _quantity_aligned_evidence("Prepare the annual member list within 18 months.", [annual])


def test_statute_year_is_not_money_but_currency_value_is_preserved():
    from app.modules.conversations.grounding_service import _money_amounts

    assert _money_amounts("Companies Act 1994, s. 181: fine Tk 5000 after default") == {5000}
    assert _money_amounts("A fine of Tk 1994 is payable.") == {1994}


def test_admitted_overview_scope_only_certifies_the_execution_limitation():
    from app.modules.conversations.grounding_service import _coverage_scope_verification

    coverage = {
        "coverage": {
            "partial_scope_validated": False,
            "full_coverage_validated": False,
            "admitted_evidence_fallback": True,
        }
    }
    limitation = "This is a limited source-based overview; complete coverage has not been verified."
    assert _coverage_scope_verification(limitation, coverage)[0] == "supported"
    assert _coverage_scope_verification(limitation, None)[0] == "unverified"
    assert (
        _coverage_scope_verification(
            "The reviewed sources do not establish any AGM duty.", coverage
        )[0]
        == "unverified"
    )


def test_record_location_and_retention_keep_quantity_bearing_clauses():
    from app.modules.conversations.grounding_service import (
        _duration_quantities,
        _quantity_aligned_evidence,
    )

    source = (
        "হিসাব-বহি অন্য যে কোন স্থানে অনধিক ছয় মাসের জন্য রাখা যাইবে এবং সাত দিনের মধ্যে নোটিশ দাখিল করিবে।\n"
        "পূর্বের অন্যুন বার বৎসর সময়কালের সকল হিসাব-বহি এবং সংশ্লিষ্ট ভাউচার সংরক্ষণ করিবে।"
    )
    location = _quantity_aligned_evidence(
        "Keep them at an alternative location for six months and give notice within seven days.",
        [source],
    )
    retention = _quantity_aligned_evidence("Records must be retained for 12 years.", [source])
    assert {(6, "month"), (7, "day")} <= _duration_quantities(" ".join(location))
    assert (12, "year") in _duration_quantities(" ".join(retention))
    assert (11, "year") not in _duration_quantities(" ".join(retention))


def test_inherited_document_heading_cannot_win_claim_locator_over_rule_text():
    from dataclasses import replace

    from app.modules.conversations.grounding_service import (
        _best_evidence_spans,
        _claim_candidate_spans,
    )

    title = "Income Tax Act 2023 — official consolidated statutory text"
    section = "Section 166 — Returns"
    body = "Every company must file a return."
    source = replace(
        _chunk(content=f"{title}\n\n{section}\n\n{body}"),
        metadata={"heading_path": [title, section]},
    )
    candidates = _claim_candidate_spans(source)
    assert title not in [span.text for span in candidates]
    assert section not in [span.text for span in candidates]
    assert source.content in [span.text for span in candidates]
    claim = "A company must file an income tax return."
    scores = {(claim, title): 0.99, (claim, body): 0.9}
    selected = _best_evidence_spans(claim, [(1, source)], scores, {source.chunk_id: candidates})
    assert selected[source.chunk_id].text == body
    assert (
        source.content[selected[source.chunk_id].char_start : selected[source.chunk_id].char_end]
        == body
    )


@pytest.mark.parametrize("has_verdict", [True, False])
async def test_reviewed_provisions_limitation_requires_matching_verdict(has_verdict: bool) -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "The reviewed provisions do not establish the annual return filing penalty.",
        [_chunk(content="The annual return must be filed within 21 days.")],
        coverage={"missing": ["Annual return filing penalty"]} if has_verdict else None,
    )
    assert result.claims[0]["claim_kind"] == "coverage_scope"
    assert result.claims[0]["verification"] == ("supported" if has_verdict else "unverified")


def test_cited_run_before_uncited_limitation_retains_own_citations() -> None:
    from app.modules.conversations.grounding_service import _answer_segments

    segments = _answer_segments(
        "Audited statements accompany the return. Required schedules accompany it too. [2] "
        "These passages do not establish the filing deadline.\n\n"
        "A different uncited paragraph."
    )
    assert [_citation_indexes(segment) for segment in segments] == [[2], [2], [], []]


def test_separate_cited_runs_do_not_borrow_the_last_source() -> None:
    from app.modules.conversations.grounding_service import _answer_segments

    segments = _answer_segments(
        "First duty. First condition. [1] Second duty. Second condition. [2]"
    )
    assert [_citation_indexes(segment) for segment in segments] == [[1], [1], [2], [2]]


@pytest.mark.parametrize(
    "evidence",
    [
        "The annual fee for 2026 is Tk 500.",
        "The annual fee for 2,026 employees is Tk 500.",
        "The annual fee after 2026 days is Tk 500.",
        "The annual fee after 2026% adjustment is Tk 500.",
    ],
)
async def test_money_claim_cannot_borrow_year_count_duration_or_percent(
    evidence: str,
) -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "The annual fee is Tk 2026. [1]", [_chunk(content=evidence)]
    )
    assert result.claims[0]["verification"] == "unsupported"


async def test_bare_bengali_money_and_scaled_claim_still_match() -> None:
    result = await GroundingService(ChatConfig()).map_claims(
        "The rebate cap is Tk 7.50 lac. [1]",
        [_chunk(content="The rebate cap is \u09ed,\u09eb\u09e6,\u09e6\u09e6\u09e6.")],
    )
    assert result.claims[0]["verification"] == "supported"
