"""Fixed evidence comparisons. Assertions score visible answers independently of the verifier."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from app.platform.providers.request_work import current_request_purpose
from tests.unit.modules.conversations.test_phase2_completion import execute_contract
from tests.unit.modules.conversations.test_post_qa_contract import comparison_turn, journey

pytestmark = pytest.mark.unit


def test_requirements_round_trip_and_optional_dependency_purposes():
    from app.modules.conversations.execution_contracts import RequirementGraph
    from app.modules.conversations.services.evidence_repair_service import (
        _prepare_search_plan,
        _SearchPlan,
    )

    plan = _SearchPlan.model_validate(
        {
            "queries": [],
            "requirements": [
                {
                    "requirement_id": "R",
                    "description": "Personal result",
                    "task_kind": "personal_eligibility",
                    "depends_on": ["O"],
                    "dependency_purposes": {"O": "definition"},
                },
                {
                    "requirement_id": "O",
                    "description": "Example",
                    "origin": "optional_corroboration",
                },
            ],
        }
    )
    requirements, _, _ = _prepare_search_plan(plan, "Is this required?")
    graph = RequirementGraph.from_coverage({"requirements": [r.model_dump() for r in requirements]})
    assert (
        graph.requirements == requirements and requirements[0].task_kind == "personal_eligibility"
    )
    assert not requirements[0].depends_on and not requirements[0].dependency_purposes


def report(case, result, repository):
    lifecycle = repository.add.call_args.args[0].message_metadata["lifecycle"]
    print(
        "DELIVERY",
        json.dumps(
            {
                "case": case,
                "answer": result["content"],
                "citations": [v["chunk_id"] for v in result["citations"]],
                "terminal": result["terminal_outcome"],
                "ms": lifecycle["processing_ms"],
                "usage": lifecycle.get("all_llm_usage"),
                "calls": lifecycle["calls_by_purpose"],
            }
        ),
    )


@pytest.mark.parametrize("case", ["category", "tagged", "healthy", "lost", "gap", "reversed"])
async def test_fixed_proof(case):
    if case == "reversed":
        answer, _, _, repository, _, equation = await comparison_turn(reverse=True)
        result = answer.model_dump(mode="json")
        report(case, result, repository)
        assert equation not in answer.content
        return
    service, provider, conversation, repository, question = journey(
        "tax" if case in {"tagged", "category"} else "agm"
    )
    if case in {"tagged", "category"}:
        draft = json.loads(provider.answer())
        draft["segments"] = draft["segments"][:1]
        if case == "tagged":
            draft["segments"][0]["requirement_ids"].append("R2")
        provider.answer = lambda: json.dumps(draft)
    if case == "gap":
        service._retrieval.retrieve.return_value.chunks.clear()
        requirements, coverage = provider.review()
        for row in coverage["checks"]:
            row.update(supported=False, fulfillment="none", answerable_scope="", evidence=[])
        provider.review = lambda: (
            requirements,
            {**coverage, "complete": False, "missing": ["meeting deadlines"]},
        )
    if case == "lost":
        original = provider.generate

        async def reject_then_accept_first(messages, **kwargs):
            result = await original(messages, **kwargs)
            if current_request_purpose() == "claim_verification":
                body = json.loads(result.content)
                for i, verdict in enumerate(body["verdicts"]):
                    verdict["status"] = (
                        "supported"
                        if i == 0 and provider.purposes.count("claim_verification") == 2
                        else "unsupported"
                    )
                return replace(result, content=json.dumps(body))
            return result

        provider.generate = reject_then_accept_first
    result = await execute_contract(
        service, provider, conversation, repository, question, "regular"
    )
    report(case, result, repository)
    if case == "gap":
        assert not result["grounded"]
    elif case == "lost":
        assert result["grounded"] and result["terminal_outcome"]["outcome"] == "partial"
    elif case == "healthy":
        assert "18 months" in result["content"] and "15 months" in result["content"]
        assert provider.purposes.count("claim_verification") == 1
    else:
        assert "400,000" in result["content"]
        assert provider.purposes.count("claim_verification") == 2


@pytest.mark.parametrize("joining", ["and", "but", "এবং", "কিন্তু"])
async def test_typed_limitation_cannot_publish_an_unchecked_obligation(joining):
    service, provider, conversation, repository, question = journey()
    draft = json.loads(provider.answer())
    draft["segments"][1]["text"] = (
        f"The available sources do not establish the annual return deadline {joining} "
        "every applicant must attend in person."
    )
    provider.answer = lambda: json.dumps(draft)
    result = await execute_contract(
        service, provider, conversation, repository, question, "regular"
    )
    assert result["grounded"] and "18 months" in result["content"]
    assert "attend in person" not in result["content"]


def test_source_offsets_need_a_unique_attested_base():
    from app.modules.conversations.grounding_service import (
        _evidence_unit,
        _proof_locator,
        _SelectedSpan,
    )
    from tests.unit.modules.conversations.test_phase2_completion import source

    chunk = source("Heading. The fee is USD 100.")
    span = _SelectedSpan(chunk.content[9:], 9, len(chunk.content), "reviewed_proof", None, False)
    for start in [None, 500]:
        unit = _evidence_unit(
            replace(chunk, char_start=start, char_end=None),
            span,
            query_variant_id="original",
            corroboration_method="fixture",
        )
        assert unit.evidence_char_start == 9
        assert _proof_locator(unit, None)[1:] == (
            (509, 500 + len(chunk.content)) if start else (None, None)
        )
    repeated = replace(
        chunk, content=chunk.content * 2, char_start=500, char_end=500 + len(chunk.content) * 2
    )
    assert _proof_locator(repeated, span)[1:] == (None, None)


@pytest.mark.parametrize(
    "request_text",
    [
        "show the difference",
        "what is the difference",
        "calculate the difference",
        "calculate the threshold difference",
        "compute the difference",
        "compute the annual allowance difference",
        "পার্থক্য",
    ],
)
@pytest.mark.parametrize("transport", ["regular", "sse"])
async def test_undirected_difference_uses_verified_magnitude(request_text, transport):
    question = f"Compare thresholds for AY 2025-26 and AY 2026-27 and {request_text}."
    answer, provider, _, repository, _, equation = await comparison_turn(
        question=question, omit_node=True, transport=transport
    )
    assert answer.terminal_outcome.outcome == "answered", answer.content
    assert equation in answer.content and "50000" in answer.content
    assert "350,000" in answer.content and "400,000" in answer.content
    assert provider.purposes.count("claim_verification") == 1
    assert (
        repository.add.call_args.args[0].message_metadata["execution"]["terminal"]["coverage"]
        == "complete"
    )


@pytest.mark.parametrize(
    "request_text",
    [
        "compare",
        "compare but do not calculate the difference",
        "compare and calculate a total",
        "explain the policy difference",
        "compare and avoid calculating the annual fee difference",
    ],
)
def test_side_by_side_does_not_authorize_subtraction(request_text):
    from app.modules.conversations.services.evidence_repair_service import (
        _prepare_search_plan,
        _SearchPlan,
    )

    plan = _SearchPlan.model_validate(
        {
            "queries": [],
            "requirements": [
                {"requirement_id": "A", "description": "Fee for FY 2025-26"},
                {"requirement_id": "B", "description": "Fee for FY 2026-27"},
                {
                    "requirement_id": "T",
                    "description": "Total fees",
                    "task_kind": "calculation",
                    "depends_on": ["A", "B"],
                    "dependency_purposes": {"A": "calculation_operand", "B": "calculation_operand"},
                },
            ],
        }
    )
    requirements, _, _ = _prepare_search_plan(plan, f"{request_text} for FY 2025-26 and FY 2026-27")
    assert [r.id for r in requirements] == ["A", "B", "T"]
    assert not any(r.operation for r in requirements)


@pytest.mark.parametrize(
    "direction", ["subtract AY 2026-27 from AY 2025-26", "AY 2025-26 minus AY 2026-27"]
)
async def test_explicit_period_direction_takes_precedence(direction):
    answer, _, _, _, _, equation = await comparison_turn(
        question=f"Compare thresholds and {direction}.", omit_node=True, reverse=True
    )
    assert answer.terminal_outcome.outcome == "answered"
    assert equation in answer.content
    assert "400000 - 350000 = 50000" not in answer.content


@pytest.mark.parametrize("operator", ["বিয়োগ", "বি\u09dfোগ"])
@pytest.mark.parametrize("omit_node,reverse", [(True, False), (False, False), (False, True)])
async def test_unresolved_bangla_subtraction_keeps_only_period_amounts(
    operator, omit_node, reverse
):
    answer, _, _, _, difference_id, _ = await comparison_turn(
        question=f"Compare thresholds. AY 2025-26 থেকে AY 2026-27 {operator} করে পার্থক্য দেখান।",
        omit_node=omit_node,
        reverse=reverse,
    )
    assert "50000" not in answer.content
    assert "350,000" in answer.content and "400,000" in answer.content
    assert answer.grounded and answer.citations
    assert answer.terminal_outcome.outcome == "partial"
    assert answer.terminal_outcome.unresolved_requirement_ids == [difference_id]
    assert not any(claim.calculation_references for claim in answer.claims)


@pytest.mark.parametrize("attribution", [None, [], ["R1"]])
@pytest.mark.parametrize(
    "statement",
    [
        "The schedule provides rules for tax.",
        "The next 400,000 taka of total income is taxed at zero.",
    ],
)
async def test_bound_verifier_cannot_grant_amount_credit_for_a_side_fact(statement, attribution):
    from unittest.mock import AsyncMock

    from app.core.config import ChatConfig
    from app.modules.conversations.grounding_service import GroundingService
    from app.modules.conversations.services.claim_entailment_service import ClaimEntailmentService
    from tests.unit.modules.conversations.test_phase2_completion import (
        _bind_active_verdict_fixture,
        source,
    )
    from tests.unit.modules.conversations.test_review5_initial_assessment_boundaries import (
        completion,
    )

    scope = "The first 400,000 taka of total income is taxed at zero."
    chunk = source(f"{scope} {statement}")
    chunk = replace(
        chunk,
        metadata={
            "reviewed_proof": [
                {
                    "requirement_id": "R1",
                    "quote": chunk.content,
                    "fulfillment": "full",
                    "supported_scope": scope,
                }
            ]
        },
    )
    llm = AsyncMock()
    llm.supports_output_contract = True
    verdict = {"status": "supported", "failed_dimensions": [], "evidence_binding": "fixture"}
    if attribution is not None:
        verdict["realized_requirement_ids"] = attribution
    llm.generate.return_value = completion({"verdicts": [verdict]})
    _bind_active_verdict_fixture(llm)
    result = await GroundingService(
        ChatConfig(), entailment=ClaimEntailmentService(llm)
    ).map_claims(
        statement,
        [chunk],
        draft_segments=[
            {
                "assertion_id": "A1",
                "text": statement,
                "requirement_ids": ["R1"],
                "proof_ids": [str(chunk.chunk_id)],
            }
        ],
    )
    schema = llm.generate.call_args.kwargs["output_contract"].schema
    row = schema["$defs"]["BoundEntailmentVerdict"]
    assert set(row["required"]) == set(row["properties"])
    assert "realized_requirement_ids" in row["properties"]
    assert row["additionalProperties"] is False
    assert result.claims[0]["requirement_ids"] == []
    assert result.claims[0]["verification_reason"] != "verifier_schema_invalid"


async def test_rejected_unreviewed_prose_does_not_retry_whole_passages():
    from tests.unit.modules.conversations.test_review2_publication_identity import (
        contextual_journey,
    )

    parts, allowed, inputs = contextual_journey("raw", "flat")
    allowed.clear()
    response = await execute_contract(*parts, "regular")
    assert len(inputs) == 2
    assert not response["claims"] and not response["citations"]
    assert response["terminal_outcome"]["outcome"] == "insufficient_evidence"
    assert response["terminal_outcome"]["reason_code"] == "unsupported_by_evidence"
    assert "internal" not in response["content"]


@pytest.mark.parametrize("transport", ["regular", "sse"])
@pytest.mark.parametrize(
    "direction",
    [
        "Give the earlier value minus the later value.",
        "Show the difference, subtracting the later year from the earlier year.",
    ],
)
@pytest.mark.parametrize("omit_node,reverse", [(True, True), (False, True), (False, False)])
async def test_signed_result_follows_arguments(direction, transport, omit_node, reverse):
    answer, provider, sources, _, delta, _ = await comparison_turn(
        question=f"Compare thresholds for AY 2025-26 and AY 2026-27. {direction}",
        omit_node=omit_node,
        reverse=reverse,
        transport=transport,
    )
    assert "400000 - 350000 = 50000" not in answer.content
    assert "350,000" in answer.content and "400,000" in answer.content
    assert {c.chunk_id for c in answer.citations} == {s.chunk_id for s in sources}
    assert provider.checkpoint.content == answer.content
    calculation = provider.checkpoint.finalization.calculations
    if reverse:
        assert "350000 - 400000 = -50000" in answer.content
        assert answer.terminal_outcome.outcome == "answered"
        assert calculation["status"] == "verified"
    else:
        assert answer.terminal_outcome.unresolved_requirement_ids == [delta]
        assert calculation["published"] == [] and calculation["status"] == "failed"


@pytest.mark.parametrize("transport", ["regular", "sse"])
@pytest.mark.parametrize(
    "reject,keep,pending", [("350,000", "400,000", "R2"), ("400,000", "350,000", "R4")]
)
async def test_rejected_operand_blocks_equation_before_publication(
    transport, reject, keep, pending
):
    answer, provider, _, _, delta, equation = await comparison_turn(
        omit_node=True,
        question="Compare thresholds. AY 2026-27 minus AY 2025-26.",
        transport=transport,
        reject_amount=reject,
    )
    assert reject not in answer.content and keep in answer.content
    assert equation not in answer.content and "50000" not in answer.content
    assert not any(c.calculation_references for c in answer.claims)
    assert answer.terminal_outcome.outcome == "partial"
    assert answer.terminal_outcome.unresolved_requirement_ids == [pending, delta]
    assert provider.checkpoint.content == answer.content
    calculation = provider.checkpoint.finalization.calculations
    assert calculation["published"] == [] and calculation["status"] == "failed"


@pytest.mark.parametrize(
    "request_text,quote,expected",
    [
        ("Compare thresholds for AY 2025-26 and AY 2026-27.", "Compare thresholds", None),
        (
            "Compare AY 2025-26 and AY 2026-27. Avoid calculating the difference.",
            "difference",
            None,
        ),
        (
            "Compare AY 2025-26 and AY 2026-27. Explain the difference in rules.",
            "difference",
            None,
        ),
        ("AY 2025-26 menos AY 2026-27.", "AY 2025-26 menos AY 2026-27", None),
        (
            "Give the difference for AY 2025-26 and AY 2026-27.",
            "difference",
            "absolute_difference",
        ),
        ("AY 2025-26 and AY 2026-27. Do not subtract either amount.", "subtract", None),
        (
            "AY 2025-26 থেকে AY 2026-27 বিয়োগ করে পার্থক্য দেখান।",
            "AY 2025-26 থেকে AY 2026-27 বিয়োগ",
            "unordered_difference",
        ),
    ],
)
def test_planner_operation_needs_an_attested_operator(request_text, quote, expected):
    from app.modules.conversations.services.evidence_repair_service import (
        _prepare_search_plan,
        _SearchPlan,
    )

    plan = _SearchPlan.model_validate(
        {
            "queries": [],
            "requirements": [
                {"requirement_id": "A", "description": "Fee for AY 2025-26"},
                {"requirement_id": "B", "description": "Fee for AY 2026-27"},
                {
                    "requirement_id": "D",
                    "description": "Fee delta",
                    "task_kind": "calculation",
                    "operation": "subtraction",
                    "request_quote": quote,
                    "operator_quote": "menos" if "menos" in quote else None,
                    "depends_on": ["A", "B"],
                    "dependency_purposes": {"A": "calculation_operand", "B": "calculation_operand"},
                },
            ],
        }
    )
    requirements, _, _ = _prepare_search_plan(plan, request_text)
    difference = [r for r in requirements if r.operation]
    if expected:
        assert len(difference) == 1 and difference[0].id == "D"
        assert difference[0].operation == expected
    else:
        assert not difference


def change_verdicts(provider, revise):
    original = provider.generate

    async def generate(messages, **kwargs):
        result = await original(messages, **kwargs)
        if current_request_purpose() != "claim_verification":
            return result
        payload = json.loads(result.content)
        for item, verdict in zip(json.loads(messages[1].content), payload["verdicts"], strict=True):
            revise(item["assertion"], verdict)
        return replace(result, content=json.dumps(payload))

    provider.generate = generate


@pytest.mark.parametrize("transport", ["regular", "sse"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("omit_node", [False, True])
@pytest.mark.parametrize(
    "direction",
    [
        "Give the signed difference from the later year to the earlier year.",
        "Report the difference relative to the more recent assessment.",
        "পরের বছরের তুলনায় আগের বছরের পার্থক্য কী?",
    ],
)
async def test_no_sign_from_an_unbound_direction(direction, reverse, omit_node, transport):
    answer, provider, _, _, delta, _ = await comparison_turn(
        question=f"Compare thresholds for AY 2025-26 and AY 2026-27. {direction}",
        transport=transport,
        reverse=reverse,
        omit_node=omit_node,
    )
    assert "350,000" in answer.content and "400,000" in answer.content
    assert answer.terminal_outcome.unresolved_requirement_ids == [delta]
    assert "50000" not in answer.content and answer.terminal_outcome.coverage == "partial"
    assert provider.checkpoint.content == answer.content
    assert not any(c.calculation_references for c in answer.claims)


@pytest.mark.parametrize("transport", ["regular", "sse"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("plan_order", [["R2", "R4"], ["R4", "R2"]])
async def test_planned_signed_equation_needs_matching_request_and_graph(
    transport, reverse, plan_order
):
    quote = "AY 2025-26 minus AY 2026-27"
    answer, _, _, _, delta, equation = await comparison_turn(
        question=f"Compare thresholds and report {quote}.",
        planned_difference={
            "operation": "subtraction",
            "request_quote": quote,
            "operator_quote": "minus",
            "depends_on": plan_order,
        },
        omitted_difference=False,
        reverse=reverse,
        transport=transport,
    )
    assert "350,000" in answer.content and "400,000" in answer.content
    assert "400000 - 350000 = 50000" not in answer.content
    if reverse and plan_order == ["R2", "R4"]:
        assert equation in answer.content and answer.terminal_outcome.coverage == "complete"
    else:
        assert equation not in answer.content
        assert answer.terminal_outcome.unresolved_requirement_ids == [delta]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "request_text,operator,expected",
    [
        ("Show AY 2025-26 and AY 2026-27 side by side", "and", None),
        ("Please show AY 2025-26 and AY 2026-27 separately", "show", None),
        ("Show FY 2025-26 and AY 2026-27 separately", "and", None),
        ("Show AY 2024-25, AY 2025-26 and AY 2026-27 separately", "and", None),
        ("AY 2025-26 menos AY 2026-27", "menos", None),
        ("AY 2025-26 থেকে AY 2026-27 বিয়োগ", "বিয়োগ", None),
        ("AY 2025-26 minus AY 2026-27", "min", None),
        ("AY 2025-26 minus AY 2026-27", "minus", ["A", "B"]),
        ("Subtract AY 2025-26 from AY 2026-27", "Subtract", ["B", "A"]),
        ("২০২৫-২৬ করবর্ষ \u2212 ২০২৬-২৭ করবর্ষ", "\u2212", None),
        ("করবর্ষ ২০২৫-২৬ \u2212 করবর্ষ ২০২৬-২৭", "\u2212", ["A", "B"]),
    ],
)
def test_semantic_operand_roles_need_independent_validation(
    request_text, operator, expected, reverse
):
    from app.modules.conversations.services.evidence_repair_service import (
        _prepare_search_plan,
        _SearchPlan,
    )

    order = ["B", "A"] if reverse else ["A", "B"]
    plan = _SearchPlan.model_validate(
        {
            "queries": [],
            "requirements": [
                {"requirement_id": "A", "description": "Fee for AY 2025-26"},
                {"requirement_id": "B", "description": "Fee for AY 2026-27"},
                {
                    "requirement_id": "D",
                    "description": "Difference in fees",
                    "task_kind": "calculation",
                    "operation": "subtraction",
                    "request_quote": request_text,
                    "operator_quote": operator,
                    "depends_on": order,
                    "dependency_purposes": dict.fromkeys(order, "calculation_operand"),
                },
            ],
        }
    )
    requirements, _, _ = _prepare_search_plan(plan, request_text)
    authorized = [r.dependencies for r in requirements if r.operation == "subtraction"]
    assert authorized == ([expected] if expected == order else [])
    assert {r.id for r in requirements} >= {"A", "B"}


@pytest.mark.parametrize("transport", ["regular", "sse"])
@pytest.mark.parametrize("correct", [True, False])
async def test_applicability_prerequisite_must_be_approved_before_amount(transport, correct):
    service, provider, conversation, repository, question = journey("tax")

    draft = json.loads(provider.answer())
    draft["segments"][0]["text"] = "The ordinary individual schedule has no assessment year."
    provider.answer = lambda: json.dumps(draft)

    def revise(assertion, verdict):
        if "400,000" not in assertion:
            verdict["status"] = (
                "supported"
                if correct and provider.purposes.count("claim_verification") == 2
                else "unsupported"
            )

    change_verdicts(provider, revise)
    result = await execute_contract(
        service, provider, conversation, repository, question, transport
    )
    assert ("400,000" in result["content"]) == correct
    assert bool(result["citations"]) == correct
    assert repository.add.call_count == 2
    if correct:
        assert result["terminal_outcome"]["outcome"] == "answered"
    else:
        assert not result["claims"] and not result["terminal_outcome"]["supported_requirement_ids"]


@pytest.mark.parametrize("transport", ["regular", "sse"])
@pytest.mark.parametrize(
    "both,attribution", [(False, None), (False, []), (False, ["R1"]), (True, None), (True, ["R1"])]
)
async def test_compound_scope_needs_both_approved_events(transport, both, attribution):
    service, provider, conversation, repository, question = journey()
    requirements, coverage = provider.review()
    draft = json.loads(provider.answer())
    draft["segments"][1]["requirement_ids"] = ["R1"]
    if not both:
        draft["segments"].pop()
    desc = "First deadline and interval between subsequent AGMs"
    requirements[0]["description"] = desc
    check = coverage["checks"][0]
    check.update(
        description=desc,
        answerable_scope=" ".join(c["answerable_scope"] for c in coverage["checks"]),
    )
    check["evidence"][0]["start_line"] = 5
    provider.review = lambda: (requirements[:1], {**coverage, "checks": [check]})
    provider.answer = lambda: json.dumps(draft)

    def revise(assertion, verdict):
        verdict["status"] = (
            "supported" if any(s["text"] == assertion for s in draft["segments"]) else "unsupported"
        )
        if attribution is not None:
            verdict["realized_requirement_ids"] = attribution

    change_verdicts(provider, revise)
    result = await execute_contract(
        service, provider, conversation, repository, question, transport
    )
    assert "18 months" in result["content"] and ("15 months" in result["content"]) == both
    assert result["terminal_outcome"]["coverage"] == ("complete" if both else "partial")
    assert result["terminal_outcome"]["unresolved_requirement_ids"] == ([] if both else ["R1"])
    assert result["grounded"] and result["citations"]


@pytest.mark.parametrize("transport", ["regular", "sse", "get"])
@pytest.mark.parametrize(
    ("scope_shape", "both"),
    [
        ("separate", False),
        ("separate", True),
        ("sentences", False),
        ("sentences", True),
        ("joined", False),
    ],
)
async def test_deadline_and_notice_need_separate_approved_assertions(transport, scope_shape, both):
    service, provider, conversation, repository, _ = journey()
    question = (
        "Under Companies Act 1994, what is the first AGM deadline and what must the notice say?"
    )
    requirements, coverage = provider.review()
    first, notice = coverage["checks"]
    desc = "What the meeting notice must state"
    notice_text = "The notice must specify that the meeting is an annual general meeting."
    requirements[1]["description"] = desc
    notice.update(description=desc, answerable_scope=notice_text)
    draft = json.loads(provider.answer())
    draft["segments"][1]["text"] = notice_text
    merged = scope_shape != "separate"
    if merged:
        desc = "First AGM deadline and what the meeting notice must state"
        requirements[0]["description"] = desc
        scope = f"{first['answerable_scope']} {notice_text}"
        if scope_shape == "joined":
            notice_clause = notice_text[0].lower() + notice_text[1:]
            scope = f"{first['answerable_scope'].rstrip('.')} and {notice_clause}"
        first.update(description=desc, answerable_scope=scope)
        first["evidence"][0]["start_line"] = 5
        requirements.pop()
        coverage["checks"].pop()
        draft["segments"][1]["requirement_ids"] = ["R1"]
    if not both:
        draft["segments"].pop()
    provider.review = lambda: (requirements, coverage)
    provider.answer = lambda: json.dumps(draft)

    def approve_only_delivered(assertion, verdict):
        match = next((s for s in draft["segments"] if s["text"] == assertion), None)
        # Model the verifier's narrower-fact verdict for a shared requirement.
        completes = match and scope_shape != "joined"
        verdict.update(
            status="supported" if match else "unsupported",
            realized_requirement_ids=match["requirement_ids"] if completes else [],
        )

    change_verdicts(provider, approve_only_delivered)
    result = await execute_contract(
        service, provider, conversation, repository, question, transport
    )
    assert "18 months" in result["content"] and (notice_text in result["content"]) == both
    assert result["grounded"] and result["citations"]
    assert result["terminal_outcome"]["coverage"] == ("complete" if both else "partial")
    assert result["terminal_outcome"]["unresolved_requirement_ids"] == (
        [] if both else ["R1" if merged else "R2"]
    )
    assert service._runner._verified_checkpoint.restore().content == result["content"]


@pytest.mark.parametrize("transport", ["regular", "sse", "get"])
@pytest.mark.parametrize("kind", ["agm", "tax"])
async def test_only_material_notice_blocks_completion(transport, kind):
    service, provider, conversation, repository, question = journey(kind)
    draft = json.loads(provider.answer())
    draft["notices"] = [
        {"kind": "unresolved_applicability", "proof_ids": [str(provider.source.chunk_id)]}
    ]
    provider.answer = lambda: json.dumps(draft)
    result = await execute_contract(
        service, provider, conversation, repository, question, transport
    )
    terminal = result["terminal_outcome"]
    assert result["grounded"] and result["citations"]
    if kind == "tax":
        assert "400,000" in result["content"] and terminal["unresolved_requirement_ids"] == ["R2"]
    assert terminal["requested_scope"]["applicability_requested"] is (kind == "tax")
    assert terminal["coverage"] == ("partial" if kind == "tax" else "complete")
    assert provider.purposes.count("claim_verification") == 1
    assert (
        service._runner._verified_checkpoint.restore().finalization.terminal.coverage
        == terminal["coverage"]
    )


async def test_incomplete_publication_does_not_duplicate_attempts():
    from unittest.mock import MagicMock

    service, provider, conversation, repository, question = journey()
    service._diagnostic_repository = MagicMock()
    change_verdicts(provider, lambda assertion, verdict: verdict.update(publication_complete=False))
    result = await execute_contract(
        service, provider, conversation, repository, question, "regular"
    )
    assert result["terminal_outcome"]["reason_code"] == "incomplete_publication"
    summary = service._diagnostic_repository.add.call_args.args[0].summary
    assert summary["attempted_claim_counts"] == {
        "factual": 2,
        "supported": 2,
        "unverified": 0,
        "unsupported": 0,
    }
    assert len(summary["publication_rejections"]) == 2
    for row in summary["publication_rejections"]:
        assert row["reason"] == "incomplete_assertion" and row["correctable"]
        assert len(row["binding"]) == len(row["scope"]) == 64 and "text" not in row


@pytest.mark.parametrize("transport", ["regular", "sse"])
@pytest.mark.parametrize("failure", ["duration", "mixed", "verifier_schema", "unavailable"])
async def test_negative_evidence_is_distinct_from_verifier_failure(transport, failure):
    from app.platform.providers.errors import ProviderError

    service, provider, conversation, repository, question = journey(failure=failure)
    draft = json.loads(provider.answer())
    draft["segments"][0]["text"] = draft["segments"][0]["text"].replace("18 months", "99 months")
    if failure == "duration":
        draft["segments"][1]["text"] = draft["segments"][1]["text"].replace(
            "15 months", "77 months"
        )
    provider.answer = lambda: json.dumps(draft)
    if failure == "unavailable":
        original = provider.generate

        async def generate(messages, **kwargs):
            if current_request_purpose() == "claim_verification":
                raise ProviderError("unavailable", provider_name="fixture")
            return await original(messages, **kwargs)

        provider.generate = generate
    elif failure != "verifier_schema":
        change_verdicts(
            provider,
            lambda assertion, verdict: verdict.update(
                status="supported"
                if "99 months" in assertion or "77 months" in assertion
                else "unsupported"
            ),
        )
    result = await execute_contract(
        service, provider, conversation, repository, question, transport
    )
    terminal = result["terminal_outcome"]
    assert not result["claims"] and not result["citations"]
    if failure in {"mixed", "duration"}:
        assert "duration" in result["metadata"]["rejected_draft"]["verification_methods"]
        assert terminal["outcome"] == "insufficient_evidence"
        assert terminal["reason_code"] == "unsupported_by_evidence"
        assert "internal" not in result["content"]
    else:
        assert terminal["outcome"] == "verification_failed"
        assert terminal["reason_code"] == (
            "verifier_schema_invalid" if failure == "verifier_schema" else "verifier_unavailable"
        )


@pytest.mark.parametrize(
    "first,second",
    [
        ("The first AGM is due in 18 months.", "The next AGM must follow within 18 months."),
        (
            "প্রথম বার্ষিক সাধারণ সভা ১৮ মাসের মধ্যে করতে হবে।",
            "পরবর্তী বার্ষিক সাধারণ সভা ১৮ মাসের মধ্যে করতে হবে।",
        ),
    ],
)
def test_same_quantity_for_two_events_needs_two_bindings(first, second):
    from app.modules.conversations.grounding_service import compound_result_missing

    scope = (
        "The first AGM may be held within 18 months from incorporation. "
        "The interval between one AGM and the next must not exceed 18 months."
    )
    assert compound_result_missing(scope, [first, first])
    assert not compound_result_missing(scope, [first, second])


@pytest.mark.parametrize(
    "amount,condition",
    [
        ("The application fee is USD 50.", "Applicants must include a signed declaration."),
        ("আবেদনের ফি ৫০ টাকা।", "আবেদনের সাথে স্বাক্ষরিত ঘোষণা দিতে হবে।"),
    ],
)
def test_approved_text_cannot_be_replaced_by_an_unrelated_fact(amount, condition):
    from app.modules.conversations.grounding_service import compound_result_missing

    scope = f"{condition} {amount}"
    assert compound_result_missing(scope, [amount, "The office accepts applications."])
    assert compound_result_missing(scope, [condition, condition])
    assert not compound_result_missing(scope, [amount, condition])
