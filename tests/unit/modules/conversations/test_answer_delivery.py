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
        "compute the difference",
        "পার্থক্য",
    ],
)
async def test_missing_difference_uses_verified_decimal_node(request_text):
    question = f"Compare thresholds for AY 2025-26 and AY 2026-27 and {request_text}."
    answer, provider, _, repository, _, equation = await comparison_turn(
        question=question, omit_node=True
    )
    assert answer.terminal_outcome.outcome == "answered", answer.content
    assert equation in answer.content
    assert provider.purposes.count("claim_verification") == 1
    assert (
        repository.add.call_args.args[0].message_metadata["execution"]["terminal"]["coverage"]
        == "complete"
    )


@pytest.mark.parametrize(
    "request_text",
    ["compare", "compare but do not calculate the difference", "compare and calculate a total"],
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
