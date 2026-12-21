"""Deterministic evidence sufficiency and claim-to-source mapping."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import regex

from app.core.config import ChatConfig, EvidenceGateMode, GroundingMode
from app.modules.conversations.calculation_graph import (
    calculate,
    render_calculation,
)
from app.modules.conversations.citation_snapshots import proof_preview
from app.modules.conversations.ports import (
    CandidateEvidenceAssessment,
    ContextChunk,
    EvidenceUnit,
)
from app.modules.conversations.quantities import (
    NUMBER_TOKEN,
    Quantity,
    calculation_quantities,
    normalize_quantities,
)
from app.modules.conversations.schemas.message import (
    AnswerClaim,
    CitationSourceKind,
    ClaimEvidence,
    ClaimVerification,
    ClaimVerificationReason,
    InsufficientEvidenceReason,
)
from app.modules.conversations.services.claim_entailment_service import ClaimEntailmentService
from app.modules.conversations.turn_resolution import (
    extract_year_ranges,
)
from app.platform.domain.content_hash import content_hash
from app.platform.domain.evidence_contracts import (
    RERANKER_RELEVANCE_CALIBRATION_ID,
    QueryVariant,
    QueryVariantKind,
)
from app.platform.domain.language_detection import ROMANIZED_BANGLA_PARTICLES, detect_language
from app.platform.domain.text_tokenization import tokenize
from app.platform.providers.contracts.embedding import BaseEmbeddingProvider, EmbeddingPurpose
from app.platform.providers.embedding_similarity import cosine_similarity, score_best_passages
from app.platform.providers.errors import ProviderError

_SEGMENT_PATTERN = regex.compile(
    r"(?<=[.!?।॥。\uff01\uff1f…])\s+|\n+",
    regex.UNICODE,
)
_CITATION_PATTERN = regex.compile(r"\[(\d+)\]")
_LEADING_CITATIONS_PATTERN = regex.compile(r"^((?:\[\d+\]\s*)+)(.*)$", regex.DOTALL)
_MARKDOWN_HEADING_PATTERN = regex.compile(r"^#{1,6}\s+\S.*$")
_MARKDOWN_ORDINAL_PATTERN = regex.compile(r"^(?:[-*+]\s*)?\p{Number}+[.)]?$")
_MARKDOWN_TABLE_DIVIDER_PATTERN = regex.compile(r"^\|?[\s:|-]+\|?$")
_TABLE_HEADER_SENTINEL = "\u2063table-header\u2063"
_LIST_PREAMBLE_PATTERN = regex.compile(
    r"^[^.\n!?।॥。\uff01\uff1f…]+[:：—–]\s*$",  # noqa: RUF001
)
_POLARITY_PATTERN = regex.compile(r"^(?:yes|no|না|হ্যাঁ)[.\u0964]?\s*$", regex.IGNORECASE)
_SHORT_STANCE_PATTERN = regex.compile(
    r"^(?:the\s+)?(?:claim|statement|assertion|premise)\s+"
    r"(?:is|was)\s+(?:incorrect|false|wrong|not\s+correct)[.!]?$",
    regex.IGNORECASE,
)
_SPAN_BOUNDARY_PATTERN = regex.compile(
    r"\n+|(?<=[.!?।॥。\uff01\uff1f…])\s+",
    regex.UNICODE,
)
_INSUFFICIENCY_MARKER = "not enough indexed evidence"
_COVERAGE_SCOPE_PATTERN = regex.compile(
    r"(?:available (?:materials|provisions) (?:do not|did not) establish|"
    r"the materials reviewed (?:do not|did not) establish|"
    r"(?:i|we) cannot responsibly state from (?:these|the) materials|"
    r"not enough indexed evidence|complete coverage has not been verified|"
    r"reviewed (?:evidence|materials|sources|provisions|passage(?:s)?) "
    r"(?:do(?:es)?|did) not|"
    r"this answer (?:does|did) not (?:cover|establish)|"
    r"selected (?:evidence|passages|materials) (?:do(?:es)?|did) not|"
    r"(?:supplied|provided|these) (?:source(?:s)?|evidence|passages|materials|provisions) "
    r"(?:do(?:es)?|did) not (?:establish|provide|cover)|"
    r"(?:the|this|that|cited)(?: cited)? (?:provision|source|passage|rule) "
    r"(?:do(?:es)?|did) not (?:establish|show|confirm)|"
    r"not established from the (?:available|selected|reviewed)|"
    r"outside the (?:reviewed|selected) evidence|"
    r"available (?:sources|passages|excerpts|citations) "
    r"(?:do(?:es)?|did) not (?:establish|show|confirm)|"
    r"উপলব্ধ (?:উপাদান|প্রমাণ)[^\n]{0,40}প্রতিষ্ঠিত হ[য়য়] না|"
    r"উপলভ্য (?:উদ্ধৃতি\p{Bengali}*|সূত্র\p{Bengali}*|প্রমাণ\p{Bengali}*)"
    r"[^\n]{0,100}(?:নিশ্চিতভাবে বলা যা(?:য়|য়) না|প্রতিষ্ঠিত হ(?:য়|য়) না)|"
    r"পর্যালোচিত (?:প্রমাণ|উপাদান|সূত্র)[^\n]{0,40}না|"
    r"যথেষ্ট সূচকীকৃত প্রমাণ নাই)",
    regex.IGNORECASE,
)
_COVERAGE_CONTINUATION_PATTERN = regex.compile(
    r"^(?:it|they|these|those|the same (?:sources|materials|provisions)) "
    r"(?:also )?(?:do(?:es)?|did) not (?:establish|provide|cover|show|confirm)\b",
    regex.IGNORECASE,
)
_COVERAGE_SUMMARY_PATTERN = regex.compile(
    r"^(?:therefore,?\s+)?this is (?:a )?(?:supported|evidence-based) "
    r"(?:baseline |partial )?(?:overview|answer),? not (?:a )?complete\b",
    regex.IGNORECASE,
)
_WHOLE_CORPUS_ABSENCE_PATTERN = regex.compile(
    r"(?:no provision exists(?:\s+anywhere)?|"
    r"(?:the )?(?:corpus|index) contains no|"
    r"nowhere in (?:the )?(?:corpus|index|materials)|"
    r"does not exist anywhere|"
    r"there is no (?:such )?(?:provision|rule) (?:anywhere|in (?:the )?(?:corpus|index))|"
    r"কর্পাসে কোনো|"
    r"সূচকে কোনো বিধান নাই)",
    regex.IGNORECASE,
)
# _SOURCE_NOTICE_MARKERS removed in Phase 3: web-fallback notice text is no longer
# prepended to answer content; it is a structured Notice metadata field instead.
_MAX_CITATION_INHERITANCE_STRUCTURAL_GAP = 1
_MAX_CITATION_INHERITANCE_LIST_GAP = 8
_BENGALI_DIGIT_FOLD = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_MARKDOWN_LIST_ITEM_PATTERN = regex.compile(r"^\s*(?:[-*+]|\p{Number}+[.)])\s+\S")
_QUANTITY_SETUP_PATTERN = regex.compile(
    r"^(?:[-*+]\s+)?.+[:：]\s*(?:[A-Za-z]{1,6}\s+)*[\d,.]+\s*"  # noqa: RUF001
    r"(?:[A-Za-z\p{Bengali}]{0,12})?\s*$"
)
_SCENARIO_INPUT_PATTERN = regex.compile(
    r"^(?:[-*+]\s+)?(?:eligible\s+investment|"
    r"using\s+(?:your\s+)?(?:eligible\s+)?(?:investment|amount)|"
    r"you\s+(?:provided|declared|gave|supplied)|"
    r"your\s+(?:eligible\s+)?investment|"
    r"\u09af\u09cb\u0997\u09cd\u09af\s+\u09ac\u09bf\u09a8\u09bf\u09af\u09bc?\u09cb\u0997"
    r")\b.+$",
    regex.IGNORECASE,
)
_CURRENCY_TOKEN = r"(?:[A-Za-z]{1,6}\s+|৳\s*)?"
_NUMBER = NUMBER_TOKEN
_EVIDENCE_RATE_PATTERN = regex.compile(r"(\d+(?:\.\d+)?)\s*%")
_BAND_WIDTH_PATTERN = regex.compile(
    r"(?:\bnext|পরবর্তী)\s+(?:[A-Z]{3}\s+)?(?P<width>\d[\d,]*(?:\.\d+)?)"
    r"[^|\n%]{0,40}\|\s*(?P<rate>\d+(?:\.\d+)?)\s*%",
    regex.IGNORECASE,
)
_EQUALS = r"(?:=|\uff1d|equals|is)"
_CALCULATION_PATTERNS = (
    regex.compile(
        rf"{_CURRENCY_TOKEN}(?P<base>{_NUMBER})\s*[\u00d7x*]\s*(?P<rate>{_NUMBER})\s*%\s*"
        rf"{_EQUALS}\s*{_CURRENCY_TOKEN}(?P<result>{_NUMBER})",
        regex.IGNORECASE,
    ),
    regex.compile(
        rf"(?P<rate>{_NUMBER})\s*%\s*[\u00d7x*]\s*{_CURRENCY_TOKEN}(?P<base>{_NUMBER})\s*"
        rf"{_EQUALS}\s*{_CURRENCY_TOKEN}(?P<result>{_NUMBER})",
        regex.IGNORECASE,
    ),
    regex.compile(
        rf"(?P<rate>{_NUMBER})\s*%\s+(?:of|on)\s+{_CURRENCY_TOKEN}(?P<base>{_NUMBER})\s*"
        rf"{_EQUALS}\s*{_CURRENCY_TOKEN}(?P<result>{_NUMBER})",
        regex.IGNORECASE,
    ),
    regex.compile(
        rf"{_CURRENCY_TOKEN}(?P<base>{_NUMBER})\s+at\s+(?P<rate>{_NUMBER})\s*%\s*"
        rf"{_EQUALS}\s*{_CURRENCY_TOKEN}(?P<result>{_NUMBER})",
        regex.IGNORECASE,
    ),
)
_CALCULATION_OPERATOR_PATTERN = regex.compile(
    r"[%＝=×]|[x*]\s*\d|\d\s*%",  # noqa: RUF001
    regex.IGNORECASE,
)
_MIXED_LIMITATION_CONNECTOR = regex.compile(
    r"(?:,|;)\s*(?=(?:so|therefore|thus|consequently|but|however|yet|and)\b)|"
    r"\s+(?=(?:but|however|yet)\b)|"
    r"\s+(?=তাই|অতএব|সুতরাং|কিন্তু|তবে)",
    regex.IGNORECASE,
)
_EVIDENCE_FOLLOWUP_PATTERN = regex.compile(
    r"^(?:(?:those|these|the) (?:points?|matters?|requirements?) )?"
    r"(?:should|must) be verified with\b.+$|"
    r"^(?:verify|confirm|check) (?:this|these|those) "
    r"(?:points?|matters?|requirements?) with\b.+$|"
    r"^(?:those|these) (?:matters?|points?|requirements?) need to be checked "
    r"against (?:the )?(?:applicable )?(?:provisions?|official guidance)\b.*$|"
    r"^(?:(?:এই|এসব|ঐ|উক্ত)\s+)?(?:বিষয়|বিষয়|দিক|তথ্য|প্রয়োজনীয়তা|প্রয়োজনীয়তা)"
    r"\p{Bengali}*[^,;।]{0,120}(?:যাচাই|নিশ্চিত) কর(?:া|তে) (?:উচিত|হবে)[।.!]?$",
    regex.IGNORECASE,
)
_FOLLOWUP_CONCLUSION_CONNECTOR = regex.compile(
    r"(?:,|;|:)\s*(?=(?:therefore|so|thus|consequently|and|since|because|the|a|an|companies?)\b)|"
    r"\s+(?=(?:because|since|therefore|thus|consequently|and)\b)",
    regex.IGNORECASE,
)
_LEGAL_CONCLUSION_PATTERN = regex.compile(
    r"\b(?:exempt|exemption|unnecessary|not required|need not|does not need to|"
    r"must|shall|required to|liable|not liable)\b|"
    r"\b(?:file|filing|register|registration|pay|taxable|deadline|due|date)\b",
    regex.IGNORECASE,
)
_INDEPENDENT_FOLLOWUP_ASSERTION_PATTERN = regex.compile(
    r"\b(?:is|are|was|were|must|shall|may|can|does|do|will|applies?|"
    r"requires?|exempts?)\b",
    regex.IGNORECASE,
)
_DUTY_MARKER_PATTERN = regex.compile(
    r"\b(?:must|shall|required to|does not|cannot|is not|are not)\b|করিতে হইবে",
    regex.IGNORECASE,
)
_NECESSARY_CONDITION_PATTERN = regex.compile(
    r"\bnot\b.{0,120}\bunless\b|"
    r"\bonly if\b|"
    r"\bonly when\b|"
    r"\bis required (?:in order )?to\b|"
    r"\brequired for\b.{0,80}\bto be valid\b",
    regex.IGNORECASE,
)
_BARE_SUFFICIENT_CONDITION_PATTERN = regex.compile(
    r"\b(?:is|are)\s+valid\s+if\b|"
    r"\bguarantees?\b|"
    r"\bsuffices?\b|"
    r"\bis enough to\b",
    regex.IGNORECASE,
)
_ENGLISH_STOPWORDS = {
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
# Conservative Bangla interrogative/copula scaffolding, analogous to English
# stopwords. No stemming and no domain vocabulary.
_BANGLA_QUERY_SCAFFOLDING = {
    "কি",
    "কী",
    "কেন",
    "কিভাবে",
    "কীভাবে",
    "কোন",
    "কোথায়",
    "কোথায়",
    "কে",
    "কখন",
    "কিসের",
    "কত",
    "কতো",
    "এবং",
    "বা",
    "যে",
    "এই",
    "সে",
    "থেকে",
    "জন্য",
    "মধ্যে",
    "একটি",
    "না",
    "হ্যাঁ",
    "আছে",
    "ছিল",
    "হবে",
    "করে",
    "করা",
}
_QUERY_SCAFFOLDING = _ENGLISH_STOPWORDS | _BANGLA_QUERY_SCAFFOLDING | ROMANIZED_BANGLA_PARTICLES
_CORROBORATION_NEAR_MISS_MARGIN = 0.08
_PASSAGE_RESCUE_MAX_CANDIDATES = 4
_STRICT_CORROBORATION_METHODS = frozenset(
    {
        "original_semantic",
        "cross_language_semantic",
        "original_lexical",
        "translated_lexical",
    }
)
_CONTEXT_SELECTION_REASONS = frozenset(
    {
        # AUTHORITY_CONTEXT_EMPTY was removed in Phase 3: authority redaction now
        # happens before admission so a redacted chunk is simply absent and cannot
        # cause a post-admission empty selection.
        InsufficientEvidenceReason.CONTEXT_SELECTION_EMPTY,
    }
)


@dataclass(frozen=True, slots=True)
class EvidenceDecision:
    sufficient: bool
    reason: InsufficientEvidenceReason | None = None
    query_token_coverage: float = 0.0
    best_score: float | None = None
    lexically_corroborated: bool = False
    winning_chunk_id: uuid.UUID | None = None
    evidence_score_method: str = "whole_chunk_cosine"
    evidence_calibration_id: str = "whole_chunk_cosine:v1"
    evidence_char_start: int | None = None
    evidence_char_end: int | None = None
    winning_semantic_score: float | None = None
    winning_rank_score: float | None = None
    admitted_units: tuple[EvidenceUnit, ...] = ()
    candidate_assessments: tuple[CandidateEvidenceAssessment, ...] = ()
    grounding_path: str = "no_reranker"
    passage_rescue_status: str | None = None
    passage_rescue_candidate_count: int = 0
    observe_context: str | None = None


@dataclass(frozen=True, slots=True)
class GroundingResult:
    claims: list[dict]
    grounded: bool | None
    citation_coverage: float
    unverified_claim_rate: float = 0.0
    claims_status: str | None = None


@dataclass(frozen=True, slots=True)
class _ClaimDraft:
    index: int
    text: str
    assertion: str
    evidence_chunks: list[tuple[int, ContextChunk]]
    has_valid_citation: bool
    kind_hint: str | None = None
    assertion_id: str | None = None


@dataclass(frozen=True, slots=True)
class _SelectedSpan:
    text: str
    char_start: int
    char_end: int
    derivation: str
    semantic_score: float | None
    semantic_span_aligned: bool


class GroundingService:
    """Apply measured thresholds without asking the generator to self-grade."""

    def __init__(
        self,
        config: ChatConfig,
        embedder: BaseEmbeddingProvider | None = None,
        entailment: ClaimEntailmentService | None = None,
    ) -> None:
        self._entailment = entailment
        self._config = config
        self._embedder = embedder
        self.publication_completeness: dict[str, bool | None] = {}
        self.publication_assertions: dict[str, str] = {}
        self.publication_displays: dict[str, str] = {}

    def assess(
        self,
        question: str,
        chunks: list[ContextChunk],
        *,
        rerank_status: str | None = None,
    ) -> EvidenceDecision:
        if _rerank_applied(chunks, rerank_status=rerank_status):
            return self.assess_candidate_wise(
                question,
                chunks,
                rerank_status=rerank_status,
            )
        return self.assess_without_reranker(question, chunks, rerank_status=rerank_status)

    def assess_without_reranker(
        self,
        question: str,
        chunks: list[ContextChunk],
        *,
        rerank_status: str | None = None,
    ) -> EvidenceDecision:
        """Admit independently supported candidates when no reranker was applied."""
        del rerank_status
        if not chunks:
            return EvidenceDecision(
                sufficient=False,
                reason=InsufficientEvidenceReason.NO_RETRIEVAL_RESULTS,
                evidence_score_method="whole_chunk_cosine",
                evidence_calibration_id="whole_chunk_cosine:v1",
                grounding_path="no_reranker",
            )
        assessments: list[CandidateEvidenceAssessment] = []
        units: list[EvidenceUnit] = []
        for rank, chunk in enumerate(chunks, start=1):
            assessment, unit = self._assess_unreranked_candidate(question, chunk, rank=rank)
            assessments.append(assessment)
            if unit is not None:
                units.append(unit)
        return _admission_decision(
            assessments,
            units,
            grounding_path="no_reranker",
            evidence_score_method="whole_chunk_cosine",
            evidence_calibration_id="whole_chunk_cosine:v1",
        )

    def assess_candidate_wise(
        self,
        question: str,
        chunks: list[ContextChunk],
        *,
        rerank_status: str | None = None,
    ) -> EvidenceDecision:
        """Evaluate every reranked candidate and admit all independently supported spans."""
        if not chunks:
            return EvidenceDecision(
                sufficient=False,
                reason=InsufficientEvidenceReason.NO_RETRIEVAL_RESULTS,
                evidence_score_method="reranker_relevance",
                evidence_calibration_id=RERANKER_RELEVANCE_CALIBRATION_ID,
                grounding_path="candidate_wise",
            )
        if not _rerank_applied(chunks, rerank_status=rerank_status):
            return self.assess_without_reranker(question, chunks, rerank_status=rerank_status)

        assessments: list[CandidateEvidenceAssessment] = []
        units: list[EvidenceUnit] = []
        for rank, chunk in enumerate(chunks, start=1):
            assessment, unit = self._assess_reranked_candidate(
                question,
                chunk,
                rank=rank,
                rerank_status=rerank_status,
            )
            assessments.append(assessment)
            if unit is not None:
                units.append(unit)

        return _admission_decision(
            assessments,
            units,
            grounding_path="candidate_wise",
            evidence_score_method="reranker_relevance",
            evidence_calibration_id=RERANKER_RELEVANCE_CALIBRATION_ID,
        )

    def merge_monotonic_admissions(
        self,
        previous: EvidenceDecision,
        current: EvidenceDecision,
    ) -> EvidenceDecision:
        """Keep previously admitted units when a later reassessment would drop them."""
        del self
        if not previous.candidate_assessments:
            return current
        previous_assessments = {item.chunk_id: item for item in previous.candidate_assessments}
        previous_units = {unit.chunk_id: unit for unit in previous.admitted_units}
        current_units = {unit.chunk_id: unit for unit in current.admitted_units}
        assessments: list[CandidateEvidenceAssessment] = []
        units: list[EvidenceUnit] = []
        for assessment in current.candidate_assessments:
            prior = previous_assessments.get(assessment.chunk_id)
            if prior is not None and prior.passed:
                assessments.append(prior)
                unit = previous_units.get(assessment.chunk_id)
            else:
                assessments.append(assessment)
                unit = current_units.get(assessment.chunk_id)
            if unit is not None:
                units.append(unit)
        return replace(
            _admission_decision(
                assessments,
                units,
                grounding_path=current.grounding_path,
                evidence_score_method=current.evidence_score_method,
                evidence_calibration_id=current.evidence_calibration_id,
            ),
            grounding_path=current.grounding_path,
        )

    def _assess_reranked_candidate(
        self,
        question: str,
        chunk: ContextChunk,
        *,
        rank: int,
        rerank_status: str | None,
    ) -> tuple[CandidateEvidenceAssessment, EvidenceUnit | None]:
        reranker_score = _reranker_relevance(chunk, rerank_status=rerank_status)
        calibration_status = _reranker_calibration_status(chunk)
        provided_calibration = chunk.evidence_calibration_id
        provenance_missing = not chunk.query_variants
        variants = chunk.query_variants or (
            QueryVariant(
                variant_id="original",
                kind=QueryVariantKind.ORIGINAL,
                language=detect_language(question).primary_language or "und",
                text=question,
            ),
        )
        span = _select_evidence_span(
            chunk,
            variants,
            max_chars=self._config.context_char_budget,
        )
        original = next(
            (variant for variant in variants if variant.kind is QueryVariantKind.ORIGINAL),
            None,
        )
        original_text = original.text if original is not None else question
        original_coverage = (
            _evidence_coverage(original_text, span.text) if span is not None else 0.0
        )
        translated_lexical_ids = {
            item.query_variant_id
            for item in chunk.branch_contributions
            if item.family.startswith("translated_lexical")
        }
        translated_coverages = {
            variant.variant_id: _evidence_coverage(variant.text, span.text)
            for variant in variants
            if variant.variant_id in translated_lexical_ids and span is not None
        }
        translated_dense_scores = {
            item.query_variant_id: item.raw_score
            for item in chunk.branch_contributions
            if item.family.startswith("translated_dense")
        }

        corroboration: str | None = None
        corroborating_variant_id = original.variant_id if original is not None else "original"
        semantic_score = span.semantic_score if span is not None else None
        if span is not None and span.semantic_span_aligned and semantic_score is not None:
            if semantic_score >= self._config.minimum_semantic_evidence_score:
                corroboration = "original_semantic"
            elif (
                not _same_language(original_text, span.text)
                and semantic_score >= self._config.cross_language_semantic_evidence_score_threshold
            ):
                corroboration = "cross_language_semantic"
        if (
            corroboration is None
            and span is not None
            and _lexical_support(
                original_text,
                span.text,
                minimum_coverage=self._config.lexical_corroboration_coverage,
            )
        ):
            corroboration = "original_lexical"
        if corroboration is None and span is not None:
            for variant in variants:
                if variant.variant_id not in translated_lexical_ids:
                    continue
                if _lexical_support(
                    variant.text,
                    span.text,
                    minimum_coverage=self._config.lexical_corroboration_coverage,
                ):
                    corroboration = "translated_lexical"
                    corroborating_variant_id = variant.variant_id
                    break

        terminal_reason = "admitted"
        if reranker_score is None:
            terminal_reason = "missing_reranker_score"
        elif calibration_status == "mismatch":
            terminal_reason = "calibration_mismatch"
        elif span is None:
            terminal_reason = "no_safe_evidence_span"
        elif reranker_score < self._config.minimum_reranker_evidence_score:
            terminal_reason = "below_reranker_threshold"
        elif corroboration is None and _balanced_high_confidence_admission(
            self._config,
            reranker_score=reranker_score,
            calibration_status=calibration_status,
            span=span,
        ):
            corroboration = "high_confidence_reranker"
        elif corroboration is None:
            terminal_reason = "no_aligned_independent_signal"
        passed = terminal_reason == "admitted"
        unit = (
            _evidence_unit(
                chunk,
                span,
                query_variant_id=corroborating_variant_id,
                corroboration_method=corroboration,
            )
            if passed and span is not None and corroboration is not None
            else None
        )
        assessment = CandidateEvidenceAssessment(
            candidate_rank=rank,
            chunk_id=chunk.chunk_id,
            reranker_score=reranker_score,
            reranker_threshold=self._config.minimum_reranker_evidence_score,
            reranker_calibration_id=provided_calibration,
            calibration_status=calibration_status,
            query_variant_ids=tuple(variant.variant_id for variant in variants),
            branch_contributions=chunk.branch_contributions,
            span_derivation=span.derivation if span is not None else None,
            evidence_char_start=span.char_start if span is not None else None,
            evidence_char_end=span.char_end if span is not None else None,
            evidence_span_hash=content_hash(span.text) if span is not None else None,
            evidence_unit_id=unit.evidence_unit_id if unit is not None else None,
            original_semantic_score=semantic_score,
            semantic_span_aligned=span.semantic_span_aligned if span is not None else False,
            original_lexical_coverage=original_coverage,
            translated_lexical_coverage=translated_coverages,
            translated_dense_scores=translated_dense_scores,
            corroboration_method=corroboration,
            query_variant_provenance_missing=provenance_missing,
            passed=passed,
            terminal_reason=terminal_reason,
        )
        return assessment, unit

    def _assess_unreranked_candidate(
        self,
        question: str,
        chunk: ContextChunk,
        *,
        rank: int,
    ) -> tuple[CandidateEvidenceAssessment, EvidenceUnit | None]:
        provenance_missing = not chunk.query_variants
        variants = chunk.query_variants or (
            QueryVariant(
                variant_id="original",
                kind=QueryVariantKind.ORIGINAL,
                language=detect_language(question).primary_language or "und",
                text=question,
            ),
        )
        original = next(
            (variant for variant in variants if variant.kind is QueryVariantKind.ORIGINAL),
            None,
        )
        original_text = original.text if original is not None else question
        span = (
            _SelectedSpan(
                text=chunk.content,
                char_start=0,
                char_end=len(chunk.content),
                derivation="complete_chunk",
                semantic_score=chunk.semantic_score,
                semantic_span_aligned=True,
            )
            if chunk.content
            else None
        )
        original_coverage = (
            _evidence_coverage(original_text, span.text) if span is not None else 0.0
        )
        semantic_score = chunk.semantic_score
        corroboration: str | None = None
        corroborating_variant_id = original.variant_id if original is not None else "original"
        terminal_reason = "admitted"
        if span is None:
            terminal_reason = "no_safe_evidence_span"
        elif semantic_score is None:
            terminal_reason = "missing_semantic_score"
        elif semantic_score >= self._config.minimum_semantic_evidence_score:
            corroboration = "original_semantic"
        elif (
            not _same_language(original_text, span.text)
            and semantic_score >= self._config.cross_language_semantic_evidence_score_threshold
        ):
            corroboration = "cross_language_semantic"
        elif semantic_score >= self._config.lexical_corroboration_floor_score and _lexical_support(
            original_text,
            span.text,
            minimum_coverage=self._config.lexical_corroboration_coverage,
        ):
            corroboration = "original_lexical"
        else:
            terminal_reason = "no_aligned_independent_signal"
        passed = terminal_reason == "admitted" and corroboration is not None
        if not passed and terminal_reason == "admitted":
            terminal_reason = "no_aligned_independent_signal"
        unit = (
            _evidence_unit(
                chunk,
                span,
                query_variant_id=corroborating_variant_id,
                corroboration_method=corroboration,
            )
            if passed and span is not None and corroboration is not None
            else None
        )
        assessment = CandidateEvidenceAssessment(
            candidate_rank=rank,
            chunk_id=chunk.chunk_id,
            reranker_score=None,
            reranker_threshold=self._config.minimum_reranker_evidence_score,
            reranker_calibration_id=None,
            calibration_status="not_applicable",
            query_variant_ids=tuple(variant.variant_id for variant in variants),
            branch_contributions=chunk.branch_contributions,
            span_derivation=span.derivation if span is not None else None,
            evidence_char_start=span.char_start if span is not None else None,
            evidence_char_end=span.char_end if span is not None else None,
            evidence_span_hash=content_hash(span.text) if span is not None else None,
            evidence_unit_id=unit.evidence_unit_id if unit is not None else None,
            original_semantic_score=semantic_score,
            semantic_span_aligned=span.semantic_span_aligned if span is not None else False,
            original_lexical_coverage=original_coverage,
            translated_lexical_coverage={},
            translated_dense_scores={},
            corroboration_method=corroboration,
            query_variant_provenance_missing=provenance_missing,
            passed=passed,
            terminal_reason=terminal_reason,
        )
        return assessment, unit

    def passage_rescue_chunk_ids(
        self,
        chunks: list[ContextChunk],
        assessments: tuple[CandidateEvidenceAssessment, ...],
    ) -> list[uuid.UUID]:
        """Select high-confidence reranker misses that may be whole-chunk diluted."""
        by_id = {chunk.chunk_id: chunk for chunk in chunks}
        ranked: list[tuple[float, int, uuid.UUID]] = []
        for assessment in assessments:
            chunk = by_id.get(assessment.chunk_id)
            if chunk is None or chunk.passage_semantic_score is not None:
                continue
            if assessment.passed or assessment.terminal_reason != "no_aligned_independent_signal":
                continue
            if assessment.calibration_status != "matched" or assessment.span_derivation is None:
                continue
            if not _high_confidence_reranker(assessment.reranker_score, self._config):
                continue
            if not _assessment_near_miss(self._config, assessment):
                continue
            ranked.append(
                (
                    assessment.reranker_score or 0.0,
                    -assessment.candidate_rank,
                    assessment.chunk_id,
                )
            )
        ranked.sort(reverse=True)
        return [chunk_id for _, _, chunk_id in ranked[:_PASSAGE_RESCUE_MAX_CANDIDATES]]

    async def apply_passage_rescue(
        self,
        question: str,
        chunks: list[ContextChunk],
        chunk_ids: list[uuid.UUID],
        *,
        window_tokens: int,
        overlap_tokens: int,
        min_tokens: int,
    ) -> tuple[list[ContextChunk], str]:
        """Score bounded passages for rescue candidates and attach the winning span."""
        if not chunk_ids:
            return chunks, "not_needed"
        if not _usable_embedder(self._embedder):
            return chunks, "unavailable"
        embedder = self._embedder
        if embedder is None:
            return chunks, "unavailable"
        selected = {
            chunk.chunk_id: chunk.content for chunk in chunks if chunk.chunk_id in chunk_ids
        }
        try:
            query_embedded = await embedder.embed_texts(
                [question],
                purpose=EmbeddingPurpose.QUERY,
            )
            best = await score_best_passages(
                embedder=embedder,
                query_vector=query_embedded.vectors[0],
                texts=selected,
                window_tokens=window_tokens,
                overlap_tokens=overlap_tokens,
                minimum_tokens=min_tokens,
            )
        except ProviderError:
            return chunks, "unavailable"
        updated: list[ContextChunk] = []
        attached = 0
        for chunk in chunks:
            winner = best.get(chunk.chunk_id)
            if winner is None:
                updated.append(chunk)
                continue
            score, passage = winner
            if chunk.semantic_score is not None and score <= chunk.semantic_score:
                updated.append(chunk)
                continue
            attached += 1
            updated.append(
                replace(
                    chunk,
                    passage_semantic_score=score,
                    passage_char_start=passage.char_start,
                    passage_char_end=passage.char_end,
                    passage_score_method="bounded_token_max_v1",
                    metadata={
                        **chunk.metadata,
                        "passage_source_hash": content_hash(chunk.content),
                        "passage_span_hash": content_hash(passage.text),
                        "passage_semantic_score": score,
                        "passage_char_start": passage.char_start,
                        "passage_char_end": passage.char_end,
                        "passage_score_method": "bounded_token_max_v1",
                        "passage_score_status": "rescued",
                    },
                )
            )
        return updated, "applied" if attached else "not_needed"

    def blocks_generation(self, decision: EvidenceDecision) -> bool:
        """Refuse before the LLM only when policy says the gate may block.

        Empty retrieval always blocks. Observe mode still records the score
        decision but does not treat cosine failure as a generation veto.
        """
        if decision.reason is InsufficientEvidenceReason.NO_RETRIEVAL_RESULTS:
            return True
        if self._config.evidence_gate_mode is EvidenceGateMode.OBSERVE:
            return False
        return not decision.sufficient

    def diagnostics(
        self,
        decision: EvidenceDecision,
        *,
        blocked_generation: bool,
        generation_ran: bool,
    ) -> dict[str, Any]:
        reason = decision.reason.value if decision.reason is not None else None
        admitted_units = list(decision.admitted_units)
        stage = failure_stage_for(decision)
        return {
            "mode": self._config.evidence_gate_mode.value,
            "sufficient": decision.sufficient,
            "reason": reason,
            "failure_stage": stage,
            "blocked_generation": blocked_generation,
            "generation_ran": generation_ran,
            "evidence_score": decision.best_score,
            "evidence_score_method": decision.evidence_score_method,
            "evidence_calibration_id": decision.evidence_calibration_id,
            "winning_chunk_id": (
                str(decision.winning_chunk_id) if decision.winning_chunk_id is not None else None
            ),
            "winning_semantic_score": decision.winning_semantic_score,
            "winning_rank_score": decision.winning_rank_score,
            "query_token_coverage": decision.query_token_coverage,
            "lexically_corroborated": decision.lexically_corroborated,
            "semantic_threshold": self._config.minimum_semantic_evidence_score,
            "lexical_floor": self._config.lexical_corroboration_floor_score,
            "cross_language_semantic_threshold": (
                self._config.cross_language_semantic_evidence_score_threshold
            ),
            "reranker_threshold": self._config.minimum_reranker_evidence_score,
            "high_confidence_reranker_threshold": (
                self._config.high_confidence_reranker_evidence_score
            ),
            "grounding_mode": self._config.grounding_mode.value,
            "high_confidence_band_enabled": self._config.high_confidence_band_enabled,
            "winning_char_start": decision.evidence_char_start,
            "winning_char_end": decision.evidence_char_end,
            "winning_evidence_unit_id": (
                admitted_units[0].evidence_unit_id if admitted_units else None
            ),
            "winning_span_hash": (admitted_units[0].evidence_span_hash if admitted_units else None),
            "passage_rescue": {
                "status": decision.passage_rescue_status,
                "candidate_count": decision.passage_rescue_candidate_count,
            },
            "context_selection": {
                "reason": reason if stage == "context_selection" else None,
                "observe_context": decision.observe_context,
            },
            "candidate_wise": {
                "path": decision.grounding_path,
                "assessed_count": len(decision.candidate_assessments),
                "admitted_count": len(decision.admitted_units),
                "alerts": {
                    "unknown_calibration_count": sum(
                        item.calibration_status == "mismatch"
                        for item in decision.candidate_assessments
                    ),
                    "failed_span_derivation_count": sum(
                        item.terminal_reason == "no_safe_evidence_span"
                        for item in decision.candidate_assessments
                    ),
                    "missing_provenance_count": sum(
                        item.query_variant_provenance_missing
                        for item in decision.candidate_assessments
                    ),
                },
                "assessments": [
                    _assessment_diagnostic(item) for item in decision.candidate_assessments
                ],
            },
        }

    async def map_claims(
        self,
        chunks: list[ContextChunk],
        *,
        direct_draft: dict[str, Any],
        user_input: str,
        canonical_scope: dict[str, Any],
        publication_context: str,
    ) -> GroundingResult:
        """Code checks steps; one material-error verdict per segment and passing step."""
        draft, question, scope, context = (
            direct_draft,
            user_input,
            canonical_scope,
            publication_context,
        )
        assert self._entailment is not None
        passed, failures = check_steps(draft.get("steps") or {}, chunks, question, scope)
        draft["step_failures"] = failures
        items: list[dict[str, Any]] = []
        placed: set[str] = set()

        def place(key: str) -> None:
            # Dependencies first, then the step, right after the segment that uses it.
            if key in placed or key not in passed:
                return
            placed.add(key)
            for dependency in passed[key]["dependencies"]:
                place(dependency)
            step = passed[key]
            items.append(
                {
                    "assertion_id": key,
                    "text": step["text"],
                    "proof_ids": list(step["proof_ids"]),
                    "operands_from": step["operands_from"],
                    "dependencies": step["dependencies"],
                    "step": True,
                }
            )

        # Resolve links before rewriting the result. The draft may name the original
        # result instead of the step. Use the same proof and a unique result to recover it.
        unproved: set[str] = set()
        # Never rewrite a user input, an operand or another step's result.
        reserved = {q.value for q in normalize_quantities(question)} | {
            v for step in passed.values() for v in (step["value"], *step["operand_values"])
        }
        changed_results = {step["corrected_from"] for step in passed.values()} - {None}
        corrected = 0
        for row in draft["segments"]:
            uses = [k for k in row["steps"] if k in passed]
            stated = {q.value for q in normalize_quantities(row["text"]) if q.kind != "rate"}
            explained = {v for k in uses for v in (passed[k]["value"], passed[k]["corrected_from"])}
            source_values = (
                {
                    q.value
                    for c in chunks
                    if str(c.chunk_id) in row["proof_ids"]
                    for q in calculation_quantities(c.content)
                }
                if changed_results & stated
                else set()
            )
            for value in stated - explained:
                matching = [
                    k
                    for k, step in passed.items()
                    if set(step["proof_ids"]).intersection(row["proof_ids"])
                    and (
                        step["value"] == value
                        or (
                            step["corrected_from"] == value
                            and value not in reserved | source_values
                        )
                    )
                ]
                if len(matching) == 1 and matching[0] not in uses:
                    uses.append(matching[0])
            text, restated = _restate_corrected(
                row["text"], {k: passed[k] for k in uses}, reserved | source_values
            )
            corrected += len(restated)
            row["steps"] = uses
            borrowed = [p for k in uses for p in passed[k]["proof_ids"]]
            proof_ids = list(dict.fromkeys([*row["proof_ids"], *borrowed]))
            if not proof_ids:
                unproved.add(row["assertion_id"])
            items.append({**row, "text": text, "proof_ids": proof_ids, "dependencies": uses})
            for key in uses:
                place(key)
        if corrected:
            draft["step_corrections"] = corrected
        verdicts = await self._entailment.verify_direct(
            question=question,
            scope=scope,
            chunks=chunks,
            items=[item for item in items if item["assertion_id"] not in unproved],
            context=context,
            parts=draft.get("parts"),
        )
        # Publication checks settlement against the surviving prose and calculations.
        draft["coverage"] = getattr(self._entailment, "last_coverage", None)
        decided: dict[str, tuple[ClaimVerification, str | None]] = {}
        dropped: list[int] = []
        for row in items:
            key = row["assertion_id"]
            verdict = verdicts.get(key)
            steps = [passed[k] for k in row["dependencies"] if k in passed]
            reason = None
            status = ClaimVerification.UNVERIFIED
            if key in unproved:
                status = ClaimVerification.UNSUPPORTED
                reason = ClaimVerificationReason.MISSING_CITATION.value
            elif verdict is None:
                reason = (self._entailment.last_failure or {}).get(
                    "reason", "verifier_schema_invalid"
                )
            elif verdict.status != "supported":
                status = ClaimVerification.UNSUPPORTED
                reason = "unsupported_claim"
                if verdict.reason:
                    draft.setdefault("rejection_details", {})[key] = verdict.reason
            elif (
                not row.get("step")
                and steps
                and not _calculation_figures_bound(
                    row["text"],
                    [c for c in chunks if str(c.chunk_id) in row["proof_ids"]],
                    question,
                    scope,
                    steps,
                )
            ):
                status = ClaimVerification.UNSUPPORTED
                reason = "unverified_amount"
                # The verifier counted this sentence when it settled the part.
                if row.get("part") is not None:
                    dropped.append(row["part"])
            else:
                status = ClaimVerification.SUPPORTED
            decided[key] = (status, reason)
        if dropped:
            draft["dropped_parts"] = sorted(set(dropped))
        # Diagnostic only: a published sentence whose step was not itself supported.
        draft["unsupported_step_dependents"] = sum(
            decided[row["assertion_id"]][0] is ClaimVerification.SUPPORTED
            and any(
                decided.get(k, (None,))[0] is not ClaimVerification.SUPPORTED
                for k in row["dependencies"]
            )
            for row in items
        )
        claims = []
        for i, row in enumerate(items, 1):
            key = row["assertion_id"]
            status, reason = decided[key]
            cited = [(n, c) for n, c in enumerate(chunks, 1) if str(c.chunk_id) in row["proof_ids"]]
            claims.append(
                AnswerClaim(
                    claim_id=f"claim-{i}",
                    assertion_id=key,
                    text=row["text"],
                    verification=status,
                    grounded=status is ClaimVerification.SUPPORTED,
                    evidence_support=status,
                    verification_method="direct_source_entailment",
                    calculation_references=[key] if row.get("step") else [],
                    arithmetic_verification=status if row.get("step") else None,
                    verification_reason=reason,
                    evidence=[_evidence_snapshot(n, c, self._config) for n, c in cited],
                )
            )
        result = _grounding_result_from_claims(claims)
        return result

    def _lexical_verification(self, text: str, evidence_texts: list[str]) -> ClaimVerification:
        claim_tokens = _significant_tokens(text)
        evidence_tokens: set[str] = set()
        for evidence in evidence_texts:
            evidence_tokens.update(_significant_tokens(evidence))
        shared_tokens = claim_tokens & evidence_tokens
        coverage = _coverage(claim_tokens, evidence_tokens)
        if coverage >= self._config.minimum_claim_token_coverage:
            return ClaimVerification.SUPPORTED
        if not shared_tokens:
            return ClaimVerification.UNVERIFIED
        return ClaimVerification.UNSUPPORTED

    def _cross_language_verification(self, score: float | None) -> ClaimVerification:
        if score is None:
            return ClaimVerification.UNVERIFIED
        if score >= self._config.minimum_claim_semantic_score:
            return ClaimVerification.SUPPORTED
        if score < self._config.claim_semantic_reject_floor:
            return ClaimVerification.UNSUPPORTED
        return ClaimVerification.UNVERIFIED

    async def _claim_similarities(
        self,
        pairs: list[tuple[str, str]],
    ) -> dict[tuple[str, str], float | None]:
        unique_pairs = list(dict.fromkeys(pairs))
        missing = dict.fromkeys(unique_pairs)
        if not unique_pairs or not _usable_embedder(self._embedder):
            return missing
        embedder = self._embedder
        if embedder is None:
            return missing
        claim_texts = list(dict.fromkeys(pair[0] for pair in unique_pairs))
        evidence_texts = list(dict.fromkeys(pair[1] for pair in unique_pairs))
        try:
            claim_embedded = await embedder.embed_texts(
                claim_texts,
                purpose=EmbeddingPurpose.QUERY,
            )
            evidence_embedded = await embedder.embed_texts(
                evidence_texts,
                purpose=EmbeddingPurpose.DOCUMENT,
            )
        except ProviderError:
            return missing
        by_claim = dict(zip(claim_texts, claim_embedded.vectors, strict=True))
        by_evidence = dict(zip(evidence_texts, evidence_embedded.vectors, strict=True))
        return {
            pair: cosine_similarity(by_claim[pair[0]], by_evidence[pair[1]])
            for pair in unique_pairs
        }


def failure_stage_for(decision: EvidenceDecision) -> str | None:
    """Map an insufficient decision onto admission, context selection, or retrieval."""
    if decision.sufficient or decision.reason is None:
        return None
    if decision.reason is InsufficientEvidenceReason.NO_RETRIEVAL_RESULTS:
        return "retrieval"
    if decision.reason in _CONTEXT_SELECTION_REASONS:
        return "context_selection"
    return "admission"


def _admission_decision(
    assessments: list[CandidateEvidenceAssessment],
    units: list[EvidenceUnit],
    *,
    grounding_path: str,
    evidence_score_method: str,
    evidence_calibration_id: str,
) -> EvidenceDecision:
    if not assessments:
        return EvidenceDecision(
            sufficient=False,
            reason=InsufficientEvidenceReason.NO_RETRIEVAL_RESULTS,
            evidence_score_method=evidence_score_method,
            evidence_calibration_id=evidence_calibration_id,
            grounding_path=grounding_path,
        )
    winner = _winning_assessment(assessments)
    winning_unit = next(
        (unit for unit in units if unit.chunk_id == winner.chunk_id),
        None,
    )
    best_score = (
        winner.reranker_score
        if grounding_path == "candidate_wise"
        else winner.original_semantic_score
    )
    return EvidenceDecision(
        sufficient=bool(units),
        reason=(None if units else InsufficientEvidenceReason.BELOW_RELEVANCE_THRESHOLD),
        query_token_coverage=max(
            [
                winner.original_lexical_coverage,
                *winner.translated_lexical_coverage.values(),
            ]
        ),
        best_score=best_score,
        lexically_corroborated=winner.corroboration_method
        in {
            "original_lexical",
            "translated_lexical",
        },
        winning_chunk_id=winner.chunk_id,
        evidence_score_method=evidence_score_method,
        evidence_calibration_id=evidence_calibration_id,
        evidence_char_start=(
            winning_unit.evidence_char_start if winning_unit is not None else None
        ),
        evidence_char_end=(winning_unit.evidence_char_end if winning_unit is not None else None),
        winning_semantic_score=winner.original_semantic_score,
        winning_rank_score=(winning_unit.rank_score if winning_unit is not None else None),
        admitted_units=tuple(units),
        candidate_assessments=tuple(assessments),
        grounding_path=grounding_path,
    )


def _winning_assessment(
    assessments: list[CandidateEvidenceAssessment],
) -> CandidateEvidenceAssessment:
    strict = next(
        (
            item
            for item in assessments
            if item.passed and is_strict_corroboration(item.corroboration_method)
        ),
        None,
    )
    if strict is not None:
        return strict
    return next((item for item in assessments if item.passed), assessments[0])


def is_strict_corroboration(method: str | None) -> bool:
    return method in _STRICT_CORROBORATION_METHODS


def _admission_kind(corroboration: str | None, passed: bool) -> str | None:
    if not passed or corroboration is None:
        return None
    if corroboration == "high_confidence_reranker":
        return "balanced_high_confidence"
    return "strict"


def _select_evidence_span(
    chunk: ContextChunk,
    variants: tuple[QueryVariant, ...],
    *,
    max_chars: int,
) -> _SelectedSpan | None:
    """Choose a scored passage, complete chunk, or deterministic match-local span."""
    if chunk.metadata.get("element_type") == "table":
        # A numeric passage can score highly while excluding the table's scope.
        # Admit the whole table unit or omit it; do not transfer a passage score
        # to a larger span that was never scored.
        if len(chunk.content) > max_chars:
            return None
        return _SelectedSpan(
            text=chunk.content,
            char_start=0,
            char_end=len(chunk.content),
            derivation="complete_chunk",
            semantic_score=chunk.semantic_score,
            semantic_span_aligned=True,
        )
    passage_start = chunk.passage_char_start
    passage_end = chunk.passage_char_end
    if (
        chunk.passage_semantic_score is not None
        and passage_start is not None
        and passage_end is not None
        and 0 <= passage_start < passage_end <= len(chunk.content)
        and chunk.metadata.get("passage_source_hash") == content_hash(chunk.content)
        and chunk.metadata.get("passage_span_hash")
        == content_hash(chunk.content[passage_start:passage_end])
    ):
        return _SelectedSpan(
            text=chunk.content[passage_start:passage_end],
            char_start=passage_start,
            char_end=passage_end,
            derivation="scored_passage",
            semantic_score=chunk.passage_semantic_score,
            semantic_span_aligned=True,
        )
    if len(chunk.content) <= max_chars:
        return _SelectedSpan(
            text=chunk.content,
            char_start=0,
            char_end=len(chunk.content),
            derivation="complete_chunk",
            semantic_score=chunk.semantic_score,
            semantic_span_aligned=True,
        )
    local = _bounded_match_span(
        chunk.content,
        tuple(variant.text for variant in variants),
        max_chars=max_chars,
    )
    if local is None:
        return None
    start, end = local
    return _SelectedSpan(
        text=chunk.content[start:end],
        char_start=start,
        char_end=end,
        derivation="match_local_sentence_v1",
        semantic_score=None,
        semantic_span_aligned=False,
    )


def _bounded_match_span(
    content: str,
    query_texts: tuple[str, ...],
    *,
    max_chars: int,
) -> tuple[int, int] | None:
    token_sets = [tokens for text in query_texts if (tokens := _significant_tokens(text))]
    if not content or not token_sets:
        return None
    segments: list[tuple[int, int]] = []
    start = 0
    for boundary in _SPAN_BOUNDARY_PATTERN.finditer(content):
        end = boundary.start()
        if content[start:end].strip():
            segments.append((start, end))
        start = boundary.end()
    if content[start:].strip():
        segments.append((start, len(content)))
    if not segments:
        segments = [(0, len(content))]

    scored: list[tuple[float, int, int, int, int]] = []
    for index, (segment_start, segment_end) in enumerate(segments):
        actual = _significant_tokens(content[segment_start:segment_end])
        best_coverage = max(_coverage(tokens, actual) for tokens in token_sets)
        shared = max(len(tokens & actual) for tokens in token_sets)
        if shared:
            scored.append(
                (best_coverage, shared, -segment_start, index, segment_end - segment_start)
            )
    if not scored:
        return None
    _, _, _, winner_index, winner_length = max(scored)
    span_start, span_end = segments[winner_index]
    if winner_length > max_chars:
        return _bounded_token_window(
            content,
            span_start,
            span_end,
            token_sets,
            max_chars=max_chars,
        )

    left = winner_index - 1
    right = winner_index + 1
    while True:
        changed = False
        if left >= 0 and span_end - segments[left][0] <= max_chars:
            span_start = segments[left][0]
            left -= 1
            changed = True
        if right < len(segments) and segments[right][1] - span_start <= max_chars:
            span_end = segments[right][1]
            right += 1
            changed = True
        if not changed:
            break
    return span_start, span_end


def _bounded_token_window(
    content: str,
    segment_start: int,
    segment_end: int,
    token_sets: list[set[str]],
    *,
    max_chars: int,
) -> tuple[int, int] | None:
    folded = content.casefold()
    shared_tokens = sorted(
        set().union(*token_sets) & _significant_tokens(content[segment_start:segment_end]),
        key=lambda value: (-len(value), value),
    )
    anchor = next(
        (
            position
            for token in shared_tokens
            if (position := folded.find(token.casefold(), segment_start, segment_end)) >= 0
        ),
        None,
    )
    if anchor is None:
        return None
    start = max(segment_start, anchor - max_chars // 2)
    end = min(segment_end, start + max_chars)
    start = max(segment_start, end - max_chars)
    if start > segment_start:
        whitespace = regex.search(r"\s", content[start:end])
        if whitespace is not None:
            start += whitespace.end()
    if end < segment_end:
        trailing = list(regex.finditer(r"\s", content[start:end]))
        if trailing:
            end = start + trailing[-1].start()
    return (start, end) if start < end else None


def _evidence_unit(
    chunk: ContextChunk,
    span: _SelectedSpan,
    *,
    query_variant_id: str,
    corroboration_method: str,
) -> EvidenceUnit:
    if (
        chunk.metadata.get("table_id")
        or chunk.metadata.get("table_context")
        or chunk.metadata.get("table_row_group")
        or chunk.metadata.get("element_type") == "table"
    ):
        # Headers, category/period cells, continuation and footnotes in the
        # hydrated bounded chunk travel together; ranking cannot detach a row.
        span = replace(
            span,
            text=chunk.content,
            char_start=0,
            char_end=len(chunk.content),
            derivation="structured_table_proof",
        )
    span_hash = content_hash(span.text)
    unit_id = content_hash(
        f"evidence-unit:v1:{chunk.chunk_id}:{span.char_start}:{span.char_end}:{span_hash}"
    )
    document_start: int | None = (
        chunk.char_start + span.char_start if chunk.char_start is not None else None
    )
    document_end: int | None = (
        chunk.char_start + span.char_end if chunk.char_start is not None else None
    )
    if (
        chunk.metadata.get("table_context")
        or chunk.metadata.get("table_row_group")
        or chunk.metadata.get("heading_context_status") == "preserved"
    ):
        # Repeated headings/row prefixes are not a contiguous slice of the
        # parsed document. Report its source envelope; local evidence offsets and
        # hashes still identify exactly the text shown to generation.
        document_start = chunk.char_start
        document_end = chunk.char_end
    metadata = {
        **chunk.metadata,
        "evidence_unit_id": unit_id,
        "evidence_span_hash": span_hash,
        "evidence_source_chunk_hash": chunk.chunk_hash,
        "source_chunk_char_end": chunk.char_end,
        "evidence_chunk_char_start": span.char_start,
        "evidence_chunk_char_end": span.char_end,
        "evidence_span_derivation": span.derivation,
        "evidence_query_variant_id": query_variant_id,
        "evidence_corroboration_method": corroboration_method,
    }
    return EvidenceUnit(
        chunk_id=chunk.chunk_id,
        project_id=chunk.project_id,
        document_id=chunk.document_id,
        chunk_index=chunk.chunk_index,
        content=span.text,
        score=chunk.score,
        filename=chunk.filename,
        chunk_hash=span_hash,
        semantic_score=span.semantic_score if span.semantic_span_aligned else None,
        rank_score=chunk.rank_score,
        rerank_relevance_score=chunk.rerank_relevance_score,
        evidence_relevance_score=chunk.evidence_relevance_score,
        evidence_score_method=chunk.evidence_score_method,
        evidence_calibration_id=chunk.evidence_calibration_id,
        passage_semantic_score=(
            span.semantic_score if span.derivation == "scored_passage" else None
        ),
        passage_char_start=0 if span.derivation == "scored_passage" else None,
        passage_char_end=len(span.text) if span.derivation == "scored_passage" else None,
        passage_score_method=(
            chunk.passage_score_method if span.derivation == "scored_passage" else None
        ),
        page_number=chunk.page_number,
        char_start=document_start,
        char_end=document_end,
        query_variants=chunk.query_variants,
        branch_contributions=chunk.branch_contributions,
        metadata=metadata,
        evidence_unit_id=unit_id,
        source_chunk_hash=chunk.chunk_hash,
        evidence_span_hash=span_hash,
        evidence_char_start=span.char_start,
        evidence_char_end=span.char_end,
        span_derivation=span.derivation,
        query_variant_id=query_variant_id,
        corroboration_method=corroboration_method,
    )


def _evidence_coverage(query: str, evidence: str) -> float:
    expected = _significant_tokens(query)
    if not expected:
        return 0.0
    return _coverage(expected, _significant_tokens(evidence))


def _lexical_support(query: str, evidence: str, *, minimum_coverage: float) -> bool:
    expected = _significant_tokens(query)
    if not expected:
        return False
    actual = _significant_tokens(evidence)
    shared = expected & actual
    minimum_shared = 1 if len(expected) == 1 else 2
    return len(shared) >= minimum_shared and _coverage(expected, actual) >= minimum_coverage


def _high_confidence_reranker(score: float | None, config: ChatConfig) -> bool:
    return score is not None and score >= config.high_confidence_reranker_evidence_score


def _near_miss_value(value: float, threshold: float) -> bool:
    return threshold - _CORROBORATION_NEAR_MISS_MARGIN <= value < threshold


def _assessment_near_miss(config: ChatConfig, assessment: CandidateEvidenceAssessment) -> bool:
    if assessment.semantic_span_aligned and assessment.original_semantic_score is not None:
        semantic = assessment.original_semantic_score
        if _near_miss_value(semantic, config.minimum_semantic_evidence_score):
            return True
        if _near_miss_value(semantic, config.cross_language_semantic_evidence_score_threshold):
            return True
    coverages = [
        assessment.original_lexical_coverage,
        *assessment.translated_lexical_coverage.values(),
    ]
    return any(
        _near_miss_value(coverage, config.lexical_corroboration_coverage) for coverage in coverages
    )


def _balanced_high_confidence_admission(
    config: ChatConfig,
    *,
    reranker_score: float | None,
    calibration_status: str,
    span: _SelectedSpan | None,
) -> bool:
    return (
        config.grounding_mode is GroundingMode.BALANCED
        and config.high_confidence_band_enabled
        and _high_confidence_reranker(reranker_score, config)
        and calibration_status == "matched"
        and span is not None
    )


def _assessment_diagnostic(assessment: CandidateEvidenceAssessment) -> dict[str, Any]:
    return {
        "candidate_rank": assessment.candidate_rank,
        "chunk_id": str(assessment.chunk_id),
        "reranker_score": assessment.reranker_score,
        "reranker_threshold": assessment.reranker_threshold,
        "reranker_calibration_id": assessment.reranker_calibration_id,
        "calibration_status": assessment.calibration_status,
        "query_variant_ids": list(assessment.query_variant_ids),
        "branch_contributions": [
            {
                "branch_id": item.branch_id,
                "family": item.family,
                "query_variant_id": item.query_variant_id,
                "target_language": item.target_language,
                "rank": item.rank,
                "raw_score": item.raw_score,
                "score_type": item.score_type.value,
            }
            for item in assessment.branch_contributions
        ],
        "span_derivation": assessment.span_derivation,
        "evidence_char_start": assessment.evidence_char_start,
        "evidence_char_end": assessment.evidence_char_end,
        "evidence_span_hash": assessment.evidence_span_hash,
        "evidence_unit_id": assessment.evidence_unit_id,
        "original_semantic_score": assessment.original_semantic_score,
        "semantic_span_aligned": assessment.semantic_span_aligned,
        "original_lexical_coverage": assessment.original_lexical_coverage,
        "translated_lexical_coverage": dict(assessment.translated_lexical_coverage),
        "translated_dense_scores": dict(assessment.translated_dense_scores),
        "corroboration_method": assessment.corroboration_method,
        "admission_kind": _admission_kind(assessment.corroboration_method, assessment.passed),
        "query_variant_provenance_missing": assessment.query_variant_provenance_missing,
        "passed": assessment.passed,
        "terminal_reason": assessment.terminal_reason,
    }


def _fold_indic_digits(text: str) -> str:
    return text.translate(_BENGALI_DIGIT_FOLD)


_CLAUSE_NEGATION = regex.compile(
    r"\b(?:no|not|never|cannot|can't|doesn't|does not|isn't|is not|without)\b|"
    r"(?<![\p{L}\p{M}])(?:না|নয়|নয়|নাই|ব্যতীত)(?![\p{L}\p{M}])",
    regex.IGNORECASE,
)


_SPECIFIC_QUANTITY_SUBJECTS = frozenset(
    {
        "first_agm",
        "successive_agm",
        "agm_extension",
        "first_auditor",
        "auditor_term",
        "registered_office_change",
    }
)


def governing_periods(prefix: str) -> set[tuple[int, int]]:
    return extract_year_ranges(_period_heading(prefix))


def _period_heading(prefix: str) -> str:
    """Find the closest heading, skipping page markers and other table rows."""
    lines = [line.strip() for line in prefix.splitlines() if line.strip()]
    for i in reversed(range(len(lines))):
        line = lines[i]
        if "|" in line or regex.search(r"[।·•]\s*\d+\s*$|[.!?।]$", line):
            continue
        if extract_year_ranges(line):
            # Lists of periods can wrap between the conjunction and the next year.
            while i and regex.match(r"^\d{4}\s*[-\u2010-\u2015/]", lines[i]):
                previous = lines[i - 1]
                if "|" in previous or not regex.search(
                    r"(?:[,،、&]|\s(?:and|or|ও|এবং|আর))$", previous, regex.I
                ):
                    break
                line = previous + " " + line
                i -= 1
            return line
    return ""


_CURRENCY = regex.compile(r"Tk\.?|BDT|USD|EUR|GBP|taka|টাকা|৳|[$€£]", regex.I)


def _decimal(text: str) -> Decimal | None:
    # Accept a currency token around a step number; the value is what is checked.
    folded = "".join(str(int(c)) if c.isdecimal() else c for c in _CURRENCY.sub("", text))
    folded = folded.replace(",", "").replace("\u2212", "-").strip()
    try:
        value = Decimal(folded)
    except ArithmeticError:
        return None
    return value if value.is_finite() else None


def _is_rate(chunk: ContextChunk, item: Quantity) -> bool:
    tail = chunk.content[item.end : item.end + 12].lstrip().casefold()
    return item.kind == "rate" or tail.startswith(("%", "percent", "শতাংশ"))


# A step value, whether it is a rate, and where it came from.
_StepEntry = tuple[Decimal, bool, str]


def check_steps(
    steps: dict[str, dict[str, Any]],
    chunks: list[ContextChunk],
    user_text: str,
    scope: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Recompute model-proposed steps in order. Every literal needs provenance.

    Operands and bands are typed numbers. A literal comes from the user's turn or from the
    step's cited excerpts, or else it is an earlier checked step's result. An operand naming
    a known step uses that step; a value beside it is ignored. A failed step fails its
    dependants and is simply not shown.
    """
    by_id = {str(c.chunk_id): c for c in chunks}
    user = [q for q in normalize_quantities(user_text) if q.kind not in {"period", "locator"}]
    user_values = {q.value for q in user if q.kind != "rate"} | {
        value
        for f in scope.get("stipulated_facts", ())
        if f.get("origin") == "user" and (value := _decimal(str(f.get("value")))) is not None
    }
    user_rates = {q.value for q in user if q.kind == "rate"}
    passed: dict[str, dict[str, Any]] = {}
    failed: dict[str, str] = {}

    # Parse each cited excerpt once per turn, preserving citation order for equal values.
    figures: dict[str, set[tuple[Decimal, bool]]] = {}

    def literal(value: Decimal, percent: bool, cited: list[str]) -> _StepEntry:
        if value in (user_rates if percent else user_values):
            origin = "user"
        else:
            for origin in cited:
                if origin not in figures:
                    chunk = by_id[origin]
                    figures[origin] = {
                        (q.value, _is_rate(chunk, q)) for q in calculation_quantities(chunk.content)
                    }
                if (value, percent) in figures[origin]:
                    break
            else:
                if not percent and any((value, True) in figures[key] for key in cited):
                    raise ValueError("rate_as_number")
                raise ValueError("unattested_operand")
        return (value / 100 if percent else value), percent, origin

    for key, step in steps.items():
        try:
            operation = step["operation"]
            cited = [p for p in step["proof_ids"] if p in by_id]
            entries: list[_StepEntry] = []
            dependencies: list[str] = []
            for operand in step["operands"]:
                ref, value = operand["step"], operand["value"]
                if ref not in steps:
                    if value is None:
                        raise ValueError("invalid_operand")
                    try:
                        entries.append(literal(value, operand["percent"], cited))
                        continue
                    except ValueError:
                        # An unattested amount may be an earlier checked result.
                        matching = [
                            k
                            for k in passed
                            if not operand["percent"] and passed[k]["value"] == value
                        ]
                        if len(matching) != 1:
                            raise
                        ref = matching[0]
                if ref not in passed:
                    raise ValueError("dependency_failed")
                entries.append((passed[ref]["value"], False, ref))
                dependencies.append(ref)
            bands = step["bands"]
            if operation == "ordered_brackets":
                if len(entries) != 1 or entries[0][1] or not bands:
                    raise ValueError("invalid_brackets")
                for position, band in enumerate(bands):
                    if band["width"] is None:
                        if position != len(bands) - 1:
                            raise ValueError("invalid_brackets")
                        # The open last band covers whatever remains of the base.
                        entries.append((entries[0][0], False, "rest"))
                    else:
                        entries.append(literal(band["width"], False, cited))
                    entries.append(literal(band["rate_percent"], True, cited))
            elif bands:
                raise ValueError("invalid_operand")
            elif operation in {"addition", "subtraction", "minimum", "maximum"}:
                if len({percent for _, percent, _ in entries}) > 1:
                    raise ValueError("incompatible_units")
            values = [value for value, *_ in entries]
            percents = [percent for _, percent, _ in entries]
            origins = [origin for *_, origin in entries]
            applied: list[tuple[Decimal, Decimal]] = []
            total = calculate(operation, values, bands=applied)
            expected = step["result"]
            exponent = expected.as_tuple().exponent
            unit = Decimal(1).scaleb(min(exponent if isinstance(exponent, int) else 0, 0))
            shown = total.quantize(unit, rounding=ROUND_HALF_UP)
        except (ValueError, ArithmeticError) as exc:
            failed[key] = str(exc) if isinstance(exc, ValueError) else "invalid_arithmetic"
            continue
        passed[key] = {
            "value": shown,
            # Every operand is attested, so the code's result stands over the model's.
            "corrected_from": expected if shown != expected else None,
            # The band slices and their tax are printed in the working line, so an answer
            # may state them too.
            "operand_values": [v for v, p in zip(values, percents, strict=True) if not p]
            + [n for amount, rate in applied for n in (amount, amount * rate)],
            "rates": [v * 100 for v, p in zip(values, percents, strict=True) if p],
            "text": f"{step['label'].rstrip(': .।')}: "
            + render_calculation(operation, values, shown, bands=applied, grouped=True),
            "dependencies": dependencies,
            "operands_from": origins,
            "proof_ids": step["proof_ids"],
        }
    return passed, failed


_ASCII_NUMBER = regex.compile(r"[0-9][0-9,]*(?:\.[0-9]+)?")
_WESTERN_NUMBER = regex.compile(r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?|[0-9]+(?:\.[0-9]+)?")


def _restate_corrected(
    text: str, passed: dict[str, dict[str, Any]], reserved: set[Decimal]
) -> tuple[str, list[tuple[Decimal, Decimal]]]:
    """Restate a corrected step's result where the text gives the model's wrong figure.

    Only a figure that one corrected step alone produced, and that no input or other result
    has, is replaced; only a plain or Western-grouped ASCII number with no unit multiplier.
    Anything else stays as written and is checked as before.
    """
    wrong = [s["corrected_from"] for s in passed.values() if s["corrected_from"] is not None]
    changed: list[tuple[Decimal, Decimal]] = []
    for step in passed.values():
        old, new = step["corrected_from"], step["value"]
        if old is None or wrong.count(old) != 1 or old in reserved:
            continue
        exponent = new.as_tuple().exponent
        places = max(-exponent, 0) if isinstance(exponent, int) else 0
        hits = [q for q in normalize_quantities(text) if q.kind != "rate" and q.value == old]
        for hit in reversed(hits):
            token = _ASCII_NUMBER.search(hit.raw)
            if (
                token is None
                or not _WESTERN_NUMBER.fullmatch(token.group())
                or Decimal(token.group().replace(",", "")) != old
            ):
                continue
            number = f"{new:,.{places}f}" if "," in token.group() else f"{new:.{places}f}"
            raw = hit.raw[: token.start()] + number + hit.raw[token.end() :]
            text = text[: hit.start] + raw + text[hit.end :]
            if (old, new) not in changed:
                changed.append((old, new))
    return text, changed


def _calculation_figures_bound(
    text: str,
    cited: list[ContextChunk],
    question: str,
    scope: dict[str, Any],
    steps: list[dict[str, Any]],
) -> bool:
    """A sentence resting on checked steps may state only figures it can trace.

    Each money figure is the user's, one of those steps' results, operands or rates, or is
    printed in the sentence's own excerpts. Wording, periods and kinds belong to the verifier.
    """
    given = [question, *map(str, scope.get("explicit_inputs", ()))]
    given += [
        str(f.get("source_text") or f.get("value")) for f in scope.get("stipulated_facts", ())
    ]
    user = {q.value for text_ in given for q in normalize_quantities(text_)}
    derived = {v for step in steps for v in (step["value"], *step["operand_values"])}
    rates = {r for step in steps for r in step["rates"]}
    source: set[Decimal] = set()
    for chunk in cited:
        source |= {q.value for q in calculation_quantities(chunk.content)}
    for quantity in normalize_quantities(text):
        if quantity.kind not in {"money", "rate"} or quantity.value in user | source:
            continue
        if quantity.kind == "rate" and (quantity.value in rates or quantity.value == 0):
            continue
        if quantity.kind != "rate" and quantity.value in derived:
            continue
        return False
    return True


def _grounding_result_from_claims(
    claims: list[AnswerClaim], *, cited_factual: int | None = None
) -> GroundingResult:
    if not claims:
        return GroundingResult(
            claims=[],
            grounded=None,
            citation_coverage=0.0,
            unverified_claim_rate=0.0,
            claims_status="no_verifiable_claims",
        )
    factual = [claim for claim in claims if claim.claim_kind != "coverage_scope"]
    invalid_scope = [
        claim
        for claim in claims
        if claim.claim_kind == "coverage_scope"
        and claim.verification is not ClaimVerification.SUPPORTED
    ]
    if not factual:
        return GroundingResult(
            claims=[claim.model_dump(mode="json") for claim in claims],
            grounded=False if invalid_scope else None,
            citation_coverage=0.0,
            unverified_claim_rate=0.0,
            claims_status=(
                "invalid_coverage_statement" if invalid_scope else "no_verifiable_claims"
            ),
        )
    supported = sum(claim.verification is ClaimVerification.SUPPORTED for claim in factual)
    unverified = sum(claim.verification is ClaimVerification.UNVERIFIED for claim in factual)
    cited = (
        cited_factual
        if cited_factual is not None
        else sum(bool(claim.evidence) for claim in factual)
    )
    total = len(factual)
    return GroundingResult(
        claims=[claim.model_dump(mode="json") for claim in claims],
        grounded=supported == total,
        citation_coverage=cited / total,
        unverified_claim_rate=unverified / total,
        claims_status="invalid_coverage_statement" if invalid_scope else None,
    )


def _evidence_snapshot(
    citation_index: int,
    chunk: ContextChunk,
    config: ChatConfig,
    span: _SelectedSpan | None = None,
) -> ClaimEvidence:
    source = span.text if span is not None else chunk.content
    excerpt = (
        proof_preview(source, config.citation_excerpt_max_chars)
        if config.citation_excerpt_max_chars > 0
        else None
    )
    is_web = chunk.metadata.get("source_kind") == CitationSourceKind.WEB.value
    span_hash = (
        None
        if is_web
        else (
            content_hash(span.text)
            if span is not None
            else chunk.metadata.get("evidence_span_hash")
        )
    )
    page_number, source_start, source_end = _proof_locator(chunk, span)
    return ClaimEvidence(
        citation_index=citation_index,
        chunk_id=None if is_web else chunk.chunk_id,
        document_id=None if is_web else chunk.document_id,
        filename=chunk.filename,
        chunk_index=None if is_web else chunk.chunk_index,
        page_number=None if is_web else page_number,
        char_start=None if is_web else source_start,
        char_end=None if is_web else source_end,
        excerpt=excerpt,
        evidence_unit_id=None if is_web else chunk.metadata.get("evidence_unit_id"),
        evidence_span_hash=span_hash,
        source_kind=CitationSourceKind.WEB if is_web else CitationSourceKind.KNOWLEDGE,
        web_url=chunk.metadata.get("web_url") if is_web else None,
        web_title=chunk.metadata.get("web_title") if is_web else None,
        web_retrieved_at=chunk.metadata.get("web_retrieved_at") if is_web else None,
        web_provider=chunk.metadata.get("web_provider") if is_web else None,
    )


def _proof_locator(
    chunk: ContextChunk, span: _SelectedSpan | None
) -> tuple[int | None, int | None, int | None]:
    """Locate the quoted proof, never a repeated/reconstructed chunk heading."""
    text = span.text if span is not None else chunk.content
    matches: set[tuple[int | None, int, int]] = set()
    for item in chunk.metadata.get("source_spans", []):
        if not isinstance(item, dict) or item.get("provenance") != "exact_source_span":
            continue
        source = item.get("text")
        start, end = item.get("char_start"), item.get("char_end")
        if (
            not isinstance(source, str)
            or not isinstance(start, int)
            or not isinstance(end, int)
            or end - start != len(source)
        ):
            continue
        position = source.find(text)
        if position < 0:
            continue
        if source.find(text, position + 1) >= 0:
            return None, None, None
        page_start, page_end = item.get("page_start"), item.get("page_end")
        page = page_start if isinstance(page_start, int) and page_start == page_end else None
        matches.add((page, start + position, start + position + len(text)))
    if len(matches) == 1:
        return next(iter(matches))
    reconstructed = (
        chunk.metadata.get("evidence_source_envelope") == "reconstructed_context"
        or chunk.metadata.get("provenance_precision") == "chunk_with_source_spans"
        or chunk.metadata.get("heading_context_status") == "preserved"
        or bool(chunk.metadata.get("table_context") or chunk.metadata.get("table_row_group"))
    )
    if reconstructed or len(matches) > 1:
        return None, None, None
    if (
        chunk.char_start is None
        or chunk.char_start < 0
        or (chunk.char_end is not None and chunk.char_end - chunk.char_start != len(chunk.content))
        or chunk.content.count(text) != 1
    ):
        return chunk.page_number, None, None
    return (
        chunk.page_number,
        chunk.char_start + (span.char_start if span is not None else 0)
        if chunk.char_start is not None
        else None,
        chunk.char_start + span.char_end
        if span is not None and chunk.char_start is not None
        else chunk.char_end,
    )


def _significant_tokens(text: str) -> set[str]:
    return {
        token
        for token in tokenize(_fold_indic_digits(text), for_query=True)
        if token not in _QUERY_SCAFFOLDING
    }


def _same_language(claim: str, evidence: str) -> bool:
    # Indic digit glyphs alone do not make otherwise English passages
    # cross-language evidence; token and amount checks already fold them.
    claim_language = detect_language(_fold_indic_digits(claim))
    evidence_language = detect_language(_fold_indic_digits(evidence))
    if claim_language.is_mixed or evidence_language.is_mixed:
        return False
    if claim_language.primary_language is None or evidence_language.primary_language is None:
        return False
    return claim_language.primary_language == evidence_language.primary_language


def _usable_embedder(embedder: BaseEmbeddingProvider | None) -> bool:
    return embedder is not None and embedder.provider_name != "hash"


def _coverage(expected: set[str], actual: set[str]) -> float:
    """Raw query-token coverage. Corpus-IDF weighting was compared and not selected."""
    if not expected:
        return 1.0
    return len(expected & actual) / len(expected)


def _reranker_calibration_status(chunk: ContextChunk) -> str:
    provided = chunk.evidence_calibration_id
    if provided == RERANKER_RELEVANCE_CALIBRATION_ID:
        return "matched"
    if provided is None:
        return "missing_compatibility"
    return "mismatch"


def _reranker_relevance(
    chunk: ContextChunk,
    *,
    rerank_status: str | None = None,
) -> float | None:
    """Return the dedicated reranker relevance score mapped onto the chunk."""
    del rerank_status
    return chunk.rerank_relevance_score


def _rerank_applied(
    chunks: list[ContextChunk],
    *,
    rerank_status: str | None = None,
) -> bool:
    if rerank_status in {
        "skipped_same_language",
        "unavailable",
        "disabled",
        "passthrough",
        "empty",
    }:
        return False
    if rerank_status == "applied":
        return True
    return any(str(chunk.metadata.get("rerank_status")) == "applied" for chunk in chunks)
