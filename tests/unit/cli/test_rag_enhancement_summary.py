"""Evaluation summaries must expose wrong amounts without overstating token matches."""

import json

import pytest
from scripts.summarize_rag_enhancements import expected_fact_presence, summarize

pytestmark = pytest.mark.unit


def test_capture_summary_keeps_partial_repeats_and_omits_private_inputs(tmp_path):
    for name, data in {
        "Q01.json": {
            "response": {
                "content": "example",
                "total_latency_ms": 230,
                "metadata": {
                    "terminal_outcome": {"coverage": "complete"},
                    "lifecycle": {"stages_ms": {"preparation": 80, "claim_verification": 90}},
                },
            }
        },
        "Q01-r2.private.json": {
            "case": "Q01",
            "drift": [{"query": "private text"}],
            "answer": {
                "content": "example",
                "metadata": {"terminal_outcome": {"coverage": "partial"}},
            },
        },
        "other.private.json": {
            "case": "other",
            "sha256": "abc",
            "result": {
                "answer": "ok",
                "execution": {"terminal": {"coverage": "partial"}},
                "complete_turn_latency_ms": 40,
            },
        },
    }.items():
        (tmp_path / name).write_text(json.dumps(data), encoding="utf-8")
    cases = summarize([tmp_path])["runs"][tmp_path.name]
    assert cases["Q01"]["platform_coverage_counts"] == {"complete": 1, "partial": 1}
    assert cases["Q01"]["timings"]["all"]["preparation_p50_ms"] == 80
    assert cases["other"]["attempts"][0]["total_ms"] == 40
    assert "private text" not in json.dumps(cases)


def test_tax_amount_checks_accept_bangla_digits_and_lakh_grouping():
    amount = "১,১০,০০০ - ৬,০০০ = ১,০৪,০০০"  # noqa: RUF001 -- Intentional Bengali numerals.
    assert all(expected_fact_presence("taxable", amount).values())


def test_answered_but_wrong_band_allocation_does_not_pass_amount_smoke_check():
    checks = expected_fact_presence("taxable", "105,000 minus 6,000 equals 99,000")
    assert checks == {"110000": False, "6000": True, "104000": False}


def test_rebate_percentage_checks_do_not_accept_fifteen_for_ten():
    assert not expected_fact_presence("rebate", "3%, 15%, cap 750,000")["10%"]


@pytest.mark.parametrize("unit", ["lakh", "লাখ"])
def test_rebate_cap_accepts_equivalent_lakh_notation(unit):
    assert all(expected_fact_presence("rebate", f"3%, 10%, cap 7.50 {unit}").values())
