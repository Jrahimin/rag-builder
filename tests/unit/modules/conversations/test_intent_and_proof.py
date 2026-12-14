"""Scripted regressions for original intent and independent evidence."""

import uuid
from datetime import UTC, datetime

import pytest

from app.core.calendar import ProjectCalendarPolicy
from app.modules.conversations.services.message_execution_runner_service import (
    _calculation_operands,
)
from app.modules.conversations.turn_resolution import (
    BindingKind,
    BindingOrigin,
    BindingReference,
    HistoryMessage,
    ReferenceBinding,
    TurnResolution,
    TurnResolutionError,
    TurnResolutionInput,
    normalize_request_scope,
    validate_turn_resolution,
)
from app.modules.conversations.turn_resolver import TurnResolver, bypass_resolution
from tests.unit.modules.conversations.test_turn_resolver import JsonLLM

pytestmark = pytest.mark.unit

GROSS = (
    "For AY 2026\u201327 I\u2019m an ordinary resident male, 35, living in Dhaka city. "
    "My only income was Tk 12 lakh gross cash salary. No investments, surcharge or tax credits. "
    "Show my tax calculation."
)
CORRECTION = (
    "Correction: the Tk 12 lakh was already taxable after exclusions. "
    "My employer also withheld Tk 25,000, fully creditable. "
    "What\u2019s my tax before credit and balance after credit?"
)


def turn(question, history=()):
    return TurnResolutionInput(
        current_message_id=uuid.uuid4(),
        current_message=question,
        reference_time=datetime(2026, 7, 1, tzinfo=UTC),
        history=list(history),
    )


@pytest.mark.parametrize(
    "question,kind",
    [
        ("২০২৬\u2013২\u09ed করবর্ষে আয়ের সীমা কত?", "assessment"),
        ("Compare FY 2025-26 and 2026-27", "fiscal"),
        ("2026\u201327 assessment year", "assessment"),
        ("2026-27", "bare"),
    ],
)
def test_attested_period_labels(question, kind):
    scope = normalize_request_scope(question)
    assert [p.kind for p in scope.requested_periods] == [kind] * (2 if "Compare" in question else 1)
    assert not scope.period_ambiguous


def test_cutoff_and_calendar_are_separate():
    resolved = bypass_resolution(
        turn("Published before 2026-12-14 using only indexed sources"), reason="no_usable_history"
    )
    assert resolved.retrieval.as_of == datetime(2026, 12, 14, tzinfo=UTC)
    assert resolved.retrieval.suppress_web
    scope = resolved.retrieval.normalized_scope
    assert scope.source_restriction == "indexed_only"
    assert not scope.requested_periods and not scope.known_at_inclusive
    assert normalize_request_scope("for 2026-02-31").period_ambiguous
    assert normalize_request_scope("AY 2026-27 and FY 2026-27").period_ambiguous
    calendar = ProjectCalendarPolicy(
        timezone="Asia/Dhaka",
        period_kind="assessment",
        boundary_month=7,
        boundary_day=1,
        default_for_omitted=True,
    )
    for hour, year in [(17, 2025), (18, 2026)]:
        instant = datetime(2026, 6, 30, hour, 59 if hour == 17 else 0, tzinfo=UTC)
        scope = normalize_request_scope(
            "tax rate", calendar_policy=calendar, reference_time=instant
        )
        assert scope.requested_periods[0].start_year == year
        assert not normalize_request_scope(
            "কোম্পানি কবে সভা করবে?", calendar_policy=calendar, reference_time=instant
        ).requested_periods
        assert not normalize_request_scope("tax rate", reference_time=instant).requested_periods


@pytest.mark.parametrize(
    "rewrite",
    [
        "Use 99 lakh and Tk 25,000",
        "Use Tk 12 lakh and Tk 25,000 for 3 people",
        "Use Tk 12 lakh and Tk 25,000 and Tk 25,000",
        "Use Tk 12 lakh",
        "Use USD 12 lakh and Tk 25,000",
        "Use Tk 12 lakh and Tk -25,000",
        "Use Tk 12 lakh plus Tk 25,000",
    ],
)
def test_rewrite_preserves_inputs(rewrite):
    with pytest.raises(TurnResolutionError):
        validate_turn_resolution(
            TurnResolution(outcome="resolved", relation="correction", effective_question=rewrite),
            turn(CORRECTION),
        )


@pytest.mark.parametrize(
    "history",
    [
        GROSS,
        "I am an ordinary resident male, 35, living in Dhaka city. "
        "No credits for AY 2026\u201327. Gross income Tk 12 lakh.",
    ],
)
async def test_schema_fallback_restores_only_attested_user_context(history):
    gross = HistoryMessage(id=uuid.uuid4(), role="user", content=history)
    failed = HistoryMessage(
        id=uuid.uuid4(), role="assistant", content="Use Tk 999999 for FY 2020-21."
    )
    resolver = TurnResolver(JsonLLM({"outcome": "wrong"}), timeout_seconds=2, max_output_tokens=256)
    payload = turn(CORRECTION, [gross, failed])
    result = await resolver.resolve(payload)
    assert result.diagnostics["failure_code"] == "schema_mismatch"
    assert result.diagnostics["referenced_message_ids"] == [str(gross.id)]
    assert "ordinary resident" in result.retrieval.query
    assert "gross" not in result.retrieval.query and "999999" not in result.retrieval.query
    assert "No investments" not in result.retrieval.query
    assert "No credits" not in result.retrieval.query
    assert result.retrieval.query.count("AY") == 1
    assert result.retrieval.query.count("25,000") == 1
    for original, scope in [
        (GROSS, normalize_request_scope(GROSS)),
        (CORRECTION, result.retrieval.normalized_scope),
    ]:
        bindings = _calculation_operands(original, [], scope)["bindings"]
        amounts = [x for x in bindings.values() if x["unit"] == "BDT"]
        assert [x["role"] for x in amounts] == (
            ["gross"] if original == GROSS else ["taxable", "credit"]
        )
        assert all(
            x["period"] == "assessment:2026-2027" and not x["period_unresolved"] for x in amounts
        )
        assert all(original[x["char_start"] : x["char_end"]] == x["quote"] for x in amounts)
    fresh = await resolver.resolve(turn("New topic. When is the first meeting?", [gross, failed]))
    assert not fresh.retrieval.normalized_scope.requested_periods
    ambiguous = await resolver.resolve(payload.model_copy(update={"history_truncated": True}))
    assert ambiguous.resolution.outcome == "clarify"


@pytest.mark.parametrize(
    "claim,accepted",
    [
        ("দুটি এজিএমের মধ্যে সর্বোচ্চ ১৫ মাস বিরতি দেওয়া যায়।", True),
        ("প্রথম এজিএম ১৫ মাসের মধ্যে করতে হবে।", False),
        ("The first AGM must be held within 18 months of incorporation.", True),
        ("The first AGM must be held within 15 months of incorporation.", False),
        ("The interval between successive AGMs must not exceed 18 months.", False),
        ("The interval between successive AGMs must not exceed fifteen (15) months.", True),
        ("The interval between successive AGMs must not exceed 90 days.", False),
        ("The interval between successive AGMs must not exceed eighteen (15) months.", False),
        ("The gap from one AGM to the next must not exceed 15 months.", True),
        ("The gap from one AGM to the next must not exceed 18 months.", False),
        ("The initial AGM must be held within 15 months of incorporation.", False),
        ("The initial AGM must be held within 18 months of incorporation.", True),
        (
            "The first AGM must be held within 15 months of incorporation and the "
            "interval between successive AGMs must not exceed 18 months.",
            False,
        ),
        (
            "The first AGM must be held within 18 months of incorporation and the "
            "interval between successive AGMs must not exceed 15 months.",
            True,
        ),
    ],
)
async def test_duration_must_belong_to_the_same_event(claim, accepted):
    from tests.unit.modules.conversations.test_review5_initial_assessment_boundaries import mapped

    result, _, _ = await mapped(claim)
    assert (result["verification"] == "supported") is accepted, result


def test_one_missing_dependency_does_not_cancel_a_sibling():
    from app.modules.conversations.execution_contracts import EvidenceRequirement
    from app.modules.conversations.services.evidence_coverage import CoverageVerdict
    from app.modules.conversations.services.evidence_repair_service import _retain_independent_scope
    from tests.unit.modules.conversations.test_evidence_repair_service import chunk

    source = chunk("The company must register. A director may apply.")
    requirements = [
        EvidenceRequirement(
            requirement_id=key,
            description=key,
            deliverable=key != "C",
            depends_on=["C"] if key == "B" else [],
        )
        for key in ["A", "B", "C"]
    ]
    verdict = CoverageVerdict.model_validate(
        {
            "complete": False,
            "missing": ["C"],
            "checks": [
                {
                    "requirement_id": key,
                    "description": key,
                    "supported": key != "C",
                    "fulfillment": "full" if key != "C" else "none",
                    "answerable_scope": key,
                    "evidence": [{"chunk_id": str(source.chunk_id), "quote": source.content}]
                    if key != "C"
                    else [],
                }
                for key in ["A", "B", "C"]
            ],
        }
    )
    _retain_independent_scope(verdict, requirements, [source])
    assert verdict.partial_answer.requirement_ids == ["A"]
    assert "B" in verdict.partial_answer.exclusions
    verdict.checks.append(verdict.checks[0])
    _retain_independent_scope(verdict, requirements, [source])
    assert verdict.partial_answer is None


@pytest.mark.parametrize("transport", ["regular", "sse", "get"])
@pytest.mark.parametrize("mode", ["partial", "gap", "success"])
async def test_ordinary_calculation_publication(transport, mode):
    from dataclasses import replace

    from app.platform.domain.content_hash import content_hash
    from app.platform.providers.contracts.llm import ChatCompletionResult, ChatUsage
    from app.platform.providers.request_work import current_request_purpose
    from tests.unit.modules.conversations.test_phase2_completion import execute_contract
    from tests.unit.modules.conversations.test_post_qa_contract import journey

    service, provider, conversation, repository, _ = journey()
    service._chat_config.bounded_recovery_enabled = False
    service._evidence_approach = "factual"
    fact = "The example shows a fee of Tk 100."
    bad = "The total payable is 999999."
    original = provider.generate
    provider.source = replace(
        provider.source,
        content=fact,
        chunk_hash=content_hash(fact),
        metadata={
            k: v
            for k, v in provider.source.metadata.items()
            if k
            in {"index_build_id", "source_revision_id", "source_metadata_generation", "project_id"}
        },
    )
    service._retrieval.retrieve.return_value.chunks[:] = [provider.source]
    provider.review = lambda: (
        [],
        {"checks": [{"answerable_scope": fact}, {"answerable_scope": bad}]},
    )

    async def generate(messages, **kwargs):
        if current_request_purpose() == "claim_verification":
            return await original(messages, **kwargs)
        assert current_request_purpose() == "answer_generation"
        content = " ".join(
            text + " [1]"
            for text in (
                [fact, bad] if mode == "partial" else [fact] if mode == "success" else [bad]
            )
        )
        return ChatCompletionResult(
            content=content,
            provider=provider.provider_name,
            model=provider.model_name,
            finish_reason="stop",
            usage=ChatUsage(1, 1),
            provider_version="fixture",
        )

    provider.generate = generate
    answer = await execute_contract(
        service, provider, conversation, repository, "Calculate my example fee.", transport
    )
    assert "999999" not in answer["content"]
    if mode == "gap":
        assert answer["terminal_outcome"]["reason_code"] == "unsupported_by_evidence", answer[
            "terminal_outcome"
        ]
        assert not answer["terminal_outcome"]["retryable"]
        assert not answer["citations"]
    else:
        assert fact in answer["content"], answer["content"]
        assert len(answer["citations"]) == 1
        assert answer["content"].count("not the full calculation") == int(mode == "partial")
        assert sum(n["kind"] == "incomplete_calculation" for n in answer["notices"]) == int(
            mode == "partial"
        )


@pytest.mark.parametrize("slots", [2, 10])
async def test_focused_rule_survives_full_initial_context(slots):
    from app.core.config import ChatConfig
    from tests.unit.modules.conversations.test_evidence_repair_service import chunk, run_repair

    initial = [chunk(f"General guidance {i}.") for i in range(slots)]
    focused = chunk("The renewal deadline is June.")
    result, _, _ = await run_repair(
        [([focused], {})],
        queries=["renewal deadline"],
        requirements=[{"requirement_id": "R", "description": "renewal deadline"}],
        selected_context=initial,
        config=ChatConfig(max_context_chunks=slots),
        coverage={
            "complete": True,
            "missing": [],
            "checks": [
                {
                    "requirement_id": "R",
                    "supported": True,
                    "evidence": [{"chunk_id": str(focused.chunk_id), "quote": focused.content}],
                }
            ],
        },
    )
    assert result.diagnostics["review_inputs"][0]["chunk_ids"][0] == str(focused.chunk_id)
    assert [c.chunk_id for c in result.selected] == [focused.chunk_id]


def test_equal_rows_have_distinct_owners_and_reverse_links_are_atomic():
    from dataclasses import replace

    from app.core.config import ChatConfig
    from app.modules.conversations.context_builder import ContextBuilder
    from tests.unit.modules.conversations.test_evidence_repair_service import chunk

    title = chunk("First schedule")
    row = chunk("Rate 10%", proof_unit_chunk_ids=[str(title.chunk_id)])
    twin = chunk("Rate 10%", heading_path=["Second schedule"])
    assert ContextBuilder(ChatConfig(max_context_chunks=1)).select([title, row, twin]) == [twin]
    assert ContextBuilder(ChatConfig()).select([title, row, twin]) == [title, row, twin]
    absent = replace(row, metadata={"proof_unit_chunk_ids": [str(uuid.uuid4())]})
    assert not ContextBuilder(ChatConfig()).select([absent])


@pytest.mark.parametrize(
    "draft_mode", ["combined", "absent", "foreign", "alias_notice", "incomplete"]
)
async def test_scripted_assessment_cost(draft_mode):
    import json
    from dataclasses import replace

    from app.modules.conversations.schemas.message import MessageSendRequest
    from app.platform.providers.request_work import current_request_purpose
    from tests.unit.modules.conversations.test_post_qa_contract import journey

    service, provider, conversation, _, question = journey("threshold")
    from app.platform.providers.prompt_budget import prompt_budget

    generate = provider.generate
    sent = []

    async def scripted(messages, **kwargs):
        estimate = prompt_budget(messages, model="gpt-6-luna", capacity=100000, reserved_output=0)
        sent.append((current_request_purpose(), estimate["text_tokens"], estimate["count_method"]))
        result = await generate(messages, **kwargs)
        if current_request_purpose() == "recovery_planning" and draft_mode != "absent":
            data = json.loads(result.content)
            draft = json.loads(provider.answer())
            for row in draft["segments"]:
                row["proof_ids"] = ["E1"]
            if draft_mode == "foreign":
                draft["segments"][0]["proof_ids"] = ["E7"]
            if draft_mode == "alias_notice":
                draft["notices"] = [{"kind": "documentary_scope", "proof_ids": ["E1"]}]
            if draft_mode == "incomplete":
                draft["segments"] = draft["segments"][:1]
            data["answer_draft"] = draft
            return replace(result, content=json.dumps(data))
        return result

    provider.generate = scripted
    answer = (
        await service.send_message(conversation.id, MessageSendRequest(content=question))
    ).assistant_message
    print(
        draft_mode,
        sent,
        provider.purposes,
        answer.terminal_outcome.outcome,
        service._retrieval.retrieve.await_count,
    )
    assert "400,000" in answer.content and answer.grounded
    assert service._retrieval.retrieve.await_count == 1
    assert provider.purposes.count("answer_generation") == int(
        draft_mode in {"absent", "foreign", "incomplete"}
    )
    assert provider.purposes.count("claim_verification") == 1
    assert not service._work.counts["semantic_repairs"]


async def test_identical_search_with_valid_independent_initial_scope():
    import json
    from dataclasses import replace

    from app.modules.conversations.schemas.message import MessageSendRequest
    from app.platform.providers.request_work import current_request_purpose
    from tests.unit.modules.conversations.test_post_qa_contract import journey

    service, provider, conversation, _, question = journey()
    original = provider.generate
    requirements, coverage = provider.review()
    missing = coverage["checks"][1]
    missing.update(supported=False, fulfillment="none", answerable_scope="", evidence=[])
    coverage.update(complete=False, missing=[missing["description"]])
    provider.review = lambda: (requirements, coverage)
    answer = json.loads(provider.answer())
    answer["segments"] = answer["segments"][:1]
    provider.answer = lambda: json.dumps(answer)

    async def scripted(messages, **kwargs):
        result = await original(messages, **kwargs)
        if current_request_purpose() == "recovery_planning":
            plan = json.loads(result.content)
            plan["queries"] = [{"query": question, "requirement_ids": ["R2"]}]
            return replace(result, content=json.dumps(plan))
        return result

    provider.generate = scripted
    result = (
        await service.send_message(conversation.id, MessageSendRequest(content=question))
    ).assistant_message
    print(
        provider.purposes,
        service._retrieval.retrieve.await_count,
        result.terminal_outcome.outcome,
        result.content,
    )
    assert "18 months" in result.content and result.terminal_outcome.outcome == "partial"
    assert service._retrieval.retrieve.await_count == 1
    assert provider.purposes == ["recovery_planning", "answer_generation", "claim_verification"]


async def test_only_review_fits_after_planning(monkeypatch):
    import json
    import time
    from dataclasses import replace

    from app.modules.conversations.schemas.message import MessageSendRequest
    from app.modules.conversations.services import evidence_repair_service, recovery_schedule
    from app.platform.providers.request_work import RequestWork, current_request_purpose
    from tests.unit.modules.conversations.test_post_qa_contract import journey

    monkeypatch.setattr(RequestWork, "extend_guarded_legacy_recovery", lambda self: None)
    service, provider, conversation, _, question = journey("threshold")
    original = provider.generate
    advance = [0.0]
    for module in [evidence_repair_service, recovery_schedule]:
        monkeypatch.setattr(module, "monotonic", lambda: time.monotonic() + advance[0])

    async def scripted(messages, **kwargs):
        result = await original(messages, **kwargs)
        if current_request_purpose() == "recovery_planning":
            advance[0] = 18.0
            plan = json.loads(result.content)
            plan.pop("coverage")
            plan["queries"] = [{"query": "threshold", "requirement_ids": ["R2"]}]
            return replace(result, content=json.dumps(plan))
        return result

    provider.generate = scripted
    answer = (
        await service.send_message(conversation.id, MessageSendRequest(content=question))
    ).assistant_message
    assert "400,000" in answer.content, (answer.content, provider.purposes)
    assert provider.purposes.count("coverage_review") == 1
    assert service._retrieval.retrieve.await_count == 1


@pytest.mark.parametrize(
    "first,second,missing",
    [
        (
            "Online filing is voluntary at age 65 or above.",
            "A return is required.",
            "Income trigger",
        ),
        ("The company must file annually.", "A director must personally file.", "Proof of shares"),
        (
            "The existing director must report shares.",
            "The company must file annually.",
            "Company trigger",
        ),
        (
            "The first meeting must occur within 18 months.",
            "An extension is available.",
            "Later meeting rule",
        ),
        ("The current threshold is Tk 400,000.", "The increase is Tk 50,000.", "Earlier threshold"),
    ],
)
async def test_a_local_gap_never_becomes_a_general_requirement(first, second, missing):
    from tests.unit.modules.conversations.test_evidence_repair_service import chunk, run_repair

    source = chunk(first + " " + second)
    requirements = [
        {"requirement_id": "A", "description": first, "deliverable": True},
        {"requirement_id": "B", "description": second, "deliverable": True, "depends_on": ["C"]},
        {"requirement_id": "C", "description": missing, "deliverable": False},
    ]
    checks = [
        {
            "requirement_id": row["requirement_id"],
            "description": row["description"],
            "supported": i < 2,
            "fulfillment": "full" if i < 2 else "none",
            "answerable_scope": row["description"] if i < 2 else "",
            "evidence": [{"chunk_id": str(source.chunk_id), "quote": row["description"]}]
            if i < 2
            else [],
        }
        for i, row in enumerate(requirements)
    ]
    result, _, _ = await run_repair(
        [([source], {})],
        queries=["rules"],
        requirements=requirements,
        coverage={"complete": False, "missing": [missing], "checks": checks},
        max_followup_queries=0,
    )
    assert result.diagnostics.get("partial_answer", {}).get("requirement_ids") == ["A"], (
        result.diagnostics.get("status"),
        result.diagnostics.get("coverage"),
        result.diagnostics.get("partial_answer"),
    )


@pytest.mark.parametrize(
    "question,age",
    [
        ("I am age 64. Is online filing mandatory?", "64"),
        ("আমি ৬৫ বছর বয়সী। অনলাইনে দাখিল কি বাধ্যতামূলক?", "65"),
        ("I am 67 years old. Can I file voluntarily?", "67"),
        ("Can I file voluntarily?", None),
    ],
)
def test_age_is_a_user_fact_and_never_an_elapsed_deadline(question, age):
    scope = normalize_request_scope(question, message_id=uuid.uuid4())
    if age is None:
        assert not scope.stipulated_facts
    else:
        (fact,) = scope.stipulated_facts
        assert (fact.value, fact.unit, fact.role) == (age, "year", "age")


def test_missing_admission_cannot_support_an_initial_handoff():
    from dataclasses import replace

    from app.core.config import ChatConfig
    from app.modules.conversations.grounding_service import GroundingService
    from app.modules.conversations.services.evidence_coverage import CoverageVerdict
    from app.modules.conversations.services.evidence_repair_service import (
        EvidenceRepairResult,
        _handoff_reviewed_proof,
    )
    from tests.unit.modules.conversations.test_evidence_repair_service import chunk

    item = chunk("A return is due on Friday.")
    decision = GroundingService(ChatConfig()).assess("return", [item], rerank_status="off")
    verdict = CoverageVerdict.model_validate(
        {
            "complete": True,
            "missing": [],
            "checks": [
                {
                    "requirement_id": "A",
                    "supported": True,
                    "fulfillment": "full",
                    "description": "return deadline",
                    "evidence": [{"chunk_id": str(item.chunk_id), "quote": item.content}],
                }
            ],
        }
    )
    result = EvidenceRepairResult([], None, {})
    _handoff_reviewed_proof(
        result, verdict, [item], [], {"A"}, [replace(decision, admitted_units=())]
    )
    assert not result.selected and result.diagnostics["status"] == "coverage_incomplete"
    _handoff_reviewed_proof(result, verdict, [item], [], {"A"}, [decision])
    assert result.selected[0].metadata["reviewed_proof"][0]["quote"] == item.content


async def test_period_branch_restores_scope_and_keeps_filters():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from app.composition.message_retrieval import SearchServiceRetrievalAdapter
    from app.modules.conversations.turn_resolution import RequestFilters, requirement_scope

    doc = uuid.uuid4()
    filters = RequestFilters(document_id=doc, metadata_filter={"jurisdiction": "local"})
    question = (
        "Compare AY 2025-26 and 2026-27, published before 2026-12-14 using only indexed sources"
    )
    inputs = bypass_resolution(
        turn(question).model_copy(update={"request_filters": filters}), reason="no_usable_history"
    ).retrieval
    canonical = inputs.normalized_scope.model_dump(mode="json")
    canonical["index_build_id"] = str(uuid.uuid4())
    branch = requirement_scope(canonical, ["AY 2025-26 first band"])
    assert len(branch["requested_periods"]) == 1
    assert requirement_scope(canonical, ["AY 2027-28"]) == canonical
    assert requirement_scope(canonical, ["AY 2025-26", "AY 2026-27"]) == canonical
    assert branch["source_restriction"] == "indexed_only" and inputs.suppress_web
    assert (
        branch["jurisdiction"] == "local"
        and branch["index_build_id"] == canonical["index_build_id"]
    )
    search = SimpleNamespace(_request_scope=canonical)
    search.set_request_scope = lambda scope: setattr(search, "_request_scope", scope)

    async def perform(request, **kwargs):
        assert search._request_scope == branch
        assert request.metadata_filter == filters.metadata_filter and request.document_id == doc
        assert request.as_of == inputs.as_of == datetime(2026, 12, 14, tzinfo=UTC)
        return SimpleNamespace(results=[], diagnostics=MagicMock(model_dump=lambda **kwargs: {}))

    search.search = AsyncMock(side_effect=perform)
    await SearchServiceRetrievalAdapter(search).retrieve(
        query="first band",
        top_k=3,
        document_id=inputs.document_id,
        metadata_filter=inputs.metadata_filter,
        as_of=inputs.as_of,
        request_scope=branch,
    )
    assert search._request_scope == canonical


@pytest.mark.parametrize(
    "question",
    [
        "What is the tax-free threshold for an ordinary individual for AY 2026-27?",
        "For an ordinary individual, what is the zero rate band in 2026-27 assessment year?",
        "২০২৬-২\u09ed করবর্ষে সাধারণ ব্যক্তির করমুক্ত আয়ের সীমা কত?",
    ],
)
async def test_threshold_language_variants_keep_the_same_approved_value(question):
    from app.modules.conversations.schemas.message import MessageSendRequest
    from tests.unit.modules.conversations.test_post_qa_contract import journey

    service, provider, conversation, _, _ = journey("threshold")
    answer = (
        await service.send_message(conversation.id, MessageSendRequest(content=question))
    ).assistant_message
    assert answer.grounded and "400,000" in answer.content, (answer.content, provider.purposes)
    assert service._retrieval.retrieve.await_count == 1


@pytest.mark.parametrize(
    "question",
    [
        "What is the first AGM deadline and the maximum interval between subsequent meetings?",
        "প্রথম সভার সময়সীমা ও পরবর্তী দুই সভার সর্বোচ্চ ব্যবধান কত?",
        "First AGM সময়সীমা এবং দুই সভার interval কত?",
    ],
)
async def test_meeting_variants_keep_both_events(question):
    from app.modules.conversations.schemas.message import MessageSendRequest
    from tests.unit.modules.conversations.test_post_qa_contract import journey

    service, provider, conversation, _, _ = journey()
    answer = (
        await service.send_message(conversation.id, MessageSendRequest(content=question))
    ).assistant_message
    assert answer.grounded and "18 months" in answer.content and "15 months" in answer.content, (
        answer.content,
        provider.purposes,
    )


@pytest.mark.parametrize(
    "original,rewrite,valid",
    [
        ("Subtract Tk 25,000 from Tk 12 lakh.", "Subtract Tk 12 lakh from Tk 25,000.", False),
        ("Subtract Tk 25,000 from Tk 12 lakh.", "Tk 12 lakh minus Tk 25,000.", True),
        ("Gross salary Tk 12 lakh.", "Taxable salary Tk 12 lakh.", False),
        ("Tk 12 lakh gross salary.", "Gross salary Tk 12 lakh.", True),
        (
            "Credit Tk 25,000 and taxable salary Tk 12 lakh.",
            "Taxable salary Tk 12 lakh and credit Tk 25,000.",
            True,
        ),
        (
            "Credit Tk 25,000 and taxable salary Tk 12 lakh.",
            "Taxable salary Tk 25,000 and credit Tk 12 lakh.",
            False,
        ),
    ],
)
def test_ordered_operands_and_local_roles(original, rewrite, valid):
    parsed = TurnResolution(outcome="resolved", relation="follow_up", effective_question=rewrite)
    if valid:
        validate_turn_resolution(parsed, turn(original))
    else:
        with pytest.raises(TurnResolutionError):
            validate_turn_resolution(parsed, turn(original))


def test_strictest_cutoff_and_shared_suffix():
    from app.modules.conversations.turn_resolution import RequestFilters

    assert normalize_request_scope("Published before 2026-12-1").period_ambiguous
    assert {
        p.kind
        for p in normalize_request_scope("2026-27 and 2025-26 assessment years").requested_periods
    } == {"assessment"}
    for day in [2, 20]:
        payload = turn("Published before 2026-12-14").model_copy(
            update={"request_filters": RequestFilters(as_of=datetime(2026, 12, day, tzinfo=UTC))}
        )
        result = bypass_resolution(payload, reason="no_usable_history").retrieval
        assert result.suppress_web
        assert (
            result.as_of
            == result.normalized_scope.exact_as_of
            == datetime(2026, 12, min(14, day), tzinfo=UTC)
        )


@pytest.mark.parametrize(
    "changed",
    [
        "document_id",
        "source_revision_id",
        "index_build_id",
        "source_metadata_generation",
        "project_id",
    ],
)
@pytest.mark.parametrize("dependent", [False, True])
def test_handoff_requires_original_identity_per_independent_result(changed, dependent):
    from dataclasses import replace

    from app.core.config import ChatConfig
    from app.modules.conversations.grounding_service import GroundingService
    from app.modules.conversations.services.evidence_coverage import CoverageVerdict
    from app.modules.conversations.services.evidence_repair_service import (
        EvidenceRepairResult,
        _handoff_reviewed_proof,
    )
    from tests.unit.modules.conversations.test_evidence_repair_service import chunk

    proof = [chunk("A return is due on Friday."), chunk("A return is due on Monday.")]
    decision = GroundingService(ChatConfig()).assess("return", proof, rerank_status="off")
    verdict = CoverageVerdict.model_validate(
        {
            "complete": True,
            "missing": [],
            "checks": [
                {
                    "requirement_id": key,
                    "supported": True,
                    "fulfillment": "full",
                    "description": item.content,
                    "evidence": [{"chunk_id": str(item.chunk_id), "quote": item.content}],
                }
                for key, item in zip(["A", "B"], proof, strict=True)
            ],
        }
    )
    item = proof[1]
    proof[1] = (
        replace(item, **{changed: uuid.uuid4()})
        if changed in {"project_id", "document_id"}
        else replace(item, metadata={**item.metadata, changed: str(uuid.uuid4())})
    )
    result = EvidenceRepairResult([], None, {})
    _handoff_reviewed_proof(
        result, verdict, proof, [], {"A", "B"}, [decision], {"A": {"B"}} if dependent else {}
    )
    if dependent:
        assert not result.selected and result.decision is None
    else:
        assert [x.chunk_id for x in result.selected] == [proof[0].chunk_id]
        assert result.partial_answer["requirement_ids"] == ["A"]
        assert not result.diagnostics["coverage"]["full_coverage_validated"]
        assert len(result.decision.admitted_units) == 1


@pytest.mark.parametrize(
    "age,claim,supported",
    [
        (67, "You are 67 years old and may file online voluntarily.", True),
        (65, "You are 65 years old and may file online voluntarily.", True),
        (64, "You may file online voluntarily.", False),
        (64, "You are not eligible to file online voluntarily.", True),
        (64, "You may not file online voluntarily.", True),
        (64, "You are eligible to file online voluntarily if you want to.", False),
        (64, "You are 65 years old and may file online voluntarily.", False),
        (None, "You may file online voluntarily.", False),
        (64, "If you are 65 years old or above you may file online voluntarily.", True),
        (64, "You are 64 years old and do not meet the age condition.", True),
        (67, "You must renew within 67 years.", False),
    ],
)
async def test_personal_age_bound_is_not_a_duration(age, claim, supported):
    await _verify_age(
        "Only persons 65 years old or above may file online voluntarily.", age, claim, supported
    )


@pytest.mark.parametrize(
    "rule, supported",
    [
        (
            "Persons 65 years old or above are exempt from mandatory online filing. "
            "Everyone may file online voluntarily.",
            True,
        ),
        ("Only persons aged 65 and above may file online voluntarily.", False),
        ("Only persons 65 years of age or older may file online voluntarily.", False),
    ],
)
async def test_condition_only_controls_its_own_permission(rule, supported):
    await _verify_age(rule, 64, "You may file online voluntarily.", supported)


async def _verify_age(rule, age, claim, supported):
    from dataclasses import replace

    from app.core.config import ChatConfig
    from app.modules.conversations.grounding_service import GroundingService
    from tests.unit.modules.conversations.test_grounding_service import (
        _ApprovedAssertionEntailment,
        _chunk,
    )

    row = _chunk(content=rule)
    source = replace(
        row,
        metadata={
            "reviewed_proof": [{"requirement_id": "R1", "quote": rule, "fulfillment": "full"}]
        },
    )
    question = (f"I am {age} years old. " if age is not None else "") + "Can I file voluntarily?"
    result = await GroundingService(
        ChatConfig(), entailment=_ApprovedAssertionEntailment([claim])
    ).map_claims(
        claim,
        [source],
        user_input=question,
        draft_segments=[
            {
                "assertion_id": "A1",
                "text": claim,
                "proof_ids": [str(source.chunk_id)],
                "requirement_ids": ["R1"],
            }
        ],
    )
    assert (result.claims[0]["verification"] == "supported") is supported, result.claims[0]


@pytest.mark.parametrize("identity", ["a teacher", "a resident of Nepal", "a software developer"])
def test_resolved_correction_keeps_user_identity(identity):
    user = "I am " + identity
    period = "AY 2026\u201327"
    prior = HistoryMessage(
        id=uuid.uuid4(),
        role="user",
        content=f"For {period} {user}. My gross salary was Tk 12 lakh.",
    )
    resolution = TurnResolution(
        outcome="resolved",
        relation="correction",
        effective_question=f"For {period} {user}. {CORRECTION}",
        active_bindings=[
            ReferenceBinding(
                kind=kind,
                active_value=value,
                origin=BindingOrigin.USER_LITERAL,
                references=[BindingReference(message_id=prior.id, role="user", excerpt=value)],
            )
            for kind, value in [(BindingKind.PERIOD_DATE, period), (BindingKind.TOPIC_ENTITY, user)]
        ],
    )
    result = validate_turn_resolution(resolution, turn(CORRECTION, [prior]))
    assert result.outcome == "resolved"
    assert result.effective_question == resolution.effective_question
    assert result.active_bindings == resolution.active_bindings
