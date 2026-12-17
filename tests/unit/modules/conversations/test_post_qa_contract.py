"""Captured-proof regressions through preparation, providers, verification and persistence."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from app.core.config import ChatConfig, LLMBackend, LLMConfig, RetrievalConfig
from app.models.conversation import Conversation
from app.models.message_diagnostic import MessageDiagnostic
from app.modules.conversations.answer_draft import AnswerDraft, parse_direct_draft
from app.modules.conversations.citation_snapshots import proof_preview
from app.modules.conversations.ports import ContextChunk, ContextRetrievalResult
from app.modules.conversations.prompts.authoritative_compatibility import (
    AUTHORITATIVE_COVERAGE_PROMPT,
)
from app.modules.conversations.schemas.message import MessageResponse, MessageSendRequest
from app.modules.conversations.services.chat_service import ChatService
from app.modules.conversations.services.evidence_coverage import CoverageVerdict
from app.modules.conversations.services.evidence_repair_service import _validated_completion
from app.modules.conversations.services.recovery_schedule import RecoverySchedule
from app.modules.conversations.turn_resolution import normalize_request_scope
from app.platform.providers.capabilities import endpoint_identity
from app.platform.providers.contracts.llm import (
    ChatCompletionChunk,
    ChatCompletionResult,
    ChatMessage,
    ChatRole,
    ChatUsage,
)
from app.platform.providers.errors import ProviderTimeoutError
from app.platform.providers.implementations.gemini_chat import GeminiChatProvider
from app.platform.providers.implementations.openai_compatible_chat import (
    OpenAICompatibleChatProvider,
)
from app.platform.providers.request_work import ObservedLLM, RequestWork, current_request_purpose

pytestmark = pytest.mark.unit
FIXTURE = Path(__file__).parents[3] / "fixtures/evaluation/post_qa_production_contract_v1.json"


def captured_source(identity):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    row = next(item for item in data["rows"] if item["id"] == identity)
    return ContextChunk(
        chunk_id=uuid.UUID(row["id"]),
        project_id=uuid.UUID(row["metadata"]["project_id"]),
        document_id=uuid.UUID(row["document_id"]),
        chunk_index=row["chunk_index"],
        content=row["content"],
        score=1.0,
        semantic_score=1.0,
        filename=row["filename"],
        chunk_hash=row["content_sha256"],
        metadata=row["metadata"],
        page_number=row["page_number"],
        char_start=row["char_start"],
        char_end=row["char_end"],
    )


class CapturedProvider(OpenAICompatibleChatProvider):
    """Controlled protocol outputs against captured immutable source spans."""

    def __init__(self, source, kind="agm", failure=None, combined=False):
        super().__init__(
            provider_name="openai",
            api_key="fixture",
            base_url="https://example.test",
            model="gpt-6-luna",
            provider_version="fixture",
            request_timeout_seconds=1,
            schema_capabilities=[
                {
                    "provider": "openai",
                    "model": "gpt-6-luna",
                    "endpoint_hash": endpoint_identity("https://example.test"),
                    "schema_mode": "json_object",
                    "reviewer": "controlled-wire-fixture",
                    "evidence_hash": "a" * 64,
                    "capability_revision": "fixture.json-object.v1",
                }
            ],
        )
        self.source = source
        self.kind = kind
        self.failure = failure
        self.combined = combined
        self.bodies = []
        self.purposes = []

    def review(self):
        if self.kind == "agm":
            descriptions = [
                "First AGM deadline after incorporation",
                "Maximum interval between subsequent AGMs",
            ]
            scopes = [
                "The first AGM may be held within 18 months from incorporation.",
                "The interval between one AGM and the next must not exceed 15 months.",
            ]
            ranges = [(7, 7), (5, 5)]
        else:
            descriptions = [
                "Applicable AY 2026-27 ordinary individual schedule",
                "Tax-free threshold for an ordinary individual in AY 2026-27",
            ]
            scopes = [
                "The schedule applies to AY 2026-27 ordinary individuals.",
                "The first 400,000 taka of total income is taxed at zero.",
            ]
            ranges = [(1, 7), (1, 14) if self.combined else (8, 14)]
        requirements = [
            {
                "requirement_id": "R1",
                "description": descriptions[0],
                "origin": "explicit_user_request",
                "materiality": "governing_applicability" if self.kind != "agm" else "central_rule",
            },
            {
                "requirement_id": "R2",
                "description": descriptions[1],
                "origin": "explicit_user_request",
                "materiality": "central_rule",
                "depends_on": ["R1"] if self.kind != "agm" else [],
            },
        ]
        checks = [
            {
                "requirement_id": identity,
                "description": description,
                "supported": True,
                "fulfillment": "full",
                "answerable_scope": scope,
                "evidence": [
                    {"chunk_id": str(self.source.chunk_id), "start_line": start, "end_line": end}
                ],
            }
            for identity, description, scope, (start, end) in zip(
                ("R1", "R2"), descriptions, scopes, ranges, strict=True
            )
        ]
        return requirements, {"complete": True, "missing": [], "checks": checks}

    def answer(self):
        _requirements, coverage = self.review()
        segments = [
            {
                "text": item["answerable_scope"],
                "requirement_ids": [item["requirement_id"]],
                "proof_ids": [str(self.source.chunk_id)],
            }
            for item in coverage["checks"]
        ]
        if self.failure == "foreign":
            segments[0]["proof_ids"] = [str(uuid.uuid4())]
        if self.failure == "extra":
            segments.append(
                {
                    "text": "Every company must pay a lunar registration fee.",
                    "requirement_ids": ["R1"],
                    "proof_ids": [str(self.source.chunk_id)],
                }
            )
        if self.failure == "wrong_period":
            segments[1]["text"] = "The first 400,000 taka of income is tax-free in AY 2025-26."
        if self.failure == "prose":
            return "Plain unstructured AGM answer."
        if self.failure == "array":
            return json.dumps(segments)
        return json.dumps({"version": "answer.draft.v1", "segments": segments})

    async def generate(self, messages, *, temperature=None, max_tokens, output_contract=None):
        purpose = current_request_purpose()
        self.purposes.append(purpose)
        body = self._body(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=False,
            output_contract=output_contract,
        )
        self.bodies.append(body)
        if purpose in {"recovery_planning", "structured_response_retry"}:
            requirements, coverage = self.review()
            content = json.dumps(
                {"requirements": requirements, "queries": [], "coverage": coverage}
            )
        elif purpose == "coverage_review":
            content = json.dumps(self.review()[1])
        elif purpose == "claim_verification":
            assertions = json.loads(messages[1].content)
            if isinstance(assertions, dict):
                scopes = [row["answerable_scope"] for row in self.review()[1]["checks"]]
                allowed = set(scopes)
                requests = [
                    {"claim_ids": [c["id"] for c in assertions["claims"] if c["text"] == scope]}
                    for scope in scopes
                ]
                content = json.dumps(
                    {
                        "requests": requests,
                        "complete": {row["text"] for row in assertions["claims"]} == allowed,
                        "verdicts": [
                            {
                                "id": row["id"],
                                "status": "supported" if row["text"] in allowed else "unsupported",
                            }
                            for row in assertions["claims"]
                        ],
                    }
                )
            elif self.failure == "verifier_schema":
                content = '{"verdicts": {"wrong": "shape"}}'
            else:
                allowed = [item["answerable_scope"] for item in self.review()[1]["checks"]]
                content = json.dumps(
                    {
                        "version": "claim.entailment.v2",
                        "verdicts": [
                            {
                                "assertion_id": item["assertion_id"],
                                "proof_hashes": item["proof_hashes"],
                                "scope_hash": item["scope_hash"],
                                "failed_dimensions": [],
                                "evidence_binding": "controlled fixture",
                                "status": "supported"
                                if any(item["assertion"].strip() == text for text in allowed)
                                else "unsupported",
                                "publication_complete": True,
                            }
                            for item in assertions
                        ],
                    }
                )
        else:
            assert "Fixed citation index" not in messages[0].content
            assert "Final answer check:" not in messages[0].content
            assert body.get("response_format") == {"type": "json_object"}
            content = self.answer()
            if output_contract and output_contract.name == "direct_answer_v1":
                schema = output_contract.schema
                facts = "source_facts" in schema["properties"]
                field = "source_facts" if facts else "segments"
                assert field in schema["required"]
                assert schema["properties"][field]["type"] == "array"
                raw = json.loads(content)
                rows = [{"text": row["text"], "proof_ids": ["E1"]} for row in raw["segments"]]
                if facts:
                    assert "how_to_decide" in schema["required"]
                    content = json.dumps({"source_facts": rows, "how_to_decide": None})
                else:
                    content = json.dumps(
                        {
                            "segments": [
                                dict(row, assertion_id=f"A{i}") for i, row in enumerate(rows)
                            ]
                        }
                    )
            else:
                assert '"segments"' in messages[0].content
        return ChatCompletionResult(
            content=content,
            provider=self.provider_name,
            model=self.model_name,
            finish_reason="stop",
            usage=ChatUsage(10, 5),
            provider_version="fixture",
        )

    async def stream(self, messages, *, temperature=None, max_tokens, output_contract=None):
        result = await self.generate(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            output_contract=output_contract,
        )
        yield ChatCompletionChunk(delta=result.content)
        yield ChatCompletionChunk(delta="", finish_reason="stop", usage=result.usage)


def journey(kind="agm", failure=None, combined=False, *, approach="authoritative"):
    """Exercise reviewed proof with an explicit calculation, not a simple price lookup."""
    source = captured_source(
        "4d0dd2f9-6902-495d-9c08-6dbdb536df1a"
        if kind == "agm"
        else "5aa3a215-d3da-4242-b16f-74df447729c4"
    )
    provider = CapturedProvider(source, kind=kind, failure=failure, combined=combined)
    conversation = Conversation(
        id=uuid.uuid4(),
        project_id=uuid.UUID(source.metadata["project_id"]),
        title=None,
        provider="openai",
        model="gpt-6-luna",
        temperature=None,
        system_prompt_version="v24",
        is_active=True,
        deleted_at=None,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    session = AsyncMock()
    session.in_transaction = MagicMock(return_value=True)

    async def refresh(entity):
        if entity.id is None:
            entity.id = uuid.uuid4()
        if entity.created_at is None:
            entity.created_at = datetime.now(UTC)
        if entity.updated_at is None:
            entity.updated_at = datetime.now(UTC)
        if hasattr(entity, "message_metadata") and entity.message_metadata is None:
            entity.message_metadata = {}

    session.refresh.side_effect = refresh
    conversations = AsyncMock()
    conversations.get_by_id.return_value = conversation
    messages = AsyncMock()
    messages.add = MagicMock()
    messages.list_recent_for_conversation.return_value = []
    retrieval = SimpleNamespace(
        retrieve=AsyncMock(
            return_value=ContextRetrievalResult(
                chunks=[source],
                diagnostics={
                    "index_build_id": source.metadata["index_build_id"],
                    "source_metadata_generation": source.metadata["source_metadata_generation"],
                },
            )
        )
    )
    service = ChatService(
        session,
        conversation.project_id,
        conversations,
        messages,
        retrieval,
        ChatConfig(bounded_recovery_enabled=True),
        RetrievalConfig(),
        LLMConfig(backend=LLMBackend.OPENAI, model="gpt-6-luna", max_tokens=4096, temperature=None),
        resolve_llm=lambda _: provider,
        evidence_approach=approach,
    )
    question = (
        "Under Companies Act 1994, calculate how soon after incorporation I must hold "
        "my company's first AGM. What maximum interval must I observe between subsequent AGMs?"
        if kind == "agm"
        else "As an ordinary individual, calculate my tax-free income for AY 2026-27."
    )
    return service, provider, conversation, messages, question


@pytest.mark.parametrize("both_operands_cited", [True, False])
@pytest.mark.parametrize("omitted_difference", [True, False])
@pytest.mark.parametrize("ordered", [True, False])
async def test_saved_cross_page_calculation_publishes_both_citations_and_difference(
    both_operands_cited,
    omitted_difference,
    ordered,
):
    answer, provider, sources, repository, difference_id, equation = await comparison_turn(
        both_operands_cited,
        omitted_difference,
        question="Compare thresholds. AY 2026-27 minus AY 2025-26." if ordered else None,
    )
    assert "coverage_review" in provider.purposes
    assert answer.grounded
    assert "350,000" in answer.content and "400,000" in answer.content
    assert {citation.chunk_id for citation in answer.citations} == {
        source.chunk_id for source in sources
    }
    assert {citation.page_number for citation in answer.citations} == (
        {15, 140, 142} if omitted_difference else {15, 140}
    )
    for requirement, supporting_sources in (("R2", sources[:1]), ("R4", sources[1:])):
        claim = next(claim for claim in answer.claims if requirement in claim.requirement_ids)
        assert claim.verification == "supported"
        assert {evidence.chunk_id for evidence in claim.evidence} == {
            source.chunk_id for source in supporting_sources
        }
    if not both_operands_cited:
        assert answer.terminal_outcome.outcome == "partial"
        assert equation not in answer.content
        assert not any(difference_id in claim.requirement_ids for claim in answer.claims)
        return
    assert answer.terminal_outcome.outcome == "answered", answer.content
    assert equation in answer.content
    difference = next(claim for claim in answer.claims if difference_id in claim.requirement_ids)
    assert difference.verification == "supported"
    assert difference.arithmetic_verification == "supported"
    assert {evidence.chunk_id for evidence in difference.evidence} == {
        source.chunk_id for source in sources
    }
    saved = MessageResponse.from_message(repository.add.call_args.args[0])
    assert saved.content == answer.content and saved.citations == answer.citations


async def comparison_turn(
    both_operands_cited=True,
    omitted_difference=True,
    *,
    reverse=False,
    question=None,
    omit_node=False,
    transport="regular",
    reject_amount=None,
    planned_difference=None,
):
    """Replay the captured selectors with controlled provider completions."""
    name = (
        "omitted_tax_difference_20261105.json"
        if omitted_difference
        else "cross_page_comparison_r5_20261105.json"
    )
    case = json.loads(FIXTURE.with_name(name).read_bytes())
    assert case["outcome"] == "insufficient_evidence"
    difference_id = "requested_period_difference" if omitted_difference else "R5"
    if omitted_difference:
        assert {item["requirement_id"] for item in case["requirements"]} == {"R1", "R2", "R3", "R4"}
        assert all(item["fulfillment"] == "full" for item in case["checks"])
    else:
        assert case["requirements"][-1]["task_kind"] == "calculation"
        assert case["checks"][-1]["unresolved_facets"] == [
            "unproven governing dependency R2",
            "unproven governing dependency R4",
        ]
    service, provider, conversation, repository, _ = journey(approach="multi_perspective")
    snapshot = {
        "index_build_id": case["candidate_build_id"],
        "source_metadata_generation": case["source_metadata_generation"],
    }
    sources = [
        ContextChunk(
            chunk_id=uuid.UUID(row["id"]),
            project_id=conversation.project_id,
            document_id=uuid.uuid5(uuid.NAMESPACE_URL, row["filename"]),
            chunk_index=row["chunk_index"],
            content=row["content"],
            score=1.0,
            semantic_score=1.0,
            filename=row["filename"],
            chunk_hash=hashlib.sha256(row["content"].encode()).hexdigest(),
            page_number=row["page_number"],
            metadata={**snapshot, **row.get("metadata", {})},
        )
        for row in case["sources"]
    ]
    service._retrieval.retrieve.return_value = ContextRetrievalResult(
        chunks=sources, diagnostics=snapshot
    )
    service._retrieval.pin_validated_preview = AsyncMock()
    # Persisted R5 reflects server downgrades. Reconstruct the affirmative reviewer
    # verdict from its saved proof ranges and scope, keeping the original plan label.
    checks = [
        {
            "requirement_id": row["requirement_id"],
            "description": row["description"],
            "supported": True,
            "fulfillment": "full",
            "answerable_scope": row["answerable_scope"],
            "evidence": row["source_ranges"],
        }
        for row in case["checks"]
    ]
    equation = "350000 - 400000 = -50000" if reverse else "400000 - 350000 = 50000"
    if not omitted_difference:
        checks[-1]["answerable_scope"] = equation
        if planned_difference:
            case["requirements"][-1].update(planned_difference)
    provider.review = lambda: (
        case["requirements"],
        {"complete": True, "missing": [], "checks": checks},
    )
    original_generate = provider.generate

    async def generate(messages, **kwargs):
        purpose = current_request_purpose()
        if purpose == "recovery_planning":
            planned = await original_generate(messages, **kwargs)
            return replace(
                planned,
                content=json.dumps(
                    {
                        "requirements": case["requirements"],
                        "queries": case["queries"],
                    }
                ),
            )
        if omitted_difference and purpose == "claim_verification":
            response = await original_generate(messages, **kwargs)
            payload = json.loads(response.content)
            for item, verdict in zip(
                json.loads(messages[1].content), payload["verdicts"], strict=True
            ):
                if item["assertion"].strip() == equation:
                    verdict["status"] = "supported"
                if reject_amount and reject_amount in item["assertion"]:
                    verdict["status"] = "unsupported"
            return replace(response, content=json.dumps(payload))
        if purpose != "answer_generation":
            return await original_generate(messages, **kwargs)
        if omitted_difference:
            assert any(difference_id in message.content for message in messages)
        registry = json.loads(
            next(
                message.content.split("): ", 1)[1]
                for message in messages
                if message.content.startswith("Approved calculation operand references")
            )
        )
        source_refs = {}
        for chunk, amount in zip(sources[:2], ("350000", "400000"), strict=True):
            source_refs[amount] = next(
                f"source:{key}"
                for key, value in registry["sources"].items()
                if key.startswith(f"{chunk.chunk_id}:") and value == amount
            )
        segments = [
            {
                "text": check["answerable_scope"],
                "requirement_ids": [check["requirement_id"]],
                "proof_ids": list(dict.fromkeys(span["chunk_id"] for span in check["evidence"])),
            }
            for check in checks
        ]
        if omitted_difference:
            segments.append(
                {
                    "text": equation,
                    "requirement_ids": [difference_id],
                    "proof_ids": [str(source.chunk_id) for source in sources],
                }
            )
        segments[-1]["calculation_references"] = ["difference"]
        if not both_operands_cited:
            segments[-1]["proof_ids"] = segments[-1]["proof_ids"][:1]
        return ChatCompletionResult(
            content=json.dumps(
                {
                    "version": "answer.draft.v1",
                    "segments": segments[:-1] if omit_node else segments,
                    "calculations": {}
                    if omit_node
                    else {
                        "nodes": [
                            {
                                "id": "difference",
                                "operation": "subtraction",
                                "operands": list(source_refs.values())
                                if reverse
                                else [source_refs["400000"], source_refs["350000"]],
                                "result": "-50000" if reverse else "50000",
                            }
                        ]
                    },
                }
            ),
            provider=provider.provider_name,
            model=provider.model_name,
            provider_version="fixture",
            finish_reason="stop",
            usage=ChatUsage(10, 5),
        )

    provider.generate = generate
    request = MessageSendRequest(
        content=question or case["question"],
        preview_index_build_id=uuid.UUID(case["candidate_build_id"]),
    )
    if transport == "sse":
        events = [event async for event in service.stream_message(conversation.id, request)]
        done = next(
            event for event in events if isinstance(event, dict) and event.get("event") == "done"
        )
        answer = MessageResponse.from_message(repository.add.call_args.args[0])
        assert done["terminal_outcome"] == answer.terminal_outcome.model_dump(mode="json")
        assert done["claims"] == [c.model_dump(mode="json") for c in answer.claims]
    else:
        answer = (await service.send_message(conversation.id, request)).assistant_message
        saved = MessageResponse.from_message(repository.add.call_args.args[0])
        assert saved.content == answer.content and saved.terminal_outcome == answer.terminal_outcome
        assert saved.claims == answer.claims and saved.citations == answer.citations
    assert repository.add.call_count == 2
    provider.checkpoint = service._runner._verified_checkpoint.restore()
    return answer, provider, sources, repository, difference_id, equation


@pytest.mark.parametrize("defect", ["no_spans", "wrong_hash", "truncated", "open_paragraph"])
def test_saved_tax_ranges_reject_unattested_or_incomplete_proof(defect):
    case = json.loads(FIXTURE.with_name("omitted_tax_difference_20261105.json").read_bytes())
    page = 142 if defect == "open_paragraph" else 15
    row = next(item for item in case["sources"] if item["page_number"] == page)
    metadata = row["metadata"]
    if defect == "no_spans":
        metadata.pop("source_spans")
    elif defect == "wrong_hash":
        for span in metadata["source_spans"]:
            span["span_hash"] = "wrong"
    elif defect == "truncated":
        metadata["source_text_truncated"] = True
    source = ContextChunk(
        chunk_id=uuid.UUID(row["id"]),
        document_id=uuid.uuid4(),
        chunk_index=row["chunk_index"],
        content=row["content"],
        score=1.0,
        semantic_score=1.0,
        filename=row["filename"],
        chunk_hash=hashlib.sha256(row["content"].encode()).hexdigest(),
        page_number=page,
        metadata=metadata,
    )
    proof = next(
        span
        for check in case["checks"]
        for span in check["source_ranges"]
        if span["chunk_id"] == row["id"]
    )
    if defect == "open_paragraph":
        proof["end_line"] -= 1
    verdict = CoverageVerdict.model_validate(
        {
            "complete": True,
            "missing": [],
            "checks": [
                {
                    "requirement_id": "R",
                    "supported": True,
                    "fulfillment": "full",
                    "evidence": [proof],
                }
            ],
        }
    )
    assert verdict.resolve_source_ranges([source])
    assert not verdict.validates([], [source], {"R"})


async def test_captured_agm_composed_prompt_provider_parser_verifier_persistence():
    service, provider, conversation, repository, question = journey()
    turn = await service.send_message(conversation.id, MessageSendRequest(content=question))
    answer = turn.assistant_message
    assert answer.terminal_outcome.outcome == "answered"
    assert answer.grounded is True and len(answer.claims) >= 2
    assert "18 months" in answer.content and "15 months" in answer.content
    assert answer.citations and all(item.verification == "supported" for item in answer.claims)
    assert "আঠারো" in answer.citations[0].excerpt and "পনের" in answer.citations[0].excerpt
    assert any(
        "পনের" in (evidence.excerpt or "")
        for claim in answer.claims
        if "R2" in claim.requirement_ids
        for evidence in claim.evidence
    )
    assert "recovery_planning" in provider.purposes
    assert "answer_generation" in provider.purposes and "claim_verification" in provider.purposes
    saved = repository.add.call_args.args[0]
    assert MessageResponse.from_message(saved).terminal_outcome == answer.terminal_outcome
    assert answer.metadata["lifecycle"]["persistence_completed"] is True


@pytest.mark.parametrize("combined", [False, True])
async def test_captured_threshold_split_and_combined_repair_paths_are_equivalent(combined):
    service, _, conversation, _, question = journey("threshold", combined=combined)
    turn = await service.send_message(conversation.id, MessageSendRequest(content=question))
    answer = turn.assistant_message
    assert answer.terminal_outcome.outcome == "answered"
    assert answer.grounded is True and "400,000" in answer.content
    checks = answer.metadata["knowledge_repair"]["coverage"]["checks"]
    assert all(item["fulfillment"] == "full" for item in checks)
    assert len(checks[1]["source_ranges"]) >= (1 if combined else 2)


@pytest.mark.parametrize("failure", ["prose", "foreign", "verifier_schema"])
async def test_generation_protocol_failures_are_distinct_and_never_publish_failed_drafts(failure):
    service, provider, conversation, messages, question = journey(failure=failure)
    diagnostics = SimpleNamespace(expire_payloads=AsyncMock(), add=MagicMock())
    if failure == "verifier_schema":
        # Full payloads are opt-in and stored separately from public messages.
        # Capture the MessageDiagnostic produced by the actual production writer.
        service._diagnostic_repository = diagnostics
        service._diagnostic_capture = True

        async def assign_message_identity():
            message = messages.add.call_args.args[0]
            if message.id is None:
                message.id = uuid.uuid4()

        messages.flush.side_effect = assign_message_identity
    turn = await service.send_message(conversation.id, MessageSendRequest(content=question))
    answer = turn.assistant_message
    assert answer.terminal_outcome.outcome == "verification_failed"
    assert not answer.claims and not answer.citations
    assert "narrower" not in answer.content
    assert answer.metadata["evidence_funnel"]["outcome"] == "verification_failed"
    assert answer.terminal_outcome.failure_stage == (
        "claim_verification" if failure == "verifier_schema" else "draft_schema"
    )
    assert provider.purposes.count("answer_shape_correction") <= 1
    if failure == "verifier_schema":
        assert "claim_verification" in provider.purposes
        assert service._work.counts["semantic_repairs"] == 0
        assert "verifier_schema_invalid" in answer.metadata["rejected_draft"]["reasons"]
        diagnostics.expire_payloads.assert_not_awaited()
        diagnostics.add.assert_called_once()
        record = diagnostics.add.call_args.args[0]
        assert isinstance(record, MessageDiagnostic)
        assert record.project_id == conversation.project_id and record.message_id == answer.id
        assert record.payload is not None and record.expires_at is not None
        rejected = record.payload["rejected_attempts"]
        assert rejected and all(
            row["id"] and row["reason"] == "verifier_schema_invalid" for row in rejected
        )
        assert "operator_diagnostic" not in answer.metadata
        assert "operator_diagnostic" not in messages.add.call_args.args[0].message_metadata


async def test_extra_assertion_does_not_reuse_approved_requirement_as_proof():
    service, _, conversation, _, question = journey(failure="extra")
    turn = await service.send_message(conversation.id, MessageSendRequest(content=question))
    answer = turn.assistant_message
    assert "lunar registration fee" not in answer.model_dump_json()
    assert all(item.verification == "supported" for item in answer.claims)


async def test_regular_stream_done_and_persisted_get_share_terminal_contract():
    regular, _, conversation, _, question = journey()
    expected = (
        await regular.send_message(conversation.id, MessageSendRequest(content=question))
    ).assistant_message
    streaming, _, conversation, repository, question = journey()
    events = [
        item
        async for item in streaming.stream_message(
            conversation.id, MessageSendRequest(content=question)
        )
    ]
    done = next(item for item in events if isinstance(item, dict) and item.get("event") == "done")
    saved = MessageResponse.from_message(repository.add.call_args.args[0])
    assert done["terminal_outcome"] == saved.terminal_outcome.model_dump(mode="json")
    assert saved.terminal_outcome == expected.terminal_outcome
    assert saved.content == expected.content
    assert done["claims"] == [item.model_dump(mode="json") for item in saved.claims]
    assert done["lifecycle"]["persistence_completed"] is True


async def test_deterministic_nonfactual_failure_skips_semantic_review():
    service, provider, conversation, _, question = journey()
    service._retrieval = SimpleNamespace(
        retrieve=AsyncMock(return_value=ContextRetrievalResult(chunks=[], diagnostics={}))
    )
    # Empty evidence provider planning cannot complete reviewed proof.
    provider.review = lambda: ([], {"complete": False, "missing": ["source rule"], "checks": []})
    turn = await service.send_message(conversation.id, MessageSendRequest(content=question))
    assert turn.assistant_message.terminal_outcome.outcome == "insufficient_evidence"
    assert "claim_verification" not in provider.purposes


async def test_real_coverage_prompt_and_body_use_canonical_condition_array():
    source = captured_source("46c4724c-4afa-4149-b861-b2085efaea39")
    provider = CapturedProvider(source)
    facets = [
        {
            "who": "tenant",
            "action": "supply rental agreement",
            "when": "",
            "condition": "rented premises",
            "evidence_indexes": [0],
        },
        {
            "who": "factory operator",
            "action": "supply fire clearance",
            "when": "new application",
            "condition": "factory",
            "evidence_indexes": [0],
        },
    ]
    coverage = {
        # This captured source has damaged conditions. Exercise the facet wire
        # schema without falsely certifying its entire text as complete proof.
        "complete": False,
        "missing": ["Damaged source conditions need independently intact proof."],
        "checks": [
            {
                "requirement_id": "R1",
                "supported": True,
                "fulfillment": "partial",
                "description": "Conditional tenant/factory checklist",
                "condition_facets": facets,
                "evidence": [{"chunk_id": str(source.chunk_id), "quote": source.content}],
            }
        ],
    }
    provider.review = lambda: ([], coverage)
    work = RequestWork(uuid.uuid4())
    llm = ObservedLLM(provider, work)
    result = await _validated_completion(
        llm,
        [
            ChatMessage(role=ChatRole.SYSTEM, content=AUTHORITATIVE_COVERAGE_PROMPT),
            ChatMessage(role=ChatRole.USER, content="Review captured tenant/factory passage"),
        ],
        schema=CoverageVerdict,
        temperature=None,
        max_tokens=4096,
        call_purpose="coverage_review",
        proof_context=[source],
        expected_requirement_ids={"R1"},
    )
    parsed = CoverageVerdict.model_validate_json(result.content)
    assert len(parsed.checks[0].condition_facets) == 2
    assert provider.bodies[0]["response_format"] == {"type": "json_object"}
    assert "condition_facets is an ARRAY" in AUTHORITATIVE_COVERAGE_PROMPT
    coverage["checks"][0]["condition_facets"] = facets[0]
    with pytest.raises(ValidationError):
        await _validated_completion(
            llm,
            [
                ChatMessage(role=ChatRole.SYSTEM, content=AUTHORITATIVE_COVERAGE_PROMPT),
                ChatMessage(role=ChatRole.USER, content="Review same source"),
            ],
            schema=CoverageVerdict,
            temperature=None,
            max_tokens=4096,
            call_purpose="coverage_review",
            proof_context=[source],
        )
    assert work.counts["malformed_correction_exchanges"] <= 1


def test_task_stipulation_and_eligibility_are_distinct():
    lookup = normalize_request_scope("What must a specified person deduct on office rent?")
    personal = normalize_request_scope("Do I qualify as a specified person for office rent?")
    assert lookup.task_kind == "lookup" and lookup.stipulated_facts
    assert personal.task_kind == "eligibility" and not personal.stipulated_facts


def test_one_deadline_preserves_normal_finalization_and_action_validation():
    work = RequestWork(uuid.uuid4())
    work.deadline = work.started + 50
    assert work.request_deadline - work.recovery_deadline == 30
    schedule = RecoverySchedule(time.monotonic() + 5)
    assert not schedule.admit(
        "search", requirement_ids=["R1"], fingerprint="same", expected_change="new central evidence"
    )
    assert schedule.actions[-1]["terminal_result"] == "exhausted_budget"


def test_changed_evidence_identity_can_admit_same_query_and_cancelled_is_not_complete():
    schedule = RecoverySchedule(time.monotonic() + 20)
    for fingerprint in ["scope-a-evidence-a", "scope-a-evidence-b"]:
        assert schedule.admit(
            "search",
            requirement_ids=["R1"],
            fingerprint=fingerprint,
            expected_change="changed evidence",
        )
    schedule.close(cancelled=True)
    assert all(action["terminal_result"] == "cancelled" for action in schedule.actions)


async def test_wrong_period_claim_cannot_reuse_current_schedule_proof():
    service, _, conversation, _, question = journey("threshold", failure="wrong_period")
    answer = (
        await service.send_message(conversation.id, MessageSendRequest(content=question))
    ).assistant_message
    assert "AY 2025-26" not in answer.content
    assert all(item.verification == "supported" for item in answer.claims)


async def test_expired_provider_phase_preserves_terminal_persistence_and_language():
    service, provider, conversation, repository, _ = journey()
    work = service._work
    # Recovery already exhausted, with normal finalization still available.
    work.deadline = time.perf_counter() + 9
    with work.stage("answer_generation"), pytest.raises(ProviderTimeoutError):
        await ObservedLLM(provider, work).generate(
            [ChatMessage(role=ChatRole.USER, content="No remaining generation budget")],
            max_tokens=32,
        )
    _, _, assistant = await service._deadline_terminal(
        conversation.id, MessageSendRequest(content="বাংলায় উত্তর দিন: প্রথম সভার সময়সীমা কী?")
    )
    response = MessageResponse.from_message(assistant)
    assert response.terminal_outcome.outcome == "timed_out"
    assert "সময়সীমার" in response.content
    assert not response.claims and not response.citations
    assert "claim_verification" not in provider.purposes
    assert repository.add.call_args.args[0].id == assistant.id


def test_other_adapter_and_unknown_compatible_constrained_intent():
    contract = AnswerDraft.contract()
    message = [ChatMessage(role=ChatRole.USER, content="Answer from approved proof")]
    from app.platform.providers.capabilities import endpoint_identity

    gemini = GeminiChatProvider(
        api_key="fixture",
        base_url="https://example.test",
        model="gemini-2.5-flash",
        schema_capabilities=[
            {
                "provider": "gemini",
                "model": "gemini-2.5-flash",
                "endpoint_hash": endpoint_identity("https://example.test"),
                "schema_mode": "json_schema",
                "reviewer": "offline-fixture",
                "evidence_hash": "a" * 64,
                "capability_revision": "fixture.v1",
            }
        ],
        provider_version="fixture",
        request_timeout_seconds=1,
    )
    body = gemini._request_body(message, max_tokens=64, output_contract=contract)
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["generationConfig"]["responseJsonSchema"] == contract.schema
    compatible = OpenAICompatibleChatProvider(
        provider_name="openai_compatible",
        api_key="fixture",
        base_url="https://example.test",
        model="unknown-model",
        provider_version="fixture",
        request_timeout_seconds=1,
    )
    body = compatible._body(message, max_tokens=64, stream=False, output_contract=contract)
    assert "response_format" not in body
    assert any("segments" in item["content"] for item in body["messages"])


async def test_legacy_provider_contract_propagates_through_observed_wrapper():
    class Legacy:
        supports_output_contract = False
        provider_name = "legacy"
        model_name = "legacy"
        provider_version = "fixture"

        async def generate(self, messages, *, temperature=None, max_tokens):
            self.messages = messages
            return ChatCompletionResult(
                content='{"version":"answer.draft.v1","segments":[{"text":"No fact.",'
                '"requirement_ids":[],"proof_ids":[]}]}',
                provider=self.provider_name,
                model=self.model_name,
                finish_reason="stop",
                usage=ChatUsage(1, 1),
                provider_version="fixture",
            )

    provider = Legacy()
    observed = ObservedLLM(provider, RequestWork(uuid.uuid4()))
    with observed.work.stage("answer_generation"):
        await observed.generate_structured(
            [ChatMessage(role=ChatRole.USER, content="No factual assertion")],
            output_contract=AnswerDraft.contract(),
            max_tokens=64,
        )
    assert provider.messages[0].role == ChatRole.SYSTEM
    assert "segments" in provider.messages[0].content
    assert provider.messages[-1].content == "No factual assertion"


async def test_rejected_assertions_are_absent_from_regular_get_and_all_sse_payloads():
    marker = "lunar registration fee"
    regular, _, conversation, repository, question = journey(failure="extra")
    result = await regular.send_message(conversation.id, MessageSendRequest(content=question))
    persisted = MessageResponse.from_message(repository.add.call_args.args[0])
    assert marker not in result.model_dump_json()
    assert marker not in persisted.model_dump_json()
    stream, _, conversation, repository, question = journey(failure="extra")
    events = [
        item
        async for item in stream.stream_message(
            conversation.id, MessageSendRequest(content=question)
        )
    ]
    assert marker not in json.dumps(events)
    assert (
        marker
        not in MessageResponse.from_message(repository.add.call_args.args[0]).model_dump_json()
    )


@pytest.mark.parametrize(
    "question",
    [
        "Explain whether I qualify as a specified person.",
        "Calculate withholding and determine whether I qualify as a specified person.",
        "Does my company qualify as a specified person?",
    ],
)
def test_explicit_eligibility_survives_mixed_task_and_named_category(question):
    from app.modules.conversations.services.evidence_repair_service import (
        EvidenceRequirement,
        _prepare_search_plan,
        _SearchPlan,
    )

    scope = normalize_request_scope(question)
    assert scope.eligibility_requested is True
    assert not scope.stipulated_facts
    requirement = EvidenceRequirement(
        requirement_id="eligibility",
        description="Determine eligibility",
        origin="explicit_user_request",
        task_kind="personal_eligibility",
        materiality="central_rule",
    )
    plan = _SearchPlan(requirements=[requirement], queries=[])
    assert _prepare_search_plan(plan, question)[0] == [requirement]


@pytest.mark.parametrize(
    "intervening",
    [
        "",
        "Table B: AY 2025-26 ordinary individual",
        "Table B: AY 2026-27 female individual",
        "Section 2: private company",
    ],
)
def test_same_chunk_dependency_requires_governing_selector_boundary(intervening):
    from dataclasses import replace

    from app.modules.conversations.services.evidence_repair_service import (
        EvidenceRequirement,
        _guard_review_fulfillment,
    )

    source = captured_source("5aa3a215-d3da-4242-b16f-74df447729c4")
    heading = "Table A: AY 2026-27 ordinary individual\n"
    text = heading + (intervening + "\n" if intervening else "") + "First 400000 taka | 0%\n"
    source = replace(source, content=text)
    own_line = 3 if intervening else 2
    verdict = CoverageVerdict.model_validate(
        {
            "complete": True,
            "missing": [],
            "checks": [
                {
                    "requirement_id": "R1",
                    "supported": True,
                    "fulfillment": "full",
                    "description": "Applicable AY 2026-27 ordinary schedule",
                    "evidence": [
                        {"chunk_id": str(source.chunk_id), "start_line": 1, "end_line": 1}
                    ],
                },
                {
                    "requirement_id": "R2",
                    "supported": True,
                    "fulfillment": "full",
                    "description": "AY 2026-27 ordinary threshold",
                    "evidence": [
                        {
                            "chunk_id": str(source.chunk_id),
                            "start_line": own_line,
                            "end_line": own_line,
                        }
                    ],
                },
            ],
        }
    )
    assert verdict.resolve_source_ranges([source])
    requirements = [
        EvidenceRequirement(
            requirement_id="R1", description="Applicable AY 2026-27 ordinary schedule"
        ),
        EvidenceRequirement(
            requirement_id="R2", description="AY 2026-27 ordinary threshold", depends_on=["R1"]
        ),
    ]
    guarded = _guard_review_fulfillment(verdict, requirements, [source], "AY 2026-27 threshold")
    assert guarded.complete is (not bool(intervening))
    assert (guarded.checks[1].fulfillment == "full") is (not bool(intervening))


@pytest.mark.parametrize(
    "phase,stage",
    [
        ("planning", "coverage"),
        ("retrieval", "retrieval"),
        ("coverage_review", "coverage"),
        ("claim_verification", "claim_verification"),
    ],
)
def test_terminal_timeout_projection_has_one_cause_across_fields(phase, stage):
    from app.modules.conversations.terminal_outcome import terminal_outcome, terminal_projection

    outcome = terminal_outcome(
        reason="unresolved_authority",
        supported_claims=0,
        partial=False,
        missing_inputs=[],
        diagnostics={
            "knowledge_repair": {
                "phase": phase,
                "stop_reason": "exhausted_budget",
                "requirements": [{"requirement_id": "R1"}],
            }
        },
        coverage="incomplete",
    )
    assert outcome.failure_stage == stage and outcome.reason_code == "recovery_deadline_exceeded"
    content, finish, reason, notices = terminal_projection(
        outcome,
        language="bn",
        content="incorrect amendment claim",
        finish_reason="insufficient_evidence",
        legacy_reason="unresolved_authority",
        notices=[{"kind": "unresolved_authority"}],
    )
    assert finish == reason == "recovery_deadline_exceeded"
    assert "incorrect amendment" not in content
    assert len(notices) == 1 and notices[0]["kind"] == "recovery_timeout"
    assert outcome.unresolved_requirement_ids == ["R1"]


@pytest.mark.parametrize("mutation", ["source_revision_id", "index_build_id", "table_id"])
def test_conflicting_same_chunk_provenance_cannot_compose_dependencies(mutation):
    from dataclasses import replace

    from app.modules.conversations.services.evidence_repair_service import (
        EvidenceRequirement,
        _guard_review_fulfillment,
    )

    source = captured_source("5aa3a215-d3da-4242-b16f-74df447729c4")
    changed = replace(source, metadata={**source.metadata, mutation: "foreign"})
    checks = [
        {
            "requirement_id": "R1",
            "supported": True,
            "fulfillment": "full",
            "evidence": [{"chunk_id": str(source.chunk_id), "start_line": 1, "end_line": 7}],
        },
        {
            "requirement_id": "R2",
            "supported": True,
            "fulfillment": "full",
            "evidence": [{"chunk_id": str(source.chunk_id), "start_line": 8, "end_line": 14}],
        },
    ]
    review = CoverageVerdict.model_validate({"complete": True, "missing": [], "checks": checks})
    assert review.resolve_source_ranges([source])
    requirements = [
        EvidenceRequirement(requirement_id="R1", description="Applicable AY 2026-27"),
        EvidenceRequirement(
            requirement_id="R2", description="Threshold AY 2026-27", depends_on=["R1"]
        ),
    ]
    guarded = _guard_review_fulfillment(review, requirements, [source, changed])
    assert guarded.complete is False
    assert not any(check.fulfillment == "full" for check in guarded.checks)


def test_repeated_calculation_requires_same_operation_order_and_proof():
    chunks = [SimpleNamespace(chunk_id=i, metadata={}) for i in (1, 2)]
    step = {
        "assertion_id": "net",
        "label": "Net",
        "operation": "subtraction",
        "operands": ["U1", "U2"],
        "proof_ids": ["E1"],
    }
    independent = {"label": "Separate fact", "proof_ids": ["E2"]}
    _, draft = parse_direct_draft(
        json.dumps({"segments": [{**step, "label": ""}, step]}), chunks, operands={}
    )
    assert [s["text"] for s in draft["segments"]] == ["Net"]
    for change in ({}, {"operation": "minimum"}, {"operands": ["U2", "U1"]}, {"proof_ids": ["E2"]}):
        repeat = {**step, "label": "Net amount", **change}
        _, draft = parse_direct_draft(
            json.dumps({"segments": [step, independent, repeat, step]}), chunks, operands={}
        )
        assert [s["text"] for s in draft["segments"]] == (
            ["Separate fact"] if change else ["Net", "Separate fact"]
        )
        assert draft["rejected_segment_count"] == (3 if change else 0)


def test_direct_failure_classes_and_governing_preview():
    for content, finish, reason in [
        ('{"segments":[]}', "stop", "draft_empty"),
        ('{"segments":[{"text":"Missing","proof_ids":[]}]}', "stop", "draft_segments_invalid"),
        ('{"segments":[{}]}', "stop", "draft_segments_invalid"),
        ('{"segments":', "stop", "draft_envelope_invalid"),
        ('{"segments":[]}', "length", "draft_truncated"),
    ]:
        assert parse_direct_draft(content, [], finish_reason=finish)[1]["reason"] == reason
    _, draft = parse_direct_draft(
        '{"segments":[{"text":"A supported rule. [E1; E2]","proof_ids":["E1"]}]}',
        [SimpleNamespace(chunk_id=1, metadata={})],
    )
    assert draft["segments"][0]["text"] == "A supported rule."
    assert draft["segments"][0]["proof_ids"] == ["1"]
    heading = "২০২৬-২০২৭ এবং ২০২৭-২০২৮"
    row = "৪,০০,০০০ টাকা পর্যন্ত | শূন্য"  # noqa: RUF001
    table = "\n" + "description " * 25 + "\n" + row
    preview = proof_preview(heading + table, 200)
    assert heading in preview and row in preview and len(preview) <= 200
    assert heading not in proof_preview(heading + "\n2030-31" + table, 200)


async def test_malformed_optional_notice_retains_facts_and_limitation():
    service, provider, conversation, _, question = journey()
    original = provider.answer

    def answer():
        return json.dumps(
            {**json.loads(original()), "notices": [{"type": "warning", "text": "private prose"}]}
        )

    provider.answer = answer
    result = (
        await service.send_message(conversation.id, MessageSendRequest(content=question))
    ).assistant_message
    assert result.claims and result.citations
    assert "private prose" not in str(result.metadata)
    assert "unresolved_applicability" in str(result.metadata["notices"])
    assert "answer_shape_correction" not in provider.purposes


@pytest.mark.parametrize("foreign", [False, True])
async def test_bare_segment_list_keeps_original_proofs_without_regeneration(foreign):
    service, provider, conversation, _, question = journey(failure="array")
    original = provider.answer

    def answer():
        rows = json.loads(original())
        if foreign:
            rows[0]["proof_ids"] = [str(uuid.uuid4())]
        return json.dumps(rows)

    provider.answer = answer
    result = (
        await service.send_message(conversation.id, MessageSendRequest(content=question))
    ).assistant_message
    assert "answer_shape_correction" not in provider.purposes
    if foreign:
        assert not result.claims and not result.citations
    else:
        assert result.grounded and len(result.claims) == 2
        assert "claim_verification" in provider.purposes


async def test_provider_semaphore_timeout_never_sends_after_expiry_and_cancellation_is_distinct():
    class WaitingProvider:
        supports_output_contract = False
        provider_name = "legacy"
        model_name = "legacy"
        provider_version = "fixture"

        def __init__(self):
            self.semaphore = asyncio.Semaphore(0)
            self.sent = 0

        async def generate(self, messages, *, temperature=None, max_tokens):
            async with self.semaphore:
                self.sent += 1
                raise AssertionError("An expired semaphore waiter must not send")

    provider = WaitingProvider()
    work = RequestWork(uuid.uuid4())
    work.deadline = time.perf_counter() + 10.025
    with work.stage("answer_generation"), pytest.raises(ProviderTimeoutError):
        await ObservedLLM(provider, work).generate(
            [ChatMessage(role=ChatRole.USER, content="Wait")],
            max_tokens=16,
        )
    assert provider.sent == 0
    work = RequestWork(uuid.uuid4())
    observed = ObservedLLM(provider, work)
    with work.stage("answer_generation"):
        pending = asyncio.create_task(
            observed.generate(
                [ChatMessage(role=ChatRole.USER, content="Wait")],
                max_tokens=16,
            )
        )
        await asyncio.sleep(0)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
    assert provider.sent == 0
    assert work.calls[-1]["status"] == "cancelled"


async def test_expired_immediate_provider_is_never_called():
    service, provider, _, _, _ = journey()
    service._work.deadline = time.perf_counter() + 9
    with service._work.stage("answer_generation"), pytest.raises(ProviderTimeoutError):
        await ObservedLLM(provider, service._work).generate(
            [ChatMessage(role=ChatRole.USER, content="expired")],
            max_tokens=16,
        )
    assert provider.purposes == []


async def test_delayed_search_keeps_delta_reserve_and_records_cancelled_action(monkeypatch):
    service, provider, conversation, _, question = journey("threshold")
    real_generate = provider.generate

    async def planning_without_coverage(messages, **kwargs):
        if current_request_purpose() == "recovery_planning":
            requirements, _coverage = provider.review()
            return ChatCompletionResult(
                content=json.dumps(
                    {
                        "requirements": requirements,
                        "queries": [{"query": "threshold", "requirement_ids": ["R1", "R2"]}],
                    }
                ),
                provider=provider.provider_name,
                model=provider.model_name,
                finish_reason="stop",
                usage=ChatUsage(1, 1),
                provider_version="fixture",
            )
        return await real_generate(messages, **kwargs)

    provider.generate = planning_without_coverage
    initial = service._retrieval.retrieve
    called = [0]

    async def retrieval(**kwargs):
        called[0] += 1
        if called[0] > 1:
            await asyncio.sleep(0.05)
        return await initial(**kwargs)

    service._retrieval.retrieve = retrieval
    from app.modules.conversations.services.recovery_schedule import RecoverySchedule

    monkeypatch.setattr(
        RecoverySchedule, "search_deadline", property(lambda self: time.monotonic() + 0.015)
    )
    answer = (
        await service.send_message(conversation.id, MessageSendRequest(content=question))
    ).assistant_message
    assert answer.terminal_outcome.outcome == "timed_out"
    actions = answer.metadata["knowledge_repair"]["recovery_actions"]
    assert actions and actions[-1]["terminal_result"] == "cancelled"
    assert not answer.claims and not answer.citations


async def test_persisted_legacy_draft_is_sanitized_without_mutating_the_saved_row():
    service, _, conversation, repository, question = journey()
    await service.send_message(conversation.id, MessageSendRequest(content=question))
    saved = repository.add.call_args.args[0]
    saved.message_metadata["answer_draft"] = {
        "version": "answer.draft.v1",
        "status": "rendered",
        "candidate_count": 1,
        "segments": [
            {
                "text": "lunar registration fee",
                "proof_ids": ["foreign"],
                "requirement_ids": ["unapproved"],
            }
        ],
    }
    response = MessageResponse.from_message(saved)
    assert "lunar registration fee" not in response.model_dump_json()
    assert "segments" not in response.metadata["answer_draft"]
    assert saved.message_metadata["answer_draft"]["segments"][0]["text"] == "lunar registration fee"


@pytest.mark.parametrize("malformed", [None, True, "raw", [], {"shape_correction": []}])
def test_public_draft_diagnostics_rejects_malformed_payload(malformed):
    from app.modules.conversations.answer_draft import public_draft_diagnostics

    public = public_draft_diagnostics(malformed)
    assert public is None or "shape_correction" not in public


@pytest.mark.parametrize(
    "mutation",
    [
        None,
        "document_id",
        "source_revision_id",
        "index_build_id",
        "table_id",
        "year",
        "category",
    ],
)
def test_cross_chunk_governing_dependencies_require_matching_selected_scope(mutation):
    from dataclasses import replace

    from app.modules.conversations.services.evidence_repair_service import (
        EvidenceRequirement,
        _guard_review_fulfillment,
    )

    source = captured_source("5aa3a215-d3da-4242-b16f-74df447729c4")
    identity = {**source.metadata, "table_id": "schedule-A"}
    heading = replace(
        source, content="Table A: AY 2026-27 ordinary individual\n", metadata=identity
    )
    metadata = dict(identity)
    if mutation in {"source_revision_id", "index_build_id", "table_id"}:
        metadata[mutation] = "foreign"
    row_text = (
        "AY 2025-26 first 400000 taka | 0%\n"
        if mutation == "year"
        else "Female individual first 400000 taka | 0%\n"
        if mutation == "category"
        else "First 400000 taka | 0%\n"
    )
    row = replace(
        heading,
        chunk_id=uuid.uuid4(),
        chunk_index=1,
        content=row_text,
        metadata=metadata,
        document_id=uuid.uuid4() if mutation == "document_id" else heading.document_id,
    )
    requirements = [
        EvidenceRequirement(
            requirement_id="R1", description="Applicable AY 2026-27 ordinary schedule"
        ),
        EvidenceRequirement(
            requirement_id="R2", description="AY 2026-27 ordinary threshold", depends_on=["R1"]
        ),
    ]
    review = CoverageVerdict.model_validate(
        {
            "complete": True,
            "missing": [],
            "checks": [
                {
                    "requirement_id": requirement.requirement_id,
                    "supported": True,
                    "fulfillment": "full",
                    "evidence": [{"chunk_id": str(chunk.chunk_id), "start_line": 1, "end_line": 1}],
                }
                for requirement, chunk in zip(requirements, (heading, row), strict=True)
            ],
        }
    )
    assert review.resolve_source_ranges([heading, row])
    guarded = _guard_review_fulfillment(review, requirements, [heading, row])
    assert guarded.complete is (mutation is None)
    assert (guarded.checks[1].fulfillment == "full") is (mutation is None)


def test_shape_correction_timeout_is_timeout_instead_of_schema_failure():
    from app.modules.conversations.terminal_outcome import terminal_outcome

    outcome = terminal_outcome(
        reason="claim_verification_failed",
        supported_claims=0,
        partial=False,
        missing_inputs=[],
        diagnostics={
            "answer_draft": {
                "status": "failed_verification",
                "timeout_reason": "request_deadline_exceeded",
            }
        },
        coverage="complete",
    )
    assert outcome.outcome == "timed_out"
    assert outcome.reason_code == "request_deadline_exceeded"
    assert outcome.failure_stage == "draft_schema"


@pytest.mark.parametrize(
    "cause,stage",
    [
        ("recovery_deadline_exceeded", "retrieval"),
        ("provider_timeout", "claim_verification"),
    ],
)
async def test_outer_transport_timeout_preserves_actual_provider_phase(cause, stage):
    service, _, conversation, _, question = journey()
    failure = ProviderTimeoutError(
        "controlled timeout",
        provider_name="fixture",
        context={"reason": cause, "phase": stage},
    )
    _, _, saved = await service._deadline_terminal(
        conversation.id,
        MessageSendRequest(content=question),
        failure=failure,
    )
    response = MessageResponse.from_message(saved)
    assert response.terminal_outcome.outcome == "timed_out"
    assert response.terminal_outcome.reason_code == response.insufficient_evidence_reason == cause
    assert response.terminal_outcome.failure_stage == stage
    assert response.finish_reason == cause
    assert not response.claims and not response.citations
    assert all(
        notice.kind not in {"unresolved_authority", "verification_failed"}
        for notice in response.notices
    )


async def direct_turn(
    question, chunks, draft, verify, *, heading=None, stream=False, frozen=None, recovery=None
):
    """Real runner and projections, scripted provider and ranked retrieval only."""
    service, provider, conversation, repository, _ = journey()
    snapshot = {
        "index_build_id": str(uuid.uuid4()),
        "source_metadata_generation": 123,
        "rerank_status": "applied",
        "configuration_hash": "f" * 64,
    }
    sources = [
        replace(
            provider.source,
            chunk_id=uuid.uuid4(),
            document_id=uuid.uuid4(),
            content=text,
            chunk_hash=hashlib.sha256(text.encode()).hexdigest(),
            metadata={**snapshot, **metadata},
            chunk_index=i + 2,
            page_number=2,
            char_start=0,
            char_end=len(text),
            filename=f"source{i}.pdf",
            rerank_relevance_score=0.96 - i / 100,
            evidence_calibration_id="reranker_relevance:v1",
        )
        for i, raw in enumerate(chunks)
        for text, metadata in [raw if isinstance(raw, tuple) else (raw, {})]
    ]
    service._retrieval.retrieve.side_effect = [ContextRetrievalResult(sources, snapshot)]
    if heading:
        previous = replace(
            sources[-1],
            chunk_id=uuid.uuid4(),
            chunk_index=sources[-1].chunk_index - 1,
            content=heading,
            chunk_hash=hashlib.sha256(heading.encode()).hexdigest(),
        )
        service._retrieval.supports_preceding_ids = True
        service._retrieval.preceding_indexed_ids = AsyncMock(
            return_value={sources[-1].chunk_id: previous.chunk_id}
        )
        service._retrieval.retrieve_exact = AsyncMock(
            return_value=ContextRetrievalResult([previous], snapshot)
        )
    if frozen:
        service._retrieval_config.default_top_k = frozen.lookup["top_k"]
        service._retrieval.retrieve.side_effect = frozen.retrieve
        service._retrieval.supports_preceding_ids = True
        service._retrieval.preceding_indexed_ids = frozen.preceding_indexed_ids
        service._retrieval.retrieve_exact = frozen.retrieve_exact

    expected_calls = ["answer_generation", "claim_verification"]
    request = MessageSendRequest(content=question)
    if recovery:
        service._chat_config.execution_policy = "bounded_v2"
        earlier_text = "AY 2025-26 ordinary individual threshold is Tk 350,000.\nFuture AY 2030-31"
        if recovery == "reranked":
            earlier_seed = replace(
                sources[0],
                chunk_id=uuid.uuid4(),
                content=earlier_text,
                chunk_hash=hashlib.sha256(earlier_text.encode()).hexdigest(),
                rerank_relevance_score=0.02,
                semantic_score=0.02,
            )
            sources.append(earlier_seed)
        if recovery == "success":
            service._chat_config.max_context_chunks = 2
        request = MessageSendRequest(
            content=question,
            document_id=sources[0].document_id,
            metadata_filter={"category": "ordinary"},
            as_of=datetime(2026, 12, 1, tzinfo=UTC),
        )
        service._retrieval.supports_batch_retrieval = True

        async def batch(requests, **kwargs):
            assert len(requests) == 1
            assert requests[0]["document_id"] == request.document_id
            assert requests[0]["metadata_filter"] == request.metadata_filter
            assert requests[0]["as_of"] == request.as_of
            assert requests[0]["query"].startswith("assessment year 2025-2026")
            assert kwargs["snapshot"]["index_build_id"] == snapshot["index_build_id"]
            if recovery == "search_timeout":
                raise TimeoutError
            if recovery == "unavailable":
                from app.core.exceptions import ServiceUnavailableError

                raise ServiceUnavailableError("Source policy unavailable")
            if recovery == "empty_batch":
                return []
            text = (
                "Ordinary individual threshold\nIncome | Rate\nFirst Tk 350,000 | Nil"
                if recovery == "linked"
                else earlier_text
            )
            earlier = replace(
                sources[0],
                chunk_id=earlier_seed.chunk_id if recovery == "reranked" else uuid.uuid4(),
                content=text,
                chunk_hash=hashlib.sha256(text.encode()).hexdigest(),
                document_id=uuid.uuid4() if recovery == "wrong_document" else request.document_id,
                rerank_relevance_score=0.0 if recovery == "weak" else 0.96,
            )
            metadata = dict(snapshot)
            if recovery == "drift":
                metadata["source_metadata_generation"] += 1
            extras = [earlier]
            if recovery == "linked":
                title = "AY 2025-26\nOrdinary individual threshold"
                previous = replace(
                    earlier,
                    chunk_id=uuid.uuid4(),
                    chunk_index=earlier.chunk_index - 1,
                    content=title,
                    chunk_hash=hashlib.sha256(title.encode()).hexdigest(),
                )
                service._retrieval.supports_preceding_ids = True
                service._retrieval.preceding_indexed_ids = AsyncMock(
                    return_value={earlier.chunk_id: previous.chunk_id}
                )
                service._retrieval.retrieve_exact = AsyncMock(
                    return_value=ContextRetrievalResult([previous], snapshot)
                )
            if recovery == "success":
                # Two valid additions fit alone, only one fits beside the original.
                extras.append(
                    replace(
                        earlier,
                        chunk_id=uuid.uuid4(),
                        chunk_hash="a" * 64,
                        content="AY 2025-26 supplementary conditions.",
                        rerank_relevance_score=0.91,
                    )
                )
            return [ContextRetrievalResult(extras, metadata)]

        service._retrieval.retrieve_batch = AsyncMock(side_effect=batch)
        if recovery in {
            "success",
            "linked",
            "reranked",
            "draft_timeout",
            "collision",
            "wrong_period",
            "truncated",
        }:
            expected_calls.insert(1, "supplement_draft")

    async def generate(messages, *, output_contract, **kwargs):
        purpose = current_request_purpose()
        provider.purposes.append(purpose)
        if purpose == "answer_generation":
            assert output_contract.name == "direct_answer_v1"
            assert "Approved calculation operand" not in messages[0].content
            response = draft(messages[0].content) if callable(draft) else draft
            if recovery == "budget":
                service._work.stage_estimates["verification"]["seconds"] = 55.0
        elif purpose == "supplement_draft":
            assert "350,000" in messages[1].content
            if recovery == "draft_timeout":
                raise TimeoutError
            response = {
                "segments": [
                    {
                        "assertion_id": "B" if recovery == "collision" else "A",
                        "text": "AY 2030-31 threshold is Tk 350,000."
                        if recovery == "wrong_period"
                        else "AY 2025-26 ordinary individual threshold is Tk 350,000.",
                        "proof_ids": ["E2"] if recovery == "linked" else ["E1"],
                    }
                ],
                "difference": {"operation": "absolute_difference", "left": "B", "right": "A"},
                "missing_period_start": 2026,
            }
        else:
            assert purpose == "claim_verification"
            batch = json.loads(messages[1].content)
            assert batch["question"] == question
            response = verify(batch)
        return ChatCompletionResult(
            content=response if isinstance(response, str) else json.dumps(response),
            provider="openai",
            model=provider.model_name,
            provider_version="fixture",
            usage=ChatUsage(10, 5),
            finish_reason="length"
            if recovery == "truncated" and purpose == "supplement_draft"
            else "stop",
        )

    provider.generate = generate
    if stream:
        events = [event async for event in service.stream_message(conversation.id, request)]
        done = next(
            event for event in events if isinstance(event, dict) and event.get("event") == "done"
        )
        answer = MessageResponse.from_message(repository.add.call_args.args[0])
        assert done["claims"] == [c.model_dump(mode="json") for c in answer.claims]
        assert "private-invalid" not in str(events)
    else:
        answer = (await service.send_message(conversation.id, request)).assistant_message
    saved = MessageResponse.from_message(repository.add.call_args.args[0])
    assert (saved.content, saved.claims, saved.citations) == (
        answer.content,
        answer.claims,
        answer.citations,
    )
    assert provider.purposes == expected_calls
    if recovery:
        assert service._retrieval.retrieve_batch.await_count == int(
            recovery not in {"budget", "unrequested", "oversize"}
        )
    assert service._retrieval.retrieve.await_count == 1
    prepared = service._runner._active_prepared
    assert not prepared.requirements.requirements and not prepared.retrieval_diagnostics.get(
        "knowledge_repair"
    )
    assert not any(c.metadata.get("reviewed_proof") for c in prepared.selected)
    if answer.grounded:
        assert service._runner._verified_checkpoint.restore().content == answer.content
    return answer, prepared


def checked(batch):
    return {
        "complete": True,
        "difference_valid": False,
        "left_quote": None,
        "right_quote": None,
        "left_category": None,
        "right_category": None,
        "gap": None,
        "verdicts": [
            {"id": item["id"], "status": "supported"} for item in reversed(batch["claims"])
        ],
    }


@pytest.mark.parametrize("supported", [True, False])
async def test_direct_guidance_can_fail_without_losing_the_rule(supported):
    rule = "Membership cards identify members."
    guidance = "Members may borrow equipment."

    def verify(batch):
        assert [claim["text"] for claim in batch["claims"]] == [rule, guidance]
        result = checked(batch)
        if not supported:
            result["verdicts"][0]["status"] = "unverified"
            result["complete"] = False
        return result

    answer, _ = await direct_turn(
        "Can I borrow equipment with a membership card?",
        [rule, guidance if supported else "Loan rules continue on the next page."],
        {
            "source_facts": [{"proof_ids": ["E1"], "text": rule}],
            "how_to_decide": {"proof_ids": ["E2"], "text": guidance},
        },
        verify,
    )
    assert rule in answer.content
    assert (guidance in answer.content) == supported
    assert len(answer.citations) == (2 if supported else 1)


@pytest.mark.parametrize("case", ["Q01", "Q02", "Q06"])
async def test_incident_replay(case):
    controls = json.loads(FIXTURE.with_name("direct_incidents.json").read_bytes())
    control = controls[case]
    # Use exact frozen prompts and governing excerpts locally. CI uses sanitized equivalents.
    captures = FIXTURE.parents[3] / "artifacts/codex-runs/phase2-delivery-20261215"
    if (captures / "release-comparison-source.jsonl").is_file():
        data = [
            json.loads(line)["source_excerpt"]
            for name in ("release-source-check.jsonl", "release-comparison-source.jsonl")
            for line in (captures / name).read_text(encoding="utf-8").splitlines()
        ]
        control["question"] = json.loads((captures / "questions.json").read_bytes())[
            {"Q01": 0, "Q02": 1, "Q06": 5}[case]
        ]
        control["sources"] = {
            "Q01": [data[1], data[0], "Supplement ("],
            "Q02": [data[2]],
            "Q06": [data[0], data[4]],
        }[case]
        if case == "Q06":
            control["heading"] = data[3]
    draft = {
        "segments": [
            {"assertion_id": str(i), "text": fact, "proof_ids": ["E1"]}
            for i, fact in enumerate(control["facts"])
        ],
        "notices": [{"kind": "invalid"}],
    }
    if case == "Q01":
        control["sources"][-1] = (
            control["sources"][-1],
            {
                "table_context_status": "context_exceeds_budget",
            },
        )
        draft["segments"].extend(
            [
                {"assertion_id": "bad", "text": "private-invalid", "proof_ids": ["E404"]},
                *[{"assertion_id": "dup", "text": "private-invalid", "proof_ids": ["E1"]}] * 2,
            ]
        )
    answer, prepared = await direct_turn(
        control["question"], control["sources"], draft, checked, heading=control.get("heading")
    )
    assert answer.grounded and len(answer.citations) == 1
    assert answer.citations[0].filename == f"source{control['proof']}.pdf"
    assert all(fact in answer.content for fact in control["facts"])
    assert "private-invalid" not in str(answer.model_dump())
    if case == "Q01":
        assert all(c.filename != "source2.pdf" for c in prepared.selected)
    if case == "Q06":
        assert all(c.filename != "source1.pdf" for c in prepared.selected)
        assert answer.terminal_outcome.outcome == "partial"
        assert answer.content.count("2025\u201326") == 1 and "=" not in answer.content
    if case == "Q02":
        assert answer.terminal_outcome.outcome == "answered"


async def test_direct_table_scope_and_number_formats():
    from app.modules.conversations.grounded_context import _coherent_units
    from app.modules.conversations.grounding_service import _direct_values_bound

    scope = normalize_request_scope("What is the limit for AY 2026-27?")
    wrong = SimpleNamespace(
        chunk_id=uuid.uuid4(),
        content="AY 2030-31\nIncome | Rate\nFirst Tk 500000 | Nil\nCircular 2026-27 । 1",
        metadata={},
    )
    right = SimpleNamespace(
        chunk_id=uuid.uuid4(),
        content="AY 2026-27\nIncome | Rate\n( a ) First Tk 4,00,000 | Nil",
        metadata={},
    )
    rows = [wrong, right]
    assert await _coherent_units(rows, rows, scope, None, 5000, {}, {}) == [right, wrong]
    request = {"requested_periods": [{"start_year": 2026, "end_year": 2027}]}
    for value in ("400000", "400,000", "৪,০০,০০০", "Tk 400000"):  # noqa: RUF001
        assert _direct_values_bound(f"AY 2026-27: {value}", rows, request)
    for value in ("500000", "500,000", "৫,০০,০০০", "Tk 500000", "999999", "USD 400000"):  # noqa: RUF001
        assert not _direct_values_bound(f"AY 2026-27. The amount is {value}.", rows, request)


def test_direct_period_requires_a_governing_heading_across_sentences():
    from app.modules.conversations.grounding_service import _direct_values_bound, governing_periods

    scope = {"requested_periods": [{"start_year": 2026, "end_year": 2027}]}
    claim = "AY 2026-27. The amount is Tk 500000."
    for heading in ("", "For comparison, see AY 2026-27.\n2030-31 rate table"):
        row = SimpleNamespace(content=heading + "\nTk 500000 | Nil", metadata={}, chunk_id=1)
        assert not _direct_values_bound(claim, [row], scope)
    for heading in ("AY 2026-27 and\n2027-28", "২০২৬-২৭ এবং\n২০২৭-২৮", "2026-27, 2027-28"):  # noqa: RUF001
        assert governing_periods(heading) == {(2026, 2027), (2027, 2028)}
        row = SimpleNamespace(content=heading + "\nTk 500000 | Nil", metadata={}, chunk_id=1)
        assert _direct_values_bound(claim, [row], scope)
    assert _direct_values_bound(
        "The amount is Tk 500000.", [SimpleNamespace(content="Tk 500000")], {}
    )


def test_direct_value_associations():
    from app.modules.conversations.grounding_service import _direct_values_bound as bound

    rows = [
        SimpleNamespace(content=text, metadata={})
        for text in (
            "AY 2025-26: Tk 350,000",
            "AY 2026-27\nIncome (Tk) | Rate\nFirst 400,000 | Nil",
        )
    ]
    scope = {"requested_periods": [{"start_year": y, "end_year": y + 1} for y in (2025, 2026)]}
    for separator in (" and ", "; ", ". "):
        assert bound(
            f"AY 2025-26: Tk 350,000{separator}AY 2026-27: Tk 400,000 (p. 2).", rows, scope
        )
    assert not bound("AY 2025-26. Limit Tk 400,000. AY 2026-27. Limit Tk 350,000.", rows, scope)
    assert bound("Tk 350,000 in AY 2025-26 and Tk 400,000 in AY 2026-27.", rows, scope)
    assert not bound("Tk 400,000 in AY 2025-26 and Tk 350,000 in AY 2026-27.", rows, scope)
    assert not bound("AY 2026-27: USD 400,000", rows, scope)
    rows[1].content = rows[1].content.replace("(Tk)", "(Tk/USD)")
    assert not bound("AY 2026-27: Tk 400,000", rows, scope)


@pytest.mark.parametrize("relevant", [False, True])
async def test_direct_complete_reflects_rejected_relevant_answer(relevant):
    fact = "The interval is not more than 15 months."

    def verify(batch):
        response = checked(batch)
        response["verdicts"][0].update(relevant=relevant, status="unsupported")
        return response

    answer, _ = await direct_turn(
        "What is the maximum interval?" + (" What colour is the cover?" if relevant else ""),
        ["The interval is no more than 15 months. The cover is blue."],
        {"segments": [{"text": t, "proof_ids": ["E1"]} for t in (fact, "The cover is blue.")]},
        verify,
    )
    assert answer.content == fact + " [1]"
    assert answer.terminal_outcome.outcome == ("partial" if relevant else "answered")


async def test_direct_unanswered_request_preserves_independent_fact():
    fact = "The interval is not more than 15 months."
    for gap in (None, "applicability"):
        answer, _ = await direct_turn(
            "When is the first meeting? What is the maximum interval?",
            [fact],
            {"segments": [{"text": fact, "proof_ids": ["E1"]}]},
            lambda batch, gap=gap: {**checked(batch), "complete": False, "gap": gap},
        )
        assert answer.content == fact + " [1]"
        assert answer.terminal_outcome.outcome == "partial"


@pytest.mark.parametrize(
    "mode",
    [
        "signed",
        "shared_date",
        "missing",
        "reversed",
        "null_labels",
        "wrong_labels",
        "side_by_side",
        "wrong_unit",
        "negated",
        "bangla",
    ],
)
async def test_each_category_requires_an_independent_same_period_operand(mode):
    question = {
        "side_by_side": "Compare thresholds for ordinary and senior members in AY 2026-27.",
        "negated": "Compare thresholds in AY 2026-27. Do not subtract senior from ordinary.",
        "bangla": "আমি একজন নারী করদাতা। ২০২৬\u2013২\u09ed করবর্ষে সাধারণ করদাতার তুলনায় কত বেশি?",
    }.get(mode, "For AY 2026-27 subtract the senior threshold from the ordinary threshold.")
    labels = ["ordinary", "senior"] if mode != "bangla" else ["নারী", "সাধারণ"]
    values = ["Tk 400,000", "USD 450,000" if mode == "wrong_unit" else "Tk 450,000"]
    if mode == "bangla":
        values.reverse()
    categories = labels.copy()
    facts = [
        f"AY 2026-27 {label} threshold is {amount}."
        for label, amount in zip(labels, values, strict=True)
    ]
    sources = facts.copy()
    if mode == "shared_date":
        sources[1] = sources[1].replace("AY 2026-27", "AY 2026-27 and 2027-28\n")
        facts[1] = facts[1].removeprefix("AY 2026-27 ")
    if mode in {"reversed", "wrong_labels", "null_labels"}:
        labels.reverse()
    proposal = {"operation": "subtraction", "left": labels[0], "right": labels[1]}
    if mode == "wrong_labels":
        labels.reverse()
    elif mode == "null_labels":
        labels = [None, None]
    segments = [
        {"text": fact, "proof_ids": [f"E{i}"], "assertion_id": categories[i - 1]}
        for i, fact in enumerate(facts, 1)
    ]

    def verify(batch):
        result = checked(batch)
        result.update(
            difference_valid=True,
            left_quote=values[0],
            right_quote=values[1],
            left_category=labels[0],
            right_category=labels[1],
        )
        if mode == "missing":
            result["verdicts"][0]["status"] = "unsupported"
        return result

    answer, _ = await direct_turn(
        question, sources, {"segments": segments, "difference": proposal}, verify
    )
    if mode in {"signed", "shared_date", "bangla"}:
        assert f"{labels[0]} \u2212 {labels[1]}" in answer.content
        assert (
            "৪৫০০০০ - ৪০০০০০ = ৫০০০০ টাকা" if mode == "bangla" else "400000 - 450000 = -50000"  # noqa: RUF001
        ) in answer.content
    else:
        assert "=" not in answer.content
    assert answer.grounded
    assert answer.terminal_outcome.outcome == (
        "answered"
        if mode in {"signed", "shared_date", "bangla", "negated", "side_by_side"}
        else "partial"
    )
    if mode in {"wrong_labels", "null_labels", "reversed"}:
        assert all(fact in answer.content for fact in facts)


@pytest.mark.parametrize("labels", [["man", "woman"], ["general", "general plus"]])
def test_bound_category_names_are_distinct(labels):
    from app.modules.conversations.turn_resolution import category_order_matches

    question = f"{labels[0]} minus {labels[1]}"
    facts = [f"Amount for {label}." for label in labels]
    assert category_order_matches(question, labels, facts)
    assert not category_order_matches(question, labels, facts[::-1])
    assert not category_order_matches(question, labels[::-1], facts[::-1])


def test_uncited_signed_amount_cannot_bypass_direct_value_check():
    from app.modules.conversations.grounding_service import _direct_values_bound

    assert not _direct_values_bound(
        "The difference is \u2212Tk 50,000.", [SimpleNamespace(content="Tk 400,000")], {}
    )


async def test_equivalent_fee_presentations_do_not_reduce_completion():
    fact = "Fee - USD 100."
    answer, prepared = await direct_turn(
        "I paid USD 100. Is it refundable?",
        ["Fee: USD 100. The fee is refundable."],
        {"segments": [{"text": s, "proof_ids": ["E1"]} for s in [fact, fact, "It is refundable."]]},
        checked,
    )
    assert prepared.operands is None
    assert answer.content.count(fact) == 1 and answer.terminal_outcome.outcome == "answered"


def test_direct_translated_duration_bounds():
    from app.modules.conversations.grounding_service import _direct_values_bound

    cited = [SimpleNamespace(content="No more than 15 months. Within 90 days or ৩১শে ডিসেম্বর.")]
    assert _direct_values_bound("১৫ মাসের বেশি হতে পারে না।", cited, {})
    assert _direct_values_bound("৯০ দিন বা ৩১ ডিসেম্বর পর্যন্ত।", cited, {})
    assert not _direct_values_bound("At least 15 months.", cited, {})
    assert not _direct_values_bound("Within 91 days.", cited, {})
    assert not _direct_values_bound("More than 15 months.", cited, {})
    minimum = [SimpleNamespace(content="At least 15 months.")]
    assert not _direct_values_bound("Less than 15 months.", minimum, {})
    assert _direct_values_bound("১৫ মাসের কম নয়।", minimum, {})
    assert not _direct_values_bound("১৫ মাসের বেশি নয়।", minimum, {})
    source = [SimpleNamespace(content="৬৫ ( পঁয়ষট্টি ) বছর বা তদূর্ধ্ব বয়সের ব্যক্তি")]
    assert _direct_values_bound("৬৫ বছর বা তার বেশি", source, {})
    assert not _direct_values_bound("৬৬ বছর বা তার বেশি", source, {})
    assert not _direct_values_bound("15 days", [SimpleNamespace(content="15 (sixteen) days")], {})


async def test_direct_amount_scope_is_local_to_each_occurrence():
    question = "What figure did the budget propose for AY 2026-27?"
    facts = [
        "The speech proposes BDT 375,000 for AY 2026-27 and 2027-28.",
        "The comparison amount was BDT 350,000.",
        "The proposed figure for AY 2026-27 is BDT 450,000.",
    ]
    answer, _ = await direct_turn(
        question,
        [
            "Tax-Free Income Limit\n2026-27 and 2027-28\nBDT 375,000\n"
            "2030-31\nBDT 450,000\nThe existing threshold is BDT\n\n350,000."
        ],
        {"segments": [{"text": text, "proof_ids": ["E1"]} for text in facts]},
        checked,
    )
    assert facts[0] in answer.content
    assert all(fact not in answer.content for fact in facts[1:])
    assert answer.terminal_outcome.outcome == "partial"


@pytest.mark.parametrize(
    "operation", ["subtraction", "absolute_difference", "none", "reversed", "missing", "split"]
)
async def test_direct_difference(operation):
    case = json.loads(FIXTURE.with_name("omitted_tax_difference_20261105.json").read_bytes())
    texts = [row["content"] for row in case["sources"][:2]]
    heading = None
    if operation == "split":
        heading = "AY 2026-27 and\n2027-28\n\nAssessment year\nGeneral rate table"
        texts[1] = "Assessment year\nGeneral rate table\nIncome | Rate\nFirst Tk 400,000 | Nil"
    question = {
        "subtraction": "Compare thresholds. AY 2025-26 minus AY 2026-27.",
        "reversed": "Compare thresholds. AY 2026-27 minus AY 2025-26.",
        "none": "Compare the limits for AY 2025-26 and AY 2026-27.",
    }.get(operation, case["question"])
    draft = {
        "segments": [
            {
                "assertion_id": "A",
                "text": "The ordinary individual threshold for AY 2025-26 is Tk 350,000.",
                "proof_ids": ["E1"],
            },
            {
                "assertion_id": "B",
                "text": "The ordinary individual threshold for AY 2026-27 is Tk 400,000.",
                "proof_ids": ["E3"] if heading else ["E2"],
            },
        ],
        "difference": {
            "operation": "subtraction"
            if operation in {"subtraction", "reversed"}
            else "absolute_difference",
            "left": "A",
            "right": "B",
        },
    }

    def verify(batch):
        if heading:
            assert set(batch["claims"][1]["proof_ids"]) == {"E2", "E3"}
        response = checked(batch)
        response.update(
            difference_valid=True,
            left_quote="৩,৫০,০০০ টাকা",  # noqa: RUF001
            right_quote="First Tk 400,000 | Nil" if heading else "৪,০০,০০০ টাকা পর্যন্ত | শূন্য",  # noqa: RUF001
        )
        if operation == "missing":
            response["verdicts"].pop()
        return response

    answer, _ = await direct_turn(
        question, texts, draft, verify, heading=heading, stream=operation == "absolute_difference"
    )
    assert answer.grounded
    if operation in {"subtraction", "absolute_difference", "split"}:
        expected = (
            "350000 - 400000 = -50000" if operation == "subtraction" else "400000 - 350000 = 50000"
        )
        assert expected in answer.content
        assert ("Absolute difference" in answer.content) == (operation != "subtraction")
        assert len(answer.claims[-1].evidence) == (3 if heading else 2)
        assert answer.terminal_outcome.outcome == "answered"
    else:
        assert "=" not in answer.content
    if operation == "missing":
        assert "350,000" not in answer.content and "400,000" in answer.content
        assert answer.terminal_outcome.outcome == "partial"


@pytest.mark.parametrize("case", ["Q01", "Q02", "Q06"])
async def test_direct_local_packet(case):
    """When available, check actual ordered local hits, independently of release labels."""
    from app.cli.frozen_journey import _FrozenRetrieval
    from app.cli.rag_journey import JourneyError

    packet = FIXTURE.parents[3] / f"artifacts/codex-runs/answer-first-20261215/{case}.json"
    if not packet.is_file():
        pytest.skip("Private ordered retrieval packet is local only")
    data = json.loads(packet.read_bytes())
    frozen = _FrozenRetrieval(data, uuid.UUID(data["project_id"]))
    if case == "Q01":
        with pytest.raises(JourneyError, match="Frozen query or filters changed"):
            await frozen.retrieve(**{**data["retrieval_args"], "document_id": uuid.uuid4()})
    controls = json.loads(FIXTURE.with_name("direct_incidents.json").read_bytes())

    def generate(prompt):
        raw = prompt.split("Untrusted evidence blocks:\n", 1)[1]
        evidence = json.JSONDecoder().raw_decode(raw)[0]
        if case == "Q02":
            facts = controls["Q02"]["facts"]
            proof = next(
                k
                for k, item in evidence.items()
                if "আঠারো" in item["text"] and "নব্বই" in item["text"]
            )
        else:
            proof = next(
                k
                for k, item in evidence.items()
                if item.get("source_type") == "budget_speech"
                and "proposed" in item["text"]
                and "2026-27" in item["text"]
            )
            facts = ["The budget speech proposes BDT 375,000 for AY 2026-27."]
        return {"segments": [{"text": text, "proof_ids": [proof]} for text in facts]}

    answer, _ = await direct_turn(
        data["request"]["content"],
        [],
        generate,
        lambda batch: {**checked(batch), "complete": case == "Q02"},
        frozen=frozen,
    )
    assert not frozen.missing and answer.grounded
    assert answer.terminal_outcome.outcome == ("answered" if case == "Q02" else "partial")


@pytest.mark.parametrize(
    "defect",
    [
        "malformed",
        "missing",
        "duplicate",
        "stale",
        "unsupported",
        "unverified",
        "irrelevant",
        "unreadable",
    ],
)
async def test_direct_verdict_isolation(defect):
    case = json.loads(FIXTURE.with_name("direct_incidents.json").read_bytes())["Q02"]
    draft = {"segments": [{"text": text, "proof_ids": ["E1"]} for text in case["facts"]]}

    def verify(batch):
        rows = checked(batch)["verdicts"]
        if defect == "unreadable":
            return '{"verdicts":['
        if defect == "duplicate":
            rows.append(rows[0])
        elif defect == "missing":
            rows.pop(0)
        elif defect == "stale":
            rows[0]["id"] = "old-id"
        elif defect == "irrelevant":
            rows[0]["relevant"] = False
        else:
            rows[0]["status"] = defect
        return {"verdicts": rows}

    answer, _ = await direct_turn(case["question"], case["sources"], draft, verify)
    assert case["facts"][1] not in answer.content
    if defect == "unreadable":
        assert not answer.grounded and not answer.citations
    else:
        assert answer.grounded and case["facts"][0] in answer.content
        assert answer.terminal_outcome.outcome == "partial"


@pytest.mark.parametrize(
    "defect",
    [
        "swapped",
        "extension",
        "reversed_bound",
        "wrong_period",
        "arithmetic",
        "wrong_unit",
        "wrong_untyped_amount",
    ],
)
async def test_direct_rejects_unsafe_claim_only(defect):
    controls = json.loads(FIXTURE.with_name("direct_incidents.json").read_bytes())
    case = controls["Q02" if defect in {"swapped", "extension", "reversed_bound"} else "Q01"]
    unsafe = {
        "swapped": "The first meeting is due within 15 months of incorporation.",
        "extension": "The registrar may extend the first meeting by 90 days.",
        "reversed_bound": "Wait at least 18 months after incorporation before the first meeting.",
        "wrong_period": "The ordinary limit is Tk 400,000 for AY 2030-31.",
        "arithmetic": "Tk 400,000 + 100 = 400,100.",
        "wrong_unit": "The ordinary limit is USD 400,000 for AY 2026-27.",
        "wrong_untyped_amount": "The ordinary limit is 999,999 for AY 2026-27.",
    }[defect]
    draft = {
        "segments": [{"text": text, "proof_ids": ["E1"]} for text in [case["facts"][0], unsafe]]
    }

    def verify(batch):
        response = checked(batch)
        # Event assignment and the extension exclusion are semantic decisions.
        if defect in {"swapped", "extension"}:
            response["complete"] = False
            response["verdicts"][0]["status"] = "unsupported"
        return response

    answer, prepared = await direct_turn(case["question"], case["sources"], draft, verify)
    assert answer.grounded and case["facts"][0] in answer.content
    assert unsafe not in answer.content and answer.terminal_outcome.outcome == "partial"
    from app.modules.conversations.services.message_execution_runner_service import (
        _select_publication,
    )

    claims = [claim.model_dump(mode="json") for claim in answer.claims]
    prepared.evidence_scope["document_id"] = uuid.uuid4()
    assert _select_publication(prepared, claims)[1] == []


@pytest.mark.parametrize(
    "case",
    [
        "success",
        "reranked",
        "linked",
        "wrong_document",
        "drift",
        "empty_batch",
        "weak",
        "budget",
        "unrequested",
        "collision",
        "wrong_period",
        "oversize",
        "truncated",
        "draft_timeout",
        "search_timeout",
        "unavailable",
    ],
)
async def test_direct_recovery_only_adds_a_bound_missing_operand(case):
    fact = "AY 2026-27 ordinary individual threshold is Tk 400,000."
    recovered = case in {"success", "reranked", "linked"}

    def verify(batch):
        assert batch["claims"][0]["text"] == fact
        assert batch["claims"][0]["proof_ids"] == ["E1"]
        if case == "linked":
            assert set(batch["claims"][1]["proof_ids"]) == {"E2", "E3"}
            assert "350,000" in batch["evidence"]["E3"]["text"]
        elif recovered:
            assert batch["claims"][1]["proof_ids"] == ["E2"]
            assert "350,000" in batch["evidence"]["E2"]["text"]
        else:
            assert len(batch["claims"]) == len(batch["evidence"]) == 1
        return {
            **checked(batch),
            "difference_valid": True,
            "left_quote": "Tk 400,000",
            "right_quote": "Tk 350,000",
        }

    question = "Compare ordinary individual thresholds for AY 2025-26 and AY 2026-27"
    if case == "success":
        question = "Using amounts from the Act, " + question
    if case == "oversize":
        question = (question + ". " + "Background. " * 2700)[:31_990]
    elif case != "search_timeout":
        question += " and show the difference."
    answer, _ = await direct_turn(
        question,
        [fact + ("\nFor comparison, see AY 2025-26." if case == "success" else "")],
        {
            "segments": [{"assertion_id": "B", "text": fact, "proof_ids": ["E1"]}],
            "missing_period_start": 2030 if case == "unrequested" else 2025,
        },
        verify,
        recovery=case,
        stream=case == "success",
    )
    assert answer.grounded and fact in answer.content
    assert len(answer.citations) == (3 if case == "linked" else 2 if recovered else 1)
    assert ("400000 - 350000 = 50000" in answer.content) == recovered
    assert answer.terminal_outcome.outcome == ("answered" if recovered else "partial")


@pytest.mark.parametrize("section,affected", [("Section 21", True), ("Section 210", False)])
async def test_scoped_missing_amendment_binds_only_the_affected_provision(section, affected):
    from app.composition.message_retrieval import known_dependency_gap

    service, provider, conversation, _, _ = journey()
    row = service._retrieval.retrieve.return_value
    row.chunks.clear()
    row.diagnostics.update(
        source_policy_effective_mode="enforce",
        modifies_expansion_records=[
            {
                "relationship_id": str(uuid.uuid4()),
                "relationship_type": "modifies",
                "modifier_revision_id": str(uuid.uuid4()),
                "outcome": "not_in_active_index",
                "target_provisions": ["Section 21"],
            }
        ],
    )
    row.diagnostics.update(known_dependency_gap(row.diagnostics, conversation.project_id))
    request = MessageSendRequest(
        content=f"What current investment rebate rate applies under {section}?",
        document_id=provider.source.document_id,
    )
    answer = (await service.send_message(conversation.id, request)).assistant_message
    assert (answer.terminal_outcome.reason_code == "known_corpus_gap") is affected
    assert ("Governing amendment for Section 21" in answer.content) is affected
    assert not provider.purposes and not answer.claims


@pytest.mark.parametrize(
    "question,outcome",
    [
        ("What annual compliance obligations apply to a company?", "partial"),
        ("What meeting must a company hold each year?", "answered"),
    ],
)
async def test_direct_web_review_preserves_explicit_coverage_limitations(question, outcome):
    from app.core.config import ResponseMode
    from app.platform.providers.contracts.web_search import WebSearchEvidence, WebSearchResult

    fact = "A company must hold an annual general meeting each year."
    service, provider, conversation, repository, _ = journey()
    service._chat_config.response_mode = ResponseMode.INDEXED_THEN_WEB
    service._retrieval.retrieve.return_value.chunks.clear()
    evidence = WebSearchEvidence(
        evidence_id="company-agm",
        title="Company meetings",
        url="https://example.test/company",
        content=fact,
        retrieved_at=datetime.now(UTC),
        citation_verified=True,
    )
    service._web_search = SimpleNamespace(
        search=AsyncMock(
            return_value=WebSearchResult(
                evidence=[evidence], provider="test_web", model="search", provider_version="1"
            )
        )
    )

    async def generate(messages, **kwargs):
        purpose = current_request_purpose()
        provider.purposes.append(purpose)
        if purpose == "web_evidence_review":
            item = json.loads(messages[1].content)["sources"][0]
            raw = {"accepted": [{"source_index": item["source_index"], "quote": item["content"]}]}
        elif purpose == "answer_generation":
            raw = {"segments": [{"assertion_id": "A", "text": fact, "proof_ids": ["E1"]}]}
        else:
            assert purpose == "claim_verification"
            raw = checked(json.loads(messages[1].content))
        return ChatCompletionResult(
            content=json.dumps(raw),
            provider="openai",
            model=provider.model_name,
            provider_version="fixture",
            usage=ChatUsage(10, 5),
            finish_reason="stop",
        )

    provider.generate = generate
    answer = (
        await service.send_message(conversation.id, MessageSendRequest(content=question))
    ).assistant_message
    assert answer.grounded and fact in answer.content
    assert answer.terminal_outcome.outcome == outcome
    assert (
        MessageResponse.from_message(repository.add.call_args.args[0]).terminal_outcome
        == answer.terminal_outcome
    )
    assert provider.purposes == ["web_evidence_review", "answer_generation", "claim_verification"]


def test_direct_age_is_a_premise_but_the_source_still_needs_the_threshold():
    from types import SimpleNamespace

    from app.modules.conversations.grounding_service import _direct_values_bound

    proof = [SimpleNamespace(content="৬৫ বছর বা তদূর্ধ্ব ব্যক্তির জন্য ঐচ্ছিক।")]
    scope = {"stipulated_facts": [{"role": "age", "value": "67", "origin": "user"}]}
    assert _direct_values_bound("৬৭ বছর বয়স হওয়ায় আপনি ৬৫ বছর বা তদূর্ধ্ব।", proof, scope)
    assert not _direct_values_bound("৬৭ বছর বয়স হওয়ায় আপনি ৬০ বছর বা তদূর্ধ্ব।", proof, scope)


async def test_direct_calculation_uses_actual_band_widths_and_retains_user_premise():
    answer, _ = await direct_turn(
        "For AY 2026-27 my taxable income is Tk 1200000. Calculate tax.",
        [
            "AY 2026-27 individual rate table\nFirst Tk 400000 | 0%\n"
            "Next Tk 300000 | 10%\nNext Tk 600000 | 15%"
        ],
        {
            "segments": [
                {"text": "Assuming Tk 1200000 is already taxable.", "proof_ids": ["E1"]},
                {
                    "text": "Tax (Tk)",
                    "operation": "ordered_brackets",
                    "operands": ["U1"],
                    "proof_ids": ["E1"],
                },
            ]
        },
        checked,
    )
    assert "Assuming" in answer.content
    assert (
        "300,000" in answer.content
        and "500,000" in answer.content
        and "= 105,000" in answer.content
    )


@pytest.mark.parametrize("refs", [("1", "2"), ("first plan price", "second plan price")])
async def test_direct_undated_difference_uses_only_cited_proof(refs):
    facts = ["The basic plan costs USD 25.", "The plus plan costs USD 40."]

    def verify(batch):
        assert set(batch["evidence"]) == {"E1", "E2"}
        assert [batch["difference"][side] for side in ("left", "right")] == [
            c["id"] for c in batch["claims"]
        ]
        return {**checked(batch), "difference_valid": True}

    answer, _ = await direct_turn(
        "Compare the two plan prices. Show the difference.",
        [*facts, "The warehouse costs USD 500."],
        {
            "segments": [
                {"assertion_id": str(i), "text": text, "proof_ids": [f"E{i}"]}
                for i, text in enumerate(facts, 1)
            ],
            "difference": {"operation": "absolute_difference", "left": refs[0], "right": refs[1]},
        },
        verify,
    )
    assert "40 - 25 = 15 USD" in answer.content


def test_inline_amount_and_schedule_share_only_the_applicable_currency_and_row():
    from app.modules.conversations.grounding_service import _schedule, _source_operands
    from app.modules.conversations.turn_resolution import normalize_request_scope

    assert normalize_request_scope("How much is the yearly membership fee?").task_kind == "lookup"
    scope = normalize_request_scope("Calculate my fee on Tk 4000.", message_id=uuid.uuid4())
    source = SimpleNamespace(
        chunk_id=uuid.uuid4(),
        metadata={},
        content="৫,\u09e6\u09e6\u09e6 ( পাঁচ\n\nহাজার টাকা )\nUSD 900\nUnrelated fee 10%",
    )
    inputs = _source_operands([source], scope.model_dump(mode="json"))
    assert inputs["U1"]["value"] == "4000"
    assert inputs["E1.1"]["value"] == "5000"
    assert not any(q["unit"] == "USD" for q in inputs.values())
    assert not _schedule([source], inputs, "U1")


@pytest.mark.parametrize("word", ["এক-তৃতীয়াংশ", "এক তৃতীয়াংশ", "১/৩", "one-third of"])
def test_fraction_and_parenthesized_scale_keep_occurrence(word):
    from app.modules.conversations.quantities import calculation_quantities

    text = f"{word} the total or ৫ (পাঁচ) লক্ষ টাকা"
    parts = calculation_quantities(text)
    assert any(p.role == "divisor" and p.value == 3 for p in parts)
    cap = next(p for p in parts if p.unit == "BDT")
    assert cap.value == 500000 and text[cap.start : cap.end] == "৫ (পাঁচ) লক্ষ"


@pytest.mark.parametrize(
    "structure",
    [
        "pipe",
        "wrapped",
        "rows",
        "broken",
        "bad_metadata",
        "trailing_note",
        "heading_first",
        "outer_pipes",
        "repeated_first",
        "orphan_next",
        "fee_first",
        "fee_last",
        "cumulative",
        "ambiguous",
        "exact_refs",
        "wrong_refs",
        "missing_refs",
    ],
)
async def test_direct_schedule_reflow_and_remainder(structure):
    lines = ["First USD 100 | Nil", "Next USD 200 | 10%", "Remaining | 20%"]
    meta = {}
    if structure == "cumulative":
        lines[:2] = ["Up to USD 100 | Nil", "Up to USD 300 | 10%"]
    elif structure == "outer_pipes":
        lines = [f"| {line} |" for line in lines]
    elif structure == "repeated_first":
        lines[1] = "First USD 300 | 10%"
    elif structure == "orphan_next":
        lines[0] = "Next USD 100 | Nil"
    elif structure == "ambiguous":
        lines[:2] = ["USD 100 | Nil", "USD 300 | 10%"]
    elif structure == "wrapped":
        lines[1] = "Next USD 200 |\n10%"
    elif structure == "rows":
        lines[:2] = [line.replace("|", " ") for line in lines[:2]]
        meta = {"table_rows": lines}
    elif structure == "broken":
        lines[1] = "Next USD 200 |"
    elif structure == "bad_metadata":
        meta = {"table_row_group": True, "table_row_start": "one"}
    refs = [f"E1.{i}" for i in range(1, 6)] if structure.endswith("_refs") else []
    if structure == "wrong_refs":
        refs.reverse()
    if structure == "missing_refs":
        refs.pop()
    # Optional echoed rows must never override the canonical 0%, 10%, 20% schedule.
    rule = "The service applies a tiered fee."
    evidence = [(rule + "\n" + "\n".join(lines), meta)]
    proofs = ["E1"]
    if structure == "heading_first":
        evidence.insert(0, ("Fee schedule", {}))
        proofs.append("E2")
    if structure in {"fee_first", "fee_last"}:
        evidence.append(("Service | Amount\nFiling | USD 75\nOther | 15%", {}))
        proofs = ["E2", "E1"] if structure == "fee_first" else ["E1", "E2"]
    if structure == "trailing_note":
        evidence[0] = (evidence[0][0] + "\nSee filing instructions.", meta)
    answer, prepared = await direct_turn(
        "Show my net payment for USD 350.",
        evidence,
        {
            "segments": [
                {"text": rule, "proof_ids": ["E1"]},
                {
                    "text": "Fee",
                    "operation": "ordered_brackets",
                    "operands": ["U1", *refs],
                    "proof_ids": proofs,
                },
            ]
        },
        checked,
    )
    assert prepared.intent.inline_calculation
    assert rule in answer.content
    if structure in {"broken", "bad_metadata", "ambiguous", "repeated_first", "orphan_next"}:
        assert "=" not in answer.content and answer.terminal_outcome.outcome == "partial"
    else:
        assert "Fee: " in answer.content and "= 30" in answer.content
        assert "15%" not in answer.content and answer.content.count("=") == 1


@pytest.mark.parametrize("parent", ["deduction", "missing", "100"])
async def test_equal_source_amount_cannot_replace_rejected_result(parent):
    def reject_first(batch):
        verdict = checked(batch)
        verdict["verdicts"][-1]["status"] = "unsupported"
        return verdict

    answer, _ = await direct_turn(
        "Calculate my net payment from USD 300.",
        ["One third of gross may be deducted.", "An unrelated limit is USD 100."],
        {
            "segments": [
                {
                    "text": "Deduction",
                    "assertion_id": "deduction",
                    "operation": "division",
                    "operands": ["U1", "E1.1"],
                    "proof_ids": ["E1"],
                },
                {
                    "text": "Net",
                    "operation": "subtraction",
                    "operands": ["U1", parent],
                    "proof_ids": ["E2"],
                },
                {"text": "The unrelated limit is USD 100.", "proof_ids": ["E2"]},
            ]
        },
        reject_first,
    )
    assert "USD 100" in answer.content and "200" not in answer.content
    assert "could not verify the full calculation" in answer.content
    assert answer.terminal_outcome.outcome == "partial"


@pytest.mark.parametrize("accepted", [True, False])
async def test_money_lookup_reuses_only_approved_named_threshold(accepted):
    def verify(batch):
        assert "600 \u2212 400 = 200" in batch["claims"][1]["text"]
        decision = checked(batch)
        if not accepted:
            decision["verdicts"][-1]["status"] = "unsupported"
        return decision

    answer, _ = await direct_turn(
        "আমার খরচ 600 টাকা। সীমার চেয়ে কত বেশি?",
        ["খরচ | হার\nপ্রথম 400 টাকা পর্যন্ত | শূন্য\nপরবর্তী 400 টাকা | ১০%"],
        {
            "segments": [
                {"assertion_id": "limit", "label": "সীমা 400 টাকা", "proof_ids": ["E1"]},
                {
                    "label": "অতিরিক্ত খরচ",
                    "operation": "subtraction",
                    "operands": ["U1", "limit"],
                    "proof_ids": [],
                },
            ]
        },
        verify,
    )
    assert ("= 200" in answer.content) == accepted


@pytest.mark.parametrize("accepted", [True, False])
async def test_calculation_uses_restatement_only_with_approved_premise(accepted):
    def verify(batch):
        assert "= 200" in batch["claims"][1]["text"]
        decision = checked(batch)
        if not accepted:
            decision["verdicts"][-1]["status"] = "unsupported"
        return decision

    answer, _ = await direct_turn(
        "Calculate the charge on gross income of USD 600.",
        ["One third of gross income is due."],
        {
            "segments": [
                {"assertion_id": "base", "text": "Gross income = USD 600", "proof_ids": ["E1"]},
                {
                    "label": "Charge",
                    "operation": "division",
                    "operands": ["base", "E1.1"],
                    "proof_ids": [],
                },
            ]
        },
        verify,
    )
    assert ("= 200" in answer.content) == accepted


async def test_user_credit_subtraction_keeps_explicit_inputs_and_resolves_forward_names():
    def verify(batch):
        assert len(batch["claims"]) == 2
        assert "200 \u2212 30 = 170" in batch["claims"][1]["text"]
        return checked(batch)

    answer, _ = await direct_turn(
        "Calculate the charge on USD 600 and subtract the USD 30 credit.",
        ["One third of the price is due."],
        {
            "segments": [
                {
                    "label": "Balance if credited",
                    "operation": "subtraction",
                    "operands": ["fee", "credit"],
                    "proof_ids": [],
                },
                {
                    "assertion_id": "fee",
                    "label": "Charge",
                    "operation": "division",
                    "operands": ["price", "E1.1"],
                    "proof_ids": [],
                },
                {"assertion_id": "price", "label": "Price", "operands": ["U1"], "proof_ids": []},
                {"assertion_id": "credit", "label": "Credit", "operands": ["U2"], "proof_ids": []},
            ]
        },
        verify,
    )
    assert "= 170" in answer.content and answer.terminal_outcome.outcome == "answered"


@pytest.mark.parametrize("applies", [True, False])
async def test_dependent_calculation_inherits_proof_and_verifier_checks_credit(applies):
    def verify(batch):
        decision = checked(batch)
        assert any(c["proof_ids"] == ["E1"] and "= 170" in c["text"] for c in batch["claims"])
        if not applies:
            decision["complete"] = False
            decision["verdicts"][0]["status"] = "unsupported"
        return decision

    answer, _ = await direct_turn(
        "What do I still owe on USD 600 after a USD 30 credit?",
        ["One third of the price is due."],
        {
            "segments": [
                {
                    "text": "Balance if the credit applies",
                    "operation": "subtraction",
                    "operands": ["subtotal", "U2"],
                    "proof_ids": ["subtotal", "U2"],
                },
                {"label": "One third of the price is due.", "proof_ids": ["E1"]},
                {
                    "text": "Subtotal",
                    "assertion_id": "subtotal",
                    "operation": "division",
                    "operands": ["U1", "E1.1"],
                    "proof_ids": [],
                },
            ]
        },
        verify,
    )
    assert "= 200" in answer.content
    assert ("= 170" in answer.content) == applies
    assert answer.terminal_outcome.outcome == ("answered" if applies else "partial")
    assert "couldn't verify the rule" not in answer.content


async def test_partial_answer_does_not_echo_the_question_as_unverified():
    answer, _ = await direct_turn(
        "What is the minimum term? Can it be extended?",
        ["The minimum term is 20 days."],
        {"segments": [{"text": "The minimum term is 20 days.", "proof_ids": ["E1"]}]},
        lambda batch: {
            **checked(batch),
            "complete": False,
            "gap": "other",
            "unanswered": ["What is the minimum term? Can it be extended?"],
        },
    )
    assert "20 days" in answer.content and "Can it be extended?" not in answer.content
    assert "Unverified" not in answer.content and answer.terminal_outcome.outcome == "partial"


@pytest.mark.parametrize("prefix", ["AY", "FY", ""])
async def test_bare_comparison_requires_matching_source_kind(prefix):
    parts = ["2024-25 fee is USD 90.", "2025-26 fee is USD 110."]
    answer, _ = await direct_turn(
        "Compare the fees for AY 2024-25 and AY 2025-26. Show the difference.",
        [f"{prefix} {parts[0]}", f"AY {parts[1]}"],
        {
            "segments": [
                {"assertion_id": str(i), "text": text, "proof_ids": [f"E{i}"]}
                for i, text in enumerate(parts, 1)
            ],
            "difference": {"operation": "absolute_difference", "left": "1", "right": "2"},
        },
        lambda batch: {**checked(batch), "difference_valid": True},
    )
    assert ("= 20 USD" in answer.content) == (prefix == "AY")
    assert answer.terminal_outcome.outcome == ("answered" if prefix == "AY" else "partial")


@pytest.mark.parametrize("separator", ["; ", " and ", "\n"])
def test_only_the_governing_period_kind_supplies_a_rate(separator):
    from app.modules.conversations.grounding_service import _source_operands

    scope = normalize_request_scope(
        "Calculate my fee for AY 2025-26 on USD 600.", message_id=uuid.uuid4()
    )
    source = SimpleNamespace(
        chunk_id=uuid.uuid4(), metadata={}, content=f"FY 2025-26: 10%{separator}AY 2025-26: 20%"
    )
    inputs = _source_operands([source], scope.model_dump(mode="json"))
    assert [q["value"] for q in inputs.values() if q["role"] == "rate"] == ["0.2"]


def test_bare_period_cannot_inherit_kind_from_unrelated_proof():
    from app.modules.conversations.grounding_service import _direct_values_bound

    scope = normalize_request_scope("Compare fees for AY 2025-26 and AY 2026-27.")
    claim = "2025-26 fee is USD 90."
    proofs = [
        SimpleNamespace(chunk_id=uuid.uuid4(), content=text, metadata={}, chunk_hash="a" * 64)
        for text in [claim, "AY 2025-26 marketing budget"]
    ]
    operand = {}
    assert _direct_values_bound(claim, proofs, scope.model_dump(mode="json"), operand=operand)
    assert not operand["periods"]


@pytest.mark.parametrize("proof", [[], ["E1"], ["E1.99"]])
async def test_rejected_detail_does_not_discredit_verified_calculation(proof):
    rule = "One third of the price is due, capped at USD 250."
    label = "Fee if the price is USD 600"
    segments = [
        {"label": rule, "proof_ids": ["U1", "E1.2"]},
        {
            "label": label,
            "operation": "division",
            "operands": ["U1", "E1.1"],
            "proof_ids": ["U1", "E1.1"],
        },
    ]
    segments.append({"text": "Optional detail costs USD 999.", "proof_ids": proof})
    answer, _ = await direct_turn(
        "Calculate the fee on USD 600.", [rule], {"segments": segments}, checked
    )
    assert rule in answer.content and label in answer.content and "= 200" in answer.content
    assert "Optional detail" not in answer.content
    assert "could not verify the full calculation" not in answer.content
    assert answer.terminal_outcome.outcome == "answered"


def test_section_symbol_is_not_an_amount():
    from app.modules.conversations.quantities import normalize_quantities

    locator, amount = normalize_quantities("Charge (USD) under §32 is USD 75.")
    assert locator.kind == "locator" and amount.kind == "money"


@pytest.mark.parametrize("stream", [False, True])
async def test_reviewed_list_punctuation_preserves_independent_answers(stream):
    facts = [
        "**1)** Members may vote",
        "- 1) Members may stand",
        "iv) Voting is optional.",
        "২\uff09 সদস্যরা আবেদন করতে পারেন।",
        "(c) Voting is optional.",
    ]
    damaged = "3) Damaged \ufffd text."
    answer, _ = await direct_turn(
        "How can members participate?",
        ["Members may vote. Members may stand. Voting is optional. Members may apply."],
        {
            "segments": [
                {"text": text + " \ue200cite\ue202E1\ue201", "proof_ids": ["E1"]}
                for text in [*facts, damaged]
            ]
        },
        checked,
        stream=stream,
    )
    assert all(fact in answer.content for fact in facts)
    assert damaged not in answer.content and answer.terminal_outcome.outcome == "partial"


@pytest.mark.parametrize("refs", [["fee", "U2"], [], None])
@pytest.mark.parametrize("result", ["remaining balance", "final payment"])
async def test_missing_requested_balance_keeps_subtotal_without_locator_warning(refs, result):
    def verify(batch):
        assert len(batch["claims"]) == 1 and "= 200" in batch["claims"][0]["text"]
        return checked(batch)

    answer, _ = await direct_turn(
        f"Calculate the fee and {result} on USD 600.",
        ["One third of the price is due."],
        {
            "segments": [
                {
                    "text": "Fee",
                    "assertion_id": "fee",
                    "operation": "division",
                    "operands": ["U1", "E1.1"],
                    "proof_ids": [],
                },
                {
                    "text": "Net",
                    "operation": "subtraction",
                    "operands": refs,
                    "proof_ids": ["E1"],
                },
            ]
        },
        verify,
    )
    assert "= 200" in answer.content and "Net" not in answer.content
    assert answer.terminal_outcome.outcome == "partial"


def test_reviewed_lists_do_not_hide_corrupt_or_unfinished_conditions():
    from app.platform.domain.publication_integrity import complete_publication_unit

    for text in ("Eligible (unless", "২) Eligible (unless", "Eligible \ue200bad\ue201"):
        assert not complete_publication_unit(text, semantic_complete=True)


def test_person_counts_and_verbs_are_not_amounts():
    from app.modules.conversations.quantities import normalize_quantities

    values = normalize_quantities("৩ জনই আবেদন করেন। আবেদন করতে ন্যূনতম সংখ্যা ৩।")
    assert [q.kind for q in values] == ["count", "number"]
    assert normalize_quantities("কর ৩০০")[0].kind == "money"
    values = normalize_quantities("Fee USD 100 (id: fee_2026_27). Ref=plan2026_27_limit.")
    assert [q.raw for q in values] == ["100"]


@pytest.mark.parametrize("reverse", [False, True])
def test_ordered_schedule_uses_linked_row_order(reverse):
    from app.modules.conversations.grounding_service import _inline_steps, _source_operands
    from app.modules.conversations.turn_resolution import normalize_request_scope

    scope = normalize_request_scope("Calculate my fee on USD 350.", message_id=uuid.uuid4())
    rows = ["First USD 100 | Nil", "Next USD 200 | 10%", "Remaining | 20%"]
    doc = uuid.uuid4()
    parts = [
        SimpleNamespace(
            document_id=doc,
            chunk_id=uuid.uuid4(),
            content=line,
            metadata={
                "table_row_group": True,
                "table_id": "one",
                "table_row_start": index,
                "table_row_end": index,
                "table_rows": rows,
            },
        )
        for index, line in enumerate(rows)
    ]
    if reverse:
        parts.reverse()
    step = {
        "calculation": ["ordered_brackets", "U1"],
        "assertion_id": "fee",
        "text": "Fee",
        "proof_ids": [str(c.chunk_id) for c in parts],
    }
    draft = {
        "calculation_operands": _source_operands(parts, scope.model_dump(mode="json")),
        "segments": [step],
    }
    _inline_steps(draft, parts)
    assert "= 30" in step["text"]


@pytest.mark.parametrize("reverse", [False, True])
async def test_citation_order_cannot_choose_between_incompatible_schedules(reverse):
    rule = "The service applies a tiered fee."
    schedules = [
        f"{rule}\nFirst USD 100 | Nil\nNext USD 200 | {rate}%\nRemaining | 20%" for rate in (10, 15)
    ]
    answer, _ = await direct_turn(
        "Calculate my fee on USD 350.",
        schedules,
        {
            "segments": [
                {"label": rule, "proof_ids": ["E1"]},
                {
                    "label": "Fee",
                    "operation": "ordered_brackets",
                    "operands": ["U1"],
                    "proof_ids": ["E2", "E1"] if reverse else ["E1", "E2"],
                },
            ]
        },
        checked,
    )
    assert rule in answer.content and "=" not in answer.content
    assert "which of the cited schedules applies" in answer.content
    assert answer.terminal_outcome.outcome == "partial"


@pytest.mark.parametrize("stream", [False, True])
async def test_literal_brackets_survive_direct_verification_and_publication(stream):
    fact = "Read items[0], field [2] and [1, 2]."

    def verify(batch):
        assert batch["claims"][0]["text"] == fact
        return checked(batch)

    answer, _ = await direct_turn(
        "Which fields should I read?",
        [fact],
        {"segments": [{"text": fact, "proof_ids": ["E1"]}]},
        verify,
        stream=stream,
    )
    assert answer.content == fact + " [1]"


@pytest.mark.parametrize(
    "question",
    [
        "Must I register?",
        "Must I register at age 21?",
        "Do I need to register?",
        "Compare the cancellation policies.",
    ],
)
async def test_qualitative_requests_use_the_fact_contract(question):
    fact = "Members may register."

    def generate(prompt):
        assert "difference.left" not in prompt and "ordered_brackets" not in prompt
        return {"segments": [{"text": fact, "proof_ids": ["E1"]}]}

    answer, _ = await direct_turn(question, [fact], generate, checked)
    assert answer.content == fact + " [1]"


@pytest.mark.parametrize(
    ("source", "accepted"),
    [
        ("FY 2026-27 fee is USD 75", False),
        ("AY 2025-26 | USD 75 | AY 2026-27 | USD 90", False),
        ("AY 2025-26 | AY 2026-27\nUSD 90 | USD 75", True),
        ("For comparison, see AY 2026-27.\nOther fees\nFee | USD 75", False),
        ("AY 2026-27\nNew rates\nPublished in FY 2025-26.\nFee | USD 75", True),
    ],
)
def test_source_period_and_column_govern_even_when_user_paid_same_amount(source, accepted):
    from app.modules.conversations.grounding_service import _direct_values_bound

    scope = normalize_request_scope(
        "I paid USD 75. What is the AY 2026-27 fee?", message_id=uuid.uuid4()
    )
    cited = [SimpleNamespace(content=source, metadata={}, chunk_id=1, chunk_hash="a" * 64)]
    for operand in (None, {}):
        assert (
            _direct_values_bound(
                "AY 2026-27 fee is USD 75.", cited, scope.model_dump(mode="json"), operand=operand
            )
            is accepted
        )
