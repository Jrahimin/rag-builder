"""Direct answer contract v3: parse, checked steps and signed binding."""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.modules.conversations.answer_draft import parse_direct_draft
from app.modules.conversations.grounding_service import _direct_values_bound, check_steps

pytestmark = pytest.mark.unit


def chunk(text, table=None):
    return SimpleNamespace(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        content=text,
        metadata={"table_id": table} if table else {},
    )


def operand(text):
    # Shorthand: "600" is a number, "10%" a rate, anything else an earlier step id.
    if text[0].isdigit():
        return {"value": Decimal(text.rstrip("%")), "percent": text.endswith("%"), "step": None}
    return {"value": None, "percent": False, "step": text}


def step(key, operation, operands, result, *proof, bands=()):
    """A parsed step, as ``parse_direct_draft`` hands it to ``check_steps``."""
    return {
        "id": key,
        "label": key,
        "operation": operation,
        "operands": [operand(o) for o in operands],
        "bands": [
            {"width": None if w is None else Decimal(w), "rate_percent": Decimal(r)}
            for w, r in bands
        ],
        "result": Decimal(result),
        "proof_ids": [str(c.chunk_id) for c in proof],
    }


def test_parse_assigns_parts_from_structure_and_types_step_numbers():
    rows = [chunk("Fee: USD 100."), chunk("Rate 10%.")]
    typed = {"value": 100, "percent": False, "step": None}
    content = {
        "parts": [
            {
                "ask": "fee",
                "segments": [{"text": "The fee is USD 100. [E1]", "proof_ids": ["E1"]}],
                "gap": None,
            },
            {"ask": "tax", "segments": [], "gap": "private"},
        ],
        "details": [{"text": "Tax is USD 10.", "proof_ids": ["S1"]}],
        "steps": [
            {
                "id": "S1",
                "label": "Tax",
                "operation": "multiplication",
                "operands": [typed, {"value": 10, "percent": True, "step": None}],
                "bands": [],
                "result": 10,
                # A step id among a step's proofs is ignored, not fatal.
                "proof_ids": ["E1", "E2", "S1"],
            },
            {
                "id": "S2",
                "label": "Text number",
                "operation": "addition",
                "operands": [{"value": "Tk 100", "percent": False, "step": None}],
                "bands": [],
                "result": 100,
                "proof_ids": ["E1"],
            },
        ],
    }
    _, draft = parse_direct_draft(json.dumps(content), rows)
    first, second = draft["segments"]
    assert first["text"] == "The fee is USD 100." and first["part"] == 0
    assert second["part"] is None and second["steps"] == ["S1"]
    # Borrowed step excerpts are added only once the step passes its check.
    assert second["proof_ids"] == []
    assert draft["parts"] == ["fee", "tax"] and draft["gaps"] == [{"part": 1, "text": "private"}]
    assert list(draft["steps"]) == ["S1"] and draft["steps"]["S1"]["result"] == Decimal(10)
    assert {"type": "invalid_calculation", "path": "steps.1"} in draft["issues"]


def test_checked_steps_need_provenance_units_and_exact_arithmetic():
    source = chunk("Fee: USD 600. Tax rate 10%.")
    user = "I earned USD 50."
    cases = {
        "ok": step("ok", "multiplication", ["600", "10%"], "60", source),
        "user": step("user", "addition", ["600", "50"], "650", source),
        "free": step("free", "multiplication", ["600", "12"], "7200", source),
        "rate": step("rate", "multiplication", ["600", "10"], "6000", source),
        "units": step("units", "addition", ["600", "10%"], "600.1", source),
        "wrong": step("wrong", "subtraction", ["600", "50"], "500", source),
        "dep": step("dep", "subtraction", ["600", "wrong"], "100", source),
        "chain": step("chain", "subtraction", ["600", "ok"], "540", source),
    }
    passed, failed = check_steps(cases, [source], user, {})
    assert set(passed) == {"ok", "user", "chain"}
    assert failed == {
        "free": "unattested_operand",
        "rate": "rate_as_number",
        "units": "incompatible_units",
        "wrong": "arithmetic_mismatch",
        "dep": "dependency_failed",
    }
    assert passed["chain"]["dependencies"] == ["ok"] and passed["ok"]["rates"] == [10]


def test_ordered_brackets_use_one_table_and_the_rest():
    first = chunk("First Tk 400,000 | 0%\nRest | 10%", table="t1")
    other = chunk("Next Tk 300,000 | 15%", table="t2")
    user = "My income is Tk 600,000."
    steps = {
        "S1": step(
            "S1", "ordered_brackets", ["600000"], "20000", first, bands=[(400000, 0), (None, 10)]
        ),
        "S2": step(
            "S2",
            "ordered_brackets",
            ["600000"],
            "30000",
            first,
            other,
            bands=[(400000, 0), (300000, 15)],
        ),
    }
    passed, failed = check_steps(steps, [first, other], user, {})
    assert passed["S1"]["value"] == Decimal(20000)
    assert failed == {"S2": "mixed_tables"}


def test_signed_results_bind_only_through_cited_steps():
    cited = [SimpleNamespace(content="Tk 400,000 and Tk 350,000")]
    text = "The limit rose by Tk 50,000."
    assert not _direct_values_bound(text, cited, {})
    assert _direct_values_bound(text, cited, {}, derived=frozenset({Decimal(50000)}))
    signed = "The difference is \u2212Tk 50,000."
    assert not _direct_values_bound(signed, cited, {})
    assert _direct_values_bound(signed, cited, {}, derived=frozenset({Decimal(-50000)}))
    # Bullets, ranges and spaced label dashes are not signs.
    for text in (
        "- Tk 400,000 is the threshold.",
        "AY 2026-27 - Tk 400,000.",
        "The band runs from Tk 350,000-Tk 400,000.",
        "সীমা - ৳৪,০০,০০০।",  # noqa: RUF001
    ):
        assert _direct_values_bound(text, cited, {}), text


BRACKETS = "AY 2026-27 individual rate table\nFirst Tk 400,000 | 0%\nRest | 10%"


@pytest.mark.parametrize("case", ["passes", "wrong_arithmetic", "step_rejected"])
async def test_step_journey_publishes_only_what_its_steps_support(case):
    from tests.unit.modules.conversations.test_post_qa_contract import checked, direct_turn

    answer_text = "Your tax for AY 2026-27 is Tk 20,000."
    rule = "The first Tk 400,000 is taxed at 0%."

    def verify(batch):
        result = checked(batch)
        if case == "step_rejected":
            for verdict, item in zip(result["verdicts"], reversed(batch["items"]), strict=True):
                if item["text"].startswith("Tax"):
                    verdict.update(status="unsupported", reason="applicability")
        return result

    answer, _ = await direct_turn(
        "I earned Tk 600,000. What is my tax for AY 2026-27?",
        [BRACKETS],
        {
            "parts": [
                {
                    "ask": "tax for AY 2026-27",
                    "segments": [{"text": answer_text, "proof_ids": ["S1", "E1"]}],
                    "gap": None,
                }
            ],
            "details": [{"text": rule, "proof_ids": ["E1"]}],
            "steps": [
                {
                    "id": "S1",
                    "label": "Tax",
                    "operation": "ordered_brackets",
                    "operands": [{"value": 600000, "percent": False, "step": None}],
                    "bands": [
                        {"width": 400000, "rate_percent": 0},
                        {"width": None, "rate_percent": 10},
                    ],
                    "result": 21000 if case == "wrong_arithmetic" else 20000,
                    "proof_ids": ["E1"],
                },
                {
                    # A passing step no answer uses is not published (F3).
                    "id": "S9",
                    "label": "Unused",
                    "operation": "addition",
                    "operands": [
                        {"value": 400000, "percent": False, "step": None},
                        {"value": 600000, "percent": False, "step": None},
                    ],
                    "bands": [],
                    "result": 1000000,
                    "proof_ids": ["E1"],
                },
            ],
        },
        verify,
    )
    assert rule in answer.content and "Unused" not in answer.content
    if case == "passes":
        assert answer.content.startswith(answer_text) and "= 20,000" in answer.content
        assert answer.terminal_outcome.outcome == "answered"
    else:
        assert "20,000" not in answer.content and "21,000" not in answer.content
        assert answer.terminal_outcome.outcome == "partial"
        assert answer.content.endswith("sources: tax for AY 2026-27.")


def test_an_answer_may_restate_the_years_its_source_covers():
    from app.modules.conversations.turn_resolution import normalize_request_scope

    question = "What is the tax-free threshold for AY 2026-27?"
    scope = normalize_request_scope(question, message_id=uuid.uuid4()).model_dump(mode="json")
    both = chunk("AY 2026-27 and AY 2027-28 rates\nFirst Tk 400,000 | 0%")
    fiscal = chunk("FY 2026-27 rates\nFirst Tk 400,000 | 0%")
    claim = "The table for 2026-27 and 2027-28 sets the first Tk 400,000 at zero."
    assert _direct_values_bound(claim, [both], scope)
    # The requested year keeps its kind: an FY row does not prove an AY threshold.
    assert not _direct_values_bound("For 2026-27 the first Tk 400,000 is at zero.", [fiscal], scope)


def test_drafting_and_verifier_share_the_no_yes_or_no_from_silence_rule():
    from app.modules.conversations.prompts.registry import DIRECT_ANSWER, GROUNDED_PROMPT_VERSION
    from app.modules.conversations.services.claim_entailment_service import _DIRECT_CHECK

    drafting = " ".join(DIRECT_ANSWER.split())
    verifier = " ".join(_DIRECT_CHECK.split())
    assert GROUNDED_PROMPT_VERSION == "v60"
    assert "Answer yes or no only when an excerpt states the rule that decides it." in drafting
    assert "the cited provisions do or do not say is fine;" in verifier
    assert "even when worded about the cited provisions" in verifier


def _bracket_step(key, result=20000):
    return {
        "id": key,
        "label": "Tax",
        "operation": "ordered_brackets",
        "operands": [{"value": 600000, "percent": False, "step": None}],
        "bands": [{"width": 400000, "rate_percent": 0}, {"width": None, "rate_percent": 10}],
        "result": result,
        "proof_ids": ["E1"],
    }


async def _turn(question, segment_text, proof_ids, steps):
    from tests.unit.modules.conversations.test_post_qa_contract import checked, direct_turn

    answer, _ = await direct_turn(
        question,
        [BRACKETS],
        {
            "parts": [
                {
                    "ask": "tax for AY 2026-27",
                    "segments": [{"text": segment_text, "proof_ids": proof_ids}],
                    "gap": None,
                }
            ],
            "details": [],
            "steps": steps,
        },
        checked,
    )
    return answer


async def test_a_segment_depends_on_the_steps_it_cites_even_for_their_inputs():
    # The segment states the user's Tk 600,000 (S1's operand) and S2's result, citing both.
    # Citing S1 makes its operand part of what the segment may state.
    subtract = {
        "id": "S2",
        "label": "After credit",
        "operation": "subtraction",
        "operands": [
            {"value": None, "percent": False, "step": "S1"},
            {"value": 5000, "percent": False, "step": None},
        ],
        "bands": [],
        "result": 15000,
        "proof_ids": ["E1"],
    }
    answer = await _turn(
        "I earned Tk 600,000 and Tk 5,000 tax was already deducted. What is my tax for AY 2026-27?",
        "On Tk 600,000 for AY 2026-27 the balance is Tk 15,000 after the Tk 5,000.",
        ["S1", "S2", "E1"],
        [_bracket_step("S1"), subtract],
    )
    assert (
        answer.content.startswith("On Tk 600,000") and answer.terminal_outcome.outcome == "answered"
    )


@pytest.mark.parametrize("cites", [True, False])
async def test_equal_results_need_a_citation_to_say_which_step_a_number_came_from(cites):
    # Two checked steps both give Tk 20,000. A bare number cannot say which one it is.
    answer = await _turn(
        "I earned Tk 600,000. What is my tax for AY 2026-27?",
        "Your tax for AY 2026-27 is Tk 20,000.",
        ["S1", "E1"] if cites else ["E1"],
        [_bracket_step("S1"), _bracket_step("S3")],
    )
    if cites:
        assert (
            answer.content.startswith("Your tax") and answer.terminal_outcome.outcome == "answered"
        )
    else:
        assert "Tk 20,000" not in answer.content.split("\n")[0]
        assert answer.terminal_outcome.outcome != "answered"
