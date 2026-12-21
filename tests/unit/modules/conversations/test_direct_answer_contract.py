"""Direct answer contract v3: parse, checked steps and signed binding."""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.modules.conversations.answer_draft import parse_direct_draft
from app.modules.conversations.grounding_service import _calculation_figures_bound, check_steps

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
    assert draft["parts"] == ["fee", "tax"] and "gaps" not in draft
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
    assert set(passed) == {"ok", "user", "chain", "wrong", "dep"}
    assert failed == {
        "free": "unattested_operand",
        "rate": "rate_as_number",
        "units": "incompatible_units",
    }
    # A wrong result over attested operands is replaced by the code's value, and
    # a dependant recomputes from it.
    assert passed["wrong"]["value"] == Decimal(550) and passed["wrong"]["corrected_from"] == 500
    assert passed["dep"]["value"] == Decimal(50) and passed["dep"]["corrected_from"] == 100
    assert passed["ok"]["corrected_from"] is None
    assert passed["chain"]["dependencies"] == ["ok"] and passed["ok"]["rates"] == [10]


def test_ordered_brackets_use_the_rest_and_need_no_single_table():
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
    # Where a band came from is the verifier's concern, not a gate in code.
    assert passed["S2"]["value"] == Decimal(30000) and failed == {}


def test_an_untraceable_operand_hides_the_step_and_never_rewrites_the_answer():
    source = chunk("First Tk 400,000 | 0%\nRest | 10%")
    steps = {
        # The model mistyped the user's income; code must not "correct" a right result.
        "S1": step(
            "S1", "ordered_brackets", ["602000"], "20000", source, bands=[(400000, 0), (None, 10)]
        ),
        "S2": step("S2", "subtraction", ["S1", "5000"], "15000", source),
    }
    passed, failed = check_steps(steps, [source], "I earned Tk 600,000. I paid Tk 5,000.", {})
    assert passed == {}
    assert failed == {"S1": "unattested_operand", "S2": "dependency_failed"}


def _figures(text, *, cited="First Tk 400,000 | 0%", question="I earned Tk 600,000."):
    source = chunk(cited)
    steps = [{"value": Decimal(20000), "operand_values": [Decimal(600000)], "rates": [10]}]
    return _calculation_figures_bound(text, [source], question, {}, steps)


def test_a_calculation_sentence_may_state_only_figures_it_can_trace():
    # The user's figure, a step's result or operand, and an excerpt's figure all trace.
    assert _figures("On Tk 600,000 the tax is Tk 20,000; the first Tk 400,000 is at 0%.")
    # A rate the step used traces; a figure from nowhere does not.
    assert _figures("Tax of Tk 20,000 is 10% of the excess.")
    assert not _figures("The tax is Tk 27,500.")
    assert not _figures("The tax is Tk 20,000 and the excess is Tk 250,000.")
    # Wording, periods and kinds are not this check's business.
    assert _figures("For 2031-32 only, the tax is Tk 20,000.")


BRACKETS = "AY 2026-27 individual rate table\nFirst Tk 400,000 | 0%\nRest | 10%"


@pytest.mark.parametrize("case", ["passes", "wrong_arithmetic", "step_rejected", "prose_rejected"])
async def test_step_journey_publishes_only_what_its_steps_support(case):
    from tests.unit.modules.conversations.test_post_qa_contract import checked, direct_turn

    # The model's wrong figure is restated with the code's value, not refused.
    answer_text = "Your tax for AY 2026-27 is Tk 20,000."
    stated = "Your tax for AY 2026-27 is Tk 21,000." if case == "wrong_arithmetic" else answer_text
    rule = "The first Tk 400,000 is taxed at 0%."

    def verify(batch):
        result = checked(batch)
        if case == "prose_rejected":
            result["settled"] = [0]
            result["verdicts"][-1].update(status="unsupported", reason="applicability")
        if case == "step_rejected":
            for verdict, item in zip(result["verdicts"], reversed(batch["items"]), strict=True):
                if item["text"].startswith("Tax"):
                    verdict.update(status="unsupported", reason="applicability")
        return result

    answer, prepared = await direct_turn(
        "I earned Tk 600,000. What is my tax for AY 2026-27?",
        [BRACKETS],
        {
            "parts": [
                {
                    "ask": "tax for AY 2026-27",
                    "segments": [{"text": stated, "proof_ids": ["S1", "E1"]}],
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
    if case in {"passes", "wrong_arithmetic"}:
        assert answer.content.startswith(answer_text) and "21,000" not in answer.content
        assert "= 20,000" in answer.content and answer.terminal_outcome.outcome == "answered"
    elif case == "prose_rejected":
        assert answer_text not in answer.content and "= 20,000" in answer.content
        assert "could not confirm" not in answer.content
        assert answer.terminal_outcome.outcome == "answered"
    else:
        # Each item stands on its own verdict: the sentence the verifier supported is
        # published, the rejected working line is not, and the mismatch is only counted.
        assert answer.content.startswith(answer_text) and "= 20,000" not in answer.content
        assert answer.terminal_outcome.outcome == "answered"
        assert prepared.retrieval_diagnostics["answer_draft"]["unsupported_step_dependents"] == 1


def test_drafting_and_verifier_share_the_no_yes_or_no_from_silence_rule():
    from app.modules.conversations.prompts.registry import DIRECT_ANSWER, GROUNDED_PROMPT_VERSION
    from app.modules.conversations.services.claim_entailment_service import _DIRECT_CHECK

    drafting = " ".join(DIRECT_ANSWER.split())
    verifier = " ".join(_DIRECT_CHECK.split())
    assert GROUNDED_PROMPT_VERSION == "v65"
    assert "Where a deciding rule is missing" in drafting
    assert "accurate statements of gaps" in verifier
    assert "general conclusion solely from missing evidence" in verifier
    assert "drafter_gap" not in verifier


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


async def _turn(question, segment_text, proof_ids, steps, verify=None):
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
        verify or checked,
    )
    return answer


async def test_a_segment_depends_on_the_steps_it_cites_even_for_their_inputs():
    from tests.unit.modules.conversations.test_post_qa_contract import checked

    def verify(batch):
        sentence, tax, balance = batch["items"]
        assert sentence["steps"] == [tax["id"], balance["id"]]
        assert balance["operands_from"] == [tax["id"], "user"]
        return checked(batch)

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
        verify,
    )
    assert (
        answer.content.startswith("On Tk 600,000") and answer.terminal_outcome.outcome == "answered"
    )


async def test_an_unused_calculation_cannot_rewrite_a_separate_source_fact():
    from tests.unit.modules.conversations.test_post_qa_contract import checked, direct_turn

    fact = "The membership fee is Tk 21,000."
    answer, _ = await direct_turn(
        "I earned Tk 600,000. What is the membership fee?",
        [BRACKETS, fact],
        {
            "parts": [{"ask": "fee", "segments": [{"text": fact, "proof_ids": ["E2"]}]}],
            "details": [],
            "steps": [_bracket_step("S1", result=21000)],
        },
        checked,
    )
    assert fact in answer.content and "20,000" not in answer.content


async def test_unique_original_result_recovers_missing_step_reference():
    answer = await _turn(
        "I earned Tk 600,000. What is my tax for AY 2026-27?",
        "Your tax is Tk 21,000.",
        ["E1"],
        [_bracket_step("S1", result=21000)],
    )
    assert "Your tax is Tk 20,000." in answer.content
    assert "21,000" not in answer.content


async def test_same_excerpt_source_fact_is_not_rewritten_by_unreferenced_step():
    from tests.unit.modules.conversations.test_post_qa_contract import checked, direct_turn

    fact = "The membership fee is Tk 21,000."
    answer, _ = await direct_turn(
        "I earned Tk 600,000. What is the membership fee?",
        [BRACKETS + "\n" + fact],
        {
            "parts": [{"ask": "fee", "segments": [{"text": fact, "proof_ids": ["E1"]}]}],
            "details": [],
            "steps": [_bracket_step("S1", result=21000)],
        },
        checked,
    )
    assert fact in answer.content and "20,000" not in answer.content


async def test_a_bare_number_two_steps_share_is_published_on_the_verifier_verdict():
    # Two checked steps both give Tk 20,000. Which one a bare number came from no longer gates
    # the sentence: the verifier judged it, and its own excerpts carry the proof.
    answer = await _turn(
        "I earned Tk 600,000. What is my tax for AY 2026-27?",
        "Your tax for AY 2026-27 is Tk 20,000.",
        ["E1"],
        [_bracket_step("S1"), _bracket_step("S3")],
    )
    assert answer.content.startswith("Your tax") and answer.terminal_outcome.outcome == "answered"


async def test_matching_correct_result_does_not_attach_unrequested_calculation():
    from tests.unit.modules.conversations.test_post_qa_contract import checked, direct_turn

    fact = "The membership fee is Tk 20,000."
    answer, _ = await direct_turn(
        "I earned Tk 600,000. What is the membership fee?",
        [BRACKETS + "\n" + fact],
        {
            "parts": [{"ask": "fee", "segments": [{"text": fact, "proof_ids": ["E1"]}]}],
            "details": [],
            "steps": [_bracket_step("S1")],
        },
        checked,
    )
    assert fact in answer.content
    assert "Tax:" not in answer.content
