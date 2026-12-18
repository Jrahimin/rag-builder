"""Infer headings and numbered units from text shape when a parser supplied no headings.

OCR parsers emit only paragraphs and tables, so a statute or guidance note arrives as a flat run
of rows. The structure is still in the text: a short label row (``Part 9``), a title row before a
numbered unit (``166. (1) ...``), and numbers that count up. This module marks that structure
with the existing element vocabulary (HEADING elements, a ``unit_start`` flag) and nothing more.
Rows are never merged and heading text is always the exact source slice, so span binding and
table context behave as for parser headings.

No vocabulary and no domain words are used: only row length, ordinals, punctuation, repetition and
sequence. The thresholds are heuristics tuned on a few documents; when the structure is ambiguous
the document is returned unchanged and the existing strategies run as they do today.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from app.platform.providers.contracts.document_parser import (
    ParsedDocument,
    ParsedElement,
    ParsedElementType,
)

INFERRED_KEY = "inferred_structure"
UNIT_START_KEY = "unit_start"
HEADER_ROLE = "header"

# Title rows: 1-14 tokens. Rows folded into a label heading and rows before a unit are both
# short, unpunctuated lines.
MAX_TITLE_TOKENS = 14
# The one row folded into a label is held to a tighter limit: a longer row is probably body text.
MAX_FOLDED_TITLE_TOKENS = 8
MAX_LABEL_TOKENS = 3
# A unit start only counts as a titled section when it has body text of its own.
MIN_HEAD_UNIT_TOKENS = 5
# A number may skip a few (repealed or inserted units) and still count as continuing the count.
MAX_SEQUENCE_STEP = 3
# Units are compared with this many neighbouring numbered units on each side.
RUN_LOOKAHEAD = 12
# Keep unit titles only if they precede at least this share of sequential unit starts.
TITLE_GATE = 0.35
# A row repeated on this share of pages (and on at least FURNITURE_MIN_PAGES) is page furniture.
FURNITURE_PAGE_SHARE = 0.3
FURNITURE_MIN_PAGES = 5
FURNITURE_MAX_TOKENS = 12
# A numbered row whose number tracks the page (same offset on this share of rows) is a page counter.
PAGE_COUNTER_SHARE = 0.7
# A label word must recur with at least this many distinct ordinals ("Part 1", "Part 2").
MIN_LABEL_ORDINALS = 2

_DANDA = chr(0x0964)  # the Bengali/Devanagari full stop
_EN_DASH = chr(0x2013)
_AMENDMENT = re.compile(r"^\s*\d+\s*\[\s*|\s*\]\s*$")
_UNIT_START = re.compile(rf"^\s*(?:\d+\s*\[\s*)?(?:\d+\s*[{_DANDA}.)]\s*\S|\d+(?:\.\d+)+\s+\S)")
_UNIT_NUMBER = re.compile(rf"^\s*(?:\d+\s*\[\s*)?(\d+)\s*[{_DANDA}.)]\s*\S")
_LABEL_LAST = re.compile(rf"^[-{_EN_DASH}]?(?:\d+|[IVXLC]+)$")
_END_PUNCTUATION = tuple(f"{_DANDA};,:.-{_EN_DASH})]")
_TERMINAL = tuple(f'{_DANDA}.;:?!)]"\u201d\u2019')
_DIGIT = re.compile(r"\d")
_DIGITS = re.compile(r"\d+")


@dataclass(slots=True)
class _Scan:
    elements: list[ParsedElement] = field(default_factory=list)
    label_headings: int = 0
    title_headings: int = 0
    sequential_units: int = 0


def infer_structure(parsed: ParsedDocument) -> ParsedDocument:
    """Return ``parsed`` with inferred headings, or unchanged when none can be inferred."""
    if not parsed.elements or any(
        element.element_type is ParsedElementType.HEADING for element in parsed.elements
    ):
        return parsed
    counters = _page_counter_stems(parsed.elements)
    labels = _label_stems(parsed.elements, counters)
    furniture = _furniture_keys(parsed, labels, counters)
    scan = _scan(parsed, labels, furniture, titles=True)
    if scan.title_headings / max(scan.sequential_units, 1) < TITLE_GATE:
        # Numbered units rarely carry a title row here (lists, forms, tables): label headings only.
        scan = _scan(parsed, labels, furniture, titles=False)
    if scan.label_headings + scan.title_headings == 0:
        return parsed
    return replace(parsed, elements=tuple(scan.elements))


def is_unit_start(text: str) -> bool:
    return bool(_UNIT_START.match(text))


def _tokens(text: str) -> list[str]:
    return text.split()


def _unit_number(text: str) -> int | None:
    match = _UNIT_NUMBER.match(text)
    return int(match.group(1)) if match else None


def _is_head_unit(text: str) -> bool:
    return _unit_number(text) is not None and len(_tokens(text)) >= MIN_HEAD_UNIT_TOKENS


def _label_shape(text: str) -> tuple[str, str] | None:
    """Return (stem, ordinal) for a row like ``Part 9`` / ``Schedule -2``, else None."""
    tokens = _tokens(text)
    if not 2 <= len(tokens) <= MAX_LABEL_TOKENS or not _LABEL_LAST.match(tokens[-1]):
        return None
    first = tokens[0]
    if len(first) < 2 or re.search(r"[\d(\[,;:" + _DANDA + "]", first):
        return None
    return " ".join(tokens[:-1]), tokens[-1].lstrip("-" + _EN_DASH)


def _page_counter_stems(elements: tuple[ParsedElement, ...]) -> set[str]:
    """Label-shaped rows whose number just follows the page (``Report 12`` footers)."""
    offsets: dict[str, list[int]] = {}
    for element in elements:
        if element.element_type is not ParsedElementType.PARAGRAPH or element.page_start is None:
            continue
        shape = _label_shape(element.text.strip())
        if shape and shape[1].isdigit():
            offsets.setdefault(shape[0], []).append(int(shape[1]) - element.page_start)
    counters: set[str] = set()
    for stem, values in offsets.items():
        common = max(values.count(value) for value in set(values))
        if len(values) >= FURNITURE_MIN_PAGES and common / len(values) >= PAGE_COUNTER_SHARE:
            counters.add(stem)
    return counters


def _label_stems(elements: tuple[ParsedElement, ...], counters: set[str]) -> set[str]:
    """Label words that recur with several distinct ordinals (``Part 1``, ``Part 2``)."""
    seen: dict[str, set[str]] = {}
    for element in elements:
        if element.element_type is not ParsedElementType.PARAGRAPH:
            continue
        shape = _label_shape(element.text.strip())
        if shape and shape[0] not in counters:
            seen.setdefault(shape[0], set()).add(shape[1])
    return {stem for stem, ordinals in seen.items() if len(ordinals) >= MIN_LABEL_ORDINALS}


def _is_label(text: str, labels: set[str]) -> bool:
    shape = _label_shape(text)
    return shape is not None and shape[0] in labels


def _is_title_like(text: str, max_tokens: int = MAX_TITLE_TOKENS) -> bool:
    core = _AMENDMENT.sub("", text).strip()
    tokens = _tokens(core)
    if not 1 <= len(tokens) <= max_tokens:
        return False
    if core.endswith(_END_PUNCTUATION) or core.startswith(("(", "[")) or _DANDA in core:
        return False
    if core[0].islower():
        return False  # a wrapped continuation of a sentence, not a title (cased scripts only)
    digit_tokens = sum(1 for token in tokens if _DIGIT.search(token))
    return digit_tokens / len(tokens) <= 0.34


def _furniture_key(text: str) -> str | None:
    tokens = _tokens(text)
    if not tokens or len(tokens) > FURNITURE_MAX_TOKENS:
        return None
    return _DIGITS.sub("#", text.strip())


def _furniture_keys(parsed: ParsedDocument, labels: set[str], counters: set[str]) -> set[str]:
    """Short rows repeated, digits aside, on many pages: running headers and footers.

    A recurring label (``Part 3``) is structure, not furniture, unless its number is the page.
    """
    pages: dict[str, set[int | None]] = {}
    for element in parsed.elements:
        if element.element_type is not ParsedElementType.PARAGRAPH:
            continue
        key = _furniture_key(element.text)
        if key is not None:
            pages.setdefault(key, set()).add(element.page_start)
    needed = max(FURNITURE_MIN_PAGES, FURNITURE_PAGE_SHARE * max(parsed.page_count, 1))
    label_keys = {f"{stem} #" for stem in labels}
    counter_keys = {f"{stem} #" for stem in counters}
    repeated = {key for key, where in pages.items() if len(where) >= needed}
    return (repeated - label_keys) | (counter_keys & set(pages))


def _sequential_units(elements: tuple[ParsedElement, ...]) -> set[int]:
    """Ids of unit-start rows that continue a count: a neighbouring unit has the next or previous
    number (gaps up to ``MAX_SEQUENCE_STEP`` for repealed or inserted units).

    The test is local, so a restart (a schedule starting again at 1) or a stray number does not
    disturb the rest of the document.
    """
    units = [
        (element, number)
        for element in elements
        if element.element_type is ParsedElementType.PARAGRAPH
        and _is_head_unit(element.text.strip())
        and (number := _unit_number(element.text.strip())) is not None
    ]
    numbers = [number for _, number in units]
    accepted: set[int] = set()
    for index, (element, number) in enumerate(units):
        before = numbers[max(0, index - RUN_LOOKAHEAD) : index]
        after = numbers[index + 1 : index + 1 + RUN_LOOKAHEAD]
        continues = any(number - MAX_SEQUENCE_STEP <= other < number for other in before)
        continued = any(number < other <= number + MAX_SEQUENCE_STEP for other in after)
        if continues or continued:
            accepted.add(id(element))
    return accepted


def _heading(
    parsed: ParsedDocument, rows: list[ParsedElement], level: int, kind: str
) -> ParsedElement | None:
    """A heading whose text is the exact source slice covering adjacent ``rows``."""
    first, last = rows[0], rows[-1]
    if first.char_start is None or last.char_end is None:
        return None
    start, end = first.char_start, last.char_end
    text = parsed.text[start:end].strip()
    if not text or " ".join(text.split()) != " ".join(" ".join(r.text.split()) for r in rows):
        return None
    metadata = {
        key: value
        for key, value in first.metadata.items()
        if key not in {"bounding_box", "source_spans", "table_element_id"}
    }
    metadata[INFERRED_KEY] = kind
    return ParsedElement(
        text=text,
        element_type=ParsedElementType.HEADING,
        page_start=first.page_start,
        page_end=last.page_end,
        heading_level=level,
        char_start=start,
        char_end=end,
        metadata=metadata,
    )


def _scan(parsed: ParsedDocument, labels: set[str], furniture: set[str], *, titles: bool) -> _Scan:
    result = _Scan()
    pending: list[ParsedElement] = []  # short rows that may form headings
    held: list[ParsedElement] = []  # furniture rows seen while rows are pending
    sequential = _sequential_units(parsed.elements)
    previous_text: str | None = None  # last non-pending paragraph row; None after a heading/table

    def resolve(next_unit: ParsedElement | None) -> None:
        """Turn pending rows into headings and body rows; ``next_unit`` is the unit that follows."""
        nonlocal pending, previous_text
        rows, pending = pending, []
        sequential_head = next_unit is not None and id(next_unit) in sequential
        before: list[ParsedElement] = []
        headings: list[ParsedElement] = []
        after: list[ParsedElement] = []
        # Rows after an unfinished sentence continue it: wrapped text, never a unit title.
        # (Rows that follow a label are titled by it, not by the text before it.)
        wrapped = previous_text is not None and not previous_text.endswith(_TERMINAL)
        label_at = next(
            (i for i, row in enumerate(rows) if _is_label(row.text.strip(), labels)), None
        )
        if label_at is None:
            tail = rows
        else:
            before = rows[:label_at]
            label_rows = [rows[label_at]]
            tail = rows[label_at + 1 :]
            if (
                tail
                and not _is_label(tail[0].text.strip(), labels)
                and _is_title_like(tail[0].text.strip(), MAX_FOLDED_TITLE_TOKENS)
            ):
                label_rows.append(tail[0])  # at most one title row folds into a label
                tail = tail[1:]
            label_heading = _heading(parsed, label_rows, 1, "label")
            if label_heading is None:
                before = [*before, *label_rows]
            else:
                headings.append(label_heading)
                result.label_headings += 1
        if tail:
            titled = titles and sequential_head and not (wrapped and label_at is None)
            title_heading = _heading(parsed, tail[-1:], 3, "unit_title") if titled else None
            if title_heading is not None:
                if len(tail) > 1:
                    # Rows before the section title head a group (a chapter) of sections.
                    group_heading = _heading(parsed, tail[:-1], 2, "group_title")
                    if group_heading is not None:
                        headings.append(group_heading)
                    else:
                        before = [*before, *tail[:-1]]
                headings.append(title_heading)
                result.title_headings += 1
            elif headings:
                after = tail
            else:
                before = [*before, *tail]
        result.elements.extend([*before, *headings, *after, *held])
        held.clear()
        if after:
            previous_text = after[-1].text.strip()
        elif headings:
            previous_text = None
        elif before:
            previous_text = before[-1].text.strip()

    for element in parsed.elements:
        if element.element_type is ParsedElementType.PAGE_BREAK:
            continue
        text = element.text.strip()
        if element.element_type is ParsedElementType.PARAGRAPH and not text:
            continue
        if element.element_type is not ParsedElementType.PARAGRAPH:
            resolve(None)
            result.elements.append(element)
            previous_text = None
            continue
        key = _furniture_key(text)
        if key is not None and key in furniture:
            marked = replace(element, metadata={**element.metadata, "role": HEADER_ROLE})
            (held if pending else result.elements).append(marked)
            continue
        if is_unit_start(text):
            if id(element) in sequential:
                result.sequential_units += 1
            resolve(element)
            result.elements.append(
                replace(element, metadata={**element.metadata, UNIT_START_KEY: True})
            )
            previous_text = text
            continue
        if _is_label(text, labels) or _is_title_like(text):
            pending.append(element)
            continue
        resolve(None)
        result.elements.append(element)
        previous_text = text
    resolve(None)
    return result
