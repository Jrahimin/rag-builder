"""Paired correctness cases for the shared request and proof contracts."""

import uuid
from datetime import UTC, datetime

from app.modules.conversations.ports import ContextChunk
from app.modules.conversations.turn_resolution import normalize_request_scope


def test_assessment_period_never_invents_timestamp():
    scope = normalize_request_scope(
        "Threshold for AY 2025-26 in this corpus", reference_time=datetime(2026, 9, 30, tzinfo=UTC)
    )
    assert scope.requested_periods[0].kind == "assessment"
    assert scope.requested_periods[0].start_year == 2025
    assert scope.exact_as_of is None
    assert scope.source_restriction == "indexed_only"
    current = normalize_request_scope("Current threshold")
    assert not current.requested_periods and current.exact_as_of is None


def test_known_at_scope_does_not_equate_to_applicable_rule():
    assert normalize_request_scope("Information known then").temporal_basis == "known_at"
    assert normalize_request_scope("Rule applicable then").temporal_basis == "applicable_rule"


def source(text):
    return ContextChunk(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        filename="source.txt",
        content=text,
        score=1,
        chunk_index=0,
        chunk_hash="test",
        metadata={
            "reviewed_proof": [
                {
                    "requirement_id": "R1",
                    "quote": text,
                    "fulfillment": "full",
                    "supported_scope": text,
                }
            ]
        },
    )
