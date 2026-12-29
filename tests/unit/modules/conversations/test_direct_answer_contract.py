"""Direct answer contract v3: parse, checked steps and signed binding."""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.modules.conversations.answer_draft import parse_direct_draft
from app.modules.conversations.grounding_service import check_steps, verified_calculations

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
        "free": step("free", "multiplication", ["600", "14"], "8400", source),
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
    assert passed["chain"]["dependencies"] == ["ok"]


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


def test_only_the_months_in_a_year_need_no_source():
    source = chunk("One third of salary is exempt, up to Tk 500,000.")
    yearly = step("yearly", "multiplication", ["80000", "12"], "960000", source)
    question = "I earn 80,000 a month."

    passed, failed = check_steps({"yearly": yearly}, [source], question, {})
    assert not failed and passed["yearly"]["operands_from"] == ["user", "months_in_year"]
    other = step("yearly", "multiplication", ["80000", "14"], "1120000", source)
    assert check_steps({"yearly": other}, [source], question, {})[1] == {
        "yearly": "unattested_operand"
    }
    # "a third" written as minimum(yearly, cap): code's figure must not replace the model's.
    third = step("third", "minimum", ["yearly", "500000"], "320000", source)
    steps = {"yearly": yearly, "third": third}
    passed, failed = check_steps(steps, [source], question, {})
    assert set(passed) == {"yearly"} and failed == {"third": "unreproduced_result"}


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


BRACKETS = "AY 2026-27 individual rate table\nFirst Tk 400,000 | 0%\nRest | 10%"


@pytest.mark.parametrize("case", ["passes", "wrong_arithmetic", "step_rejected", "prose_rejected"])
async def test_step_journey_publishes_only_what_its_steps_support(case):
    from tests.unit.modules.conversations.test_post_qa_contract import checked, direct_turn

    # Code shows its own working line and never edits the model's sentence; the verifier
    # sees both and decides.
    answer_text = "Your tax for AY 2026-27 is Tk 20,000."
    stated = "Your tax for AY 2026-27 is Tk 21,000." if case == "wrong_arithmetic" else answer_text
    rule = "The first Tk 400,000 is taxed at 0%."

    def verify(batch):
        result = checked(batch)
        if case == "wrong_arithmetic":
            texts = [item["text"] for item in batch["items"]]
            assert stated in texts and any("= 20,000" in text for text in texts)
            for verdict, item in zip(result["verdicts"], reversed(batch["items"]), strict=True):
                if item["text"] == stated:
                    verdict.update(status="unsupported", reason="contradicts")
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
    if case == "passes":
        assert answer.content.startswith(answer_text)
        assert "= 20,000" in answer.content and answer.terminal_outcome.outcome == "answered"
    elif case == "wrong_arithmetic":
        assert "21,000" not in answer.content and "= 20,000" in answer.content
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
    assert GROUNDED_PROMPT_VERSION == "v73"
    assert "for a yes-or-no question that is yes, no or what it depends on" in drafting
    assert "Give the rates, amounts, limits and dates the excerpts state" in drafting
    assert "never state one case as the general answer" in drafting
    assert "including for currency names" in drafting
    assert "BDT" not in drafting
    assert "Where a deciding rule is missing" in drafting
    assert "stop before the total it would change" in drafting
    # The caution must not withhold totals the user's own figures already settle.
    assert "already gives after exemptions settles this" in drafting
    assert "A step's label says whose rule it applies" in drafting
    assert "amounts the user gives after exemptions" in verifier
    assert "accurate statements of gaps" in verifier
    assert "general conclusion solely from missing evidence" in verifier
    assert "drafter_gap" not in verifier


def test_calculation_is_written_before_the_prose_that_states_it():
    from app.modules.conversations.answer_draft import DirectDraft

    schema = DirectDraft.contract().schema
    assert list(schema["properties"]) == ["steps", "parts", "details"]
    assert schema["required"] == ["steps", "parts", "details"]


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
    # The verifier receives both links.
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


@pytest.mark.parametrize("traceable", [True, False])
async def test_a_sentence_states_the_figure_code_calculated(traceable):
    from tests.unit.modules.conversations.test_post_qa_contract import checked

    seen = []

    def verify(batch):
        seen.extend(item["text"] for item in batch["items"])
        return checked(batch)

    # The model's own result is wrong; only the step's figure reaches the sentence.
    tax = _bracket_step("tax", result=21000)
    if not traceable:
        tax["operands"][0]["value"] = 602000
    answer = await _turn(
        "I earned Tk 600,000. What is my tax for AY 2026-27?",
        "Your tax is Tk {tax}.",
        ["E1"],
        [tax],
        verify,
    )
    if traceable:
        assert answer.content.startswith("Your tax is Tk 20,000.")
        assert "= 20,000" in answer.content and "21,000" not in answer.content
    else:
        # Without a checked step the verifier judges the model's figure, as for any sentence.
        assert seen == ["Your tax is Tk 21,000."]


def test_a_figure_naming_no_step_never_reaches_the_answer():
    source = chunk("Fee: USD 100.")
    rows = [
        {"text": "The fee is USD 100.", "proof_ids": ["E1"]},
        {"text": "The tax is {tax}.", "proof_ids": ["E1"]},
    ]
    content = {"steps": [], "parts": [{"ask": "fee", "segments": rows}], "details": []}
    text, draft = parse_direct_draft(json.dumps(content), [source])
    assert text == "The fee is USD 100."
    assert draft["issues"] == [{"type": "invalid_segment", "path": "segments.1"}]


def test_a_whole_schedule_is_applied_only_as_far_as_the_base_reaches():
    source = chunk("First 400 | 0%\nNext 300 | 10%\nNext 400 | 15%\nNext 500 | 20%\nRest | 25%")
    bands = [(400, 0), (300, 10), (400, 15), (500, 20), (None, 25)]
    for base, result, reached in (("950", "67.5", "250"), ("1150", "100", "50")):
        steps = {"tax": step("tax", "ordered_brackets", [base], result, source, bands=bands)}
        passed, failed = check_steps(steps, [source], f"My income is {base}.", {})
        assert not failed and passed["tax"]["value"] == Decimal(result)
        assert passed["tax"]["text"].split(" + ")[-1].startswith(f"{reached} ")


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
    # The uncited step's working line is attached; the sentence itself is not edited.
    assert "Your tax is Tk 21,000." in answer.content and "= 20,000" in answer.content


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


def test_a_follow_up_can_compute_from_what_the_previous_answer_verified():
    source = chunk("Tax deducted at source is credited against tax payable.")
    steps = {"left": step("left", "subtraction", ["100000", "40000"], "60000", source)}
    lines = ["Tax for AY 2026-27: 400000 × 0% + 750000 × 10% + 25000 = 100,000"]  # noqa: RUF001
    question = "Subtract BDT 40,000 already deducted."

    passed, failed = check_steps(steps, [source], question, {})
    assert failed == {"left": "unattested_operand"}
    passed, failed = check_steps(steps, [source], question, {}, lines)
    assert not failed and passed["left"]["value"] == 60000
    assert passed["left"]["operands_from"] == ["earlier_calculations", "user"]
    # Only amounts in the expression count: not its rates, its label or anything else.
    for value in ("10", "2026", "90000"):
        other = {"left": step("left", "subtraction", [value, "40000"], "0", source)}
        assert check_steps(other, [source], question, {}, lines)[1] == {
            "left": "unattested_operand"
        }


def test_only_published_calculation_lines_carry_forward():
    claims = [
        {"text": "kept: 1 + 1 = 2", "verification": "supported", "calculation_references": ["a"]},
        {"text": "rejected", "verification": "unsupported", "calculation_references": ["b"]},
        {"text": "prose 3", "verification": "supported", "calculation_references": []},
    ]
    assert verified_calculations(claims) == ["kept: 1 + 1 = 2"]
