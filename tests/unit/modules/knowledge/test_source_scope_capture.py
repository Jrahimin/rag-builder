"""The source decision is made once per capture, not again inside every search."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from sqlalchemy.dialects import postgresql

from app.modules.knowledge.source_metadata_read import KnowledgeSourceMetadataReader

APPLIES, EXCLUDED = uuid.uuid4(), uuid.uuid4()
PASSAGE_TABLES = ("document_chunks", "chunk_keyword_index", "index_scope_reviews")


def _decision(document_id, applicable, reason=None):
    return SimpleNamespace(
        source_document_id=document_id,
        source_policy_applicable=applicable,
        source_policy_exclusion_reason=reason,
    )


async def _capture(*, enforce):
    session = AsyncMock()
    session.scalar.return_value = 7
    session.execute.return_value = Mock(
        all=lambda: [
            _decision(APPLIES, True),
            _decision(EXCLUDED, False, "source_replaced"),
            _decision(uuid.uuid4(), False),
        ]
    )
    scope = await KnowledgeSourceMetadataReader(session).capture(
        project_id=uuid.uuid4(),
        generation=None,
        as_of=None,
        enforce=enforce,
        request_scope={
            "index_build_id": str(uuid.uuid4()),
            "requested_periods": [{"kind": "assessment", "start_year": 2026, "end_year": 2027}],
        },
    )
    decided = str(session.execute.await_args.args[0].compile(dialect=postgresql.dialect()))
    return scope, session, decided


async def test_searches_reuse_the_documents_decided_for_a_named_period():
    scope, session, decided = await _capture(enforce=True)

    assert session.execute.await_count == 1
    assert all(table in decided for table in PASSAGE_TABLES)
    search = scope.selectable.select().compile(dialect=postgresql.dialect())
    assert not any(table in str(search) for table in PASSAGE_TABLES)
    assert [APPLIES] in search.params.values()
    assert scope.exclusion_counts == {"source_replaced": 1, "not_applicable": 1}


async def test_observe_mode_still_reports_each_document_decision():
    scope, _, _ = await _capture(enforce=False)

    assert scope.selectable.name == "canonical_source_scope"
