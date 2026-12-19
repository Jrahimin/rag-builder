from decimal import Decimal

import pytest

from app.modules.conversations.quantities import normalize_quantities


def test_typed_quantities_preserve_spans_and_decimal_scale():
    text = "Section 120: 2.35 lakh income, 15%, 120 days and 500 persons in FY 2026-27."
    quantities = normalize_quantities(text)
    assert [item.kind for item in quantities] == [
        "locator",
        "money",
        "rate",
        "duration",
        "count",
        "period",
        "period",
    ]
    assert quantities[1].value == Decimal("235000.00")
    assert all(text[item.start : item.end] == item.raw for item in quantities)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Tk 1,234.56", Decimal("1234.56")),
        ("BDT 1,23,456.78", Decimal("123456.78")),
        ("৳ ১,২৩,৪৫৬.৭৮", Decimal("123456.78")),
    ],
)
def test_grouped_decimal_money_normalizes_western_indic_and_bengali_digits(text, expected):
    money = [item for item in normalize_quantities(text) if item.kind == "money"]
    assert [item.value for item in money] == [expected]
    assert text[money[0].start : money[0].end] == money[0].raw


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("৳২৫,\u09e6\u09e6\u09e6,", 25000),
        ("-25,000 USD", -25000),
        ("\u221212.5%", Decimal("-12.5")),
        ("Tk 1,23,456,", 123456),
    ],
)
def test_operand_sign_and_punctuation(text, expected):
    (quantity,) = normalize_quantities(text)
    assert quantity.value == expected
    assert text[quantity.start : quantity.end] == quantity.raw


@pytest.mark.parametrize(
    "text", ["1,23,45 USD", "1,,234 USD", "--10 USD", "10-20 USD", "for 2026-12-14", "\u2212-25%"]
)
def test_no_partial_or_date_operands(text):
    assert not normalize_quantities(text)


@pytest.mark.parametrize("text", ["BDT 1e5", "BDT 100k", "BDT 123,45,678", "BDT 1E-5"])
def test_unsupported_number_forms_never_supply_partial_operands(text):
    assert not normalize_quantities(text)
