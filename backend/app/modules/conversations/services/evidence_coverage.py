"""Validate a bounded completeness verdict against the exact final context."""

from __future__ import annotations

import json
import unicodedata
from typing import Any, Literal

import regex
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator
from pydantic_core import PydanticCustomError

from app.modules.conversations.ports import ContextChunk
from app.platform.domain.content_hash import content_hash
from app.platform.domain.publication_integrity import damaged_source_text

# Up to four rule facets with separate user/source-language discovery routes.
MAX_REPAIR_DEPENDENCIES = 8
MAX_REPAIR_FOLLOWUPS = 2


def _quote_tokens(value: str) -> tuple[str, ...]:
    # OCR line wrapping and spaces around punctuation are presentation, not
    # different evidence. Preserve every word, numeral and punctuation token;
    # in particular "1 5" must never become "15", nor 15% become 10%.
    return tuple(regex.findall(r"[\p{L}\p{M}\p{N}_]+|[^\s]", unicodedata.normalize("NFC", value)))


def _contains_quote(source: tuple[str, ...], quote: str) -> bool:
    tokens = _quote_tokens(quote)
    return bool(tokens) and any(
        source[start : start + len(tokens)] == tokens
        for start in range(len(source) - len(tokens) + 1)
    )


class _Quote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chunk_id: str
    quote: str = Field(default="", max_length=6000)
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    _resolved_range: tuple[int, int] | None = PrivateAttr(default=None)

    def source_range(self) -> dict[str, str | int | None]:
        return {
            "chunk_id": self.chunk_id,
            "start_line": self._resolved_range[0] if self._resolved_range else self.start_line,
            "end_line": self._resolved_range[1] if self._resolved_range else self.end_line,
        }

    @model_validator(mode="before")
    @classmethod
    def canonicalize_equivalent_selector_forms(cls, value: Any) -> Any:
        """Fill a missing bound on a single-line range; never invent a source identity."""
        if not isinstance(value, dict):
            return value
        data = dict(value)
        start, end = data.get("start_line"), data.get("end_line")
        if start is not None and end is None:
            data["end_line"] = start
        elif end is not None and start is None:
            data["start_line"] = end
        return data

    @model_validator(mode="after")
    def require_quote_or_range(self) -> _Quote:
        has_range = self.start_line is not None or self.end_line is not None
        if has_range:
            if self.start_line is None or self.end_line is None or self.end_line < self.start_line:
                raise ValueError("A source range requires ordered start_line and end_line")
            if self.quote:
                raise ValueError("Select a source range or provide a quote, not both")
        elif not self.quote.strip():
            raise ValueError("A source quote or line range is required")
        return self


def _intact_selected_range(chunk: ContextChunk, item: _Quote, *, damaged: bool) -> bool:
    """Distinguish document-level extraction gaps from damage in the selected proof."""
    if chunk.metadata.get("source_text_truncated") is True:
        return False
    partial = chunk.metadata.get("partial_extraction") is True
    if not partial and not damaged:
        return True
    if item._resolved_range is None or damaged_source_text(item.quote):
        return False
    start, end = item._resolved_range
    lines = chunk.content.splitlines(keepends=True)
    if "".join(lines[start - 1 : end]) != item.quote:
        return False
    if partial:
        # A document can have failed pages while this page has exact extracted spans.
        source_spans = chunk.metadata.get("source_spans")
        if damaged or not isinstance(source_spans, list):
            return False
        spans = [
            span["text"]
            for span in source_spans
            if isinstance(span, dict)
            and span.get("provenance") == "exact_source_span"
            and span.get("element_id")
            and isinstance(span.get("text"), str)
            and chunk.page_number is not None
            and span.get("page_start") == span.get("page_end") == chunk.page_number
            and content_hash(span["text"]) == span.get("span_hash")
            and not damaged_source_text(span["text"])
        ]
        tokens = [_quote_tokens(span) for span in spans]
        return all(
            any(_contains_quote(span, line) for span in tokens)
            for line in item.quote.splitlines()
            if line.strip()
        )
    # A closed, line-selected paragraph can be intact even if another paragraph
    # has an extra closing parenthesis. An open surrounding condition and
    # corrupt characters still fail closed.
    before = "".join(lines[: start - 1])
    after = "".join(lines[end:])
    return (
        start > 1
        and end < len(lines)
        and not lines[start - 2].strip()
        and not lines[end].strip()
        and item.quote.rstrip().endswith((".", ";", "।", "。"))
        and all(
            part.count(left) <= part.count(right)
            for part in (before, after)
            for left, right in (("(", ")"), ("\uff08", "\uff09"))
        )
        and not damaged_source_text(
            chunk.content.translate(str.maketrans("", "", "()\uff08\uff09"))
        )
    )


def numbered_source_lines(content: str) -> str:
    """Stable selectors for exact original lines, including empty lines."""
    return "\n".join(f"L{i}: {line}" for i, line in enumerate(content.splitlines(), start=1))


class ConditionFacet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    who: str = Field(min_length=1, max_length=400)
    action: str = Field(min_length=1, max_length=600)
    when: str = Field(default="", max_length=400)
    condition: str = Field(min_length=1, max_length=600)
    evidence_indexes: list[int] = Field(min_length=1, max_length=8)


def condition_facet_instructions() -> str:
    """Every producer uses one canonical list shape and scalar types."""
    one = ConditionFacet(
        who="tenant",
        action="supply rental agreement",
        when="",
        condition="rented premises",
        evidence_indexes=[0],
    )
    two = ConditionFacet(
        who="factory operator",
        action="supply factory clearance",
        when="new application",
        condition="factory",
        evidence_indexes=[1],
    )
    return (
        "condition_facets is an ARRAY, never an object. Examples: [] ; "
        + json.dumps([one.model_dump()], ensure_ascii=False)
        + " ; "
        + json.dumps([one.model_dump(), two.model_dump()], ensure_ascii=False)
        + "\nItem schema: "
        + json.dumps(ConditionFacet.model_json_schema())
        + "\nAll text fields are strings (when may be empty, never null). evidence_indexes "
        "are zero-based indexes of THIS check's evidence; never borrow another check. "
        "Preserve subject, action and tenant/factory conditions. Semantic equivalents are allowed. "
        "Missing source conditions remain unresolved_facets; personal eligibility needs user facts."
    )


class _Check(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query_index: int = -1  # Legacy wire compatibility only; never a new requirement identity.
    requirement_id: str | None = Field(default=None, min_length=1, max_length=80)
    description: str = Field(default="", max_length=1000)
    supported: bool
    # None represents legacy metadata; only a fresh explicit "full" can certify
    # that proof answers the original requirement in the active review.
    fulfillment: Literal["full", "partial", "none"] | None = None
    unresolved_facets: list[str] = Field(default_factory=list, max_length=12)
    resolved_gaps: list[str] = Field(default_factory=list, max_length=12)
    condition_facets: list[ConditionFacet] = Field(default_factory=list, max_length=12)
    answerable_scope: str = Field(default="", max_length=1000)
    needs_adjacent_context: bool = False
    evidence: list[_Quote] = Field(max_length=8)


class PartialAnswerScope(BaseModel):
    """A reviewed, independently answerable part; never whole-question coverage."""

    model_config = ConfigDict(extra="forbid")
    scope: str = Field(min_length=1, max_length=2000)
    requirement_ids: list[str] = Field(min_length=1, max_length=12)
    exclusions: list[str] = Field(min_length=1, max_length=12)


def resolve_source_ranges(checks: list[_Check], context: list[ContextChunk]) -> bool:
    """Materialize model-selected ranges; never approximate a transcribed quotation."""
    sources = {str(c.chunk_id): c.content.splitlines(keepends=True) for c in context}
    for check in checks:
        for item in check.evidence:
            if item.start_line is None:
                continue
            lines = sources.get(item.chunk_id)
            # An overlong range from line one of a single-line passage
            # identifies the whole passage. Preserve its actual bounds.
            if lines and len(lines) == 1 and item.start_line == 1:
                item.end_line = 1
            if lines is None or item.end_line is None or item.end_line > len(lines):
                return False
            quote = "".join(lines[item.start_line - 1 : item.end_line])
            if not quote.strip():
                return False
            item._resolved_range = (item.start_line, item.end_line)
            item.quote = quote
            item.start_line = None
            item.end_line = None
    return True


class CoverageVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    complete: bool
    missing: list[str] = Field(max_length=12)
    gap_kinds: list[Literal["source_rule", "scenario_input"]] = Field(
        default_factory=list, max_length=12
    )
    # A source can establish a conditional rule without establishing the user's
    # personal circumstances. Keep those questions out of corpus recovery.
    missing_inputs: list[str] = Field(default_factory=list, max_length=12)
    partial_answer: PartialAnswerScope | None = None
    checks: list[_Check] = Field(max_length=MAX_REPAIR_DEPENDENCIES + 2 * MAX_REPAIR_FOLLOWUPS)
    _gap_kinds_defaulted: bool = PrivateAttr(default=False)

    @model_validator(mode="after")
    def require_consistent_completion(self) -> CoverageVerdict:
        if self.gap_kinds and len(self.gap_kinds) != len(self.missing):
            # These labels are advisory diagnostics, never authority to promote a
            # gap to a personal input. Keep every gap and conservatively require
            # source evidence when the parallel labels cannot be matched safely.
            self.gap_kinds = ["source_rule"] * len(self.missing)
            self._gap_kinds_defaulted = True
        if self.missing_inputs:
            raise PydanticCustomError(
                "coverage_unreviewed_missing_inputs",
                "List unresolved gaps in missing and mark complete false. "
                "Only the caller's separate input review may classify missing_inputs.",
            )
        if self.complete and (
            self.missing
            or not self.checks
            or any(
                not c.supported or not c.evidence or c.needs_adjacent_context for c in self.checks
            )
            or any(c.fulfillment not in (None, "full") for c in self.checks)
        ):
            raise PydanticCustomError(
                "coverage_inconsistent_completion",
                "A complete verdict must have no missing requirements and source evidence for "
                "every check. Unsuccessful discovery routes may cite another route's governing "
                "evidence; otherwise mark the verdict incomplete.",
            )
        return self

    def resolve_source_ranges(self, context: list[ContextChunk]) -> bool:
        """Materialize model-selected ranges; never approximate a transcribed quotation."""
        return resolve_source_ranges(self.checks, context)

    def retain_answerable_scopes(self) -> None:
        """Preserve explicit separability decisions; exact proof is still validated later.

        Support alone is insufficient: a formula can be supported without being
        applicable to a calculation whose other inputs are unresolved.
        """
        if self.complete or not self.missing:
            return
        scopes = [
            check
            for check in self.checks
            if check.supported
            and check.evidence
            and check.answerable_scope.strip()
            and check.requirement_id
            and check.fulfillment != "none"
            and not check.needs_adjacent_context
        ]
        if not scopes:
            return
        previous = self.partial_answer
        ids = list(
            dict.fromkeys(
                [
                    *(previous.requirement_ids if previous else []),
                    *(check.requirement_id for check in scopes if check.requirement_id),
                ]
            )
        )
        exclusions = list(
            dict.fromkeys(
                [
                    *(previous.exclusions if previous else []),
                    *self.missing,
                ]
            )
        )
        # Never truncate a dependency list to make an invalid scope fit the schema.
        if len(ids) > 12:
            return
        if len(exclusions) > 12:
            exclusions = list(self.missing)
        self.partial_answer = PartialAnswerScope(
            scope=(
                "Explain the independently reviewed duties or rules; retain every stated exclusion."
            ),
            requirement_ids=ids,
            exclusions=exclusions,
        )

    def partial_validates(
        self,
        context: list[ContextChunk],
        requirement_ids: set[str],
        mandatory_ids: set[str] | dict[str, set[str]] | None = None,
    ) -> bool:
        """Require exact proof for every dependency of the explicitly limited scope."""
        partial = self.partial_answer
        if self.complete or not self.missing or partial is None or not requirement_ids:
            return False
        ids = partial.requirement_ids
        checks = [check for check in self.checks if check.requirement_id in ids]
        if any(check.fulfillment == "none" or check.needs_adjacent_context for check in checks):
            return False
        if len(ids) != len(set(ids)) or not set(ids).issubset(requirement_ids):
            return False
        if isinstance(mandatory_ids, dict):
            # Follow dependencies transitively; cycles do not remove obligations.
            needed = set(ids)
            pending = list(ids)
            while pending:
                for dependency in mandatory_ids.get(pending.pop(), set()):
                    if dependency not in needed:
                        needed.add(dependency)
                        pending.append(dependency)
            # Only prerequisites must be fully fulfilled. A narrower,
            # independently reviewed leaf can still answer part of a request.
            mandatory_ids = set().union(*(mandatory_ids.get(key, set()) for key in needed))
        if mandatory_ids:
            if not mandatory_ids.issubset(set(ids)):
                return False
            if any(
                check.requirement_id in mandatory_ids
                and (check.fulfillment != "full" or check.unresolved_facets)
                for check in checks
            ):
                return False
        # Also reject missing/duplicated original checks: a scoped review cannot
        # hide a dependency by dropping its check from the original question.
        all_ids = [check.requirement_id for check in self.checks]
        if len(all_ids) != len(set(all_ids)) or requirement_ids != set(all_ids):
            return False
        proof = self.model_copy(update={"complete": True, "missing": [], "checks": checks})
        return proof.validates([], context, set(ids))

    def validates(
        self,
        groups: list[list[ContextChunk]],
        context: list[ContextChunk],
        requirement_ids: set[str] | None = None,
    ) -> bool:
        if not self.complete or self.missing or not self.checks:
            return False
        if requirement_ids:
            ids = [c.requirement_id for c in self.checks]
            if None in ids or len(ids) != len(set(ids)) or not requirement_ids.issubset(set(ids)):
                return False
        elif len(self.checks) != len(groups) or {c.query_index for c in self.checks} != set(
            range(len(groups))
        ):
            return False
        sources = {str(c.chunk_id): _quote_tokens(c.content) for c in context}
        chunks = {str(chunk.chunk_id): chunk for chunk in context}
        damaged = {
            identity for identity, chunk in chunks.items() if damaged_source_text(chunk.content)
        }
        for check in self.checks:
            if (
                not check.supported
                or not check.evidence
                or check.needs_adjacent_context
                or (check.fulfillment == "full" and check.unresolved_facets)
            ):
                return False
            for item in check.evidence:
                if (
                    item.chunk_id not in sources
                    or not item.quote.strip()
                    or not _contains_quote(sources[item.chunk_id], item.quote)
                    or (
                        check.fulfillment == "full"
                        and not _intact_selected_range(
                            chunks[item.chunk_id], item, damaged=item.chunk_id in damaged
                        )
                    )
                ):
                    return False
        return True


class CoverageDelta(BaseModel):
    """Subset review of changed or unresolved facets only.

    ``complete`` is accepted for wire compatibility with a full verdict payload and
    is never trusted. The caller merges retained checks into a canonical
    ``CoverageVerdict`` before full/partial validation.
    """

    model_config = ConfigDict(extra="forbid")
    complete: bool | None = None
    missing: list[str] = Field(max_length=12)
    gap_kinds: list[Literal["source_rule", "scenario_input"]] = Field(
        default_factory=list, max_length=12
    )
    missing_inputs: list[str] = Field(default_factory=list, max_length=12)
    partial_answer: PartialAnswerScope | None = None
    checks: list[_Check] = Field(max_length=MAX_REPAIR_DEPENDENCIES + 2 * MAX_REPAIR_FOLLOWUPS)

    @model_validator(mode="after")
    def reject_unreviewed_missing_inputs(self) -> CoverageDelta:
        if self.gap_kinds and len(self.gap_kinds) != len(self.missing):
            self.gap_kinds = ["source_rule"] * len(self.missing)
        if self.missing:
            # ``complete`` is never trusted on a delta; a reported gap must survive.
            self.complete = False
        if self.missing_inputs:
            raise PydanticCustomError(
                "coverage_unreviewed_missing_inputs",
                "List unresolved gaps in missing. "
                "Only the caller's separate input review may classify missing_inputs.",
            )
        return self

    def resolve_source_ranges(self, context: list[ContextChunk]) -> bool:
        return resolve_source_ranges(self.checks, context)


class _GapClassification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gap_index: int = Field(ge=0, le=11)
    kind: Literal["source_rule", "scenario_input"]


class InputGapReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gaps: list[_GapClassification] = Field(min_length=1, max_length=12)

    def only_inputs_for(self, count: int) -> bool:
        return (
            count > 0
            and len(self.gaps) == count
            and {gap.gap_index for gap in self.gaps} == set(range(count))
            and all(gap.kind == "scenario_input" for gap in self.gaps)
        )
