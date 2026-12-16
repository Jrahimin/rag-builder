"""Provider-neutral provenance contracts for retrieval evidence."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

RERANKER_RELEVANCE_CALIBRATION_ID = "reranker_relevance:v1"


def passage_scope(metadata: dict[str, Any]) -> str:
    """Identical text under different governing headings is different evidence."""
    return json.dumps(
        [
            metadata.get(key)
            for key in (
                "source_revision_id",
                "heading_path",
                "section_title",
                "subject_category",
                "applicable_period",
                "table_id",
                "table_row_group",
                "table_row_start",
                "table_row_end",
                "proof_unit_chunk_ids",
            )
        ],
        default=str,
        sort_keys=True,
    )


class QueryVariantKind(StrEnum):
    """How a runtime query variant was produced."""

    ORIGINAL = "original"
    TRANSLATED = "translated"


class BranchScoreType(StrEnum):
    """Meaning of a retrieval branch's raw score."""

    COSINE_SIMILARITY = "cosine_similarity"
    KEYWORD_BM25 = "keyword_bm25"


@dataclass(frozen=True, slots=True)
class QueryVariant:
    """One immutable runtime query with stable translation provenance."""

    variant_id: str
    kind: QueryVariantKind
    language: str
    text: str
    source_variant_id: str | None = None
    translation_provider: str | None = None
    translation_model: str | None = None
    translation_prompt_version: str | None = None
    translation_provenance: dict[str, Any] = field(default_factory=dict)


def public_query_variant(variant: QueryVariant, *, include_text: bool) -> QueryVariant:
    """Keep variant identity while omitting translated runtime text when required."""
    if include_text or variant.kind is QueryVariantKind.ORIGINAL:
        return variant
    return replace(variant, text="")


@dataclass(frozen=True, slots=True)
class BranchContribution:
    """Candidate-local contribution made by one retrieval branch."""

    branch_id: str
    family: str
    query_variant_id: str
    target_language: str | None
    rank: int
    raw_score: float
    score_type: BranchScoreType
    rrf_score: float
