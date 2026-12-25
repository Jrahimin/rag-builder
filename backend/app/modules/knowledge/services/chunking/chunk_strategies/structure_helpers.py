"""Shared helpers for structure-aware chunk strategies."""

from __future__ import annotations

import re
from dataclasses import replace
from itertools import pairwise

from app.modules.knowledge.scope_facts import extract_scope_facts
from app.modules.knowledge.services.chunking.models import ChunkingContext, DraftChunk
from app.modules.knowledge.services.chunking.structural_provenance import (
    span_belongs_to_table_group,
)
from app.modules.knowledge.services.chunking.structure_inference import UNIT_START_KEY
from app.modules.knowledge.services.chunking.token_counting_service import TokenCountingService
from app.platform.providers.contracts.document_parser import ParsedElement, ParsedElementType

from .recursive_fallback_chunk_strategy import RecursiveFallbackChunkStrategy

_SKIPPED_ROLES = {"footer", "header", "contents"}
# A clause inside a numbered unit: "(1)", "( ১ )", "(a)", optionally after an amendment marker.
_CLAUSE_START = re.compile(r"^\s*(?:\d+\s*\[\s*)?\(\s*\w{1,3}\s*\)")


def _is_skipped(element: ParsedElement) -> bool:
    """Running headers, footers and contents rows are never indexed text."""
    return (
        bool(element.metadata.get("boilerplate")) or element.metadata.get("role") in _SKIPPED_ROLES
    )


def _group_tokens(
    elements: list[ParsedElement], token_counter: TokenCountingService, target_tokens: int
) -> dict[int, int]:
    """Token size of each packing group, keyed by the position of its first element.

    A group is a numbered unit (marked by structure inference); a unit larger than the target is
    cut at its clause starts, so the packer prefers unit and clause boundaries to row boundaries.
    """
    starts = [i for i, e in enumerate(elements) if e.metadata.get(UNIT_START_KEY)]
    groups: dict[int, int] = {}

    def size(low: int, high: int) -> int:
        return sum(
            token_counter.count(e.text)
            for e in elements[low:high]
            if not _is_skipped(e) and e.element_type is not ParsedElementType.TABLE
        )

    for number, first in enumerate(starts):
        end = starts[number + 1] if number + 1 < len(starts) else len(elements)
        for position in range(first + 1, end):
            if elements[position].element_type is ParsedElementType.TABLE:
                end = position  # a unit does not run through a table
                break
        if size(first, end) <= target_tokens:
            groups[first] = size(first, end)
            continue
        cuts = [
            first,
            *(p for p in range(first + 1, end) if _CLAUSE_START.match(elements[p].text)),
            end,
        ]
        for low, high in pairwise(cuts):
            groups[low] = size(low, high)
    return groups


def group_sections(elements: list[ParsedElement]) -> list[list[ParsedElement]]:
    """Group elements into sections separated by headings."""
    sections: list[list[ParsedElement]] = []
    current: list[ParsedElement] = []
    for element in elements:
        if element.element_type is ParsedElementType.PAGE_BREAK:
            continue
        if element.element_type is ParsedElementType.HEADING and current:
            sections.append(current)
            current = [element]
            continue
        current.append(element)
    if current:
        sections.append(current)
    return sections if sections else [elements]


def element_to_draft(element: ParsedElement, *, section_title: str | None) -> DraftChunk:
    return DraftChunk(
        content=element.text.strip(),
        char_start=element.char_start,
        char_end=element.char_end,
        page_start=element.page_start,
        page_end=element.page_end,
        section_title=section_title,
        heading_level=element.heading_level,
        metadata={**element.metadata, "element_type": element.element_type.value},
    )


def pack_elements(
    elements: list[ParsedElement],
    *,
    context: ChunkingContext,
    token_counter: TokenCountingService,
    fallback: RecursiveFallbackChunkStrategy,
    strategy_name: str,
) -> list[DraftChunk]:
    chunks: list[DraftChunk] = []
    current_section_title: str | None = None
    buffer: DraftChunk | None = None
    preceding: list[ParsedElement] = []
    group_tokens = _group_tokens(elements, token_counter, context.config.target_tokens)

    for position, element in enumerate(elements):
        if element.element_type is ParsedElementType.PAGE_BREAK:
            continue
        if element.element_type is ParsedElementType.HEADING:
            current_section_title = element.text.strip()
            preceding = []

        if _is_skipped(element):
            continue

        draft = element_to_draft(element, section_title=current_section_title)
        draft.metadata["strategy_used"] = strategy_name
        token_count = token_counter.count(draft.content)

        if element.element_type is ParsedElementType.TABLE:
            if buffer is not None:
                chunks.append(buffer)
                buffer = None
            # A caption extracted from the last line (e.g. "rates are below")
            # is not the scope of a table. Carry the preceding source paragraph
            # and heading into indexed content, so retrieval and generation see
            # the same context. Never synthesize applicability from a filename.
            headings = element.metadata.get("heading_path") or [current_section_title]
            while True:
                table_context = "\n\n".join(
                    dict.fromkeys(
                        part
                        for part in (*headings, *(item.text.strip() for item in preceding))
                        if part and part not in draft.content
                    )
                )
                fits = token_counter.count(table_context) <= context.config.max_tokens // 2
                if fits or len(preceding) <= 1:
                    break
                preceding.pop(0)
            if table_context and fits:
                draft.metadata["source_spans"] = [
                    *draft.metadata.get("source_spans", []),
                    *element.metadata.get("heading_source_spans", []),
                    *(span for item in preceding for span in item.metadata.get("source_spans", [])),
                ]
                draft.metadata["table_context"] = table_context
                draft.metadata["table_context_status"] = "preserved"
                draft.content = f"{table_context}\n\n{draft.content}"
                draft.char_start = preceding[0].char_start if preceding else draft.char_start
                draft.page_start = preceding[0].page_start if preceding else draft.page_start
                for key, attribute in (
                    ("heading_context_char_start", "char_start"),
                    ("heading_context_page_start", "page_start"),
                ):
                    origin = element.metadata.get(key)
                    current = getattr(draft, attribute)
                    if isinstance(origin, int):
                        setattr(
                            draft,
                            attribute,
                            min(origin, current) if current is not None else origin,
                        )
            else:
                draft.metadata["table_context_status"] = (
                    "context_exceeds_budget" if table_context else "not_available"
                )
            token_count = token_counter.count(draft.content)
            if token_count > context.config.max_tokens:
                chunks.extend(
                    _split_table_rows(
                        draft,
                        context=context,
                        token_counter=token_counter,
                        fallback=fallback,
                    )
                )
            else:
                chunks.append(draft)
            preceding = []
            continue

        # OCR layout paragraphs are often single lines. Retain a run bounded by size only,
        # including across page breaks: a line count cuts headings mid-sentence.
        preceding.append(element)
        while len(preceding) > 1 and (
            token_counter.count("\n\n".join(item.text for item in preceding))
            > context.config.max_tokens // 2
        ):
            preceding.pop(0)

        group = group_tokens.get(position)
        if (
            buffer is not None
            and group is not None
            and group <= context.config.max_tokens
            and token_counter.count(buffer.content) + group > context.config.target_tokens
        ):
            # Start a numbered unit (or clause) in a fresh chunk when it fits there whole.
            chunks.append(buffer)
            buffer = None

        if buffer is None:
            if token_count > context.config.max_tokens:
                chunks.extend(
                    fallback.split_text(
                        draft.content,
                        config=context.config,
                        base_metadata=draft.metadata,
                        page_start=draft.page_start,
                        page_end=draft.page_end,
                        section_title=draft.section_title,
                        heading_level=draft.heading_level,
                    )
                )
            else:
                buffer = draft
            continue

        combined = _merge_drafts(buffer, draft)
        if token_counter.count(combined.content) <= context.config.target_tokens:
            buffer = combined
            continue

        chunks.append(buffer)
        if token_count > context.config.max_tokens:
            chunks.extend(
                fallback.split_text(
                    draft.content,
                    config=context.config,
                    base_metadata=draft.metadata,
                    page_start=draft.page_start,
                    page_end=draft.page_end,
                    section_title=draft.section_title,
                    heading_level=draft.heading_level,
                )
            )
            buffer = None
        else:
            buffer = draft

    if buffer is not None:
        chunks.append(buffer)
    return chunks


def _split_table_rows(
    draft: DraftChunk,
    *,
    context: ChunkingContext,
    token_counter: TokenCountingService,
    fallback: RecursiveFallbackChunkStrategy,
) -> list[DraftChunk]:
    caption = draft.metadata.get("table_caption")
    header = draft.metadata.get("table_header")
    rows = draft.metadata.get("table_rows")
    if not isinstance(rows, list) or not all(isinstance(row, str) for row in rows):
        return fallback.split_text(
            draft.content,
            config=context.config,
            base_metadata=draft.metadata,
            page_start=draft.page_start,
            page_end=draft.page_end,
            section_title=draft.section_title,
            heading_level=draft.heading_level,
        )
    prefix = "\n".join(
        value.strip()
        for value in (draft.metadata.get("table_context"), caption, header)
        if isinstance(value, str) and value.strip()
    )
    groups: list[list[str]] = []
    current: list[str] = []
    for row in rows:
        candidate_rows = [*current, row]
        candidate = "\n".join(part for part in (prefix, *candidate_rows) if part)
        if current and token_counter.count(candidate) > context.config.max_tokens:
            groups.append(current)
            current = [row]
        else:
            current = candidate_rows
    if current:
        groups.append(current)

    chunks: list[DraftChunk] = []
    row_offset = 0
    for group in groups:
        content = "\n".join(part for part in (prefix, *group) if part)
        metadata = {
            **draft.metadata,
            "table_row_start": row_offset,
            "table_row_end": row_offset + len(group) - 1,
            "table_row_group": True,
        }
        metadata["source_spans"] = [
            span
            for span in draft.metadata.get("source_spans", [])
            if span_belongs_to_table_group(span, metadata)
        ]
        if token_counter.count(content) > context.config.max_tokens:
            # This row cannot fit with its scope. Preserve the failure marker
            # through fallback splits; those fragments cannot prove applicability.
            metadata["table_context_status"] = "context_exceeds_budget"
            chunks.extend(
                fallback.split_text(
                    content,
                    config=context.config,
                    base_metadata=metadata,
                    page_start=draft.page_start,
                    page_end=draft.page_end,
                    section_title=draft.section_title,
                    heading_level=draft.heading_level,
                )
            )
        else:
            chunks.append(
                DraftChunk(
                    content=content,
                    char_start=draft.char_start,
                    char_end=draft.char_end,
                    page_start=draft.page_start,
                    page_end=draft.page_end,
                    section_title=draft.section_title,
                    heading_level=draft.heading_level,
                    metadata=metadata,
                )
            )
        row_offset += len(group)
    return chunks


def chunk_by_sections(
    context: ChunkingContext,
    *,
    token_counter: TokenCountingService,
    fallback: RecursiveFallbackChunkStrategy,
    strategy_name: str,
) -> list[DraftChunk]:
    # A subsection heading does not replace its parent's period/category scope.
    elements: list[ParsedElement] = []
    heading_path: list[tuple[int, ParsedElement]] = []
    for element in context.parsed.elements:
        if element.element_type is ParsedElementType.HEADING:
            level = element.heading_level or 1
            while heading_path and heading_path[-1][0] >= level:
                heading_path.pop()
            heading_path.append((level, element))
        elements.append(
            replace(
                element,
                metadata={
                    **element.metadata,
                    "heading_path": [heading.text.strip() for _, heading in heading_path],
                    "heading_source_spans": [
                        span
                        for _, heading in heading_path
                        for span in heading.metadata.get("source_spans", [])
                    ],
                    "heading_parent_source_spans": [
                        span
                        for _, heading in heading_path[:-1]
                        for span in heading.metadata.get("source_spans", [])
                    ],
                    "heading_context_char_start": heading_path[0][1].char_start
                    if heading_path
                    else None,
                    "heading_context_page_start": heading_path[0][1].page_start
                    if heading_path
                    else None,
                },
            )
        )
    sections = group_sections(elements)
    chunks: list[DraftChunk] = []
    for section in sections:
        kept = [element for element in section if not _is_skipped(element)]
        if not kept:
            continue
        section_tokens = sum(token_counter.count(element.text) for element in kept)
        has_table = any(element.element_type is ParsedElementType.TABLE for element in kept)
        reserve = _prefix_reserve(section[0], token_counter, context.config.max_tokens)
        budget = context.config.max_tokens - reserve
        if section_tokens <= budget and not has_table:
            section_title = _section_title(section)
            combined_text = "\n\n".join(
                element.text.strip() for element in kept if element.text.strip()
            )
            if not combined_text:
                continue
            first = kept[0]
            last = kept[-1]
            chunks.append(
                DraftChunk(
                    content=combined_text,
                    char_start=first.char_start,
                    char_end=last.char_end,
                    page_start=first.page_start,
                    page_end=last.page_end,
                    section_title=section_title,
                    heading_level=first.heading_level
                    if first.element_type is ParsedElementType.HEADING
                    else None,
                    metadata={
                        **first.metadata,
                        "strategy_used": strategy_name,
                        "section_chunk": True,
                        "source_spans": [
                            span
                            for element in kept
                            for span in element.metadata.get("source_spans", [])
                        ],
                    },
                )
            )
            continue
        section_context = context
        if reserve and not has_table:
            # Leave room for the heading prefix added below, so it always fits.
            section_context = replace(
                context,
                config=context.config.model_copy(
                    update={
                        "max_tokens": budget,
                        "target_tokens": min(context.config.target_tokens, budget),
                    }
                ),
            )
        chunks.extend(
            pack_elements(
                section,
                context=section_context,
                token_counter=token_counter,
                fallback=fallback,
                strategy_name=strategy_name,
            )
        )
    chunks = _merge_sibling_sections(chunks, context=context, token_counter=token_counter)
    for draft in chunks:
        # A continuation paragraph needs its preceding governing headings just as
        # a table does. Use parser source text only; never infer periods from titles.
        headings = draft.metadata.get("heading_path") or []
        prefix = "\n\n".join(
            dict.fromkeys(
                text
                for text in headings
                if isinstance(text, str) and text and text not in draft.content
            )
        )
        if not prefix:
            continue
        content = f"{prefix}\n\n{draft.content}"
        if token_counter.count(content) > context.config.max_tokens:
            draft.metadata["heading_context_status"] = "context_exceeds_budget"
            continue
        draft.content = content
        draft.metadata["source_spans"] = [
            *draft.metadata.get("source_spans", []),
            *draft.metadata.get("heading_source_spans", []),
        ]
        draft.metadata["heading_context_status"] = "preserved"
        for key, attribute in (
            ("heading_context_char_start", "char_start"),
            ("heading_context_page_start", "page_start"),
        ):
            origin = draft.metadata.get(key)
            current = getattr(draft, attribute)
            if isinstance(origin, int):
                setattr(draft, attribute, min(origin, current) if current is not None else origin)
    return chunks


def _prefix_reserve(
    first: ParsedElement, token_counter: TokenCountingService, max_tokens: int
) -> int:
    """Tokens the heading prefix will add: the ancestor headings the content does not repeat."""
    path = [text for text in first.metadata.get("heading_path") or [] if isinstance(text, str)]
    if first.element_type is ParsedElementType.HEADING and path:
        path = path[:-1]
    if not path:
        return 0
    return min(token_counter.count("\n\n".join(dict.fromkeys(path))), max_tokens // 4)


def _periods(chunk: DraftChunk) -> set[str]:
    facts = extract_scope_facts(chunk.metadata.get("source_spans", []), unit_id="section_merge")
    return {str(fact["value"]) for fact in facts if fact["kind"] == "period"}


def _section_record(chunk: DraftChunk, path: list[str]) -> dict[str, object]:
    return {
        "title": chunk.section_title,
        "heading_path": path,
        "char_start": chunk.char_start,
        "char_end": chunk.char_end,
    }


def _merge_sibling_sections(
    chunks: list[DraftChunk], *, context: ChunkingContext, token_counter: TokenCountingService
) -> list[DraftChunk]:
    """Join consecutive small sections that share a parent heading, up to ``target_tokens``.

    A shared parent does not make two sections equivalent: sections never merge into a level-1
    heading, across different parents or depths, or when both name different periods. Each merged
    section stays identifiable: its title is inline, its exact source spans are carried, and
    ``merged_sections`` records its title, path and character range.
    """
    merged: list[DraftChunk] = []
    shape: list[tuple[tuple[str, ...], int]] = []  # (parent path, depth) of each merged chunk
    for chunk in chunks:
        path = [text for text in chunk.metadata.get("heading_path") or [] if isinstance(text, str)]
        current = (tuple(path[:-1]), len(path))
        previous = merged[-1] if merged else None
        if (
            previous is not None
            and chunk.metadata.get("section_chunk")
            and previous.metadata.get("section_chunk")
            and path
            and chunk.heading_level is not None
            and chunk.heading_level != 1
            and shape[-1] == current
        ):
            parent = "\n\n".join(dict.fromkeys(current[0]))
            limit = min(
                context.config.target_tokens,
                context.config.max_tokens - token_counter.count(parent),
            )
            left_periods, right_periods = _periods(previous), _periods(chunk)
            if token_counter.count(f"{previous.content}\n\n{chunk.content}") <= limit and not (
                left_periods and right_periods and left_periods != right_periods
            ):
                records = previous.metadata.get("merged_sections") or [
                    _section_record(previous, list(previous.metadata.get("heading_path") or []))
                ]
                records.append(_section_record(chunk, path))
                previous.metadata["merged_sections"] = records
                previous.metadata["heading_path"] = list(current[0])
                previous.metadata["heading_source_spans"] = list(
                    chunk.metadata.get("heading_parent_source_spans") or []
                )
                previous.metadata["source_spans"] = [
                    *previous.metadata.get("source_spans", []),
                    *chunk.metadata.get("source_spans", []),
                ]
                previous.content = f"{previous.content}\n\n{chunk.content}"
                previous.char_end = chunk.char_end
                previous.page_end = chunk.page_end or previous.page_end
                continue
        merged.append(chunk)
        shape.append(current)
    return merged


def _section_title(section: list[ParsedElement]) -> str | None:
    for element in section:
        if element.element_type is ParsedElementType.HEADING:
            return element.text.strip()
    return None


def _merge_drafts(left: DraftChunk, right: DraftChunk) -> DraftChunk:
    return DraftChunk(
        content=f"{left.content.strip()}\n\n{right.content.strip()}".strip(),
        char_start=left.char_start,
        char_end=right.char_end,
        page_start=left.page_start or right.page_start,
        page_end=right.page_end or left.page_end,
        section_title=left.section_title or right.section_title,
        heading_level=left.heading_level or right.heading_level,
        metadata={
            **left.metadata,
            **right.metadata,
            "source_spans": [
                *left.metadata.get("source_spans", []),
                *right.metadata.get("source_spans", []),
            ],
        },
    )
