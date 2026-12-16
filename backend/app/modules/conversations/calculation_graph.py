"""Bounded Decimal arithmetic; source applicability is verified separately."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, localcontext
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Operation = Literal[
    "addition",
    "subtraction",
    "multiplication",
    "division",
    "minimum",
    "maximum",
    "ordered_brackets",
]


class CalculationNode(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str = Field(min_length=1, max_length=80)
    operation: Operation
    operands: list[str] = Field(min_length=1, max_length=24)
    result: Decimal

    @model_validator(mode="after")
    def finite_result(self) -> CalculationNode:
        if not self.result.is_finite() or abs(self.result) > Decimal("1e30"):
            raise ValueError("Calculation result must be finite and bounded")
        return self


def requested_difference(
    operands: tuple[str, str],
    sources: dict[str, Decimal],
    bindings: dict[str, dict],
    *,
    absolute: bool = False,
) -> CalculationNode | None:
    """Resolve the ordered requirement pair to unique reviewed source occurrences."""
    refs = []
    for requirement in operands:
        matches = [
            ref
            for ref, binding in bindings.items()
            if requirement in binding.get("comparison_requirement_ids", ())
        ]
        if len(matches) != 1:
            return None
        refs.append(matches[0])
    return source_difference((refs[0], refs[1]), sources, absolute=absolute)


def source_difference(
    operands: tuple[str, str], sources: dict[str, Decimal], *, absolute: bool
) -> CalculationNode | None:
    """Use only the two approved occurrence references, never positional values."""
    refs = list(operands)
    if len(set(refs)) != 2 or any(
        not ref.startswith("source:") or ref[7:] not in sources for ref in refs
    ):
        return None
    if absolute:
        # The magnitude is larger minus smaller, independent of date and wording order.
        refs.sort(key=lambda ref: sources[ref[7:]], reverse=True)
    try:
        result = calculate("subtraction", [sources[ref[7:]] for ref in refs])
    except ValueError:
        return None
    return CalculationNode(
        id="period_difference", operation="subtraction", operands=refs, result=result
    )


def operand_dimensions(
    operation: str,
    scoped: list[dict],
    comparison_operand_pairs: set[tuple[str, str]] | None = None,
) -> dict[str, str | None]:
    """Validate the same units, periods and categories for every calculation."""
    derived: dict[str, str | None] = {}
    if any(item.get("period_unresolved") for item in scoped):
        raise ValueError("unestablished_period")
    for dimension in ("period", "category"):
        known = {str(item[dimension]) for item in scoped if item.get(dimension)}
        if len(known) > 1:
            if (
                operation == "subtraction"
                and len(scoped) == 2
                and dimension == "period"
                and comparison_operand_pairs
                and any(
                    (left, right) in comparison_operand_pairs
                    for left in scoped[0].get("comparison_requirement_ids", ())
                    for right in scoped[1].get("comparison_requirement_ids", ())
                )
            ):
                derived[dimension] = "comparison:" + ",".join(sorted(known))
                continue
            raise ValueError(f"incompatible_{dimension}")
        derived[dimension] = next(iter(known), None)
    units = [item.get("unit") for item in scoped]
    if any(unit in {None, "", "money:unspecified"} for unit in units):
        raise ValueError("unestablished_units")
    scalar_units = {"scalar", "ratio"}
    if operation in {"addition", "subtraction", "minimum", "maximum"}:
        if len(set(units)) != 1:
            raise ValueError("incompatible_units")
        unit = units[0]
    elif operation == "multiplication":
        dimensions = [unit for unit in units if unit not in scalar_units]
        if len(dimensions) > 1:
            raise ValueError("unestablished_derived_units")
        unit = dimensions[0] if dimensions else "ratio" if "ratio" in units else "scalar"
    elif operation == "division":
        if len(units) != 2:
            raise ValueError("division_requires_two_operands")
        if units[1] in scalar_units:
            unit = units[0]
        elif units[0] == units[1]:
            unit = "ratio"
        else:
            raise ValueError("unestablished_derived_units")
    else:
        if len(units) < 3 or len(units) % 2 != 1 or units[0] not in {"BDT", "USD", "EUR", "GBP"}:
            raise ValueError("incompatible_bracket_units")
        if any(value != units[0] for value in units[1::2]) or any(
            value != "ratio" for value in units[2::2]
        ):
            raise ValueError("incompatible_bracket_units")
        unit = units[0]
    derived["unit"] = unit
    return derived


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
        if not grouped:
            return format(n, "f")
        number = format(n, ",f") if n.adjusted() >= -12 else str(n)
        return number.rstrip("0").rstrip(".") if "." in number and "E" not in number else number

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


class CalculationGraph(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    nodes: list[CalculationNode] = Field(default_factory=list, max_length=32)

    def component_expressions(
        self,
        inputs: dict[str, Decimal],
        sources: dict[str, Decimal],
        bindings: dict[str, dict] | None = None,
        *,
        comparison_operand_pairs: set[tuple[str, str]] | None = None,
    ) -> tuple[dict[str, str], dict[str, str]]:
        """Keep independent arithmetic; malformed/foreign identities are fatal.

        A local arithmetic or dimensional failure poisons its descendants only.
        """
        values = {
            **{f"input:{k}": v for k, v in inputs.items()},
            **{f"source:{k}": v for k, v in sources.items()},
        }
        available = set(values)
        for node in self.nodes:
            key = f"node:{node.id}"
            if key in available or any(ref not in available for ref in node.operands):
                raise ValueError("Duplicate, foreign or forward calculation reference")
            available.add(key)
        expressions, failures = {}, {}
        for node in self.nodes:
            if any(ref.startswith("node:") and ref[5:] in failures for ref in node.operands):
                failures[node.id] = "dependency_failed"
                continue
            try:
                scoped = []
                derived: dict[str, str | None] = {}
                if bindings is not None:
                    if any(ref not in bindings for ref in node.operands):
                        raise ValueError("unestablished_units")
                    scoped = [bindings[ref] for ref in node.operands]
                    derived = operand_dimensions(node.operation, scoped, comparison_operand_pairs)
                operands = [values[ref] for ref in node.operands]
                result = calculate(node.operation, operands)
                if result != node.result:
                    raise ValueError(f"Calculation mismatch at {node.id}")
                expressions[node.id] = render_calculation(node.operation, operands, result)
                values[f"node:{node.id}"] = node.result
                if bindings is not None and scoped:
                    bindings[f"node:{node.id}"] = {
                        **derived,
                        "value": str(node.result),
                        "origin": "derived",
                        "role": node.operation,
                    }
            except ValueError as exc:
                failures[node.id] = str(exc)
        return expressions, failures

    def expressions(
        self, inputs: dict[str, Decimal], sources: dict[str, Decimal]
    ) -> dict[str, str]:
        expressions, failures = self.component_expressions(inputs, sources)
        if failures:
            raise ValueError(next(iter(failures.values())))
        return expressions

    def verify(
        self, inputs: dict[str, Decimal], source_quantities: dict[str, Decimal]
    ) -> dict[str, Decimal]:
        self.expressions(inputs, source_quantities)
        return {node.id: node.result for node in self.nodes}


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
