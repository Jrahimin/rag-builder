"""Shared proof never grants permission to publish an omitted fact."""

import json
from dataclasses import replace

import pytest

from app.modules.conversations.grounding_service import _answer_segments
from app.platform.providers.request_work import current_request_purpose
from tests.unit.modules.conversations.test_phase2_completion import execute_contract
from tests.unit.modules.conversations.test_post_qa_contract import journey

pytestmark = pytest.mark.unit


def omitted_journey(*, invalid_scope=False, omit=True):
    service, provider, conversation, repository, question = journey()
    review_original = provider.review

    def review():
        requirements, coverage = review_original()
        coverage["checks"][0]["answerable_scope"] += (
            " If held within that time, another AGM is not needed in the incorporation "
            "year or following year."
        )
        coverage["checks"][1]["answerable_scope"] += (
            " The source separately permits a Registrar extension for subsequent AGMs, "
            "excluding the first AGM."
        )
        coverage["checks"][1]["evidence"][0]["end_line"] = 9
        return requirements, coverage

    provider.review = review
    answer_original = provider.answer

    def answer():
        value = json.loads(answer_original())
        if omit:
            value["segments"] = value["segments"][:1]
        value["notices"] = [
            {"kind": "documentary_scope", "proof_ids": [str(provider.source.chunk_id)]},
            {"kind": "unresolved_applicability", "proof_ids": [str(provider.source.chunk_id)]},
        ]
        return json.dumps(value)

    provider.answer = answer
    generated = provider.generate
    verification_requests = []

    async def generate(messages, **kwargs):
        purpose = current_request_purpose()
        if purpose == "claim_verification":
            assertions = json.loads(messages[1].content)
            verification_requests.append(assertions)
        result = await generated(messages, **kwargs)
        if purpose == "claim_verification":
            allowed = {
                atom
                for check in provider.review()[1]["checks"]
                for atom in _answer_segments(check["answerable_scope"])
            }
            payload = json.loads(result.content)
            for assertion, row in zip(assertions, payload["verdicts"], strict=True):
                row.update(
                    status="supported" if assertion["assertion"] in allowed else "unsupported",
                    failed_dimensions=[] if assertion["assertion"] in allowed else ["scope"],
                )
            if invalid_scope:
                for row in payload["verdicts"]:
                    row["scope_hash"] = "foreign-scope"
            result = replace(result, content=json.dumps(payload))
        return result

    provider.generate = generate
    return service, provider, conversation, repository, question, verification_requests


@pytest.mark.parametrize("transport", ["regular", "sse", "get"])
async def test_omitted_requirement_keeps_approved_sibling_without_reverification(transport):
    service, provider, conversation, repository, question, requests = omitted_journey()
    answer = await execute_contract(
        service, provider, conversation, repository, question, transport
    )
    assert "18 months" in answer["content"] and "15 months" not in answer["content"]
    assert "incorporation year or following year" in answer["content"]
    assert "Registrar extension" not in answer["content"]
    # The draft explicitly left personal applicability open. Publish the
    # verified general rule without claiming the personal question was settled.
    assert answer["terminal_outcome"]["unresolved_requirement_ids"] == ["R1", "R2"]
    assert answer["terminal_outcome"]["supported_requirement_ids"] == []
    deadline, exception = answer["claims"]
    assert deadline["requirement_ids"] == ["R1"]
    assert exception["requirement_ids"] == []
    assert all(c["verification"] == "supported" for c in answer["claims"])
    assert any(n["kind"] == "unresolved_applicability" for n in answer["notices"])
    assert len(requests) == 1


async def test_complete_draft_does_not_add_correction_or_verifier_call():
    service, provider, conversation, repository, question, requests = omitted_journey(omit=False)
    answer = await execute_contract(
        service, provider, conversation, repository, question, "regular"
    )
    assert "18 months" in answer["content"] and "15 months" in answer["content"]
    assert len(requests) == 1


async def test_initial_verifier_protocol_failure_cannot_trigger_omission_repair():
    service, provider, conversation, repository, question, requests = omitted_journey(
        invalid_scope=True
    )
    answer = await execute_contract(
        service, provider, conversation, repository, question, "regular"
    )
    assert answer["grounded"] is False
    assert len(requests) == 1
