"""Captured terminal regressions and complete deterministic transport/evaluation parity."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.composition.evaluation import GroundedEvaluationAnswerAdapter
from app.core.config import Settings
from app.modules.conversations import turn_resolution
from app.modules.conversations.grounding_service import GroundingResult, GroundingService
from app.modules.conversations.ports import ContextRetrievalResult
from app.modules.conversations.schemas.message import MessageResponse, MessageSendRequest
from app.modules.conversations.terminal_outcome import terminal_outcome
from app.modules.evaluation.ports import QualityHit
from tests.unit.modules.conversations import captured_fixture_helpers
from tests.unit.modules.conversations import test_chat_service as chat_test
from tests.unit.modules.conversations.captured_fixture_helpers import load_captured_fixture
from tests.unit.modules.conversations.test_chat_service import (
    CitedLLM,
    FakeRetrieval,
    _service,
)


@pytest.fixture(name="session")
def fixture_session():
    return chat_test.session.__wrapped__()


@pytest.fixture(name="conversation")
def fixture_conversation():
    return chat_test.conversation.__wrapped__()


@pytest.fixture(name="conversation_repository")
def fixture_conversation_repository(conversation):
    return chat_test.conversation_repository.__wrapped__(conversation)


@pytest.fixture(name="message_repository")
def fixture_message_repository():
    return chat_test.message_repository.__wrapped__()


pytestmark = pytest.mark.unit
CASES = load_captured_fixture("message_journey_failures_20261001_v1.json")["cases"]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_saved_failure_has_truthful_terminal_stage(case):
    assert case in load_captured_fixture("message_journey_failures_20261001_v1.json")["cases"]
    result = terminal_outcome(
        reason="claim_verification_failed"
        if case["rejected_draft"]
        else "recovery_deadline_exceeded",
        supported_claims=0,
        partial=case["generation_ran"],
        missing_inputs=[],
        diagnostics={
            "knowledge_repair": case["repair"],
            "answer_draft": case["draft"],
            "normalized_scope": case["normalized_scope"],
            "generation_ran": case["generation_ran"],
        },
        coverage="partial" if case["generation_ran"] else "incomplete",
    )
    assert result.outcome == case["expected_terminal"]
    assert result.failure_stage == case["expected_stage"]


@pytest.mark.parametrize("outcome", ["answered", "partial", "verification_failed"])
async def test_regular_sse_evaluation_and_persisted_get_share_complete_result(
    session, conversation, conversation_repository, message_repository, monkeypatch, outcome
):
    monkeypatch.setattr(
        turn_resolution, "utc_reference_datetime", lambda: datetime(2026, 10, 1, tzinfo=UTC)
    )
    chunk = replace(
        (await FakeRetrieval().retrieve()).chunks[0],
        content="Customers can request a refund within 30 days of purchase.",
    )
    question = "What is the refund period?"
    rejected = outcome == "verification_failed"
    if rejected:

        async def reject(self, content, chunks, **kwargs):
            return GroundingResult(
                claims=[
                    {
                        "claim_id": "claim-1",
                        "text": content,
                        "claim_kind": "source_assertion",
                        "grounded": False,
                        "verification": "unsupported",
                        "verification_reason": "verifier_scope_mismatch",
                        "verification_method": "source_entailment",
                        "evidence": [],
                    }
                ],
                grounded=False,
                citation_coverage=0.0,
            )

        monkeypatch.setattr(GroundingService, "map_claims", reject)
    service = _service(
        session, conversation_repository, message_repository, CitedLLM(chunk.content + " [1]")
    )
    provenance = {"normalized_scope": {}, "rerank_status": "skipped"}
    if outcome == "partial":
        provenance["knowledge_repair"] = {
            "partial_answer": {
                "scope": "Refund period",
                "requirement_ids": ["R1"],
                "exclusions": ["Approval process"],
            },
            "requirements": [
                {"requirement_id": "R1", "description": "Refund period"},
                {"requirement_id": "R2", "description": "Approval process", "depends_on": ["R1"]},
            ],
            "coverage": {
                "quotes_validated": True,
                "checks": [
                    {"requirement_id": "R1", "supported": True, "fulfillment": "full"},
                    {"requirement_id": "R2", "supported": False, "fulfillment": "none"},
                ],
            },
        }
    service._retrieval = AsyncMock()
    service._retrieval.set_request_scope = MagicMock()
    service._retrieval.query_embedder = None
    service._retrieval.retrieve.return_value = ContextRetrievalResult(
        chunks=[chunk], diagnostics=provenance.copy()
    )
    regular = await service.send_message(conversation.id, MessageSendRequest(content=question))
    stream = [
        item
        async for item in service.stream_message(
            conversation.id, MessageSendRequest(content=question)
        )
    ]
    done = next(item for item in stream if isinstance(item, dict) and item.get("event") == "done")
    persisted = message_repository.add.call_args.args[0]
    get = MessageResponse.from_message(
        persisted, conversation_provider="echo", conversation_model="test"
    )
    settings = Settings(
        chat=service._chat_config, retrieval=service._retrieval_config, llm=service._llm_config
    )
    evaluation = await GroundedEvaluationAnswerAdapter(
        settings=settings, llm=CitedLLM(chunk.content + " [1]"), project_id=service._project_id
    ).answer_for_case(
        profile="semantic",
        request=MessageSendRequest(content=question),
        provenance=provenance,
        hits=[
            QualityHit(
                chunk_id=chunk.chunk_id,
                document_id=chunk.document_id,
                content=chunk.content,
                score=chunk.score,
                semantic_score=chunk.semantic_score,
                filename=chunk.filename,
                chunk_index=chunk.chunk_index,
            )
        ],
    )
    assert regular.assistant_message.content == get.content == evaluation.answer
    assert (
        regular.assistant_message.metadata["execution"]
        == get.metadata["execution"]
        == evaluation.execution
    )
    assert done["terminal_outcome"] == regular.assistant_message.terminal_outcome.model_dump(
        mode="json"
    )
    assert (
        regular.assistant_message.metadata["normalized_scope"] == get.metadata["normalized_scope"]
    )
    assert [c.assertion_id for c in get.claims] == [
        c.assertion_id for c in regular.assistant_message.claims
    ]
    assert get.metadata["execution"]["terminal"]["outcome"] == (outcome)
    if rejected:
        assert not get.claims and not get.citations
        assert get.metadata["attempted_claim_verification_counts"]["unsupported"] == 1
        assert get.metadata["published_claim_verification_counts"]["factual"] == 0


def test_requirement_contract_keeps_optional_origin_scope_and_span_identity():
    import uuid

    from app.modules.conversations.execution_contracts import EvidenceBundle, RequirementGraph
    from app.modules.conversations.ports import ContextChunk

    scope = turn_resolution.normalize_request_scope(
        "Compare and calculate for assessment year 2024-25"
    )
    assert scope.task_kind == "calculation"
    assert (
        turn_resolution.normalize_request_scope("Compare the rules without calculation").task_kind
        == "comparison"
    )
    graph = RequirementGraph.from_coverage(
        {
            "requirements": [
                {
                    "requirement_id": "R1",
                    "description": "Governing rule",
                    "origin": "explicit_user_request",
                },
                {
                    "requirement_id": "R2",
                    "description": "Extra example",
                    "origin": "optional_corroboration",
                    "depends_on": ["R1"],
                },
            ]
        },
        scope,
    )
    assert graph.requirements[0].required
    assert not graph.requirements[1].required
    assert graph.requirements[1].dependencies == ["R1"]
    assert graph.requirements[0].assigned_scope["requested_periods"][0]["start_year"] == 2024
    original = "intro rule proof conclusion"
    proof = "rule proof"
    chunk = ContextChunk(
        uuid.uuid4(),
        uuid.uuid4(),
        0,
        proof,
        0.9,
        "rule.txt",
        hashlib.sha256(proof.encode()).hexdigest(),
        char_start=106,
        char_end=116,
        metadata={
            "evidence_source_chunk_hash": hashlib.sha256(original.encode()).hexdigest(),
            "evidence_chunk_char_start": 6,
            "evidence_chunk_char_end": 16,
            "source_chunk_char_end": 100 + len(original),
        },
    )
    bundle = EvidenceBundle.from_chunk(chunk)
    assert bundle.source_hash == hashlib.sha256(original.encode()).hexdigest()
    assert bundle.span_hash == hashlib.sha256(proof.encode()).hexdigest() != bundle.source_hash
    assert (bundle.source_char_start, bundle.local_char_start, bundle.local_char_end) == (
        100,
        6,
        16,
    )
    assert original[bundle.local_char_start : bundle.local_char_end] == bundle.text


@pytest.mark.parametrize(
    "approval_state",
    ["unapproved", "approved", "incomplete", "display", "assertion", "proof", "scope"],
)
@pytest.mark.parametrize("correction", ["timeout", "reject"])
async def test_later_verification_timeout_preserves_completed_attempts_and_proof(
    session,
    conversation,
    conversation_repository,
    message_repository,
    monkeypatch,
    approval_state,
    correction,
):
    from app.platform.providers.errors import ProviderTimeoutError

    rule = "Refund requests must be made within 30 days."
    corrected = "Approved refunds are paid within 14 days."
    statement = "Approved refunds are paid within 10 days."
    source = replace(
        (await FakeRetrieval().retrieve()).chunks[0],
        content=f"{rule} {corrected}",
        metadata={
            "reviewed_proof": [
                {
                    "requirement_id": identity,
                    "quote": text,
                    "supported_scope": text,
                    "fulfillment": "full",
                }
                for identity, text in (("R1", corrected), ("R2", rule))
            ]
        },
    )
    original_map = GroundingService.map_claims
    batches = []
    approved = approval_state == "approved"

    async def map_claims(self, content, chunks, **kwargs):
        rows = kwargs["draft_segments"]
        batches.append([row["assertion_id"] for row in rows])
        if len(batches) > 1:
            assert [r["text"] for r in rows] == [corrected]
            if correction == "reject":
                return GroundingResult(
                    claims=[
                        {
                            **row,
                            "grounded": False,
                            "verification": "unsupported",
                            "verification_reason": "unrelated_or_insufficient_evidence",
                            "evidence": [],
                        }
                        for row in rows
                    ],
                    grounded=False,
                    citation_coverage=0.0,
                )
            raise ProviderTimeoutError(
                "deadline",
                provider_name="echo",
                context={"reason": "request_deadline_exceeded", "phase": "claim_verification"},
            )
        # The positive control obtains immutable approval from the real mapper.
        # A synthetic supported label in the negative control cannot publish.
        supported = (
            await original_map(
                self, rows[1]["text"], chunks, **{**kwargs, "draft_segments": rows[1:]}
            )
            if approval_state != "unapproved"
            else GroundingResult(
                claims=[
                    {
                        "claim_id": "C2",
                        "assertion_id": "A2",
                        "text": rule,
                        "verification": "supported",
                        "evidence": [{"chunk_id": str(source.chunk_id), "citation_index": 1}],
                    }
                ],
                grounded=False,
                citation_coverage=0.0,
            )
        )
        if approval_state in {"incomplete", "scope"}:
            self.publication_approvals = tuple(
                replace(approval, complete=False)
                if approval_state == "incomplete"
                else replace(approval, context="foreign-request-scope")
                for approval in self.publication_approvals
            )
        claim = supported.claims[0]
        if approval_state == "display":
            claim["text"] += " An unverified condition applies."
        elif approval_state == "assertion":
            claim["assertion_text"] = "An unverified condition applies."
        elif approval_state == "proof":
            claim["evidence"][0]["evidence_span_hash"] = "foreign-span"
        return GroundingResult(
            claims=[
                {
                    "claim_id": "C1",
                    "assertion_id": "A1",
                    "text": statement,
                    "verification": "unsupported",
                    "verification_reason": "missing_citation",
                    "evidence": [],
                },
                *supported.claims,
            ],
            grounded=False,
            citation_coverage=0.0,
        )

    monkeypatch.setattr(GroundingService, "map_claims", map_claims)
    draft = json.dumps(
        {
            "segments": [
                {
                    "assertion_id": "A1",
                    "text": statement,
                    "requirement_ids": ["R1"],
                    "proof_ids": [str(source.chunk_id)],
                },
                {
                    "assertion_id": "A2",
                    "text": rule,
                    "requirement_ids": ["R2"],
                    "proof_ids": [str(source.chunk_id)],
                },
            ]
        }
    )
    service = _service(session, conversation_repository, message_repository, CitedLLM(draft))
    service._retrieval = AsyncMock()
    service._retrieval.set_request_scope = MagicMock()
    service._retrieval.query_embedder = None
    service._retrieval.retrieve.return_value = ContextRetrievalResult(
        chunks=[source],
        diagnostics={
            "knowledge_repair": {
                "requirements": [
                    {"requirement_id": "R1", "description": "Time to pay refunds"},
                    {"requirement_id": "R2", "description": "Time to request refunds"},
                ]
            }
        },
    )
    request = MessageSendRequest(content="When must a refund be requested and paid?")
    turn = await service.send_message(conversation.id, request)
    assert len(batches) == 2 and batches[0] == ["A1", "A2"]
    (correction_id,) = batches[1]
    assert correction_id not in batches[0]
    assert corrected not in turn.assistant_message.content
    checkpoint = service._runner.deadline_result(
        request, reason="request_deadline_exceeded", failure_phase="claim_verification"
    )
    retained = checkpoint.finalization
    assert len(retained.evidence) == 1
    later_verdict = "unverified" if correction == "timeout" else "unsupported"
    assert [(c.id, c.verdict) for c in retained.rejected_attempts] == (
        [("A1", "unsupported"), (correction_id, later_verdict)]
        if approved
        else [
            ("A1", "unsupported"),
            ("A2", "supported"),
            (correction_id, later_verdict),
        ]
    )
    if not approved:
        (rejection,) = retained.publication_rejections
        assert rejection["assertion_id"] == "A2"
        assert rejection["correctable"] is (approval_state == "incomplete")
    assert [row["status"] for row in retained.correction_attempts] == [
        "completed",
        "timed_out" if correction == "timeout" else "completed",
    ]
    if approved:
        assert turn.assistant_message.claims and turn.assistant_message.citations
        assert [c.assertion_id for c in turn.assistant_message.claims] == ["A2"]
        assert rule in checkpoint.content
        assert [c.id for c in retained.verified_assertions] == ["A2"]
    else:
        assert turn.assistant_message.terminal_outcome.outcome == (
            "timed_out" if correction == "timeout" else "verification_failed"
        )
        assert not turn.assistant_message.claims and not turn.assistant_message.citations
        assert rule not in checkpoint.content
        assert not retained.verified_assertions
    assert "operator_diagnostic" not in turn.assistant_message.metadata
    assert statement not in turn.assistant_message.content


@pytest.mark.parametrize("name", captured_fixture_helpers.CAPTURE_FIXTURE_SHA256)
@pytest.mark.parametrize("newline", [b"\n", b"\r\n"], ids=["LF", "CRLF"])
def test_captured_fixture_integrity_survives_checkout_line_endings(
    name, newline, tmp_path, monkeypatch
):
    expected = load_captured_fixture(name)
    payload = (captured_fixture_helpers.FIXTURE_ROOT / name).read_bytes()
    payload = payload.replace(b"\r\n", b"\n").replace(b"\n", newline)
    (tmp_path / name).write_bytes(payload)
    monkeypatch.setattr(captured_fixture_helpers, "FIXTURE_ROOT", tmp_path)
    assert load_captured_fixture(name) == expected


@pytest.mark.parametrize("name", captured_fixture_helpers.CAPTURE_FIXTURE_SHA256)
def test_captured_fixture_integrity_rejects_changed_test_data(name, tmp_path, monkeypatch):
    data = load_captured_fixture(name)
    if "live_calls_made" in data:
        data["live_calls_made"] = True
    else:
        data["cases"][0]["repair"]["stop_reason"] = "changed"
    (tmp_path / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(captured_fixture_helpers, "FIXTURE_ROOT", tmp_path)
    with pytest.raises(AssertionError, match="Captured fixture changed"):
        load_captured_fixture(name)
