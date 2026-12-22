"""Unit tests for ContextBuilder."""

from __future__ import annotations

import uuid

import pytest

from app.core.config import ChatConfig
from app.modules.conversations.context_builder import ContextBuilder
from app.modules.conversations.ports import ContextChunk
from app.modules.conversations.turn_resolution import compliance_overview_requested
from app.platform.domain.content_hash import content_hash

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "question, expected",
    [
        (
            "What legal, regulatory, tax, and annual compliance obligations does it still have?",
            True,
        ),
        ("Which filings are required for an inactive company?", True),
        ("কোম্পানির কী কী বাধ্যবাধকতা আছে?", True),
        ("বার্ষিক পরিপালন চেকলিস্ট দিন", True),
        ("When is the first AGM due?", False),
        ("Calculate income tax on taxable income of 900000.", False),
    ],
)
def test_compliance_overview_requires_review(question, expected):
    assert compliance_overview_requested(question) is expected


def _chunk(
    *,
    chunk_id: uuid.UUID | None = None,
    content: str = "hello",
    score: float = 1.0,
) -> ContextChunk:
    cid = chunk_id or uuid.uuid4()
    return ContextChunk(
        chunk_id=cid,
        document_id=uuid.uuid4(),
        chunk_index=0,
        content=content,
        score=score,
        filename="doc.txt",
        chunk_hash=content_hash(content),
    )


def test_deduplicates_by_chunk_id() -> None:
    chunk_id = uuid.uuid4()
    builder = ContextBuilder(ChatConfig(max_context_chunks=5, context_char_budget=10_000))
    selected = builder.select([_chunk(chunk_id=chunk_id), _chunk(chunk_id=chunk_id, content="dup")])
    assert len(selected) == 1


def test_preserves_input_order() -> None:
    first = _chunk(content="first", score=0.9)
    second = _chunk(content="second", score=0.5)
    builder = ContextBuilder(ChatConfig(max_context_chunks=5, context_char_budget=10_000))
    selected = builder.select([first, second])
    assert [chunk.content for chunk in selected] == ["first", "second"]


def test_enforces_max_context_chunks() -> None:
    chunks = [_chunk(content=f"c{i}") for i in range(5)]
    builder = ContextBuilder(ChatConfig(max_context_chunks=2, context_char_budget=10_000))
    selected = builder.select(chunks)
    assert len(selected) == 2


def test_enforces_char_budget() -> None:
    chunks = [_chunk(content="a" * 600)]
    builder = ContextBuilder(ChatConfig(max_context_chunks=5, context_char_budget=500))
    selected = builder.select(chunks)
    assert len(selected) == 1
    assert len(selected[0].content) == 500


def test_trimmed_chunk_keeps_rerank_scores_for_evidence_gate() -> None:
    chunk_id = uuid.uuid4()
    ranked = ContextChunk(
        chunk_id=chunk_id,
        document_id=uuid.uuid4(),
        chunk_index=0,
        content="a" * 800,
        score=0.91,
        filename="doc.txt",
        chunk_hash=content_hash("a" * 800),
        semantic_score=0.22,
        rank_score=0.91,
        rerank_relevance_score=0.91,
        evidence_relevance_score=0.91,
        metadata={"rerank_status": "applied"},
    )
    builder = ContextBuilder(ChatConfig(max_context_chunks=5, context_char_budget=500))
    selected = builder.select([ranked])
    assert len(selected[0].content) == 500
    assert selected[0].rerank_relevance_score == 0.91
    assert selected[0].rank_score == 0.91
    assert selected[0].metadata["rerank_status"] == "applied"


def test_selected_context_restores_dropped_rerank_relevance_score() -> None:
    ranked = ContextChunk(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        chunk_index=0,
        content="gazette table",
        score=0.8693157,
        filename="doc.txt",
        chunk_hash=content_hash("gazette table"),
        semantic_score=0.32,
        rank_score=None,
        rerank_relevance_score=None,
        metadata={"rerank_status": "applied"},
    )
    selected = ContextBuilder(ChatConfig()).select([ranked])
    assert selected[0].rerank_relevance_score == pytest.approx(0.8693157)
    assert selected[0].rank_score == pytest.approx(0.8693157)


def test_keeps_the_highest_ranked_chunks_inside_the_context_budget() -> None:
    relevant = _chunk(content="relevant table body", score=0.9)
    extras = [_chunk(content=f"other-{index}", score=0.1) for index in range(9)]
    builder = ContextBuilder(ChatConfig(max_context_chunks=8, context_char_budget=10_000))

    selected = builder.select([relevant, *extras])

    assert relevant in selected
    assert len(selected) == 8
    assert extras[-1] not in selected


def test_deduplicates_by_chunk_hash() -> None:
    first_id = uuid.uuid4()
    second_id = uuid.uuid4()
    shared_hash = content_hash("duplicate-content")
    builder = ContextBuilder(ChatConfig(max_context_chunks=5, context_char_budget=10_000))
    selected = builder.select(
        [
            ContextChunk(
                chunk_id=first_id,
                document_id=uuid.uuid4(),
                chunk_index=0,
                content="first",
                score=0.9,
                filename="doc.txt",
                chunk_hash=shared_hash,
            ),
            ContextChunk(
                chunk_id=second_id,
                document_id=uuid.uuid4(),
                chunk_index=0,
                content="second",
                score=0.8,
                filename="doc.txt",
                chunk_hash=shared_hash,
            ),
        ]
    )
    assert len(selected) == 1
