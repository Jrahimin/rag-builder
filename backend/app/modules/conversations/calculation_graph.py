"""Bounded Decimal arithmetic; source applicability is verified separately."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, localcontext
from typing import Literal

Operation = Literal[
    "addition",
    "subtraction",
    "multiplication",
    "division",
    "minimum",
    "maximum",
    "ordered_brackets",
]


def format_number(n: Decimal) -> str:
    """A figure as answers show it: grouped, without trailing zeros."""
    number = format(n, ",f") if n.adjusted() >= -12 else str(n)
    return number.rstrip("0").rstrip(".") if "." in number and "E" not in number else number


def render_calculation(
    operation: str,
    values: list[Decimal],
    result: Decimal,
    *,
    bands: list[tuple[Decimal, Decimal]] | None = None,
    grouped: bool = False,
) -> str:
    """One expression writer for graphs, approved differences and inline steps."""

    def fmt(n: Decimal) -> str:
        return format_number(n) if grouped else format(n, "f")

    if bands:
        left = " + ".join(f"{fmt(amount)} \u00d7 {fmt(rate * 100)}%" for amount, rate in bands)
    else:
        operator = {
            "addition": " + ",
            "subtraction": " \u2212 " if grouped else " - ",
            "multiplication": " \u00d7 " if grouped else " * ",
            "division": " ÷ " if grouped else " / ",
        }.get(operation)
        operands = list(map(fmt, values))
        left = operator.join(operands) if operator else f"{operation}({', '.join(operands)})"
    return f"{left} = {fmt(result)}"


def calculate(
    operation: str, operands: list[Decimal], *, bands: list[tuple[Decimal, Decimal]] | None = None
) -> Decimal:
    """Evaluate one operation for either an inline step or a referenced graph."""
    if not operands:
        raise ValueError("Missing operands")
    with localcontext() as ctx:
        ctx.prec = 40
        if any(not v.is_finite() or abs(v) > Decimal("1e30") for v in operands):
            raise ValueError("Operand must be finite and bounded")
        try:
            match operation:
                case "addition":
                    result = sum(operands, Decimal(0))
                case "subtraction" | "division":
                    if len(operands) != 2:
                        raise ValueError("Subtraction/division require two operands")
                    if operation == "division" and operands[1] == 0:
                        raise ValueError("Division by zero")
                    result = (
                        operands[0] - operands[1]
                        if operation == "subtraction"
                        else operands[0] / operands[1]
                    )
                case "multiplication":
                    result = Decimal(1)
                    for value in operands:
                        result *= value
                case "minimum":
                    result = min(operands)
                case "maximum":
                    result = max(operands)
                case "ordered_brackets":
                    if len(operands) < 3 or len(operands) % 2 != 1 or operands[0] < 0:
                        raise ValueError("Brackets require income and ordered width/rate pairs")
                    remaining, result = operands[0], Decimal(0)
                    for width, rate in zip(operands[1::2], operands[2::2], strict=True):
                        if width < 0 or not 0 <= rate <= 1:
                            raise ValueError("Invalid bracket width/rate")
                        taxed = min(remaining, width)
                        if bands is not None and (taxed or not bands):
                            bands.append((taxed, rate))
                        result += taxed * rate
                        remaining -= taxed
                    if remaining:
                        raise ValueError("Ordered brackets do not cover the supplied income")
                case _:
                    raise ValueError("Unknown operation")
        except InvalidOperation as exc:
            raise ValueError("Invalid Decimal operation") from exc
        if not result.is_finite() or abs(result) > Decimal("1e30"):
            raise ValueError("invalid_result")
        return result
