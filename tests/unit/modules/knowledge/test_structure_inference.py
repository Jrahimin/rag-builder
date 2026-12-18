"""Structure inference (P1) and unit-aware packing / sibling merge (P2) for flat OCR-style text."""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.core.config import ChunkingConfig, ChunkingStrategy
from app.modules.knowledge.services.chunking.chunk_validation_service import ChunkValidationService
from app.modules.knowledge.services.chunking.models import DraftChunk
from app.modules.knowledge.services.chunking.structural_provenance import bind_parser_elements
from app.modules.knowledge.services.chunking.structure_inference import infer_structure
from app.modules.knowledge.services.chunking.token_counting_service import TokenCountingService
from app.modules.knowledge.services.chunking_service import ChunkingService
from app.platform.providers.contracts.document_parser import (
    ParsedDocument,
    ParsedElement,
    ParsedElementType,
    SourceFormat,
)

pytestmark = pytest.mark.unit

_BODY = "of the person shall be dealt with under this Act and the rules made under it"


def _doc(
    rows: list[str | tuple[str, ParsedElementType, int]],
    *,
    rows_per_page: int = 12,
    page_count: int | None = None,
):
    text = ""
    elements: list[ParsedElement] = []
    for index, row in enumerate(rows):
        kind, page = ParsedElementType.PARAGRAPH, index // rows_per_page + 1
        if isinstance(row, tuple):
            row, kind, page = row
        start = len(text)
        text += row
        elements.append(
            ParsedElement(
                text=row,
                element_type=kind,
                page_start=page,
                page_end=page,
                char_start=start,
                char_end=len(text),
            )
        )
        text += "\n\n"
    return ParsedDocument(
        text=text,
        page_count=page_count or max(len(rows) // rows_per_page, 1),
        parser_name="test-ocr",
        parser_version="1",
        elements=tuple(elements),
        source_format=SourceFormat.PDF,
    )


def _statute(parts: int = 2, sections_per_part: int = 3) -> list[str]:
    rows: list[str] = []
    number = 0
    for part in range(1, parts + 1):
        rows += [f"Part {part}", f"Heading of part {part}"]
        for _ in range(sections_per_part):
            number += 1
            rows += [
                f"Title of section {number}",
                f"{number}. ( 1 ) A claim {_BODY} for section {number}.",
                f"( 2 ) A second clause {_BODY} for section {number}.",
            ]
    return rows


def _headings(parsed: ParsedDocument) -> list[tuple[int | None, str]]:
    return [
        (e.heading_level, e.text)
        for e in parsed.elements
        if e.element_type is ParsedElementType.HEADING
    ]


def test_labels_and_unit_titles_become_headings_and_rows_stay_separate() -> None:
    parsed = _doc(_statute())
    inferred = infer_structure(parsed)

    headings = _headings(inferred)
    assert headings[0] == (1, "Part 1\n\nHeading of part 1")
    assert (3, "Title of section 1") in headings
    assert (1, "Part 2\n\nHeading of part 2") in headings
    paragraphs = [
        e.text for e in inferred.elements if e.element_type is ParsedElementType.PARAGRAPH
    ]
    assert "( 2 ) A second clause" in paragraphs[1]  # clause rows are not merged into units
    assert sum(bool(e.metadata.get("unit_start")) for e in inferred.elements) == 6


def test_inferred_headings_are_exact_source_slices_with_spans() -> None:
    parsed = _doc(_statute())
    bound = bind_parser_elements(infer_structure(parsed))
    for element in bound.elements:
        if element.element_type is ParsedElementType.HEADING:
            span = element.metadata["source_spans"][0]
            assert span["provenance"] == "exact_source_span"
            assert parsed.text[span["char_start"] : span["char_end"]] == span["text"]
            assert span["text"] == element.text


def test_documents_with_parser_headings_or_no_structure_are_unchanged() -> None:
    with_heading = _doc(["Chapter 1", "1. Body " + _BODY])
    heading = replace(
        with_heading.elements[0],
        element_type=ParsedElementType.HEADING,
        heading_level=1,
    )
    parsed = replace(with_heading, elements=(heading, with_heading.elements[1]))
    assert infer_structure(parsed) is parsed

    prose = _doc(
        [f"This is ordinary prose sentence number {i} without any structure." for i in range(20)]
    )
    assert infer_structure(prose) is prose


def test_a_lone_short_row_is_not_a_label_without_recurring_ordinals() -> None:
    rows = ["Vitamin C", "1. Take one tablet " + _BODY, "2. Take two tablets " + _BODY]
    assert all(level != 1 for level, _ in _headings(infer_structure(_doc(rows))))


def test_guidance_without_unit_titles_keeps_only_label_headings() -> None:
    rows: list[str] = []
    for number in range(1, 9):
        rows += [
            f"Example {number}",
            f"{number}. Taxpayer earns an income {_BODY}.",
            "see the note",
        ]
        rows += [f"{number}.1 Detail row that continues the example {_BODY} here."]
    inferred = infer_structure(_doc(rows))
    levels = {level for level, _ in _headings(inferred)}
    assert levels == {1}


def test_repeated_page_furniture_is_marked_as_header_but_recurring_labels_are_not() -> None:
    para = ParsedElementType.PARAGRAPH
    rows: list[str | tuple[str, ParsedElementType, int]] = []
    for page in range(1, 13):
        rows.append((f"Sample Guide {page}", para, page))  # footer whose number is the page
        if page % 4 == 1:
            rows += [(f"Part {page // 4 + 1}", para, page), ("Heading of the part", para, page)]
        rows.append((f"{page}. Clause text {_BODY} on page {page} of the document.", para, page))
    parsed = _doc(rows, page_count=12)
    inferred = infer_structure(parsed)
    headers = [e for e in inferred.elements if e.metadata.get("role") == "header"]
    assert [e.text for e in headers] == [f"Sample Guide {page}" for page in range(1, 13)]
    assert [text for level, text in _headings(inferred) if level == 1] == [
        f"Part {n}\n\nHeading of the part" for n in (1, 2, 3)
    ]
    bound = bind_parser_elements(inferred)
    assert all(not e.metadata["source_spans"] for e in bound.elements if e in headers)


@pytest.mark.asyncio
async def test_packing_never_splits_a_unit_that_fits_and_prefixes_the_path() -> None:
    config = ChunkingConfig(target_tokens=60, max_tokens=120, min_tokens=10)
    rows = ["Part 1", "Heading"]
    for number in range(1, 13):
        rows += [
            f"Title of section {number}",
            f"{number}. {' '.join(['word'] * 30)} unit {number} end.",
        ]
    rows += ["Part 2", "Other"]
    rows += ["Title of section 13", f"13. {' '.join(['word'] * 30)} unit 13 end."]
    chunks, _ = await ChunkingService(config=config).split_document(_doc(rows))

    for number in range(1, 14):
        marker = f"unit {number} end."
        holders = [c for c in chunks if marker in c.content]
        assert len(holders) == 1
        assert f"{number}. word" in holders[0].content  # the unit start travels with its body
    assert all(c.chunk_metadata.get("heading_path") for c in chunks)
    assert all(c.token_count <= config.max_tokens for c in chunks)


@pytest.mark.asyncio
async def test_a_unit_larger_than_target_splits_at_clause_starts() -> None:
    config = ChunkingConfig(target_tokens=60, max_tokens=120, min_tokens=10)
    clause = " ".join(["word"] * 25)
    rows = ["Part 1", "Heading", "Title of section 1"]
    rows += [f"1. ( 1 ) {clause} first."]
    rows += [f"( 2 ) {clause} second."]
    rows += [f"( 3 ) {clause} third."]
    rows += [f"( 4 ) {clause} fourth."]
    rows += ["Part 2", "Next", "Title of section 2", f"2. {clause} next unit."]
    chunks, _ = await ChunkingService(config=config).split_document(_doc(rows))

    contents = [c.content for c in chunks]
    assert len(chunks) > 1
    for number, ending in ((1, "first."), (2, "second."), (3, "third."), (4, "fourth.")):
        start = f"( {number} ) word" if number > 1 else "1. ( 1 ) word"
        holders = [text for text in contents if start in text]
        assert len(holders) == 1
        assert ending in holders[0]  # a clause is never cut in the middle


def _section_doc(sections: list[tuple[int, str, str]]) -> ParsedDocument:
    rows: list[tuple[str, ParsedElementType, int]] = []
    levels: dict[int, int] = {}
    for index, (level, title, body) in enumerate(sections):
        rows.append((title, ParsedElementType.HEADING, 1))
        levels[index * 2] = level
        rows.append((body, ParsedElementType.PARAGRAPH, 1))
    parsed = _doc(rows)
    elements = tuple(
        replace(e, heading_level=levels[i]) if i in levels else e
        for i, e in enumerate(parsed.elements)
    )
    return replace(parsed, elements=elements, source_format=SourceFormat.PDF)


def _structure() -> ChunkingService:
    config = ChunkingConfig(
        strategy=ChunkingStrategy.STRUCTURE, target_tokens=120, max_tokens=240, min_tokens=5
    )
    return ChunkingService(config=config)


@pytest.mark.asyncio
async def test_small_sibling_sections_merge_keeping_titles_spans_and_identity() -> None:
    parsed = _section_doc(
        [
            (2, "Chapter A", ""),
            (3, "Section one", "First section body text."),
            (3, "Section two", "Second section body text."),
            (3, "Section three", "Third section body text."),
        ]
    )
    chunks, _ = await _structure().split_document(parsed)
    merged = [c for c in chunks if c.chunk_metadata.get("merged_sections")]
    assert len(merged) == 1
    chunk = merged[0]
    assert all(title in chunk.content for title in ("Section one", "Section two", "Section three"))
    assert [s["title"] for s in chunk.chunk_metadata["merged_sections"]] == [
        "Section one",
        "Section two",
        "Section three",
    ]
    assert chunk.chunk_metadata["heading_path"] == ["Chapter A"]
    span_texts = {s["text"] for s in chunk.chunk_metadata["source_spans"]}
    assert {"Section one", "First section body text.", "Third section body text."} <= span_texts


@pytest.mark.asyncio
async def test_sections_do_not_merge_across_parents_or_into_a_level_one_heading() -> None:
    parsed = _section_doc(
        [
            (2, "Chapter A", ""),
            (3, "Section one", "First section body text."),
            (2, "Chapter B", ""),
            (3, "Section two", "Second section body text."),
            (1, "Schedule 1", "Schedule body text."),
        ]
    )
    chunks, _ = await _structure().split_document(parsed)
    for chunk in chunks:
        assert not chunk.chunk_metadata.get("merged_sections")
    joined = [c.content for c in chunks]
    assert not any("Section one" in c and "Section two" in c for c in joined)
    assert not any("Schedule body" in c and "Section two" in c for c in joined)


@pytest.mark.asyncio
async def test_sections_with_different_periods_do_not_merge() -> None:
    parsed = _section_doc(
        [
            (2, "Chapter A", ""),
            (3, "Rates one", "The rate for tax year 2026-2027 is ten percent."),
            (3, "Rates two", "The rate for tax year 2027-2028 is twelve percent."),
            (3, "Rates three", "The rate for tax year 2027-2028 is fifteen percent."),
        ]
    )
    chunks, _ = await _structure().split_document(parsed)
    contents = [c.content for c in chunks]
    assert not any("Rates one" in c and "Rates two" in c for c in contents)
    assert any("Rates two" in c and "Rates three" in c for c in contents)


@pytest.mark.asyncio
async def test_running_header_rows_are_skipped_in_whole_section_chunks() -> None:
    parsed = _section_doc(
        [(2, "Section one", "Body text of the section."), (2, "Section two", "More text.")]
    )
    marked = tuple(
        replace(e, metadata={**e.metadata, "role": "header"})
        if e.text == "Body text of the section."
        else e
        for e in parsed.elements
    )
    chunks, _ = await _structure().split_document(replace(parsed, elements=marked))
    assert not any("Body text of the section." in c.content for c in chunks)


def test_validation_never_merges_a_tiny_chunk_past_max_tokens() -> None:
    config = ChunkingConfig(target_tokens=80, max_tokens=100, min_tokens=30)
    counter = TokenCountingService()
    big = " ".join(["alpha"] * 95)
    tiny = " ".join(["beta"] * 8)
    drafts = [DraftChunk(content=big, chunk_order=0), DraftChunk(content=tiny, chunk_order=1)]
    out = ChunkValidationService().validate(drafts, config)
    assert all(counter.count(chunk.content) <= config.max_tokens for chunk in out)
    assert len(out) == 2


@pytest.mark.asyncio
async def test_table_after_units_keeps_its_lead_in_context() -> None:
    rows: list[str | tuple[str, ParsedElementType, int]] = _statute(parts=2, sections_per_part=2)
    rows += [
        "Part 3",
        "Rates",
        "Title of section 5",
        f"5. The tax is charged at the rates below {_BODY}.",
    ]
    rows += [("Band | Rate\nFirst 100 | 0\nNext 100 | 10", ParsedElementType.TABLE, 3)]
    chunks, _ = await ChunkingService(config=ChunkingConfig()).split_document(_doc(rows))
    tables = [c for c in chunks if c.chunk_metadata.get("element_type") == "table"]
    assert tables
    assert all(
        c.chunk_metadata.get("table_context_status") != "context_exceeds_budget" for c in tables
    )
