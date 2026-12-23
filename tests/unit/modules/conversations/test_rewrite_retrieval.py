import uuid
from unittest.mock import AsyncMock

import pytest

from app.modules.conversations.ports import ContextChunk, ContextRetrievalResult
from app.modules.conversations.services.rewrite_retrieval import (
    cited_passage_ids,
    drafted_passage_ids,
    retrieve_with_cited,
)

pytestmark = pytest.mark.unit


def test_rewrite_recall_uses_only_markers_rendered_in_the_previous_answer():
    uncited, cited = uuid.uuid4(), uuid.uuid4()
    citations = [
        {"chunk_id": str(uncited)},
        {"chunk_id": str(cited)},
    ]

    assert cited_passage_ids(
        "The concise supported point uses the second passage. [2]", citations
    ) == [cited]


def test_rewrite_citation_ids_include_recalled_modifier_dependencies():
    base_id, modifier_id = uuid.uuid4(), uuid.uuid4()
    relationship_id = uuid.uuid4()
    modifier_revision = uuid.uuid4()
    citations = [
        {
            "chunk_id": str(base_id),
            "source_kind": "knowledge",
            "source_revision_id": str(uuid.uuid4()),
            "authority_dependencies": [
                {
                    "relationship_id": str(relationship_id),
                    "modifier_revision_id": str(modifier_revision),
                    "outcome": "expanded",
                    "modifier_recalled": True,
                }
            ],
        },
        {
            "chunk_id": str(modifier_id),
            "source_kind": "knowledge",
            "source_revision_id": str(modifier_revision),
            "authority_dependencies": [
                {"relationship_id": str(relationship_id), "modifier_recalled": True}
            ],
        },
    ]
    assert cited_passage_ids("The rebate remains 15% for other provisions. [1]", citations) == [
        base_id,
        modifier_id,
    ]


def test_rewrite_citation_ids_seed_recorded_modifier_chunk_without_extra_citation():
    base_id, modifier_id = uuid.uuid4(), uuid.uuid4()
    citations = [
        {
            "chunk_id": str(base_id),
            "source_kind": "knowledge",
            "authority_dependencies": [
                {
                    "relationship_id": str(uuid.uuid4()),
                    "modifier_revision_id": str(uuid.uuid4()),
                    "outcome": "expanded",
                    "modifier_recalled": True,
                    "modifier_chunk_id": str(modifier_id),
                }
            ],
        }
    ]
    assert cited_passage_ids("The rebate cannot exceed tax liability. [1]", citations) == [
        base_id,
        modifier_id,
    ]


def _chunk(score: float, content: str = "Current source") -> ContextChunk:
    return ContextChunk(
        uuid.uuid4(),
        uuid.uuid4(),
        0,
        content,
        score,
        "Guide",
        uuid.uuid4().hex,
        rerank_relevance_score=score,
    )


def _retrieval(*results: list[ContextChunk], cited_supported: bool = True) -> AsyncMock:
    retrieval = AsyncMock()
    retrieval.supports_cited_retrieval = cited_supported
    retrieval.retrieve.side_effect = [ContextRetrievalResult(list(r), {}) for r in results]
    return retrieval


REQUEST = {
    "query": "Refund period",
    "top_k": 5,
    "document_id": uuid.uuid4(),
    "metadata_filter": {"region": "Dhaka"},
    "as_of": None,
}


async def test_reformat_fetches_everything_the_answer_was_drafted_from_without_searching():
    cited, uncited, gone = _chunk(0.1), _chunk(0.2), uuid.uuid4()
    proof = [{"chunk_id": str(key)} for key in (uncited.chunk_id, cited.chunk_id, gone)]
    retrieval = _retrieval([cited, uncited])
    result = await retrieve_with_cited(
        retrieval,
        cited=[cited.chunk_id],
        drafted=drafted_passage_ids({"execution": {"admitted_proof": proof}}),
        request=REQUEST,
        presentation_only=True,
    )
    # One recall under the same filters; an uncited passage that left the index is not needed.
    retrieval.retrieve.assert_awaited_once_with(
        **REQUEST, cited_chunk_ids=[cited.chunk_id, uncited.chunk_id, gone]
    )
    assert result.chunks == [cited, uncited]
    assert result.diagnostics["rewrite_recall"]["status"] == "cited_passages"


async def test_reformat_with_a_missing_passage_also_searches_at_full_size():
    cited, fresh = _chunk(0.9), _chunk(0.5)
    retrieval = _retrieval([cited], [fresh])
    result = await retrieve_with_cited(
        retrieval,
        cited=[cited.chunk_id, uuid.uuid4()],
        drafted=drafted_passage_ids({}),
        request=REQUEST,
        presentation_only=True,
    )
    assert retrieval.retrieve.await_args.kwargs == REQUEST
    assert result.chunks == [cited, fresh]
    assert "rewrite_recall" not in result.diagnostics


@pytest.mark.parametrize("presentation_only", [True, False])
@pytest.mark.parametrize(("cited", "supported"), [([], True), ([uuid.uuid4()], False)])
async def test_nothing_to_recall_is_an_ordinary_search(cited, supported, presentation_only):
    retrieval = _retrieval([], cited_supported=supported)
    await retrieve_with_cited(
        retrieval, cited=cited, drafted=[], request=REQUEST, presentation_only=presentation_only
    )
    retrieval.retrieve.assert_awaited_once_with(**REQUEST)


async def test_factual_followup_adds_only_the_cited_passages_its_search_missed():
    found, missed, fresh = _chunk(0.9), _chunk(0.6), _chunk(0.3)
    retrieval = _retrieval([found, fresh], [missed])
    result = await retrieve_with_cited(
        retrieval,
        cited=[found.chunk_id, missed.chunk_id],
        drafted=[],
        request=REQUEST,
        presentation_only=False,
    )
    assert retrieval.retrieve.await_args.kwargs["cited_chunk_ids"] == [missed.chunk_id]
    assert result.chunks == [found, missed, fresh]
    assert result.diagnostics["carried_citations"]["added_ids"] == [str(missed.chunk_id)]
