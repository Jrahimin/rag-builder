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

from app.core.config import ChatConfig, LLMBackend, LLMConfig, RetrievalConfig
from app.models.conversation import Conversation
from app.modules.conversations.answer_draft import DirectDraft, parse_direct_draft
from app.modules.conversations.citation_snapshots import proof_preview
from app.modules.conversations.ports import ContextChunk, ContextRetrievalResult
from app.modules.conversations.schemas.message import MessageResponse, MessageSendRequest
from app.modules.conversations.services.chat_service import ChatService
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
                allowed = {row["answerable_scope"] for row in self.review()[1]["checks"]}
                content = json.dumps(
                    {
                        "verdicts": [
                            {
                                "id": row["id"],
                                "status": "supported" if row["text"] in allowed else "unsupported",
                                "reason": None if row["text"] in allowed else "not_in_excerpts",
                                "labels": None,
                            }
                            for row in assertions["items"]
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
            if output_contract and output_contract.name == "direct_answer_v3":
                schema = output_contract.schema
                assert {"parts", "details", "steps"} <= set(schema["required"])
                raw = json.loads(content)
                content = json.dumps(
                    {
                        "parts": [
                            {
                                "ask": f"part {i}",
                                "segments": [{"text": row["text"], "proof_ids": ["E1"]}],
                                "gap": None,
                            }
                            for i, row in enumerate(raw["segments"])
                        ],
                        "details": [],
                        "steps": [],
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


def test_task_stipulation_and_eligibility_are_distinct():
    lookup = normalize_request_scope("What must a specified person deduct on office rent?")
    personal = normalize_request_scope("Do I qualify as a specified person for office rent?")
    assert lookup.task_kind == "lookup" and lookup.stipulated_facts
    assert personal.task_kind == "eligibility" and not personal.stipulated_facts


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
    contract = DirectDraft.contract()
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
            output_contract=DirectDraft.contract(),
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
        reason="recovery_deadline_exceeded",
        supported_claims=0,
        partial=False,
        missing_inputs=[],
        diagnostics={"failure_stage": phase},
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


def test_direct_failure_classes_and_governing_preview():
    def env(segments):
        part = {"ask": "p", "segments": segments, "gap": None}
        return json.dumps({"parts": [part], "details": [], "steps": []})

    for content, finish, reason in [
        (env([]), "stop", "draft_empty"),
        (env([{"text": "Missing", "proof_ids": []}]), "stop", "draft_segments_invalid"),
        (env([{}]), "stop", "draft_segments_invalid"),
        ('{"segments":[]}', "stop", "draft_envelope_invalid"),
        ('{"parts":["flat v2 part"],"segments":[]}', "stop", "draft_envelope_invalid"),
        ('{"parts":', "stop", "draft_envelope_invalid"),
        (env([]), "length", "draft_truncated"),
    ]:
        assert parse_direct_draft(content, [], finish_reason=finish)[1]["reason"] == reason
    _, draft = parse_direct_draft(
        env([{"text": "A supported rule. [E1; E2]", "proof_ids": ["E1"]}]),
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


def test_public_draft_diagnostics_keep_the_direct_completion_counters_only():
    from app.modules.conversations.answer_draft import public_draft_diagnostics

    public = public_draft_diagnostics(
        {
            "unsupported_step_dependents": 2,
            "dropped_parts": [1, True, "x", 3],
            "segments": [{"text": "private"}],
        }
    )
    assert public["unsupported_step_dependents"] == 2 and public["dropped_parts"] == [1, 3]
    assert "segments" not in public
    assert "dropped_parts" not in public_draft_diagnostics({"dropped_parts": "bad"})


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


async def direct_turn(question, chunks, draft, verify, *, heading=None, stream=False, frozen=None):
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

    async def generate(messages, *, output_contract, **kwargs):
        purpose = current_request_purpose()
        provider.purposes.append(purpose)
        if purpose == "answer_generation":
            assert output_contract.name == "direct_answer_v3"
            assert "Approved calculation operand" not in messages[0].content
            response = as_v3(draft(messages[0].content) if callable(draft) else draft)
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
            finish_reason="stop",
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
    assert service._retrieval.retrieve.await_count == 1
    prepared = service._runner._active_prepared
    assert not prepared.requirements.requirements and not prepared.retrieval_diagnostics.get(
        "knowledge_repair"
    )
    assert not any(c.metadata.get("reviewed_proof") for c in prepared.selected)
    if answer.grounded:
        assert service._runner._verified_checkpoint.restore().content == answer.content
    return answer, prepared


def as_v3(draft):
    """Test shorthand: fact lists and flat part-indexed drafts become nested v3 parts."""
    if not isinstance(draft, dict) or (draft.get("parts") and isinstance(draft["parts"][0], dict)):
        return draft
    rows = draft.get("segments") or []
    assert not any(row.get("operation") for row in rows), "write calculations as v3 steps"
    if "parts" not in draft:
        # Each distinct fact answers its own requested part.
        asks = list(dict.fromkeys(str(row.get("text", "")) for row in rows))
        rows = [{**row, "part": asks.index(str(row.get("text", "")))} for row in rows]
        asks = [f"part {i}" for i in range(len(asks))] or ["answer"]
    else:
        asks = draft["parts"]
    gaps = {g["part"]: g["text"] for g in draft.get("gaps", ()) if g.get("part") is not None}

    def segment(row):
        return {"text": row.get("text", ""), "proof_ids": row.get("proof_ids", [])}

    return {
        "parts": [
            {
                "ask": ask,
                "segments": [segment(r) for r in rows if r.get("part") == i],
                "gap": gaps.get(i),
            }
            for i, ask in enumerate(asks)
        ],
        "details": [segment(r) for r in rows if r.get("part") is None],
        "steps": draft.get("steps", []),
    }


def checked(batch):
    return {
        "verdicts": [
            {"id": item["id"], "status": "supported", "reason": None, "labels": None}
            for item in reversed(batch["items"])
        ],
    }


@pytest.mark.parametrize("supported", [True, False])
async def test_direct_guidance_can_fail_without_losing_the_rule(supported):
    rule = "Membership cards identify members."
    guidance = "Members may borrow equipment."

    def verify(batch):
        assert [claim["text"] for claim in batch["items"]] == [rule, guidance]
        result = checked(batch)
        if not supported:
            result["verdicts"][0].update(status="unsupported", reason="not_in_excerpts")
        return result

    answer, _ = await direct_turn(
        "Can I borrow equipment with a membership card?",
        [rule, guidance if supported else "Loan rules continue on the next page."],
        {
            "parts": ["borrow with a membership card"],
            "segments": [
                {"text": rule, "part": 0, "proof_ids": ["E1"]},
                {"text": guidance, "part": 0, "proof_ids": ["E2"]},
            ],
            "steps": [],
            "gaps": [],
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
        "parts": ["the asked figure"]
        + (["AY 2025\u201326 limit and difference"] if case == "Q06" else []),
        "segments": [{"text": fact, "part": 0, "proof_ids": ["E1"]} for fact in control["facts"]],
        "steps": [],
        "gaps": [{"part": 1, "text": "private-invalid"}] if case == "Q06" else [],
    }
    if case == "Q01":
        control["sources"][-1] = (
            control["sources"][-1],
            {
                "table_context_status": "context_exceeds_budget",
            },
        )
        draft["segments"].append({"text": "private-invalid", "part": 0, "proof_ids": ["E404"]})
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


@pytest.mark.parametrize("relevant", [False, True])
async def test_direct_complete_reflects_rejected_relevant_answer(relevant):
    fact = "The interval is not more than 15 months."

    def verify(batch):
        response = checked(batch)
        response["verdicts"][0].update(status="unsupported", reason="not_in_excerpts")
        return response

    answer, _ = await direct_turn(
        "What is the maximum interval?" + (" What colour is the cover?" if relevant else ""),
        ["The interval is no more than 15 months. The cover is blue."],
        {
            "parts": ["maximum interval", *(["cover colour"] if relevant else [])],
            "segments": [
                {"text": fact, "part": 0, "proof_ids": ["E1"]},
                {
                    "text": "The cover is blue.",
                    "part": 1 if relevant else None,
                    "proof_ids": ["E1"],
                },
            ],
            "steps": [],
            "gaps": [],
        },
        verify,
    )
    assert answer.content.startswith(fact + " [1]") and "blue" not in answer.content
    assert answer.terminal_outcome.outcome == ("partial" if relevant else "answered")


async def test_direct_unanswered_request_preserves_independent_fact():
    fact = "The interval is not more than 15 months."
    for gaps in ([], [{"part": 0, "text": "private gap prose"}]):
        answer, _ = await direct_turn(
            "When is the first meeting? What is the maximum interval?",
            [fact],
            {
                "parts": ["first meeting", "maximum interval"],
                "segments": [{"text": fact, "part": 1, "proof_ids": ["E1"]}],
                "steps": [],
                "gaps": gaps,
            },
            checked,
        )
        assert answer.content.startswith(fact + " [1]")
        assert "first meeting" in answer.content and "private gap prose" not in answer.content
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
        return {
            "parts": ["asked figure", *([] if case == "Q02" else ["enacted figure"])],
            "segments": [{"text": text, "part": 0, "proof_ids": [proof]} for text in facts],
            "steps": [],
            "gaps": [] if case == "Q02" else [{"part": 1, "text": "Only proposed."}],
        }

    answer, _ = await direct_turn(
        data["request"]["content"],
        [],
        generate,
        checked,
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
    ],
)
async def test_direct_rejects_unsafe_claim_only(defect):
    controls = json.loads(FIXTURE.with_name("direct_incidents.json").read_bytes())
    case = controls["Q02"]
    # Amount, period and bound errors are the verifier's to catch; code only checks figures
    # that rest on recomputed steps.
    unsafe = {
        "swapped": "The first meeting is due within 15 months of incorporation.",
        "extension": "The registrar may extend the first meeting by 90 days.",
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

    answer, _ = await direct_turn(case["question"], case["sources"], draft, verify)
    assert answer.grounded and case["facts"][0] in answer.content
    assert unsafe not in answer.content and answer.terminal_outcome.outcome == "partial"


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
            raw = as_v3({"segments": [{"text": fact, "proof_ids": ["E1"]}]})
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


@pytest.mark.parametrize("word", ["এক-তৃতীয়াংশ", "এক তৃতীয়াংশ", "১/৩", "one-third of"])
def test_fraction_and_parenthesized_scale_keep_occurrence(word):
    from app.modules.conversations.quantities import calculation_quantities

    text = f"{word} the total or ৫ (পাঁচ) লক্ষ টাকা"
    parts = calculation_quantities(text)
    assert any(p.role == "divisor" and p.value == 3 for p in parts)
    cap = next(p for p in parts if p.unit == "BDT")
    assert cap.value == 500000 and text[cap.start : cap.end] == "৫ (পাঁচ) লক্ষ"


async def test_partial_answer_does_not_echo_the_question_as_unverified():
    answer, _ = await direct_turn(
        "What is the minimum term? Can it be extended?",
        ["The minimum term is 20 days."],
        {
            "parts": ["minimum term", "extension"],
            "segments": [{"text": "The minimum term is 20 days.", "part": 0, "proof_ids": ["E1"]}],
            "steps": [],
            "gaps": [{"part": 1, "text": "Can it be extended?"}],
        },
        checked,
    )
    assert "20 days" in answer.content and "Can it be extended?" not in answer.content
    assert answer.content.endswith("sources: extension.")
    assert "Unverified" not in answer.content and answer.terminal_outcome.outcome == "partial"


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
    answer, _ = await direct_turn(
        "How can members participate?",
        ["Members may vote. Members may stand. Voting is optional. Members may apply."],
        {
            "segments": [
                {"text": text + " \ue200cite\ue202E1\ue201", "proof_ids": ["E1"]} for text in facts
            ]
        },
        checked,
        stream=stream,
    )
    assert all(fact in answer.content for fact in facts)
    assert answer.terminal_outcome.outcome == "answered"


def test_person_counts_and_verbs_are_not_amounts():
    from app.modules.conversations.quantities import normalize_quantities

    values = normalize_quantities("৩ জনই আবেদন করেন। আবেদন করতে ন্যূনতম সংখ্যা ৩।")
    assert [q.kind for q in values] == ["count", "number"]
    assert normalize_quantities("কর ৩০০")[0].kind == "money"
    values = normalize_quantities("Fee USD 100 (id: fee_2026_27). Ref=plan2026_27_limit.")
    assert [q.raw for q in values] == ["100"]


@pytest.mark.parametrize("stream", [False, True])
async def test_literal_brackets_survive_direct_verification_and_publication(stream):
    fact = "Read items[0], field [2] and [1, 2]."

    def verify(batch):
        assert batch["items"][0]["text"] == fact
        return checked(batch)

    answer, _ = await direct_turn(
        "Which fields should I read?",
        [fact],
        {"segments": [{"text": fact, "proof_ids": ["E1"]}]},
        verify,
        stream=stream,
    )
    assert answer.content == fact + " [1]"


async def test_verifier_gets_the_parts_and_its_coverage_decides_what_is_answered():
    rule = "Registration is required for persons who must file a return."
    unsettled = "The excerpts do not say who must file."

    def verify(batch):
        assert batch["parts"] == [
            {"part": 0, "ask": "Is registration required?"},
            {"part": 1, "ask": "Who must file?"},
        ]
        assert [item.get("part") for item in batch["items"]] == [0, 1]
        return {**checked(batch), "settled": [0], "omitted": False}

    answer, _ = await direct_turn(
        "Is registration required, and who must file?",
        [rule, unsettled],
        {
            "parts": [
                {
                    "ask": "Is registration required?",
                    "segments": [{"text": rule, "proof_ids": ["E1"]}],
                    "gap": None,
                },
                {
                    "ask": "Who must file?",
                    "segments": [{"text": unsettled, "proof_ids": ["E2"]}],
                    "gap": None,
                },
            ],
            "details": [],
            "steps": [],
        },
        verify,
    )
    # The unsettled statement is published and says what is open itself, so the answer is
    # partial without a closing line that repeats its part as unconfirmed.
    assert unsettled in answer.content
    assert "I could not confirm" not in answer.content
    assert answer.terminal_outcome.outcome == "partial"


def test_carried_passages_merge_by_score_without_displacing_own_results():
    from app.modules.conversations.services.message_execution_runner_service import _with_carried

    def chunk(score):
        return ContextChunk(
            chunk_id=uuid.uuid4(),
            project_id=uuid.uuid4(),
            document_id=uuid.uuid4(),
            chunk_index=0,
            content="text",
            score=score,
            filename="source.pdf",
            chunk_hash="0" * 64,
            rerank_relevance_score=score,
        )

    own = [chunk(0.9), chunk(0.95), chunk(0.5)]  # own order is kept even when not sorted
    repeated, strong, weak = own[2], chunk(0.92), chunk(0.1)
    merged = _with_carried(
        ContextRetrievalResult(own, {"rerank_status": "applied"}),
        ContextRetrievalResult([repeated, weak, strong], {}),
        [repeated.chunk_id, weak.chunk_id, strong.chunk_id],
    )
    assert [c.chunk_id for c in merged.chunks] == [
        strong.chunk_id,
        *(c.chunk_id for c in own),
        weak.chunk_id,
    ]
    assert merged.diagnostics["rerank_status"] == "applied"
    assert merged.diagnostics["carried_citations"]["added_ids"] == [
        str(weak.chunk_id),
        str(strong.chunk_id),
    ]


def test_a_part_counts_only_when_its_own_item_is_published_and_settled():
    from types import SimpleNamespace

    from app.modules.conversations.services.message_execution_runner_service import (
        _publication_fulfillment,
        _render_supported_claims,
    )

    draft = {
        "parts": ["Threshold for AY 2026-27", "Whether the roles may overlap"],
        "segments": [{"assertion_id": "a1", "part": 0}, {"assertion_id": "a2", "part": 1}],
        "coverage": {"settled": [0], "omitted": False},
    }
    prepared = SimpleNamespace(
        generation_mode="direct_draft",
        retrieval_diagnostics={"answer_draft": draft},
        response_policy={"answerable_scope": {}},
        requirements=SimpleNamespace(requirements=[]),
        response_language="en",
    )
    claims = [
        {"assertion_id": "a1", "text": "Tk 375,000.", "verification": "supported"},
        {
            "assertion_id": "a2",
            "text": "The excerpts do not settle it.",
            "verification": "supported",
        },
    ]
    # a2 is published, but the verifier found that it does not answer its part: the answer is
    # partial, and a2 already says so, so the closing line does not repeat the part.
    publication = _publication_fulfillment(prepared, claims)
    assert publication["direct_complete"] is False and publication["unanswered_parts"] == [1]
    assert publication["silent_parts"] == []
    prepared.retrieval_diagnostics["published_requirements"] = publication
    assert "I could not confirm" not in _render_supported_claims(claims, prepared)
    # A part with no published text of its own is named once in the closing line.
    publication = _publication_fulfillment(prepared, claims[:1])
    assert publication["silent_parts"] == [1]
    prepared.retrieval_diagnostics["published_requirements"] = publication
    assert _render_supported_claims(claims[:1], prepared).endswith(
        "I could not confirm from the available sources: Whether the roles may overlap."
    )
    # An omitted request with no part of its own gets one generic notice.
    draft["coverage"] = {"settled": [0, 1], "omitted": True}
    publication = _publication_fulfillment(prepared, claims)
    prepared.retrieval_diagnostics["published_requirements"] = publication
    assert publication["direct_complete"] is False
    assert _render_supported_claims(claims, prepared).endswith(
        "Part of the question is not answered above."
    )
    # Without verifier coverage the published segments decide, as before.
    draft["coverage"] = None
    assert _publication_fulfillment(prepared, claims)["direct_complete"] is True


def _fulfillment(draft):
    from types import SimpleNamespace

    from app.modules.conversations.services.message_execution_runner_service import (
        _publication_fulfillment,
    )

    prepared = SimpleNamespace(
        generation_mode="direct_draft",
        retrieval_diagnostics={"answer_draft": draft},
        response_policy={"answerable_scope": {}},
        requirements=SimpleNamespace(requirements=[]),
        response_language="en",
    )
    return lambda *keys: _publication_fulfillment(
        prepared, [{"assertion_id": k, "text": k, "verification": "supported"} for k in keys]
    )


def test_a_part_is_answered_by_any_of_its_own_published_sentences():
    draft = {
        "parts": ["Does an e-TIN require a return?"],
        "segments": [
            {"assertion_id": "a1", "part": 0},
            {"assertion_id": "a2", "part": 0},
            {"assertion_id": "a3", "part": None},
        ],
        "coverage": {"settled": [0], "omitted": False},
    }
    fulfil = _fulfillment(draft)
    # The key sentence was rejected but a supporting sentence of the part survives.
    assert fulfil("a2")["direct_complete"] is True
    # Unpartitioned detail and a published step answer nothing by themselves.
    assert fulfil("a3", "S1") == {**fulfil("a3", "S1"), "direct_complete": False}
    assert fulfil("a3", "S1")["unanswered_parts"] == [0]
    assert fulfil()["direct_complete"] is False


def test_an_intermediate_or_unsettled_calculation_cannot_complete_a_part():
    draft = {
        "parts": ["balance", "delivery date"],
        "segments": [{"assertion_id": "a1", "part": 0, "steps": ["balance"]}],
        "coverage": {"settled": [0, 1], "omitted": False},
    }
    fulfil = _fulfillment(draft)
    assert fulfil("subtotal")["silent_parts"] == [0, 1]
    assert fulfil("balance")["silent_parts"] == [1]
    draft["coverage"] = {"settled": [], "omitted": False}
    assert fulfil("balance")["unanswered_parts"] == [0, 1]
    draft["coverage"] = None
    assert fulfil("balance")["unanswered_parts"] == [0, 1]


def test_completion_follows_verifier_coverage_and_dropped_sentences():
    draft = {
        "parts": ["tax", "threshold"],
        "segments": [
            {"assertion_id": "a1", "part": 0},
            {"assertion_id": "a2", "part": 1},
        ],
        "coverage": {"settled": [0, 1], "omitted": False},
    }
    fulfil = _fulfillment(draft)
    assert fulfil("a1", "a2")["direct_complete"] is True
    # The verifier did not settle part 1, so its published sentence does not answer it.
    draft["coverage"] = {"settled": [0], "omitted": False}
    assert fulfil("a1", "a2")["unanswered_parts"] == [1]
    # An omitted request keeps the answer partial.
    draft["coverage"] = {"settled": [0, 1], "omitted": True}
    assert fulfil("a1", "a2")["direct_complete"] is False
    # A part whose sentence was dropped after verification is not credited by another.
    draft["coverage"] = {"settled": [0, 1], "omitted": False}
    draft["dropped_parts"] = [1]
    assert fulfil("a1", "a2")["unanswered_parts"] == [1]
    # Without coverage the delivered sentences decide.
    draft["coverage"] = None
    draft["dropped_parts"] = []
    assert fulfil("a1", "a2")["direct_complete"] is True
