"""Offline answer-path controls for independent assessment and recovery."""

import json
import uuid
from dataclasses import replace

import pytest

from app.modules.conversations.grounding_service import (
    _bounded_entailment_guard,
    _states_table_locator,
)
from app.modules.conversations.quantities import normalize_quantities
from app.modules.conversations.schemas.message import ClaimVerification
from app.modules.conversations.services.evidence_repair_service import (
    CoverageVerdict,
    _guard_review_fulfillment,
    _independent_review,
    _prepare_search_plan,
    _SearchPlan,
    _unproven_requested_scope,
)
from app.modules.conversations.services.message_execution_runner_service import (
    _requires_current_rule_coverage,
)
from app.platform.domain.content_hash import content_hash
from app.platform.providers.request_work import current_request_purpose
from tests.unit.modules.conversations.test_phase2_completion import execute_contract
from tests.unit.modules.conversations.test_post_qa_contract import journey

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("transport", ["regular", "sse", "get"])
@pytest.mark.parametrize(
    "defect", ["damaged_caption", "bad_locator", "optional_exclusions", "implicit_locator"]
)
async def test_partial_table_retains_only_verified_amount(transport, defect):
    service, provider, conversation, repository, question = journey("threshold", combined=True)
    source = provider.source
    requirements, review = provider.review()
    answer = provider.answer()
    provider.answer = lambda: answer
    if defect == "damaged_caption":
        label = "Additional reference table.\nIncomplete extraction ("
        bad = replace(
            source,
            chunk_id=uuid.uuid4(),
            content=label,
            chunk_hash=content_hash(label),
            char_end=source.char_start + len(label) if source.char_start is not None else None,
            metadata={**source.metadata, "partial_extraction": False},
        )
        service._retrieval.retrieve.return_value.chunks.append(bad)
        review["checks"][1]["evidence"].append(
            {"chunk_id": str(bad.chunk_id), "start_line": 1, "end_line": 1}
        )
    elif defect == "implicit_locator":
        requirements[1]["description"] += " according to the rate table"
    else:
        requirements.append(
            {
                "requirement_id": "where",
                "description": "Exact table designation",
                "origin": "explicit_user_request",
                "requested_locator": "table",
                "request_quote": "Which table",
            }
        )
        invalid = defect == "bad_locator"
        review["checks"].append(
            {
                "requirement_id": "where",
                "supported": invalid,
                "fulfillment": "full" if invalid else "none",
                "answerable_scope": "REJECTED-LOCATOR",
                "evidence": [{"chunk_id": str(source.chunk_id), "start_line": 300, "end_line": 305}]
                if invalid
                else [],
            }
        )
        if not invalid:
            review.update(
                complete=False,
                missing=["Exact table designation"],
                partial_answer={"scope": "threshold", "requirement_ids": ["R2"], "exclusions": []},
            )
    provider.review = lambda: (requirements, review)
    result = await execute_contract(
        service, provider, conversation, repository, question + " Which table?", transport
    )
    assert result["terminal_outcome"]["outcome"] == "partial"
    assert result["grounded"] and "400,000" in result["content"]
    assert len(result["citations"]) == 1
    assert str(result["citations"][0]["chunk_id"]) == str(source.chunk_id)
    assert "REJECTED-LOCATOR" not in json.dumps(result)
    assert provider.purposes == ["recovery_planning", "answer_generation", "claim_verification"]


@pytest.mark.parametrize(
    "condition",
    [
        "An exception applies (",
        "This schedule was repealed (",
        "শুধু এই ক্ষেত্রে প্রযোজ্য (",
        "Table\nExcept for non-residents (",
        "Table\nException for employees (",
        "Table\nSuperseded (",
        "Table\nব্যতিক্রম (",
    ],
)
def test_damaged_qualifier_is_never_dropped_from_proof(condition):
    _, provider, *_ = journey("threshold", combined=True)
    source = provider.source
    broken = replace(
        source, chunk_id=uuid.uuid4(), content=condition, chunk_hash=content_hash(condition)
    )
    requirements, review = provider.review()
    review["checks"][1]["evidence"].append(
        {"chunk_id": str(broken.chunk_id), "start_line": 1, "end_line": 1}
    )
    content = _independent_review(
        json.dumps(review), CoverageVerdict, [source, broken], None, requirements, None
    )
    parsed = CoverageVerdict.model_validate_json(content)
    assert not parsed.complete and parsed.checks[0].supported and not parsed.checks[1].supported


def test_age_and_money_in_personal_question_have_distinct_roles():
    for text in ["I am 35 years old. Salary Tk 12 lakh.", "আমার বয়স ৩৫। বেতন ১২ লাখ টাকা।"]:
        amounts = normalize_quantities(text)
        assert any(q.role == "age" and q.value == 35 for q in amounts)
        assert [q.value for q in amounts if q.kind == "money"] == [1200000]


def test_permission_is_distinct_from_personal_obligation():
    plan = _SearchPlan.model_validate(
        {
            "queries": [],
            "requirements": [
                {"requirement_id": "age", "description": "Age exception", "deliverable": False},
                {
                    "requirement_id": "duty",
                    "description": "Mandatory online filing",
                    "origin": "explicit_user_request",
                    "depends_on": ["age"],
                    "dependency_purposes": {"age": "applicability"},
                },
            ],
        }
    )
    base = "আমার বয়স ৬৭। অনলাইনে দাখিল করা কি বাধ্যতামূলক?"
    requirements, _, _ = _prepare_search_plan(plan, base + " চাইলে কি অনলাইনে দাখিল করতে পারব?")
    permission = next(r for r in requirements if r.id == "requested_permission")
    assert permission.deliverable and permission.depends_on == ["age"]
    assert not any(r.id == "requested_permission" for r in _prepare_search_plan(plan, base)[0])


def test_time_bounds_are_event_specific_and_keep_direction():
    question = "প্রথম সভা কবে করতে হয়? এরপর সর্বোচ্চ কত মাস বিরতি দেওয়া যায়?"
    assert _requires_current_rule_coverage(question, [])
    source = "দুটি বার্ষিক সাধারণ সভার মধ্যে ১৫ মাসের বেশি বিরতি রাখা যাবে না।"
    claim = "দুটি বার্ষিক সাধারণ সভার মধ্যে সর্বোচ্চ ১৫ মাস বিরতি রাখা যায়।"
    assert _bounded_entailment_guard(claim, source) is None
    assert _bounded_entailment_guard(claim.replace("১৫", "১৮"), source) is not None
    assert _bounded_entailment_guard(claim.replace("সর্বোচ্চ", "সর্বনিম্ন"), source) is not None
    assert _unproven_requested_scope("AY 2026-27", "FY 2026-27")
    assert not _unproven_requested_scope("AY 2026-27", "২০২৬-২০২৭ করবর্ষ")


@pytest.mark.parametrize(
    "source,good,bad",
    [
        (
            "প্রথম বার্ষিক সাধারণ সভা ১৮ মাসের মধ্যে হয়। "
            "দুটি বার্ষিক সাধারণ সভার মধ্যে ১৫ মাসের বেশি বিরতি রাখা যাবে না।",
            "The interval between AGMs is at most 15 months.",
            [
                f"The interval between AGMs is {bound} 15 months."
                for bound in ("at least", "less than", "under")
            ],
        ),
        (
            "The first AGM is held within 18 months. "
            "The interval between AGMs is at most 15 months.",
            "দুটি বার্ষিক সাধারণ সভার মধ্যে সর্বোচ্চ ১৫ মাস বিরতি হয়।",
            [
                "দুটি বার্ষিক সাধারণ সভার মধ্যে কমপক্ষে ১৫ মাস বিরতি হয়।",
                "দুটি বার্ষিক সাধারণ সভার মধ্যে ১৫ মাসের কম বিরতি হয়।",
            ],
        ),
    ],
)
def test_translated_duration_keeps_inclusive_upper_bound(source, good, bad):
    assert _bounded_entailment_guard(good, source) is None
    for claim in bad:
        assert _bounded_entailment_guard(claim, source) is ClaimVerification.UNSUPPORTED


def test_table_locator_needs_a_real_designation():
    quote = "Table A. First Tk 400,000 at zero rate."
    assert _states_table_locator("The rate is in Table A.", quote, [])
    assert not _states_table_locator("The rate is in the exact table.", quote, [])
    assert not _states_table_locator("The rate is in Table B.", quote, [])
    assert not _requires_current_rule_coverage("When must a refund be requested and paid?", [])
    assert _requires_current_rule_coverage("When must a company hold its first AGM?", [])


@pytest.mark.parametrize("mismatch", ["", "year", "subject", "build", "jurisdiction", "adverse"])
def test_complementary_sources_need_independent_matching_scope(mismatch):
    _, provider, *_ = journey("threshold", combined=True)
    requirements, review = provider.review()
    requirements[1]["dependency_purposes"] = {"R1": "applicability"}
    plan = _SearchPlan.model_validate({"requirements": requirements, "queries": []})
    context = []
    for index, text in enumerate(
        [
            "AY 2026-27 ordinary individuals use this schedule.",
            "AY 2026-27 ordinary individuals have a zero band of Tk 400,000.",
        ]
    ):
        if index and mismatch == "year":
            text = text.replace("AY 2026-27", "AY 2025-26")
        meta = {
            **provider.source.metadata,
            "source_revision_id": str(uuid.uuid4()),
            "subject_category": "company" if index and mismatch == "subject" else "individual",
            "jurisdiction": None if mismatch == "jurisdiction" else "BD",
        }
        if index and mismatch == "build":
            meta["index_build_id"] = "other"
        if index and mismatch == "adverse":
            meta["source_relationships"] = [
                {
                    "target_revision_id": context[0].metadata["source_revision_id"],
                    "source_revision_id": meta["source_revision_id"],
                    "applicable": False,
                    "replacement_scope_verified": False,
                }
            ]
        chunk = replace(
            provider.source,
            chunk_id=uuid.uuid4(),
            document_id=uuid.uuid4(),
            content=text,
            chunk_hash=content_hash(text),
            metadata=meta,
        )
        context.append(chunk)
        review["checks"][index]["evidence"] = [{"chunk_id": str(chunk.chunk_id), "quote": text}]
    guarded = _guard_review_fulfillment(
        CoverageVerdict.model_validate(review), plan.requirements, context, "AY 2026-27 threshold"
    )
    assert (guarded.checks[1].fulfillment == "full") == (not mismatch)


@pytest.mark.parametrize("state", ["omitted", "malformed", "rejected", "invalid_plan"])
async def test_initial_coverage_diagnostics_exclude_invalid_provider_data(state):
    service, provider, conversation, repository, question = journey("threshold", combined=True)
    generate = provider.generate
    private = "REJECTED-PRIVATE-TEXT"

    async def inject(messages, **kwargs):
        result = await generate(messages, **kwargs)
        if current_request_purpose() not in {"recovery_planning", "structured_response_retry"}:
            return result
        payload = json.loads(result.content)
        if state == "omitted":
            del payload["coverage"]
        elif state == "malformed":
            payload["coverage"] = {"checks": private}
        elif state == "rejected":
            for check in payload["coverage"]["checks"]:
                check["evidence"][0]["start_line"] = 1000
                check["evidence"][0]["end_line"] = 1000
        else:
            payload[private] = private
        return replace(result, content=json.dumps(payload))

    provider.generate = inject
    result = await execute_contract(
        service, provider, conversation, repository, question, "regular"
    )
    diagnostics = result["metadata"]["knowledge_repair"]
    assert private not in json.dumps(result)
    if state == "invalid_plan":
        assert diagnostics["validation_errors"] == [{"type": "extra_forbidden", "loc": ["field"]}]
        assert diagnostics["validation_failure"]["issues"] == [
            {"type": "extra_forbidden", "path": "field"}
        ]
    else:
        assert diagnostics["initial_coverage_status"] == state
