"""Focused tests for final retrieval duplicate suppression."""

from __future__ import annotations

import uuid

import pytest

from app.core.config import RetrievalConfig
from app.modules.retrieval.schemas.search import RetrievalResult
from app.modules.retrieval.services.duplicate_suppression_service import (
    DuplicateSuppressionService,
)

pytestmark = pytest.mark.unit


def _result(
    *,
    document_id: uuid.UUID,
    chunk_index: int,
    content: str,
    section: str | None = None,
) -> RetrievalResult:
    metadata = {"section_title": section} if section else {}
    return RetrievalResult(
        chunk_id=uuid.uuid4(),
        document_id=document_id,
        chunk_index=chunk_index,
        content=content,
        score=1.0 - chunk_index / 100,
        filename="policy.txt",
        metadata=metadata,
    )


def test_suppression_preserves_ranked_order_and_removes_exact_content() -> None:
    first_doc = uuid.uuid4()
    second_doc = uuid.uuid4()
    ranked = [
        _result(document_id=first_doc, chunk_index=0, content="Refunds are thirty days."),
        _result(document_id=first_doc, chunk_index=1, content="Refunds are thirty days."),
        _result(document_id=second_doc, chunk_index=0, content="Escalate to support."),
    ]

    selected = DuplicateSuppressionService(RetrievalConfig()).select(ranked, limit=3)

    assert [item.chunk_id for item in selected.results] == [ranked[0].chunk_id, ranked[2].chunk_id]
    assert selected.suppressed_by_reason == {"content_hash": 1}
    assert selected.backfilled_count == 0


def test_repeated_row_requires_equivalent_governing_scope() -> None:
    doc = uuid.uuid4()
    rows = [
        _result(document_id=doc, chunk_index=i, content="Basic | USD 100", section=heading)
        for i, heading in enumerate(["FY 2023-24", "FY 2024-25", "FY 2024-25"])
    ]
    result = DuplicateSuppressionService(RetrievalConfig()).select(rows, limit=3)
    assert result.results == rows[:2]
    assert result.suppressed_by_reason == {"content_hash": 1}


def test_suppression_limits_documents_and_sections_without_mutating_metadata() -> None:
    document_id = uuid.uuid4()
    other_document = uuid.uuid4()
    ranked = [
        _result(document_id=document_id, chunk_index=0, content="one", section="Refunds"),
        _result(document_id=document_id, chunk_index=1, content="two", section="Refunds"),
        _result(document_id=document_id, chunk_index=2, content="three", section="Refunds"),
        _result(document_id=document_id, chunk_index=3, content="four", section="Security"),
        _result(document_id=document_id, chunk_index=4, content="five", section="Privacy"),
        _result(document_id=other_document, chunk_index=0, content="six", section="Other"),
    ]
    config = RetrievalConfig(max_chunks_per_document=3, max_chunks_per_section=2)

    selected = DuplicateSuppressionService(config).select(ranked, limit=6)

    assert [item.content for item in selected.results] == [
        "one",
        "two",
        "three",
        "four",
        "five",
        "six",
    ]
    assert selected.suppressed_by_reason == {}
    assert selected.deferred_by_reason == {"document_limit": 1, "section_limit": 1}
    assert selected.backfilled_count == 2
    assert selected.results[0].metadata == {"section_title": "Refunds"}


def test_single_document_backfills_to_requested_limit_without_weakening_dedup() -> None:
    document_id = uuid.uuid4()
    ranked = [
        _result(document_id=document_id, chunk_index=index, content=f"unique-{index}")
        for index in range(7)
    ]
    ranked.append(_result(document_id=document_id, chunk_index=7, content="unique-6"))
    config = RetrievalConfig(max_chunks_per_document=4, max_chunks_per_section=2)

    selected = DuplicateSuppressionService(config).select(ranked, limit=7)

    assert [item.content for item in selected.results] == [f"unique-{index}" for index in range(7)]
    assert selected.backfilled_count == 3
    assert selected.suppressed_by_reason == {"content_hash": 1}


def test_few_document_corpus_backfills_without_dropping_later_ranks() -> None:
    first_doc = uuid.uuid4()
    second_doc = uuid.uuid4()
    ranked = [
        _result(document_id=first_doc, chunk_index=0, content="first-a"),
        _result(document_id=first_doc, chunk_index=1, content="first-b"),
        _result(document_id=first_doc, chunk_index=2, content="first-c"),
        _result(document_id=second_doc, chunk_index=0, content="second-a"),
        _result(document_id=second_doc, chunk_index=1, content="second-b"),
        _result(document_id=second_doc, chunk_index=2, content="second-c"),
    ]
    config = RetrievalConfig(max_chunks_per_document=2, max_chunks_per_section=2)

    selected = DuplicateSuppressionService(config).select(ranked, limit=5)

    assert [item.content for item in selected.results] == [
        "first-a",
        "first-b",
        "first-c",
        "second-a",
        "second-b",
    ]
    assert selected.deferred_by_reason == {"document_limit": 2}
    assert selected.backfilled_count == 1
    assert selected.suppressed_by_reason == {"document_limit": 1}


def test_a_heading_that_runs_on_does_not_hide_later_passages() -> None:
    """The last worked example in an OCR guide labelled 92 passages after it as its own."""
    document_id = uuid.uuid4()
    near = [
        _result(document_id=document_id, chunk_index=i, content=f"near {i}", section="Example 28")
        for i in range(4)
    ]
    far = _result(document_id=document_id, chunk_index=42, content="far", section="Example 28")
    others = [
        _result(document_id=uuid.uuid4(), chunk_index=i, content=f"other {i}") for i in range(5)
    ]
    service = DuplicateSuppressionService(
        RetrievalConfig(max_chunks_per_section=2, max_chunks_per_document=20)
    )

    selection = service.select([*near, far, *others], limit=5)

    assert [result.content for result in selection.results] == [
        "near 0",
        "near 1",
        "far",
        "other 0",
        "other 1",
    ]
