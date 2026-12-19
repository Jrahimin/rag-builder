"""Bounded turn-resolution contracts and deterministic validation helpers.

Immutable models, JSON parsing, history bounding, and calendar/binding checks live
here. Production chat invokes one ``TurnResolver`` call; Journey patches
``utc_reference_datetime`` on this module.
"""

from __future__ import annotations

import itertools
import json
import re
import unicodedata
import uuid
from collections.abc import Sequence
from contextlib import suppress
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.modules.conversations.quantities import _CURRENCY, _MONEY_CUE, normalize_quantities
from app.modules.conversations.schemas.message import SourceScope
from app.platform.domain.request_scope import ProjectCalendarPolicy
from app.platform.domain.request_scope import RequestedPeriod as RequestedPeriod
from app.platform.domain.request_scope import RequestScope as RequestScope
from app.platform.domain.request_scope import StipulatedFact as StipulatedFact

TURN_RESOLUTION_VERSION = "v1"
RESOLUTION_HISTORY_MESSAGE_CAP = 8
RESOLUTION_HISTORY_CHAR_BUDGET = 16_000
RESOLUTION_TIMEOUT_SECONDS = 10.0
RESOLUTION_MAX_OUTPUT_TOKENS = 2048

_GROUPING_CHARACTERS = frozenset({",", "_", " ", "\u00a0", "\u202f", "\u09f7", "\u066c"})


def utc_reference_datetime() -> datetime:
    """UTC instant used for conversational date interpretation.

    Journey patches this function on the module. Production chat looks it up at
    call time so the same frozen clock applies.
    """
    return datetime.now(UTC)


def utc_reference_date() -> date:
    """Calendar date of :func:`utc_reference_datetime`."""
    return utc_reference_datetime().date()


def utc_midnight(value: date) -> datetime:
    """Construct an exclusive UTC-midnight snapshot instant from a calendar date."""
    return datetime(value.year, value.month, value.day, tzinfo=UTC)


def calendar_day_before(value: date) -> date:
    """Return the calendar day immediately before ``value``, including leap days."""
    return value - timedelta(days=1)


def normalize_parameter_value(value: str) -> str:
    """Normalize Unicode digits and grouping separators while remaining case-insensitive.

    Display text on bindings stays untouched; this form is only for deterministic
    comparison of amounts, rates, and ISO dates.
    """
    characters: list[str] = []
    for char in unicodedata.normalize("NFKC", value).strip():
        try:
            characters.append(str(unicodedata.digit(char)))
        except (TypeError, ValueError):
            if char in _GROUPING_CHARACTERS:
                continue
            characters.append({"\u2212": "-", "\u066b": "."}.get(char, char))
    return "".join(characters).casefold()


def parameter_values_match(left: str, right: str) -> bool:
    """True when two parameter display strings name the same normalized value."""
    return normalize_parameter_value(left) == normalize_parameter_value(right)


def parameter_bindings_match(left: str, right: str) -> bool:
    """Match binding values, allowing a currency or unit on only one side.

    ``BDT 6,000`` matches ``6000``. Conflicting affixes such as BDT vs USD do not.
    """
    if parameter_values_match(left, right):
        return True
    left_core, left_affix = _split_quantity_token(left)
    right_core, right_affix = _split_quantity_token(right)
    if not parameter_values_match(left_core, right_core):
        return False
    if left_affix and right_affix:
        return parameter_values_match(left_affix, right_affix)
    return True


def _value_has_letter(value: str) -> bool:
    return _LETTER_RE.search(unicodedata.normalize("NFKC", value)) is not None


def _literal_value_present(value: str, text: str) -> bool:
    """Match display values without changing signs, decimals, currencies or units.

    An amount may keep a conversation currency that the current span omitted
    (``BDT 90,000`` in ``90,000``). A conflicting currency in the same span is
    still rejected. Source phrases keep their spaces (``2023 Act``).
    """
    if _literal_core_present(value, text):
        return not _quantity_affix_conflicts(value, text)
    core, _affix = _split_quantity_token(value)
    if core != value and _literal_core_present(core, text):
        return not _quantity_affix_conflicts(value, text)
    return False


def _literal_core_present(value: str, text: str) -> bool:
    """Match a source phrase, or a numeric core with sign/decimal/percent boundaries."""
    folded_value = " ".join(unicodedata.normalize("NFKC", value).casefold().split())
    folded_text = " ".join(unicodedata.normalize("NFKC", text).casefold().split())
    if folded_value and (
        _value_has_letter(value) or not any(char.isdigit() for char in folded_value)
    ):
        return re.search(rf"(?<!\w){re.escape(folded_value)}(?!\w)", folded_text) is not None
    normalized = normalize_parameter_value(value)
    if not normalized or not any(char.isdigit() for char in normalized):
        return False
    return (
        re.search(
            rf"(?<![\d.+%\-]){re.escape(normalized)}(?!\d|%|\.\d)",
            normalize_parameter_value(text),
        )
        is not None
    )


def _quantity_affix_conflicts(value: str, text: str) -> bool:
    """True when the span attaches a different currency or unit to the same amount."""
    core, affix = _split_quantity_token(value)
    if not affix or not any(char.isdigit() for char in core):
        return False
    for token in _affixed_quantity_tokens(text):
        token_core, token_affix = _split_quantity_token(token)
        if not token_affix or not parameter_values_match(token_core, core):
            continue
        if not parameter_values_match(token_affix, affix):
            return True
    return False


class TurnResolutionError(ValueError):
    """Deterministic rejection of a resolver interpretation.

    ``code`` is a stable, Journey-visible subcode. ``field`` is an optional
    contract path. Neither stores raw rejected model output.
    """

    def __init__(self, message: str, *, code: str, field: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.field = field


_CURRENCY_SYMBOLS = frozenset({"$", "€", "£", "¥", "৳"})
_AMOUNT_GROUPING = frozenset({",", "_", "\u00a0", "\u202f", "\u09f7", "\u066c"})
_ISO_DATE_RE = re.compile(r"(?<!\d)\d{4}[-/.]\d{1,2}[-/.]\d{1,2}(?!\d)")
_YEAR_RANGE_RE = re.compile(
    r"(?<!\d)(?:19|20)\d{2}\s*[-\u2010-\u2015/]\s*(?:\d{2}|(?:19|20)\d{2})"
    r"(?!\d|[-\u2013\u2014/]\d)"
)
_NAMED_YEAR_RE = re.compile(
    r"(?:\b(?:assessment|tax|fiscal|financial|calendar)\s+year\b|\b(?:AY|FY)\b|"
    r"করবর্ষ|অর্থবছর)\s*[:\-]?\s*((?:19|20)\d{2})(?!\d)",
    re.IGNORECASE,
)
_EXPLICIT_PERIOD_RE = re.compile(
    r"(?P<label>\b(?:assessment|tax|fiscal|financial|calendar)\s+year\b|"
    r"\b(?:AY|FY)\b|করবর্ষ|অর্থবছর|\b(?:in|during|for)\b)"
    r"\s*[:\-]?\s*(?P<year>(?:19|20)\d{2}(?:\s*[-\u2013\u2014/]\s*(?:\d{2}|(?:19|20)\d{2}))?)(?!\d)"
    r"|(?P<bn_year>(?:19|20)\d{2})\s*(?P<bn_label>সালে|সনের|বছরে)",
    re.IGNORECASE,
)
_CURRENCY_TOKEN_RE = re.compile(
    r"(?<![\w$€£¥৳])(?:bdt|usd|eur|gbp|inr|tk|taka|\u099f\u09be\u0995\u09be)"
    r"(?![\w$€£¥৳])",
    re.IGNORECASE,
)
_MEASURED_QUANTITY_RE = re.compile(
    r"(?<![\d.])[+\-]?\d+(?:[,_\u00a0\u202f\u09f7\u066c]\d{2,3})*(?:[.\u066b]\d+)?"
    r"\s+(?:hours?|days?|weeks?|months?|years?|minutes?|seconds?)\b",
    re.IGNORECASE,
)
_AMOUNT_RE = re.compile(
    r"(?<![\d.])[+\-]?\d+(?:[,_\u00a0\u202f\u09f7\u066c]\d{2,3})*(?:[.\u066b]\d+)?%?"
)
_CURRENCY_OR_UNIT_AFFIX_RE = re.compile(
    r"(?:bdt|usd|eur|gbp|inr|tk|taka|\u099f\u09be\u0995\u09be|"
    r"hours?|days?|weeks?|months?|years?|minutes?|seconds?)",
    re.IGNORECASE,
)
_LETTER_RE = re.compile(r"[^\W\d_]", re.UNICODE)
_ANAPHORA_RE = re.compile(
    r"(?:"
    r"\b(?:that|this|those|the same)\s+"
    r"(?:amount|rebate|investment|figure|value|number|rate|one)\b"
    r"|\b(?:use|using|not)\s+that\b"
    r"|\u09b8\u09c7\u0987|\u0990|\u0993\u0987|\u09b8\u09c7\u099f\u09be|\u098f\u099f\u09be"
    r")",
    re.IGNORECASE,
)
_META_FOLLOWUP_RE = re.compile(
    r"(?:"
    r"\b(?:explain|describe|clarify|simplify|rephrase|repeat|expand|summarize|shorten)\b"
    r".*\b(?:that|this|it)\b"
    r"|\b(?:that|this|it)\b.*\b(?:more\s+simply|in\s+simple(?:r)?\s+terms|again|differently)\b"
    r")",
    re.IGNORECASE,
)


def _fold_for_extraction(text: str) -> str:
    """Convert Unicode digits and signs while keeping grouping for span extraction."""
    characters: list[str] = []
    for char in unicodedata.normalize("NFKC", text):
        try:
            characters.append(str(unicodedata.digit(char)))
        except (TypeError, ValueError):
            characters.append({"\u2212": "-", "\u066b": "."}.get(char, char))
    return "".join(characters)


def _amount_span_is_parameter_like(span: str) -> bool:
    if span[:1] in "+-" or span.endswith("%"):
        return True
    if any(separator in span for separator in _AMOUNT_GROUPING):
        return True
    if "." in span:
        return True
    return len("".join(char for char in span if char.isdigit())) >= 5


def _skip_spaces(text: str, index: int, *, direction: int) -> int:
    cursor = index
    limit = len(text) if direction > 0 else -1
    while cursor != limit and text[cursor].isspace():
        cursor += direction
    return cursor


def _expand_adjacent_currency(folded: str, start: int, end: int) -> tuple[int, int]:
    """Attach a currency only when it sits next to an amount."""
    left = _skip_spaces(folded, start - 1, direction=-1)
    if left >= 0 and folded[left] in _CURRENCY_SYMBOLS:
        start = left
    else:
        prefix = None
        for match in _CURRENCY_TOKEN_RE.finditer(folded[:start]):
            prefix = match
        if prefix is not None and _skip_spaces(folded, prefix.end(), direction=1) == start:
            start = prefix.start()
    right = _skip_spaces(folded, end, direction=1)
    if right < len(folded) and folded[right] in _CURRENCY_SYMBOLS:
        end = right + 1
    else:
        suffix = _CURRENCY_TOKEN_RE.match(folded[right:]) if right < len(folded) else None
        if suffix is not None:
            end = right + suffix.end()
    return start, end


def _parameter_like_tokens(text: str) -> tuple[str, ...]:
    """Extract dates, signed/grouped amounts, percents, and measured quantities.

    Bare temporal words such as ``day``/``month``/``year`` and bare currency
    labels are not scenario quantities. Units and currencies count only when
    attached to a number.
    """
    folded = _fold_for_extraction(text)
    occupied = [False] * len(folded)
    tokens: list[str] = []

    def _take(start: int, end: int) -> None:
        if start >= end or any(occupied[start:end]):
            return
        occupied[start:end] = [True] * (end - start)
        tokens.append(folded[start:end].strip())

    for match in _ISO_DATE_RE.finditer(folded):
        _take(match.start(), match.end())
    for match in _YEAR_RANGE_RE.finditer(folded):
        _take(match.start(), match.end())
    for match in _MEASURED_QUANTITY_RE.finditer(folded):
        _take(match.start(), match.end())
    for match in _AMOUNT_RE.finditer(folded):
        if not _amount_span_is_parameter_like(match.group()):
            continue
        start, end = _expand_adjacent_currency(folded, match.start(), match.end())
        _take(start, end)
    return tuple(tokens)


def _split_quantity_token(token: str) -> tuple[str, str | None]:
    """Return the numeric/date/percent core and an optional currency or unit affix."""
    stripped = token.strip()
    if _ISO_DATE_RE.fullmatch(stripped):
        return stripped, None
    if stripped.endswith("%"):
        return stripped, None
    affix = None
    core = stripped
    prefix = _CURRENCY_OR_UNIT_AFFIX_RE.match(stripped)
    if prefix is not None:
        affix = prefix.group()
        core = stripped[prefix.end() :].lstrip(" \t")
        if core[:1] in _CURRENCY_SYMBOLS:
            affix = core[0]
            core = core[1:].lstrip(" \t")
    else:
        if stripped[:1] in _CURRENCY_SYMBOLS:
            affix = stripped[0]
            core = stripped[1:].lstrip(" \t")
        suffix = None
        for match in _CURRENCY_OR_UNIT_AFFIX_RE.finditer(core):
            suffix = match
        if suffix is not None and suffix.end() == len(core.rstrip()):
            trailing = core[suffix.start() :].strip()
            remainder = core[: suffix.start()].rstrip(" \t")
            if remainder:
                affix = trailing if affix is None else f"{affix} {trailing}"
                core = remainder
        elif core[-1:] in _CURRENCY_SYMBOLS:
            affix = core[-1] if affix is None else f"{affix} {core[-1]}"
            core = core[:-1].rstrip(" \t")
    return (core or stripped), affix


def _affixed_quantity_tokens(text: str) -> tuple[str, ...]:
    """Amounts with an attached currency or unit, including short 4-digit amounts."""
    folded = _fold_for_extraction(text)
    tokens = list(_parameter_like_tokens(text))
    for match in _AMOUNT_RE.finditer(folded):
        start, end = _expand_adjacent_currency(folded, match.start(), match.end())
        span = folded[start:end].strip()
        _core, affix = _split_quantity_token(span)
        if affix:
            tokens.append(span)
    return tuple(tokens)


def extract_year_ranges(text: str) -> set[tuple[int, int]]:
    """Canonicalize abbreviated fiscal/assessment ranges across digit scripts."""
    periods: set[tuple[int, int]] = set()
    for match in _YEAR_RANGE_RE.finditer(_ISO_DATE_RE.sub(" ", _fold_for_extraction(text))):
        first, second = re.split(r"\s*[-\u2010-\u2015/]\s*", match.group())
        start = int(first)
        end = int(f"{first[:2]}{second}") if len(second) == 2 else int(second)
        if len(second) == 2 and end < start:
            end += 100
        periods.add((start, end))
    return periods


def _named_years(text: str) -> set[int]:
    return {int(match.group(1)) for match in _NAMED_YEAR_RE.finditer(_fold_for_extraction(text))}


def _explicit_period_scope(text: str) -> set[tuple[str, int, int]]:
    """Keep the user's period kind as well as its years across a rewrite."""
    folded = _ISO_DATE_RE.sub(" ", _fold_for_extraction(text))
    scopes: set[tuple[str, int, int]] = set()
    labels = {
        "assessment": r"assessment years?|tax years?|\bay\b|করবর্ষ(?:ের|েরই|ে)?",
        "fiscal": r"fiscal years?|financial years?|\bfy\b|অর্থবছর(?:ের|ে)?",
        "calendar": r"calendar years?",
    }
    previous_end = 0
    previous: set[str] = set()
    ranges = list(_YEAR_RANGE_RE.finditer(folded))
    pending: list[tuple[int, int]] = []
    for match in ranges:
        before, after = folded[previous_end : match.start()], folded[match.end() :]
        kinds = {
            kind
            for kind, pattern in labels.items()
            if re.search(rf"(?:{pattern})\s*[:\-]?\s*$", before, re.I)
            or re.match(rf"\s*(?:{pattern})(?!\w)", after, re.I)
        }
        if re.fullmatch(r"\s*(?:,|and|or|vs\.?|ও|এবং|আর)\s*", before, re.I):
            kinds = kinds or previous
        else:
            pending.clear()
        start, end = next(iter(extract_year_ranges(match.group())))
        if kinds:
            for a, b in pending:
                scopes.discard(("bare", a, b))
                scopes.update((kind, a, b) for kind in kinds)
            pending.clear()
        else:
            pending.append((start, end))
        scopes.update((kind, start, end) for kind in kinds or {"bare"})
        previous_end, previous = match.end(), kinds
    for single in _EXPLICIT_PERIOD_RE.finditer(folded):
        if any(
            m.start() <= single.start("year" if single["year"] else "bn_year") < m.end()
            for m in ranges
        ):
            continue
        label = single["label"] or single["bn_label"]
        kind = next((k for k, p in labels.items() if re.fullmatch(p, label, re.I)), "bare")
        year = int(single["year"] or single["bn_year"])
        scopes.add((kind, year, year))
    return scopes


def _token_justified_by_texts(token: str, texts: Sequence[str]) -> bool:
    if _YEAR_RANGE_RE.fullmatch(token):
        attested = set().union(*(extract_year_ranges(t) for t in texts))
        return bool(extract_year_ranges(token) & attested)
    return any(_literal_value_present(token, text) for text in texts if text)


def _subtraction_order(text: str) -> tuple[str, ...]:
    """Bind operand positions across infix and 'subtract X from Y' forms."""
    parts = [q for q in normalize_quantities(text) if q.kind not in {"period", "locator"}]
    order: list[str] = []
    for i, (left, right) in enumerate(itertools.pairwise(parts)):
        if left.unit != right.unit or "age" in {left.role, right.role}:
            continue
        prefix = text[parts[i - 1].end if i else 0 : left.start]
        between = text[left.end : right.start]
        if re.search(r"\b(?:subtract|deduct)\b", prefix, re.I) and re.search(
            r"\bfrom\b", between, re.I
        ):
            first, second = right, left
        elif re.search(r"\b(?:minus|less|subtract|deduct)\b|(?<!\w)[\u2212-](?!\w)", between, re.I):
            first, second = left, right
        else:
            continue
        order.extend(str(q.value.normalize()) for q in (first, second))
    return tuple(order)


def _validate_effective_question_parameters(
    resolution: TurnResolution,
    payload: TurnResolutionInput,
) -> None:
    """Reject resolved rewrites that invent or swap parameter-like values."""
    if resolution.outcome is not TurnOutcome.RESOLVED:
        return
    current = payload.current_message
    rewritten = resolution.effective_question
    # Preserve multiplicity and dimensions, even for scripts and scales that
    # the legacy literal-token checks do not identify (e.g. ১২ লাখ).
    quantities = [q for q in normalize_quantities(rewritten) if q.kind not in {"period", "locator"}]
    for original in normalize_quantities(current):
        if original.kind in {"period", "locator"}:
            continue
        if re.search(r"\bnot\s*$|নয়\s*$|নয়\s*$", current[: original.start], re.I):
            continue
        bound = any(
            binding.kind is BindingKind.SCENARIO_PARAMETER
            and binding.origin is BindingOrigin.USER_LITERAL
            and _literal_value_present(original.raw, binding.active_value)
            and any(ref.message_id == payload.current_message_id for ref in binding.references)
            for binding in resolution.active_bindings
        )
        match = next(
            (
                q
                for q in quantities
                if q.value == original.value
                and (
                    q.role == original.role
                    or not {q.role, original.role}.intersection(
                        {"gross", "taxable", "credit", "age"}
                    )
                )
                and (
                    (bound and q.unit in {"scalar", "money:unspecified"})
                    or q.unit == original.unit
                    or (
                        original.unit in {"scalar", "money:unspecified"}
                        and q.kind in {"number", "money"}
                    )
                )
            ),
            None,
        )
        if match is None and bound and not quantities and not normalize_quantities(rewritten):
            continue
        if match is None:
            raise TurnResolutionError(
                "Effective question drops or substitutes a quantity.",
                code="mutated_effective_question",
                field="effective_question",
            )
        quantities.remove(match)
    # A short, unscaled number may be absent from parameter-like tokens.
    # Only an active binding can introduce a new quantity. A discarded old
    # amount may be repeated explicitly as the correction's contrast.
    inherited = [
        q.value
        for binding in resolution.active_bindings
        if not any(
            ref.message_id == payload.current_message_id
            and _literal_value_present(binding.active_value, ref.excerpt or current)
            for ref in binding.references
        )
        for q in normalize_quantities(binding.active_value)
    ]
    for extra in quantities:
        if extra.value in inherited:
            inherited.remove(extra.value)
            continue
        if (
            resolution.relation is TurnRelation.CORRECTION
            and re.search(r"(?:instead of|rather than|not)\s*$", rewritten[: extra.start], re.I)
            and any(_literal_value_present(extra.raw, item.content) for item in payload.history)
        ):
            continue
        raise TurnResolutionError(
            "Effective question introduces a parameter-like quantity.",
            code="mutated_effective_question",
            field="effective_question",
        )
    if set(_ISO_DATE_RE.findall(_fold_for_extraction(current))) - set(
        _ISO_DATE_RE.findall(_fold_for_extraction(rewritten))
    ):
        raise TurnResolutionError(
            "Effective question drops or substitutes a date.",
            code="mutated_effective_question",
            field="effective_question",
        )
    if _subtraction_order(current) != _subtraction_order(rewritten):
        raise TurnResolutionError(
            "Effective question changes the order of subtraction.",
            code="mutated_effective_question",
            field="effective_question",
        )
    for operation in (r"\b(?:subtract|minus|deduct)\b|বিয়োগ|বিয়োগ", r"\b(?:add|plus)\b|যোগ করুন"):
        if bool(re.search(operation, current, re.I)) != bool(re.search(operation, rewritten, re.I)):
            raise TurnResolutionError(
                "Effective question changes an operation.",
                code="mutated_effective_question",
                field="effective_question",
            )
    allowed_texts = [
        payload.current_message,
        *(binding.active_value for binding in resolution.active_bindings),
    ]
    period_texts = [*allowed_texts, payload.domain_instructions]
    explicit_periods = extract_year_ranges(payload.current_message)
    explicit_scope = _explicit_period_scope(payload.current_message)
    rewritten_scope = _explicit_period_scope(resolution.effective_question)
    if explicit_scope and rewritten_scope != explicit_scope:
        raise TurnResolutionError(
            "Effective question drops or substitutes the user's period kind or year.",
            code="mutated_effective_question",
            field="effective_question",
        )
    explicit_named_years = _named_years(payload.current_message)
    rewritten_named_years = _named_years(resolution.effective_question)
    if explicit_named_years:
        if rewritten_named_years != explicit_named_years or (
            not explicit_periods and extract_year_ranges(resolution.effective_question)
        ):
            raise TurnResolutionError(
                "Effective question drops or substitutes the user's period.",
                code="mutated_effective_question",
                field="effective_question",
            )
    elif rewritten_named_years:
        attested_named_years = set().union(*(_named_years(text) for text in period_texts))
        attested_named_years.update(start for start, _end in explicit_periods)
        if not rewritten_named_years <= attested_named_years:
            raise TurnResolutionError(
                "Effective question introduces an unattested period.",
                code="mutated_effective_question",
                field="effective_question",
            )
    # Current user scope outranks a configured default or an older binding.
    # Both omission and substitution would change the operative question.
    if explicit_periods and extract_year_ranges(resolution.effective_question) != explicit_periods:
        raise TurnResolutionError(
            "Effective question drops or substitutes the user's period.",
            code="mutated_effective_question",
            field="effective_question",
        )
    if explicit_periods or explicit_named_years:
        for binding in resolution.active_bindings:
            if binding.kind is not BindingKind.PERIOD_DATE:
                continue
            if extract_year_ranges(binding.active_value) & explicit_periods:
                continue
            if _named_years(binding.active_value) & explicit_named_years:
                continue
            if _literal_value_present(binding.active_value, payload.current_message):
                continue
            raise TurnResolutionError(
                "Prior period binding conflicts with the user's explicit period.",
                code="mutated_effective_question",
                field="active_bindings",
            )
        period_texts = [*allowed_texts]
    history_texts = [item.content for item in payload.history]
    new_amount_texts = [
        payload.current_message,
        *(
            binding.active_value
            for binding in resolution.active_bindings
            if binding.kind is BindingKind.SCENARIO_PARAMETER
        ),
    ]
    correction_mentions_old = resolution.relation is TurnRelation.CORRECTION
    for token in _parameter_like_tokens(resolution.effective_question):
        if _token_justified_by_texts(
            token,
            period_texts if _YEAR_RANGE_RE.fullmatch(token) else allowed_texts,
        ):
            continue
        if _YEAR_RANGE_RE.fullmatch(token):
            raise TurnResolutionError(
                "Effective question introduces an unattested period.",
                code="mutated_effective_question",
                field="effective_question",
            )
        core, affix = _split_quantity_token(token)
        if (
            core != token
            and _token_justified_by_texts(core, allowed_texts)
            and (
                affix is None or _token_justified_by_texts(affix, (*allowed_texts, *history_texts))
            )
        ):
            continue
        if (
            correction_mentions_old
            and not token.endswith("%")
            and _token_justified_by_texts(token, history_texts)
            and any(
                _literal_value_present(value, resolution.effective_question)
                for value in new_amount_texts
                if any(char.isdigit() for char in value)
            )
        ):
            continue
        raise TurnResolutionError(
            "Effective question introduces or substitutes a parameter-like value.",
            code="mutated_effective_question",
            field="effective_question",
        )


class BindingKind(StrEnum):
    TOPIC_ENTITY = "topic_entity"
    SCENARIO_PARAMETER = "scenario_parameter"
    PERIOD_DATE = "period_date"
    SOURCE = "source"


class BindingOrigin(StrEnum):
    USER_LITERAL = "user_literal"
    USER_ADOPTED_ASSISTANT = "user_adopted_assistant"
    ASSISTANT_REFERENCE = "assistant_reference"
    CITATION_REFERENCE = "citation_reference"


class TurnOutcome(StrEnum):
    STANDALONE = "standalone"
    RESOLVED = "resolved"
    CLARIFY = "clarify"
    FALLBACK = "fallback"


class TurnRelation(StrEnum):
    STANDALONE = "standalone"
    FOLLOW_UP = "follow_up"
    CORRECTION = "correction"
    TOPIC_CHANGE = "topic_change"


class FollowupMode(StrEnum):
    NOT_APPLICABLE = "not_applicable"
    PRESENTATION_ONLY = "presentation_only"
    ADDS_FACTS = "adds_facts"


class TemporalIntentKind(StrEnum):
    NONE = "none"
    TODAY = "today"
    YESTERDAY = "yesterday"
    DAY_BEFORE_IDENTIFIED_DATE = "day_before_identified_date"
    EXACT_DATE = "exact_date"
    UNBOUNDED = "unbounded"


class SnapshotOrigin(StrEnum):
    REQUEST_AS_OF = "request_as_of"
    USER_LITERAL = "user_literal"
    USER_ADOPTED = "user_adopted"
    TODAY = "today"
    YESTERDAY = "yesterday"
    DAY_BEFORE = "day_before"


def _blank_optional_strings(data: Any, keys: tuple[str, ...]) -> Any:
    """Treat LLM empty strings as omitted optional fields."""
    if not isinstance(data, dict):
        return data
    updated = dict(data)
    for key in keys:
        value = updated.get(key)
        if isinstance(value, str) and not value.strip():
            updated[key] = None
    return updated


def _coerce_json_bool(value: Any) -> Any:
    """Accept JSON true/false strings. Does not invent other truthy values."""
    if isinstance(value, str):
        folded = value.strip().casefold()
        if folded in {"true", "false"}:
            return folded == "true"
    return value


def _stringify_active_value(value: Any) -> Any:
    """Display bindings are strings; integer JSON amounts are the same span."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return value


def _coerce_binding_payload(item: Any) -> Any:
    if not isinstance(item, dict):
        return item
    updated = dict(item)
    if "active_value" in updated:
        updated["active_value"] = _stringify_active_value(updated["active_value"])
    return updated


class BindingReference(BaseModel):
    """A pointer back to supplied history text or citation identity/date fields."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    message_id: uuid.UUID
    role: Literal["user", "assistant"]
    field: Literal["content", "citation"] = "content"
    citation_field: str | None = None
    excerpt: str | None = None

    @model_validator(mode="before")
    @classmethod
    def blank_optional_fields(cls, data: Any) -> Any:
        return _blank_optional_strings(data, ("citation_field", "excerpt"))


class CitationIdentity(BaseModel):
    """Citation identity and date metadata supplied to the resolver; never evidence text."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    message_id: uuid.UUID
    document_id: uuid.UUID | None = None
    filename: str | None = None
    source_title: str | None = None
    source_published_date: date | None = None
    source_effective_from: date | None = None
    source_effective_to: date | None = None


class HistoryMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: uuid.UUID
    role: Literal["user", "assistant"]
    content: str
    citations: list[CitationIdentity] = Field(default_factory=list)


class RequestFilters(BaseModel):
    """Per-request scope. Omitted previous API filters never become sticky."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: uuid.UUID | None = None
    metadata_filter: dict[str, str] = Field(default_factory=dict)
    as_of: datetime | None = None
    source_scope: SourceScope = SourceScope.PROJECT_DEFAULT


class ReferenceBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: BindingKind
    active_value: str = Field(min_length=1)
    origin: BindingOrigin
    references: list[BindingReference] = Field(min_length=1)


class TemporalIntent(BaseModel):
    """Model-facing temporal interpretation. Calendar arithmetic stays in code."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: TemporalIntentKind = TemporalIntentKind.NONE
    anchor_date: date | None = None
    requires_snapshot: bool = False
    snapshot_origin: SnapshotOrigin | None = None

    @model_validator(mode="before")
    @classmethod
    def coerce_kind_and_blanks(cls, data: Any) -> Any:
        if isinstance(data, str):
            data = {"kind": data}
        payload = _blank_optional_strings(data, ("anchor_date", "snapshot_origin"))
        if isinstance(payload, dict) and "requires_snapshot" in payload:
            payload["requires_snapshot"] = _coerce_json_bool(payload["requires_snapshot"])
        return payload

    @model_validator(mode="after")
    def validate_anchor(self) -> TemporalIntent:
        if self.kind is TemporalIntentKind.DAY_BEFORE_IDENTIFIED_DATE and self.anchor_date is None:
            raise ValueError("day_before_identified_date requires an identified exact anchor_date")
        if self.kind is TemporalIntentKind.EXACT_DATE and self.anchor_date is None:
            raise ValueError("exact_date requires an identified exact anchor_date")
        if self.kind is TemporalIntentKind.NONE and self.requires_snapshot:
            raise ValueError("temporal intent none cannot require a snapshot")
        return self


class TurnResolutionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    current_message_id: uuid.UUID
    current_message: str
    history: list[HistoryMessage] = Field(default_factory=list)
    citation_metadata: list[CitationIdentity] = Field(default_factory=list)
    request_filters: RequestFilters = Field(default_factory=RequestFilters)
    reference_time: datetime
    domain_instructions: str = ""
    history_truncated: bool = False
    original_scope: RequestScope | None = Field(default=None, exclude=True)
    calendar_policy: ProjectCalendarPolicy | None = Field(default=None, exclude=True)


class TurnResolution(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: TurnOutcome
    relation: TurnRelation
    effective_question: str = Field(min_length=1)
    followup_mode: FollowupMode = FollowupMode.NOT_APPLICABLE
    new_factual_facets: list[str] = Field(default_factory=list, max_length=8)
    active_bindings: list[ReferenceBinding] = Field(default_factory=list)
    temporal_intent: TemporalIntent = Field(default_factory=TemporalIntent)
    clarification_question: str | None = None
    reason: str | None = None

    @model_validator(mode="before")
    @classmethod
    def coerce_optional_json(cls, data: Any) -> Any:
        """Normalize empty optional fields. Does not call the model again."""
        if not isinstance(data, dict):
            return data
        payload = _blank_optional_strings(
            dict(data),
            ("clarification_question", "reason"),
        )
        if payload.get("active_bindings") is None:
            payload["active_bindings"] = []
        elif isinstance(payload.get("active_bindings"), list):
            payload["active_bindings"] = [
                _coerce_binding_payload(item) for item in payload["active_bindings"]
            ]
        temporal = payload.get("temporal_intent")
        if temporal is None or temporal == "":
            payload.pop("temporal_intent", None)
        elif isinstance(temporal, str) and temporal.strip():
            payload["temporal_intent"] = {"kind": temporal.strip()}
        elif isinstance(temporal, dict):
            payload["temporal_intent"] = _blank_optional_strings(
                dict(temporal),
                ("anchor_date", "snapshot_origin"),
            )
            if "requires_snapshot" in payload["temporal_intent"]:
                payload["temporal_intent"]["requires_snapshot"] = _coerce_json_bool(
                    payload["temporal_intent"]["requires_snapshot"]
                )
        # Follow-up intent has no meaning outside a follow-up; drop it instead of
        # discarding an otherwise valid resolution.
        if payload.get("relation") not in {TurnRelation.FOLLOW_UP, TurnRelation.FOLLOW_UP.value}:
            payload.pop("followup_mode", None)
            payload.pop("new_factual_facets", None)
        if payload.get("outcome") in {TurnOutcome.CLARIFY, TurnOutcome.CLARIFY.value}:
            question = payload.get("clarification_question")
            effective = payload.get("effective_question")
            has_question = isinstance(question, str) and question.strip()
            if not has_question and isinstance(effective, str) and effective.strip():
                payload["clarification_question"] = effective
        return payload

    @model_validator(mode="after")
    def validate_outcome_shape(self) -> TurnResolution:
        if self.outcome is TurnOutcome.CLARIFY and not (
            self.clarification_question and self.clarification_question.strip()
        ):
            raise ValueError("clarify outcomes require a user-facing clarification question")
        if self.outcome is TurnOutcome.STANDALONE and self.relation is not TurnRelation.STANDALONE:
            raise ValueError("standalone outcomes must use the standalone relation")
        if self.outcome is TurnOutcome.RESOLVED and self.relation is TurnRelation.STANDALONE:
            raise ValueError("resolved outcomes cannot use the standalone relation")
        if self.relation is not TurnRelation.FOLLOW_UP and (
            self.followup_mode is not FollowupMode.NOT_APPLICABLE or self.new_factual_facets
        ):
            raise ValueError("follow-up intent applies only to follow_up relations")
        if self.followup_mode is not FollowupMode.ADDS_FACTS and self.new_factual_facets:
            raise ValueError("new factual facets require adds_facts mode")
        return self


class EffectiveSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    as_of: datetime | None = None
    origin: SnapshotOrigin | None = None
    suppress_web: bool = False
    clarify: bool = False
    clarify_reason: str | None = None


def requirement_scope(canonical: dict[str, Any], descriptions: Sequence[str]) -> dict[str, Any]:
    """Narrow only attested period labels. All source and access constraints survive."""
    requested = canonical.get("requested_periods") or []
    if len(requested) < 2 or not descriptions:
        return canonical
    owners = [_explicit_period_scope(text) for text in descriptions]
    if any(len(periods) != 1 for periods in owners):
        return canonical
    keys = set.union(*owners)
    selected = [p for p in requested if (p["kind"], p["start_year"], p["end_year"]) in keys]
    if len(selected) != len(keys):
        return canonical
    return {**canonical, "requested_periods": selected}


def asks_about_duty(question: str) -> bool:
    return bool(re.search(r"\bdo (?:i|we) (?:still )?(?:need|have) to\b", question, re.I))


def normalize_request_scope(
    question: str,
    *,
    reference_time: datetime | None = None,
    request_filters: RequestFilters | None = None,
    project_defaults: str = "",
    calendar_policy: ProjectCalendarPolicy | None = None,
    message_id: uuid.UUID | None = None,
    include_inputs: bool = False,
) -> RequestScope:
    filters = request_filters or RequestFilters()
    folded = _fold_for_extraction(question)
    periods = tuple(
        RequestedPeriod(
            kind=cast(Literal["assessment", "fiscal", "calendar", "bare"], kind),
            start_year=start,
            end_year=end,
            source_text=question,
        )
        for kind, start, end in sorted(_explicit_period_scope(question))
    )
    explicit_periods = bool(periods)
    current = bool(
        re.search(r"\b(?:current|now|today|this year)\b|বর্তমান|এখন|চলতি|এ(?:ই)?\s*বছর", folded)
    )
    period_kind = next(
        (
            kind
            for kind, pattern in (
                ("assessment", r"assessment|করবর্ষ"),
                ("fiscal", r"fiscal|financial year|অর্থবছর"),
                ("calendar", r"calendar"),
            )
            if re.search(pattern, folded)
        ),
        None,
    )
    if not periods and calendar_policy is not None:
        # "This year" alone cannot select an assessment calendar in a mixed project.
        assessment_subject = calendar_policy.period_kind == "assessment" and bool(
            re.search(
                r"\btax\b|(?<![\w\u0980-\u09ff])কর(?![\w\u0980-\u09ff])|আয়কর|আয়কর|করমুক্ত",
                folded,
            )
        )
        if (current and period_kind == calendar_policy.period_kind) or (
            period_kind is None
            and filters.as_of is None
            and (
                (assessment_subject and calendar_policy.default_for_omitted)
                or (
                    current
                    and calendar_policy.default_for_current
                    and (calendar_policy.period_kind != "assessment" or assessment_subject)
                )
            )
        ):
            periods = (calendar_policy.current_period(reference_time or utc_reference_datetime()),)
    eligibility_requested = asks_about_duty(folded) or bool(
        re.search(
            r"\b(?:(?:whether|decide if|determine if)\s+(?:i|we|my\s+\w+)|(?:do|does|am|are|is)\s+"
            r"(?:i|we|my\s+\w+|our\s+\w+)\b.*?(?:qualif\w*|eligib\w*)|"
            r"(?:my|our)\s+eligibility|(?:i|we)\s+qualif\w*)\b|আমি.*যোগ্য|"
            r"(?:আমার|আমি).*(?:দিতেই হবে|করতেই হবে|পারব|বাধ্যতামূলক)|"
            r"\b(?:must i|may i|can i)\b",
            folded,
            re.I,
        )
    )
    quantities = (
        normalize_quantities(question)
        if include_inputs or message_id or "how much" in folded
        else ()
    )
    task = "lookup"
    for label, pattern in (
        (
            "calculation",
            r"\b(?:calculat(?:e|ed|ing|ion|ions)|recalculat(?:e|ion)|"
            r"comput(?:e|ing|ation)|estim(?:ate|ated|ating|ation)|breakdown)\b|"
            r"\bbalance (?:after|before)\b|\bremaining (?:payable )?(?:tax|balance|amount)\b|"
            r"হিসাব|হিসেব|গণনা|পরিগণনা",
        ),
        ("comparison", r"compare|comparison|difference|তুলনা|পার্থক্য"),
        ("eligibility", r"am i|do i qualify|my eligibility|আমি.*যোগ্য"),
        ("overview", r"overview|summari[sz]e|সারাংশ"),
        ("explanation", r"explain|why|ব্যাখ্যা"),
    ):
        if label == "calculation" and re.search(
            r"\b(?:do not|don't|no|without|not asking (?:you )?to|not(?: a| personal)?)\s+"
            r"(?:\w+\s+){0,2}(?:calculat\w*|comput\w*|breakdown)",
            folded,
        ):
            continue
        if re.search(pattern, folded, re.I):
            task = label
            break
    if task == "calculation" and re.search(
        r"\b(?:calculate|compute) (?:the )?difference\b", folded
    ):
        task = "comparison"
    if task == "lookup" and (
        "কত" in folded.split() or re.search(r"\b(?:how much|owe|net|balance)\b", folded)
    ):
        if any(q.kind == "money" and q.explicit_currency for q in quantities):
            task = "calculation"
        elif _CATEGORY_OPERATOR.search(folded):
            task = "comparison"
    if re.search(r"\brule lookup\b|\blook(?:\s+|-)up the (?:applicable )?rule\b", folded):
        task = "lookup"
    eligibility_requested = eligibility_requested or task == "eligibility"
    if eligibility_requested and task not in {"calculation", "comparison"}:
        task = "eligibility"
    known = bool(
        re.search(
            r"known (?:as of|then|before|on)|published (?:by|before)|"
            r"information (?:was )?available(?: on| before)?",
            folded,
            re.I,
        )
    )
    instruments = tuple(
        dict.fromkeys(
            re.findall(
                r"\b[A-Z][A-Za-z ]{1,65}(?:Act|Rules|Regulations|Circular)(?:,? \d{4})?", question
            )
        )
    )
    dates = list(_ISO_DATE_RE.finditer(folded))
    invalid_date = False
    for candidate in dates:
        try:
            date.fromisoformat(candidate.group())
        except ValueError:
            invalid_date = True
    known_date = dates[0] if known and dates else None
    cutoff = None
    if known_date:
        with suppress(ValueError):
            cutoff = datetime.fromisoformat(known_date.group()).replace(tzinfo=UTC)
    jurisdiction = (filters.metadata_filter or {}).get("jurisdiction")
    category = (filters.metadata_filter or {}).get("category")
    named_category = re.search(
        r"\b(?:specified person|private compan(?:y|ies)|public compan(?:y|ies)|"
        r"tenant|factory operator|registered partnership)\b",
        question,
        re.I,
    )
    stipulated: tuple[StipulatedFact, ...] = ()
    if named_category:
        category = category or named_category.group().casefold()
        # A category scoped rule ("what must a specified person deduct") supplies
        # the lookup's subject; a question about membership does not assert it.
        if not eligibility_requested:
            stipulated = (
                StipulatedFact(
                    field="category", value=category, source_text=named_category.group()
                ),
            )
    if include_inputs or message_id is not None:
        stipulated += tuple(
            StipulatedFact(
                field="condition",
                value=str(q.value),
                source_text=q.raw,
                role=q.role or q.kind,
                unit=q.unit,
                message_id=message_id,
                start=q.start,
                end=q.end,
                period=periods[0] if len(periods) == 1 else None,
                uncertain=len(periods) > 1,
            )
            for q in quantities
            if q.kind not in {"period", "locator"}
        )
    return RequestScope(
        jurisdiction=jurisdiction,
        category=category,
        task_kind=cast(
            Literal[
                "lookup", "explanation", "eligibility", "calculation", "comparison", "overview"
            ],
            task,
        ),
        subject=question,
        requested_periods=periods,
        period_origin="explicit"
        if explicit_periods
        else "project_calendar"
        if periods
        else "unspecified",
        period_ambiguous=bool(
            invalid_date
            or len({(p.start_year, p.end_year) for p in periods}) < len(periods)
            or any(p.end_year < p.start_year for p in periods)
            or (current and period_kind and not periods)
            or (known_date and cutoff is None)
        ),
        exact_as_of=min(filters.as_of, cutoff)
        if filters.as_of and cutoff
        else filters.as_of or cutoff,
        current_reference_time=reference_time,
        temporal_basis="known_at" if known else "applicable_rule",
        known_at_inclusive=not bool(known and re.search(r"\bbefore\b", folded, re.I)),
        named_instruments=instruments,
        document_id=filters.document_id,
        source_restriction="indexed_only"
        if _message_requests_indexed_only(question)
        else filters.source_scope.value,
        explicit_inputs=_parameter_like_tokens(question),
        stipulated_facts=stipulated,
        eligibility_requested=eligibility_requested,
        project_defaults=project_defaults,
    )


class EffectiveRetrievalInputs(BaseModel):
    """Application-constructed retrieval inputs. Filters stay exactly as requested."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    query: str
    normalized_scope: RequestScope = Field(default_factory=RequestScope)
    document_id: uuid.UUID | None = None
    metadata_filter: dict[str, str] = Field(default_factory=dict)
    as_of: datetime | None = None
    suppress_web: bool = False
    requested_source_scope: SourceScope = SourceScope.PROJECT_DEFAULT
    effective_source_scope: SourceScope = SourceScope.PROJECT_DEFAULT
    source_scope_origin: str = "project_default"
    source_scope_reason: str = "project_response_mode"


def parse_iso_calendar_date(value: str) -> date:
    """Accept only an unambiguous ``YYYY-MM-DD`` calendar date."""
    normalized = unicodedata.normalize("NFKC", value).strip()
    digits: list[str] = []
    for char in normalized:
        try:
            digits.append(str(unicodedata.digit(char)))
        except (TypeError, ValueError):
            digits.append(char)
    text = "".join(digits)
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise TurnResolutionError(
            f"Value {value!r} is not an unambiguous ISO calendar date.",
            code="invalid_iso_date",
            field="active_value",
        ) from exc
    if parsed.isoformat() != text:
        raise TurnResolutionError(
            f"Value {value!r} is not an unambiguous ISO calendar date.",
            code="invalid_iso_date",
            field="active_value",
        )
    return parsed


def referenced_message_ids(bindings: Sequence[ReferenceBinding]) -> tuple[uuid.UUID, ...]:
    """Stable message identities derived from accepted bindings."""
    seen: dict[uuid.UUID, None] = {}
    for binding in bindings:
        for reference in binding.references:
            seen.setdefault(reference.message_id, None)
    return tuple(seen)


def replace_active_parameter(
    bindings: Sequence[ReferenceBinding],
    incoming: ReferenceBinding,
) -> list[ReferenceBinding]:
    """Latest explicit scenario-parameter correction replaces the prior active amount."""
    if incoming.kind is not BindingKind.SCENARIO_PARAMETER:
        return [*bindings, incoming]
    retained = [
        binding for binding in bindings if binding.kind is not BindingKind.SCENARIO_PARAMETER
    ]
    return [*retained, incoming]


def bindings_after_topic_change(
    incoming: Sequence[ReferenceBinding],
) -> list[ReferenceBinding]:
    """Drop old topic-specific bindings and conversational dates; keep only incoming ones."""
    return list(incoming)


def validate_turn_resolution(
    resolution: TurnResolution,
    payload: TurnResolutionInput,
) -> TurnResolution:
    """Reject extra semantics that are not allowed to survive into retrieval."""
    if payload.reference_time.tzinfo is None:
        raise TurnResolutionError(
            "reference_time must be timezone-aware UTC.",
            code="naive_reference_time",
            field="reference_time",
        )
    known_messages = _known_messages(payload)
    for index, binding in enumerate(resolution.active_bindings):
        _validate_binding(
            binding,
            payload=payload,
            known_messages=known_messages,
            field=f"active_bindings[{index}]",
        )
    resolution = _drop_unattested_scenario_bindings(resolution, payload)
    _validate_effective_question_parameters(resolution, payload)
    if resolution.temporal_intent.kind is TemporalIntentKind.UNBOUNDED:
        if resolution.temporal_intent.requires_snapshot:
            if resolution.outcome is not TurnOutcome.CLARIFY:
                raise TurnResolutionError(
                    "Unbounded temporal expressions cannot authorize a snapshot; clarify instead.",
                    code="unbounded_snapshot",
                    field="temporal_intent",
                )
        elif resolution.outcome is TurnOutcome.RESOLVED and resolution.temporal_intent.anchor_date:
            raise TurnResolutionError(
                "Unbounded temporal expressions cannot carry an exact snapshot date.",
                code="unbounded_snapshot",
                field="temporal_intent",
            )
    return resolution


_PARTIAL_FAILURES = frozenset(
    {"mutated_effective_question", "value_not_in_reference", "excerpt_not_in_message"}
)


def validate_keeping_parts(
    resolution: TurnResolution,
    payload: TurnResolutionInput,
) -> tuple[TurnResolution, TurnResolutionError | None]:
    """Validate a resolution; a rejected rewrite or binding costs only itself.

    When only the rewrite or a binding's value fails, the turn keeps its relation,
    periods and the bindings that do validate, with the user's own words as the
    question. Anything else still fails the whole resolution.
    """
    try:
        return validate_turn_resolution(resolution, payload), None
    except TurnResolutionError as exc:
        if resolution.outcome is not TurnOutcome.RESOLVED or exc.code not in _PARTIAL_FAILURES:
            raise
        known_messages = _known_messages(payload)
        kept = []
        for index, binding in enumerate(resolution.active_bindings):
            try:
                _validate_binding(
                    binding,
                    payload=payload,
                    known_messages=known_messages,
                    field=f"active_bindings[{index}]",
                )
            except TurnResolutionError:
                continue
            kept.append(binding)
        # Kept period bindings were attested in history. The user's own message carries
        # them forward, as the correction fallback does, so the period still scopes search.
        periods = [
            binding.active_value
            for binding in kept
            if binding.kind is BindingKind.PERIOD_DATE
            and binding.origin is BindingOrigin.USER_LITERAL
            and binding.active_value not in payload.current_message
        ]
        partial = resolution.model_copy(
            update={
                "effective_question": ". ".join([*periods, payload.current_message]),
                "active_bindings": kept,
            }
        )
        try:
            return validate_turn_resolution(partial, payload), exc
        except TurnResolutionError:
            raise exc from None


def _current_message_keeps_prior_scenario(message: str) -> bool:
    """True when the current turn attests an amount/date or anaphorically keeps one."""
    return bool(
        _parameter_like_tokens(message)
        or _ANAPHORA_RE.search(message)
        or _META_FOLLOWUP_RE.search(message)
    )


_TOPIC_CHANGE_RE = re.compile(r"\b(?:new|different|another)\s+(?:person|scenario|topic)\b", re.I)


def linked_scenario(payload: TurnResolutionInput) -> TurnResolution | None:
    """Recover one unambiguous user-authored identity on a correction.

    The shared amount establishes the referent, never the old income basis.
    Copy only the independent self-description, with a literal history pointer.
    """
    current = payload.current_message
    if not re.search(
        r"\b(?:correction|same scenario|correcting|same person|as before)\b|সংশোধন|একই পরিস্থিতি",
        current,
        re.I,
    ):
        return None
    if _TOPIC_CHANGE_RE.search(current):
        return None
    amounts = {(q.value, q.unit) for q in normalize_quantities(current) if q.kind == "money"}
    if not amounts or _explicit_period_scope(current):
        return None
    users = [m for m in payload.history if m.role == "user"]
    matches = [
        m
        for m in users
        if amounts.intersection(
            (q.value, q.unit) for q in normalize_quantities(m.content) if q.kind == "money"
        )
    ]
    if not matches:
        return None
    prior = matches[-1]
    # Keep only literal period and self-identification spans. Never inherit
    # adjacent assumptions, prior calculations, or arbitrary history prose.
    periods = list(_EXPLICIT_PERIOD_RE.finditer(prior.content))
    # Only recover a standalone self-description. Never truncate a qualifier
    # to a recognized occupation or carry a superseded financial premise.
    people = list(
        re.finditer(r"(?:\bi(?:['\u2019]m| am)\b|আমি)\s+[^.!?।;\n]+", prior.content, re.I)
    )
    if (
        payload.history_truncated
        or len(matches) != 1
        or prior != users[-1]
        or len(periods) != 1
        or len(people) != 1
        or any(q.kind == "money" for q in normalize_quantities(people[0].group()))
        or re.search(
            r"\b(?:not|no|without|gross|taxable|credit|withheld)\b|নয়|নয়|নেই",
            people[0].group(),
            re.I,
        )
        or re.search(r"\bi(?:['\u2019]m| am)\b|আমি", current, re.I)
        or not (
            {q.role for q in normalize_quantities(current)} & {"taxable", "gross", "credit"}
            or re.search(r"\bsame (?:scenario|person)\b", current, re.I)
        )
    ):
        return TurnResolution(
            outcome=TurnOutcome.CLARIFY,
            relation=TurnRelation.CORRECTION,
            effective_question=current,
            clarification_question=(
                "কোন ব্যক্তি ও সময়কাল ব্যবহার করব?"
                if re.search("[অ-হ]", current)
                else "Which person and period should I use for the correction?"
            ),
        )
    bindings = [
        ReferenceBinding(
            kind=kind,
            active_value=match.group(),
            origin=BindingOrigin.USER_LITERAL,
            references=[BindingReference(message_id=prior.id, role="user", excerpt=match.group())],
        )
        for kind, match in [
            (BindingKind.PERIOD_DATE, periods[0]),
            (BindingKind.TOPIC_ENTITY, people[0]),
        ]
    ]
    return TurnResolution(
        outcome=TurnOutcome.RESOLVED,
        relation=TurnRelation.CORRECTION,
        effective_question=f"{periods[0].group()}. {people[0].group()}. {current}",
        active_bindings=bindings,
    )


_CONTINUATION_RE = re.compile(
    r"\b(?:correction|correcting|same (?:scenario|person|year|period)|as before|what if|instead)\b"
    r"|সংশোধন|একই পরিস্থিতি|পরিবর্তে|তাহলে",
    re.I,
)
_CURRENT_PERIOD_RE = re.compile(
    r"(?<!\d)(?:19|20)\d{2}(?!\d)"
    r"|\b(?:this|last|next|current|previous|prior|following)\s+"
    r"(?:(?:tax|assessment|fiscal|financial|income)\s+)?(?:year|ay|fy)\b"
    r"|\b(?:today|now|currently)\b|এই বছর|গত বছর|চলতি|আগামী|বর্তমান",
    re.I,
)


_PERIOD_TEXT_RE = re.compile(
    r"(?:\b(?:AY|FY)\s+|(?:assessment|fiscal|financial|tax)\s+years?\s+)?"
    r"[0-9\u09e6-\u09ef]{4}\s*[-\u2013\u2014/]\s*[0-9\u09e6-\u09ef]{2,4}"
    r"(?:\s+(?:assessment|fiscal|financial|tax)\s+years?|\s*(?:করবর্ষ|অর্থবছর)(?:ে|ের)?)?",
    re.I,
)


def carried_period_scenario(payload: TurnResolutionInput) -> TurnResolution | None:
    """Carry the one period of the immediately preceding user turn into a continuation.

    Only when the current message marks itself a continuation, names no period of its own
    and the preceding user turn names exactly one. Anything else stays standalone.
    """
    current = payload.current_message
    if (
        payload.history_truncated
        or not _CONTINUATION_RE.search(current)
        or _TOPIC_CHANGE_RE.search(current)
        or _CURRENT_PERIOD_RE.search(current)
        or _explicit_period_scope(current)
    ):
        return None
    users = [m for m in payload.history if m.role == "user"]
    if not users:
        return None
    prior = users[-1]
    # One parsed period scope; the literal text is its year range with any label beside it.
    periods = list(_PERIOD_TEXT_RE.finditer(prior.content))
    if len(periods) != 1 or len(_explicit_period_scope(prior.content)) != 1:
        return None
    period = periods[0]
    return TurnResolution(
        outcome=TurnOutcome.RESOLVED,
        relation=TurnRelation.CORRECTION,
        effective_question=f"{period.group()}. {current}",
        active_bindings=[
            ReferenceBinding(
                kind=BindingKind.PERIOD_DATE,
                active_value=period.group(),
                origin=BindingOrigin.USER_LITERAL,
                references=[
                    BindingReference(message_id=prior.id, role="user", excerpt=period.group())
                ],
            )
        ],
    )


def _drop_unattested_scenario_bindings(
    resolution: TurnResolution,
    payload: TurnResolutionInput,
) -> TurnResolution:
    """Drop history-only amounts when the current turn does not keep that scenario.

    Provenance is unchanged: values attested in the current message stay.
    Correction and topic_change replace the operand. A complete question with
    no amount and no anaphora cannot carry a prior operand into retrieval.
    """
    if resolution.outcome is TurnOutcome.CLARIFY:
        return resolution
    drop_kinds = {BindingKind.SCENARIO_PARAMETER, BindingKind.PERIOD_DATE}
    current = payload.current_message
    if resolution.relation in {TurnRelation.CORRECTION, TurnRelation.TOPIC_CHANGE}:
        kept = [
            binding
            for binding in resolution.active_bindings
            if binding.kind not in drop_kinds
            or _literal_value_present(binding.active_value, current)
            or (
                resolution.relation is TurnRelation.CORRECTION
                and binding.kind is BindingKind.PERIOD_DATE
                and binding.origin is BindingOrigin.USER_LITERAL
                and not payload.history_truncated
                and _current_message_keeps_prior_scenario(current)
                and not _explicit_period_scope(current)
                and _literal_value_present(binding.active_value, resolution.effective_question)
            )
        ]
    elif not _current_message_keeps_prior_scenario(current):
        kept = [binding for binding in resolution.active_bindings if binding.kind not in drop_kinds]
    else:
        return resolution
    if kept == list(resolution.active_bindings):
        return resolution
    return resolution.model_copy(update={"active_bindings": kept})


def resolve_effective_as_of(
    *,
    request_as_of: datetime | None,
    temporal_intent: TemporalIntent,
    bindings: Sequence[ReferenceBinding],
    reference_time: datetime,
) -> EffectiveSnapshot:
    """Convert validated temporal intent into a UTC snapshot without replacing request as_of."""
    if reference_time.tzinfo is None:
        raise TurnResolutionError(
            "reference_time must be timezone-aware UTC.",
            code="naive_reference_time",
            field="reference_time",
        )
    reference_day = reference_time.astimezone(UTC).date()
    derived, origin = _derived_snapshot_date(
        temporal_intent=temporal_intent,
        bindings=bindings,
        reference_day=reference_day,
    )
    if temporal_intent.kind is TemporalIntentKind.UNBOUNDED and temporal_intent.requires_snapshot:
        return EffectiveSnapshot(
            as_of=None,
            origin=None,
            suppress_web=False,
            clarify=True,
            clarify_reason="Unbounded temporal expression cannot authorize a snapshot cutoff.",
        )
    if derived is None:
        if request_as_of is not None:
            return EffectiveSnapshot(
                as_of=request_as_of,
                origin=SnapshotOrigin.REQUEST_AS_OF,
                suppress_web=True,
            )
        if temporal_intent.requires_snapshot:
            return EffectiveSnapshot(
                as_of=None,
                origin=None,
                suppress_web=False,
                clarify=True,
                clarify_reason="Snapshot request is missing a user-supplied or adopted exact date.",
            )
        return EffectiveSnapshot()
    derived_instant = utc_midnight(derived)
    if request_as_of is not None:
        if request_as_of.astimezone(UTC) != derived_instant:
            return EffectiveSnapshot(
                as_of=None,
                origin=None,
                suppress_web=False,
                clarify=True,
                clarify_reason="Interpreted snapshot conflicts with the supplied request as_of.",
            )
        return EffectiveSnapshot(
            as_of=request_as_of,
            origin=SnapshotOrigin.REQUEST_AS_OF,
            suppress_web=True,
        )
    return EffectiveSnapshot(
        as_of=derived_instant,
        origin=origin,
        suppress_web=True,
    )


def effective_retrieval_inputs(
    *,
    original_message: str,
    resolution: TurnResolution,
    request_filters: RequestFilters,
    snapshot: EffectiveSnapshot,
    original_scope: RequestScope | None = None,
    calendar_policy: ProjectCalendarPolicy | None = None,
) -> EffectiveRetrievalInputs:
    """Build retrieval inputs. Document and metadata filters never change here."""
    query = (
        resolution.effective_question
        if resolution.outcome is TurnOutcome.RESOLVED
        else original_message
    )
    as_of = request_filters.as_of
    if as_of is None and snapshot.as_of is not None and not snapshot.clarify:
        as_of = snapshot.as_of
    message_restriction = _message_requests_indexed_only(original_message)
    api_restriction = request_filters.source_scope is SourceScope.INDEXED_ONLY
    effective_scope = (
        SourceScope.INDEXED_ONLY
        if api_restriction or message_restriction
        else SourceScope.PROJECT_DEFAULT
    )
    if api_restriction:
        source_scope_origin = "request"
        source_scope_reason = "api_indexed_only"
    elif message_restriction:
        source_scope_origin = "user_message"
        source_scope_reason = "explicit_corpus_only_instruction"
    else:
        source_scope_origin = "project_default"
        source_scope_reason = "project_response_mode"
    original_scope = original_scope or normalize_request_scope(
        original_message, request_filters=request_filters, calendar_policy=calendar_policy
    )
    if original_scope.temporal_basis == "known_at" and original_scope.exact_as_of:
        as_of = min(as_of, original_scope.exact_as_of) if as_of else original_scope.exact_as_of
    effective = original_scope
    if query != original_message:
        effective = normalize_request_scope(
            query,
            request_filters=request_filters,
            calendar_policy=calendar_policy,
            reference_time=original_scope.current_reference_time,
        )
    period_scope = original_scope if original_scope.period_origin == "explicit" else effective
    periods = period_scope.requested_periods
    corrected = resolution.relation is TurnRelation.CORRECTION and resolution.active_bindings
    normalized = original_scope.model_copy(
        update={
            "source_restriction": effective_scope.value,
            "exact_as_of": as_of,
            "subject": query if resolution.active_bindings else original_message,
            "task_kind": effective.task_kind
            if corrected and original_scope.task_kind == "lookup"
            else original_scope.task_kind,
            "requested_periods": periods,
            "period_origin": period_scope.period_origin,
            "period_ambiguous": period_scope.period_ambiguous,
            "stipulated_facts": tuple(
                fact.model_copy(update={"period": periods[0] if len(periods) == 1 else None})
                if fact.field == "condition"
                else fact
                for fact in original_scope.stipulated_facts
            ),
        }
    )
    return EffectiveRetrievalInputs(
        query=query,
        normalized_scope=normalized,
        document_id=request_filters.document_id,
        metadata_filter=dict(request_filters.metadata_filter),
        as_of=as_of,
        suppress_web=bool(
            snapshot.suppress_web
            or request_filters.document_id
            or request_filters.metadata_filter
            or as_of
            or effective_scope is SourceScope.INDEXED_ONLY
        ),
        requested_source_scope=request_filters.source_scope,
        effective_source_scope=effective_scope,
        source_scope_origin=source_scope_origin,
        source_scope_reason=source_scope_reason,
    )


_INDEXED_ONLY_PATTERNS = (
    re.compile(r"\bin (?:this|the) corpus\b", re.IGNORECASE),
    re.compile(
        r"\busing\s+only\s+(?:the\s+)?(?:active\s+)?(?:project\s+)?"
        r"(?:corpus|knowledge\s+base|uploaded\s+documents?|"
        r"indexed\s+(?:project\s+)?(?:documents?|sources?))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:only|solely|exclusively)\s+(?:answer\s+)?(?:using|from|with)\s+"
        r"(?:the\s+)?(?:active\s+)?(?:corpus|knowledge\s+base|uploaded\s+documents?|"
        r"indexed\s+(?:documents?|sources?))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\buse\s+only\s+(?:the\s+)?(?:active\s+)?(?:corpus|knowledge\s+base|"
        r"uploaded\s+documents?|indexed\s+(?:documents?|sources?))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\blimit\s+(?:the\s+answer|yourself|this\s+answer)?\s*to\s+(?:the\s+)?"
        r"(?:active\s+)?(?:corpus|knowledge\s+base|uploaded\s+documents?|"
        r"indexed\s+(?:documents?|sources?))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:শুধু|শুধুমাত্র|কেবল)\s+(?:সক্রিয়\s+)?(?:কর্পাস|আপলোড\s+করা\s+নথি|"
        r"ইনডেক্স(?:কৃত)?\s+(?:নথি|সূত্র))\s+(?:থেকে|ব্যবহার\s+করে)",
        re.IGNORECASE,
    ),
)
_SOURCE_SCOPE_NEGATION = re.compile(
    r"\b(?:do\s+not|don't|dont|not)\b[^.!?\n]{0,80}"
    r"\b(?:limit|only|solely|exclusively|corpus|uploaded\s+documents?)\b|"
    r"(?:শুধু|শুধুমাত্র|কেবল)[^।.!?\n]{0,60}(?:নয়|নয়|না)",
    re.IGNORECASE,
)


def _message_requests_indexed_only(message: str) -> bool:
    """Recognize explicit per-turn source limits without another model call."""
    # Negation is clause-local. In ``Do not guess; answer only from the active
    # corpus`` the first clause is an instruction against guessing, not a
    # negation of the independent source restriction in the second clause.
    clauses = re.split(
        r"[;,.!?।\n]+|\s+\band\b\s+|\s+(?:এবং|কিন্তু|তবে)\s+",
        message,
        flags=re.IGNORECASE,
    )
    return any(
        any(pattern.search(clause) for pattern in _INDEXED_ONLY_PATTERNS)
        and not _SOURCE_SCOPE_NEGATION.search(clause)
        for clause in clauses
        if clause.strip()
    )


def _known_messages(payload: TurnResolutionInput) -> dict[uuid.UUID, HistoryMessage | None]:
    messages: dict[uuid.UUID, HistoryMessage | None] = {
        payload.current_message_id: None,
    }
    for item in payload.history:
        messages[item.id] = item
    return messages


def _validate_binding(
    binding: ReferenceBinding,
    *,
    payload: TurnResolutionInput,
    known_messages: dict[uuid.UUID, HistoryMessage | None],
    field: str,
) -> None:
    roles = []
    value_references: list[BindingReference] = []
    for reference in binding.references:
        if reference.message_id not in known_messages:
            raise TurnResolutionError(
                f"Binding reference {reference.message_id} is not in the supplied history.",
                code="unknown_message_id",
                field=f"{field}.references",
            )
        history_item = known_messages[reference.message_id]
        expected_role = "user" if history_item is None else history_item.role
        if reference.role != expected_role:
            raise TurnResolutionError(
                f"Binding reference {reference.message_id} has role {reference.role}, "
                f"expected {expected_role}.",
                code="role_mismatch",
                field=f"{field}.references",
            )
        roles.append(reference.role)
        if reference.field == "citation" and not reference.citation_field:
            raise TurnResolutionError(
                "Citation references require a citation_field.",
                code="missing_citation_field",
                field=f"{field}.references",
            )
        if (
            reference.excerpt
            and history_item is not None
            and reference.field == "content"
            and reference.excerpt not in history_item.content
        ):
            raise TurnResolutionError(
                "Binding excerpt is not present in the referenced message.",
                code="excerpt_not_in_message",
                field=f"{field}.references",
            )
        if (
            reference.excerpt
            and history_item is None
            and reference.field == "content"
            and reference.excerpt not in payload.current_message
        ):
            raise TurnResolutionError(
                "Binding excerpt is not present in the current message.",
                code="excerpt_not_in_message",
                field=f"{field}.references",
            )
        if reference.field == "citation":
            allowed = set(CitationIdentity.model_fields) - {"message_id"}
            if reference.role != "assistant" or reference.citation_field not in allowed:
                raise TurnResolutionError(
                    "Invalid citation identity/date field.",
                    code="invalid_citation_field",
                    field=f"{field}.references",
                )
            values = [
                str(getattr(item, reference.citation_field))
                for item in payload.citation_metadata
                if item.message_id == reference.message_id
                and getattr(item, reference.citation_field) is not None
            ]
            if reference.excerpt is not None:
                values = [value for value in values if reference.excerpt == value]
            if not values:
                raise TurnResolutionError(
                    "Citation field is not in the supplied metadata.",
                    code="citation_field_not_in_metadata",
                    field=f"{field}.references",
                )
        else:
            content = payload.current_message if history_item is None else history_item.content
            values = [reference.excerpt or content]
        if any(_literal_value_present(binding.active_value, value) for value in values):
            value_references.append(reference)
    unique_roles = set(roles)
    if binding.origin is BindingOrigin.USER_LITERAL:
        if unique_roles - {"user"}:
            raise TurnResolutionError(
                "user_literal bindings may only reference user messages.",
                code="origin_role_mismatch",
                field=f"{field}.origin",
            )
    elif binding.origin is BindingOrigin.ASSISTANT_REFERENCE:
        if unique_roles - {"assistant"}:
            raise TurnResolutionError(
                "assistant_reference bindings may only identify assistant messages.",
                code="origin_role_mismatch",
                field=f"{field}.origin",
            )
    elif binding.origin is BindingOrigin.USER_ADOPTED_ASSISTANT:
        if "assistant" not in unique_roles or "user" not in unique_roles:
            raise TurnResolutionError(
                "user_adopted_assistant bindings require both the assistant value "
                "and the user adoption instruction.",
                code="adoption_missing_instruction",
                field=f"{field}.origin",
            )
    elif binding.origin is BindingOrigin.CITATION_REFERENCE and any(
        reference.field != "citation" for reference in binding.references
    ):
        raise TurnResolutionError(
            "citation_reference bindings may only cite citation fields.",
            code="origin_role_mismatch",
            field=f"{field}.origin",
        )

    if binding.origin is BindingOrigin.USER_ADOPTED_ASSISTANT:
        positions = {item.id: index for index, item in enumerate(payload.history)}
        positions[payload.current_message_id] = len(payload.history)
        if not any(
            value.role == "assistant"
            and adoption.role == "user"
            and adoption.field == "content"
            and bool(adoption.excerpt and adoption.excerpt.strip())
            and positions[adoption.message_id] > positions[value.message_id]
            for value in value_references
            for adoption in binding.references
        ):
            raise TurnResolutionError(
                "Adoption requires a referenced value and later user instruction.",
                code="adoption_missing_instruction",
                field=f"{field}.references",
            )
    elif not value_references:
        raise TurnResolutionError(
            "Active value is not present in its referenced text or metadata.",
            code="value_not_in_reference",
            field=f"{field}.active_value",
        )


def _derived_snapshot_date(
    *,
    temporal_intent: TemporalIntent,
    bindings: Sequence[ReferenceBinding],
    reference_day: date,
) -> tuple[date | None, SnapshotOrigin | None]:
    if not temporal_intent.requires_snapshot:
        return None, None
    if temporal_intent.kind is TemporalIntentKind.TODAY:
        return reference_day, SnapshotOrigin.TODAY
    if temporal_intent.kind is TemporalIntentKind.YESTERDAY:
        return calendar_day_before(reference_day), SnapshotOrigin.YESTERDAY
    if temporal_intent.kind in {
        TemporalIntentKind.DAY_BEFORE_IDENTIFIED_DATE,
        TemporalIntentKind.EXACT_DATE,
    }:
        # Model-supplied origin is descriptive only. Authority comes from the
        # validated binding whose literal date matches this exact anchor.
        origin = None
        for binding in bindings:
            if binding.kind is not BindingKind.PERIOD_DATE or binding.origin not in {
                BindingOrigin.USER_LITERAL,
                BindingOrigin.USER_ADOPTED_ASSISTANT,
            }:
                continue
            try:
                anchor = parse_iso_calendar_date(binding.active_value)
            except TurnResolutionError:
                continue
            if anchor == temporal_intent.anchor_date:
                origin = (
                    SnapshotOrigin.USER_LITERAL
                    if binding.origin is BindingOrigin.USER_LITERAL
                    else SnapshotOrigin.USER_ADOPTED
                )
                break
        if origin is None or temporal_intent.anchor_date is None:
            return None, None
        if temporal_intent.kind is TemporalIntentKind.DAY_BEFORE_IDENTIFIED_DATE:
            try:
                return calendar_day_before(temporal_intent.anchor_date), SnapshotOrigin.DAY_BEFORE
            except OverflowError as exc:
                raise TurnResolutionError(
                    "Snapshot date is outside the supported calendar.",
                    code="invalid_iso_date",
                    field="temporal_intent.anchor_date",
                ) from exc
        return temporal_intent.anchor_date, origin
    return None, None


def resolution_from_mapping(payload: MappingLike) -> TurnResolution:
    """Parse strict resolver JSON without a repair loop."""
    return TurnResolution.model_validate(payload)


def parse_resolver_json(text: str) -> TurnResolution:
    """Parse raw resolver output as strict JSON. No fence stripping or repair."""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise TurnResolutionError(
            "Resolver output is not valid JSON.",
            code="malformed_json",
        ) from exc
    if not isinstance(payload, dict):
        raise TurnResolutionError(
            "Resolver output must be a JSON object.",
            code="malformed_json",
        )
    try:
        return TurnResolution.model_validate(payload)
    except ValidationError as exc:
        loc = exc.errors()[0].get("loc") if exc.errors() else ()
        field = ".".join(str(part) for part in loc) if loc else None
        raise TurnResolutionError(
            "Resolver output does not match the resolution schema.",
            code="schema_mismatch",
            field=field,
        ) from exc


def history_char_size(messages: Sequence[HistoryMessage]) -> int:
    """Count characters of message text plus citation identity/date metadata."""
    total = 0
    for message in messages:
        total += len(message.content)
        for citation in message.citations:
            total += len(str(citation.document_id or ""))
            total += len(citation.filename or "")
            total += len(citation.source_title or "")
            if citation.source_published_date is not None:
                total += len(citation.source_published_date.isoformat())
            if citation.source_effective_from is not None:
                total += len(citation.source_effective_from.isoformat())
            if citation.source_effective_to is not None:
                total += len(citation.source_effective_to.isoformat())
    return total


def bound_resolution_history(
    messages: Sequence[HistoryMessage],
    *,
    max_messages: int,
    max_chars: int = RESOLUTION_HISTORY_CHAR_BUDGET,
) -> tuple[list[HistoryMessage], bool]:
    """Keep the newest complete messages within the resolver message and char caps."""
    cap = min(max(max_messages, 0), RESOLUTION_HISTORY_MESSAGE_CAP)
    retained = list(messages[-cap:]) if cap else []
    truncated = len(messages) > len(retained)
    while retained and history_char_size(retained) > max_chars:
        retained = retained[1:]
        truncated = True
    return retained, truncated


def fallback_resolution(original_message: str) -> TurnResolution:
    """Discard interpretation and keep the raw current message."""
    return TurnResolution(
        outcome=TurnOutcome.FALLBACK,
        relation=TurnRelation.STANDALONE,
        effective_question=original_message,
        reason="fallback",
    )


MappingLike = dict[str, Any] | TurnResolution


def requires_complex_execution_budget(scope: RequestScope) -> bool:
    """Use explicit task/dependency scope, never provider latency, for classification."""
    dependency_requested = any(
        "finance" in name.casefold() or "amendment" in name.casefold()
        for name in scope.named_instruments
    ) or bool(
        re.search(
            r"amendment|effective[- ](?:date|period)|formula.*(?:maximum|limit)",
            scope.subject,
            re.I,
        )
    )
    return scope.task_kind in {"calculation", "comparison"} or (
        bool(scope.requested_periods)
        and dependency_requested
        and scope.temporal_basis == "applicable_rule"
    )


def _comparison_period_keys(text: str) -> set[tuple[str, int, int]]:
    return {key for key in _explicit_period_scope(text) if key[0] != "bare"}


def _numeric_difference_requested(clause: str) -> bool:
    """Recognize a requested gap and reject qualitative comparisons."""
    english = re.search(
        r"(?:^|\b(?:and|then|also)\s+)(?:please\s+)?"
        r"(?:"
        r"(?:calculate|compute|quantify)\s+(?:[\w-]+\s+){0,4}"
        r"|(?:(?:show|give|report|find|state)\s+|"
        r"(?:what (?:is|was)|what['\u2019]s)\s+)?"
        r"(?:(?:the|a)\s+)?(?:(?:absolute|signed|relative|numeric(?:al)?|percentage)\s+)?"
        r")"
        r"\bdifference\b(?P<scope>.*)$",
        clause.strip(),
    )
    if english is not None:
        scope = re.split(r"\bonly if\b", english["scope"], maxsplit=1)[0].strip()
        measure = re.split(r"\s+(?:for|under|across|between)\s+", scope, maxsplit=1)[0]
        measure = re.sub(r"(?<=\w)s\b", "", measure)
        return not scope or bool(
            re.match(r"^(?:relative to|from)\s+(?:the\s+)?(?:earlier|later|more recent)\b", scope)
            or (
                re.match(r"^(?:for|between)\s+(?:ay|fy|assessment year|fiscal year)\b", scope)
                and _comparison_period_keys(scope)
            )
            or (
                re.match(r"^(?:in|between|for)\b", scope)
                and (
                    any(match.end() == len(measure) for match in _MONEY_CUE.finditer(measure))
                    or re.search(rf"(?:{_CURRENCY}|\b(?:rate|percent(?:age)?)\b|%)$", measure)
                )
            )
        )
    return bool(
        re.search(r"পার্থক্য", clause)
        and (
            re.search(r"(?:^|\b(?:and|then|also)\s+|এবং\s+)পার্থক্য\s*$", clause)
            or re.search(r"(?:পরিমাণ|টাকা[য়য়]?|শতাংশ|কত|নির্ণ[য়য়]|হিসাব)", clause)
            or re.search(r"তুলনা[য়য়].*পার্থক্য\s+কী", clause)
        )
    )


_CATEGORY_OPERATOR = re.compile(
    r"\b(?:minus|subtract(?:ing)?|how much (?:more|less|higher|lower|greater))\b|"
    r"কত(?:\s+টাকা)?\s+(?:বেশি|কম)|বিয়োগ"
)


def difference_intent(
    question: str,
    periods: set[tuple[str, int, int]],
    *,
    operation: str | None = None,
    operator_quote: str | None = None,
    request_quote: str | None = None,
    dependencies: list[tuple[str, int, int] | None] | None = None,
) -> list[tuple[str, int, int]] | None:
    """None means no subtraction request, [] means no validated arithmetic order."""
    if operation is None and (
        not periods or (len(periods) == 1 and next(iter(periods))[0] != "bare")
    ):
        # A single period fixes the time dimension. The batch verifier must still
        # attest two requested categories and their roles in the proposed operation.
        for clause in re.split(r"[.;!?।\n]", unicodedata.normalize("NFC", question.casefold())):
            clause_words = set(re.findall(r"[\w\u0980-\u09ff'\u2019]+", clause))
            if clause_words & {
                "not",
                "don't",
                "don\u2019t",
                "without",
                "never",
                "avoid",
                "না",
                "percent",
                "percentage",
                "relative",
            } or re.search(r"%|শতাংশ", clause):
                continue
            if _CATEGORY_OPERATOR.search(clause):
                return list(periods) * 2
            if absolute_difference_requested(clause):
                return []
        return None
    if (
        len(periods) != 2
        or len({p[0] for p in periods}) != 1
        or any(p[0] == "bare" for p in periods)
    ):
        return None
    earlier, later = sorted(periods)

    def argument(text: str) -> set[tuple[str, int, int]]:
        keys = _comparison_period_keys(text)
        words = set(re.findall(r"\w+", text))
        for label, period in (("earlier", earlier), ("later", later)):
            if label in words:
                keys.add(period)
        return keys

    def folded(text: str) -> str:
        return unicodedata.normalize("NFC", text.casefold())

    def ordered_roles(clause: str, operator: str) -> list[tuple[str, int, int]]:
        left, _, right = clause.partition(operator)
        if operator.startswith("subtract"):
            right, separator, left = right.partition("from")
            if not separator:
                return []
        # A bare symbol requires a leading operand label on each side.
        # Suffix year labels still scope the lookups, but a trailing noun
        # alone does not attest what the minus sign operates on.
        if operator == "\u2212" and not re.search(r"\d\s*$", left):
            return []
        a, b = argument(left), argument(right)
        if len(a) != 1 or len(b) != 1 or a | b != periods:
            return []
        return [*a, *b]

    # Dependency order alone never proves either role. Even a verbatim quote
    # can be just a conjunction, or omit a negation in the surrounding request.
    orders: list[list[tuple[str, int, int]]] = []
    for clause in re.split(r"[.;!?।\n]", folded(question)):
        words = re.findall(r"[\w\u0980-\u09ff'\u2019]+", clause)
        operators = [word for word in words if word in {"minus", "subtract", "subtracting"}]
        if operator_quote == "\u2212":
            operators.extend(["\u2212"] * clause.count("\u2212"))
        negation = {"not", "don't", "don\u2019t", "no", "without", "never", "avoid", "না"}
        negated = negation.intersection(words)
        if negated and (operators or "difference" in words or re.search(r"পার্থক্য|বিয়োগ", clause)):
            return None
        if not (operators or _numeric_difference_requested(clause) or "বিয়োগ" in clause):
            continue
        if len(operators) != 1:
            orders.append([])
            continue
        operator = operators[0]
        order = ordered_roles(clause, operator)
        if operation:
            quote = folded(request_quote or "").strip(" .;!?।")
            if (
                operation != "subtraction"
                or folded(operator_quote or "") != operator
                or not quote
                or quote not in clause
                or operator not in quote
                or ordered_roles(quote, operator) != order
                or dependencies != order
            ):
                return []
        orders.append(order)
    if not orders:
        return None
    return orders[0] if all(order == orders[0] for order in orders) else []


def absolute_difference_requested(question: str) -> bool:
    """A directional, relative or otherwise ambiguous change is never an absolute gap."""
    directional = re.compile(
        r"\b(?:signed|relative|percentage|percent|change|increase|decrease|minus|subtract\w*|"
        r"versus|compared to|more than|less than)\b|[\u2212%]|তুলনা[য়য়]|থেকে|"
        r"বিয়োগ|বিয়োগ|হ্রাস|বৃদ্ধি|শতাংশ",
        re.I,
    )
    return any(
        _numeric_difference_requested(clause)
        and not directional.search(clause)
        and not re.search(r"\bdifference\b.*\bfrom\b", clause)
        for clause in re.split(r"[.;!?।\n]", unicodedata.normalize("NFC", question.casefold()))
    )


def comparison_requested(question: str) -> bool:
    """Lightweight question cue, not an additional model classification call."""
    return bool(
        re.search(
            (
                "\\b(compare|comparison|versus|vs\\.?|disagree|perspectiv"
                "es|accounts|differences)\\b|তুলনা|মতভেদ|পার্থক্য"
            ),
            question,
            re.IGNORECASE,
        )
    )


def compliance_overview_requested(question: str) -> bool:
    """A checklist needs coverage review even when individual hits are relevant."""
    return bool(
        re.search(
            r"\b(?:compliance\s+(?:obligations|requirements|checklist)|"
            r"(?:all|what|which)\s+(?:\w+[,/-]?\s+){0,8}(?:obligations|filings))\b|"
            r"(?:কী\s*কী|কি\s*কি|সকল|সব)\s*.{0,60}(?:বাধ্যবাধকতা|দাখিল|পরিপালন)|"
            r"(?:কমপ্লায়েন্স|কমপ্লায়েন্স|পরিপালন)\s*(?:চেকলিস্ট|তালিকা)",
            question,
            re.IGNORECASE,
        )
    )
