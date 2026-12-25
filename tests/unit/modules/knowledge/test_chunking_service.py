"""Unit tests for ChunkingService and chunking pipeline."""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.core.config import ChunkingConfig, ChunkingStrategy
from app.modules.knowledge.services.chunking.chunk_strategies.recursive_fallback_chunk_strategy import (  # noqa: E501
    RecursiveFallbackChunkStrategy,
)
from app.modules.knowledge.services.chunking.chunk_strategy_selector_service import (
    ChunkStrategySelectorService,
)
from app.modules.knowledge.services.chunking.chunk_validation_service import ChunkValidationService
from app.modules.knowledge.services.chunking.models import DraftChunk
from app.modules.knowledge.services.chunking.sentence_similarity_service import (
    HashSentenceSimilarityService,
)
from app.modules.knowledge.services.chunking.structure_analyzer_service import (
    StructureAnalyzerService,
)
from app.modules.knowledge.services.chunking_service import ChunkingService
from app.platform.providers.contracts.document_parser import (
    PARSED_DOCUMENT_VERSION,
    ParsedDocument,
    ParsedElement,
    ParsedElementType,
    SourceFormat,
)

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scope,first_row",
    [
        ("১.২ স্বাভাবিক ব্যক্তি: ২০২৮-২০২৯ এবং ২০২৯-২০৩০ করবর্ষের জন্য করহার", "৪,৫০,০০০ | শূন্য"),  # noqa: RUF001
        ("Enterprise subscriptions renewed in 2028 only", "First 450000 units | zero"),
    ],
)
async def test_table_preserves_preceding_scope_across_page_and_row_splits(
    scope: str, first_row: str
) -> None:
    table = _table_parsed(
        caption="Rates are below:",
        header="Band | Rate",
        rows=[first_row, *[f"Next {i} units | 10 percent" for i in range(30)]],
        page_start=16,
        page_end=16,
    )
    paragraph = ParsedElement(
        text=scope,
        element_type=ParsedElementType.PARAGRAPH,
        page_start=15,
        page_end=15,
        char_start=0,
        char_end=len(scope),
    )
    parsed = replace(
        table,
        text=scope + "\n\n" + table.text,
        elements=(
            paragraph,
            ParsedElement(
                text="Rates continue on the following page.",
                element_type=ParsedElementType.PARAGRAPH,
                page_start=15,
                page_end=15,
            ),
            ParsedElement(
                text="15",
                element_type=ParsedElementType.PARAGRAPH,
                page_start=15,
                page_end=15,
            ),
            ParsedElement(text="", element_type=ParsedElementType.PAGE_BREAK),
            *table.elements,
        ),
    )
    config = ChunkingConfig(
        strategy=ChunkingStrategy.STRUCTURE, target_tokens=80, max_tokens=100, min_tokens=1
    )
    chunks, _ = await ChunkingService(config=config).split_document(parsed)
    groups = [c for c in chunks if c.chunk_metadata.get("table_row_group")]
    assert len(groups) > 1
    for chunk in groups:
        assert scope in chunk.content
        assert "Band | Rate" in chunk.content
        assert chunk.chunk_metadata["table_context_status"] == "preserved"
        assert chunk.page_start == 15
        assert chunk.page_end == 16
        assert chunk.token_count <= 100


@pytest.mark.asyncio
@pytest.mark.parametrize("filler", [0, 40])
async def test_table_keeps_a_heading_split_over_many_lines(filler: int) -> None:
    table = _table_parsed(
        caption="Rates", header="Band | Rate", rows=["400000 | 0%"], page_start=1, page_end=1
    )
    lines = [f"Unrelated opening line number {i}." for i in range(filler)] + [
        "Rates for individuals in the",
        "2028 assessment year,",
        "including residents,",
        "as set by the",
        "Finance Act",
        "are as follows:",
    ]
    paragraphs = tuple(
        ParsedElement(text=line, element_type=ParsedElementType.PARAGRAPH) for line in lines
    )
    parsed = replace(table, elements=(*paragraphs, *table.elements))
    config = ChunkingConfig(
        strategy=ChunkingStrategy.STRUCTURE, target_tokens=100, max_tokens=120, min_tokens=1
    )
    chunks, _ = await ChunkingService(config=config).split_document(parsed)
    chunk = next(c for c in chunks if "400000" in c.content)
    assert chunk.chunk_metadata["table_context_status"] == "preserved"
    assert "2028 assessment year" in chunk.content
    # The size limit still applies: the oldest lines are dropped first.
    assert "line number 0." not in chunk.content


@pytest.mark.asyncio
async def test_table_does_not_inherit_context_from_another_table() -> None:
    table = _table_parsed(
        caption="Rates", header="Band | Rate", rows=["400000 | 0%"], page_start=1, page_end=1
    )
    second = replace(table.elements[0], text="Band | Rate\n450000 | 0%")
    parsed = replace(table, elements=(*table.elements, second))
    config = ChunkingConfig(strategy=ChunkingStrategy.STRUCTURE, min_tokens=1)
    chunks, _ = await ChunkingService(config=config).split_document(parsed)
    assert len(chunks) == 2
    assert "400000" not in chunks[1].content
    assert chunks[1].chunk_metadata["table_context_status"] == "not_available"


@pytest.mark.asyncio
async def test_table_retains_parent_period_and_child_category() -> None:
    table = _table_parsed(
        caption="Rates", header="Band | Rate", rows=["450000 | 0%"], page_start=3, page_end=3
    )
    parent = ParsedElement(
        text="2028 renewals",
        element_type=ParsedElementType.HEADING,
        heading_level=1,
        char_start=0,
        page_start=1,
    )
    child = ParsedElement(
        text="Enterprise customers",
        element_type=ParsedElementType.HEADING,
        heading_level=2,
        char_start=50,
        page_start=2,
    )
    full_text = parent.text + "\n\n" + child.text + "\n\n" + table.text
    table_start = len(parent.text) + len(child.text) + 4
    parsed = replace(
        table,
        text=full_text,
        elements=(
            replace(parent, char_end=len(parent.text)),
            replace(child, char_start=len(parent.text) + 2, char_end=table_start - 2),
            *(
                replace(
                    e,
                    char_start=(e.char_start or 0) + table_start,
                    char_end=(e.char_end or len(e.text)) + table_start,
                )
                for e in table.elements
            ),
        ),
    )
    chunks, _ = await ChunkingService(
        config=ChunkingConfig(strategy=ChunkingStrategy.STRUCTURE)
    ).split_document(parsed)
    table_chunk = next(c for c in chunks if c.chunk_metadata.get("element_type") == "table")
    assert "2028 renewals" in table_chunk.content
    assert "Enterprise customers" in table_chunk.content
    assert table_chunk.char_start == 0
    assert table_chunk.chunk_metadata["provenance_precision"] == "exact_source_span"
    assert table_chunk.page_start == 1


def _markdown_parsed() -> ParsedDocument:
    elements = (
        ParsedElement(
            text="Introduction",
            element_type=ParsedElementType.HEADING,
            heading_level=1,
            page_start=1,
            page_end=1,
            char_start=0,
            char_end=12,
        ),
        ParsedElement(
            text="First paragraph about chunking.",
            element_type=ParsedElementType.PARAGRAPH,
            page_start=1,
            page_end=1,
            char_start=14,
            char_end=44,
        ),
        ParsedElement(
            text="Second paragraph with more detail.",
            element_type=ParsedElementType.PARAGRAPH,
            page_start=1,
            page_end=1,
            char_start=46,
            char_end=80,
        ),
    )
    return ParsedDocument(
        text=(
            "Introduction\n\nFirst paragraph about chunking.\n\nSecond paragraph with more detail."
        ),
        page_count=1,
        parser_name="plain_text",
        parser_version="2.0.0",
        parsed_document_version=PARSED_DOCUMENT_VERSION,
        elements=elements,
        source_format=SourceFormat.MARKDOWN,
        parser_confidence=0.9,
    )


def _table_parsed(
    *,
    caption: str,
    header: str,
    rows: list[str],
    page_start: int,
    page_end: int,
) -> ParsedDocument:
    table_text = "\n".join((caption, header, *rows))
    return ParsedDocument(
        text=table_text,
        page_count=max(page_end, 1),
        parser_name="ocr",
        parser_version="2.0.0",
        elements=(
            ParsedElement(
                text=table_text,
                element_type=ParsedElementType.TABLE,
                page_start=page_start,
                page_end=page_end,
                metadata={
                    "table_caption": caption,
                    "table_header": header,
                    "table_rows": rows,
                },
            ),
        ),
        source_format=SourceFormat.PDF,
        parser_confidence=0.9,
        ocr_quality=0.9,
    )


@pytest.mark.asyncio
async def test_split_document_uses_markdown_strategy_for_markdown() -> None:
    service = ChunkingService.from_settings(
        _settings_with_strategy(ChunkingStrategy.AUTO),
        similarity_service=HashSentenceSimilarityService(),
    )
    chunks, run_metadata = await service.split_document(_markdown_parsed())

    assert chunks
    assert run_metadata.strategy_used is ChunkingStrategy.MARKDOWN
    assert chunks[0].chunk_metadata["strategy_used"] == "markdown"
    assert chunks[0].chunk_metadata["parsed_document_version"] == PARSED_DOCUMENT_VERSION
    assert "structure_signals" in chunks[0].chunk_metadata


def test_split_legacy_plain_text_still_returns_chunks() -> None:
    text = " ".join(f"token{i}" for i in range(600))
    service = ChunkingService(config=ChunkingConfig(target_tokens=100, max_tokens=100))
    chunks = service.split(text.strip(), page_count=1)

    assert len(chunks) > 1
    assert chunks[0].chunk_index == 0
    assert chunks[0].token_count > 0


def test_structure_analyzer_exposes_signals() -> None:
    analysis = StructureAnalyzerService().analyze(_markdown_parsed())
    assert analysis.structure_score > 0
    assert analysis.signals.has_headings is True
    assert analysis.signals.markdown_detected is True


def test_selector_chooses_semantic_for_plain_text() -> None:
    parsed = ParsedDocument(
        text="A long unstructured blob without headings.",
        page_count=1,
        parser_name="plain_text",
        parser_version="2.0.0",
        elements=(
            ParsedElement(
                text="A long unstructured blob without headings.",
                element_type=ParsedElementType.PARAGRAPH,
                page_start=1,
                page_end=1,
            ),
        ),
        source_format=SourceFormat.PLAIN_TEXT,
        parser_confidence=0.5,
    )
    analysis = StructureAnalyzerService().analyze(parsed)
    strategy = ChunkStrategySelectorService().select(parsed, analysis, ChunkingConfig())
    assert strategy is ChunkingStrategy.SEMANTIC


@pytest.mark.asyncio
async def test_structure_chunking_repeats_table_caption_and_header_for_row_groups() -> None:
    rows = [f"row {index} contains several source tax category values" for index in range(30)]
    caption = "Source tax collection categories"
    header = "Category | Rate"
    parsed = _table_parsed(
        caption=caption,
        header=header,
        rows=rows,
        page_start=1,
        page_end=1,
    )
    service = ChunkingService(
        config=ChunkingConfig(
            strategy=ChunkingStrategy.AUTO,
            target_tokens=80,
            max_tokens=100,
            min_tokens=1,
        )
    )

    chunks, run_metadata = await service.split_document(parsed)

    assert run_metadata.strategy_used is ChunkingStrategy.STRUCTURE
    assert len(chunks) > 1
    assert all(chunk.content.startswith(f"{caption}\n{header}") for chunk in chunks)
    assert all(chunk.page_number == 1 for chunk in chunks)


@pytest.mark.asyncio
async def test_structure_chunking_keeps_table_row_groups_within_max_tokens() -> None:
    rows = [
        (
            f"row {index} lists a distinct source tax category, applicable person, "
            "collection rate, and statutory cross reference for the gazette table"
        )
        for index in range(40)
    ]
    parsed = _table_parsed(
        caption="Source tax collection categories",
        header="Category | Rate | Person | Section",
        rows=rows,
        page_start=1,
        page_end=1,
    )
    service = ChunkingService(
        config=ChunkingConfig(
            strategy=ChunkingStrategy.STRUCTURE,
            target_tokens=80,
            max_tokens=100,
            min_tokens=1,
        )
    )

    chunks, _run_metadata = await service.split_document(parsed)

    assert len(chunks) > 1
    assert all(chunk.token_count <= 100 for chunk in chunks)


@pytest.mark.asyncio
async def test_structure_chunking_preserves_page_span_for_multipage_table() -> None:
    rows = [
        (
            f"row {index} continues the source tax category list across pages "
            "with person, rate, and statutory cross reference text"
        )
        for index in range(30)
    ]
    parsed = _table_parsed(
        caption="Source tax collection categories",
        header="Category | Rate",
        rows=rows,
        page_start=2,
        page_end=3,
    )
    service = ChunkingService(
        config=ChunkingConfig(
            strategy=ChunkingStrategy.STRUCTURE,
            target_tokens=80,
            max_tokens=100,
            min_tokens=1,
        )
    )

    chunks, _run_metadata = await service.split_document(parsed)

    assert len(chunks) > 1
    assert all(chunk.page_start == 2 for chunk in chunks)
    assert all(chunk.page_end == 3 for chunk in chunks)


def test_validation_preserves_order_when_merging_tiny_chunks() -> None:
    config = ChunkingConfig(min_tokens=20, max_tokens=200)
    validator = ChunkValidationService()
    drafts = [
        DraftChunk(content="tiny", chunk_order=0),
        DraftChunk(content="Another small chunk with a few more words.", chunk_order=1),
        DraftChunk(content="Final chunk with enough content to remain separate.", chunk_order=2),
    ]
    validated = validator.validate(drafts, config)
    contents = [chunk.content for chunk in validated]
    assert contents[0].startswith("tiny")
    assert "Final chunk" in contents[-1]


@pytest.mark.asyncio
async def test_semantic_chunking_uses_similarity_service_not_embedder_directly() -> None:
    service = ChunkingService(
        config=ChunkingConfig(strategy=ChunkingStrategy.SEMANTIC, target_tokens=50, max_tokens=150),
        similarity_service=HashSentenceSimilarityService(),
    )
    parsed = ParsedDocument(
        text="Cats are mammals. Dogs are mammals. Quantum physics is complex.",
        page_count=1,
        parser_name="plain_text",
        parser_version="2.0.0",
        source_format=SourceFormat.PLAIN_TEXT,
    )
    chunks, run_metadata = await service.split_document(parsed)
    assert chunks
    assert run_metadata.semantic_refinement_used is True
    assert run_metadata.boundary_provider == "hash"


def _settings_with_strategy(strategy: ChunkingStrategy):
    from app.core.config import Settings

    return Settings(chunking=ChunkingConfig(strategy=strategy))


async def test_paragraph_continuations_keep_preceding_period_and_not_future_heading():
    from app.modules.knowledge.services.chunking.chunk_strategies.structure_helpers import (
        chunk_by_sections,
    )
    from app.modules.knowledge.services.chunking.models import (
        ChunkingContext,
        StructureAnalysis,
        StructureSignals,
    )
    from app.modules.knowledge.services.chunking.token_counting_service import TokenCountingService

    current = "Assessment year 2026-2027"
    future = "Assessment year 2028-2029"
    elements = [
        ParsedElement(text=current, element_type=ParsedElementType.HEADING, heading_level=1),
        *[
            ParsedElement(
                text=("Resident individual governing rule. " * 15) + str(i),
                element_type=ParsedElementType.PARAGRAPH,
            )
            for i in range(12)
        ],
        ParsedElement(text=future, element_type=ParsedElementType.HEADING, heading_level=1),
        ParsedElement(
            text="Future minimum tax provision.", element_type=ParsedElementType.PARAGRAPH
        ),
    ]
    parsed = replace(
        _table_parsed(caption="", header="", rows=["x"], page_start=1, page_end=1),
        text="\n\n".join(e.text for e in elements),
        elements=tuple(elements),
    )
    config = ChunkingConfig(target_tokens=128, max_tokens=256)
    counter = TokenCountingService()
    context = ChunkingContext(
        parsed=parsed,
        config=config,
        analysis=StructureAnalysis(1.0, StructureSignals(has_headings=True)),
        strategy=ChunkingStrategy.STRUCTURE,
    )
    drafts = chunk_by_sections(
        context,
        token_counter=counter,
        fallback=RecursiveFallbackChunkStrategy(token_counter=counter),
        strategy_name="structure",
    )
    drafts = ChunkValidationService().validate(drafts, config=config)
    current_drafts = [d for d in drafts if "Resident individual" in d.content]
    assert len(current_drafts) > 1
    assert all(current in d.content and future not in d.content for d in current_drafts)
    assert all(current not in d.content for d in drafts if "Future minimum" in d.content)
    assert all(counter.count(d.content) <= config.max_tokens for d in drafts)
