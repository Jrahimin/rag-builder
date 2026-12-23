"""Recall of the passages behind the previous answer, for follow-up turns."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from app.modules.conversations.citation_snapshots import (
    EVIDENCE_PROVENANCE_VERSION,
    citation_authority_records,
)
from app.modules.conversations.ports import ContextRetrievalResult, RetrievalPort
from app.modules.conversations.turn_resolution import HistoryMessage

_CITATION_MARKER = re.compile(r"\[(\d+)\]")


def used_citation_items(content: str, citations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return citation snapshots whose numbered markers appear in visible content."""
    used_positions = {
        int(match)
        for match in _CITATION_MARKER.findall(content)
        if 1 <= int(match) <= len(citations)
    }
    return [
        citation
        for position, citation in enumerate(citations, start=1)
        if position in used_positions and isinstance(citation, dict)
    ]


def cited_passage_ids(content: str, citations: list[dict[str, Any]]) -> list[uuid.UUID]:
    """Indexed passages an answer visibly cites, plus the amendments they depend on."""
    ids: list[uuid.UUID] = []
    needed_relationships: set[str] = set()
    needed_modifiers: set[str] = set()
    for citation in used_citation_items(content, citations):
        # Recalled modifier identities are seeded from
        # recorded authority_dependencies, not from extra citation slots.
        if citation.get("source_kind") == "web":
            continue
        try:
            identifier = uuid.UUID(str(citation.get("chunk_id")))
        except (ValueError, TypeError):
            continue
        if identifier not in ids:
            ids.append(identifier)
        for record in citation_authority_records(citation):
            if record.get("modifier_recalled") is False:
                continue
            relationship_id = record.get("relationship_id")
            if relationship_id:
                needed_relationships.add(str(relationship_id))
            modifier = record.get("modifier_revision_id")
            if modifier:
                needed_modifiers.add(str(modifier))
            for extra in _recorded_modifier_chunk_ids(record):
                if extra not in ids:
                    ids.append(extra)
    for citation in citations:
        if citation.get("source_kind") == "web":
            continue
        try:
            identifier = uuid.UUID(str(citation.get("chunk_id")))
        except (ValueError, TypeError):
            continue
        if identifier in ids:
            continue
        revision = str(citation.get("source_revision_id") or "")
        related = {
            str(item.get("relationship_id"))
            for item in citation_authority_records(citation)
            if item.get("relationship_id")
        }
        related.update(
            str(item.get("relationship_id"))
            for item in citation.get("relationship_recall_provenance") or []
            if isinstance(item, dict) and item.get("relationship_id")
        )
        if revision in needed_modifiers or needed_relationships & related:
            ids.append(identifier)
    return ids[:24]


def drafted_passage_ids(metadata: dict[str, Any]) -> list[uuid.UUID]:
    """Every passage an answer was drafted from, cited or not."""
    proof = (metadata.get("execution") or {}).get("admitted_proof") or []
    return [uuid.UUID(str(item["chunk_id"])) for item in proof]


def _recorded_modifier_chunk_ids(record: dict[str, Any]) -> list[uuid.UUID]:
    values: list[object] = []
    if record.get("modifier_chunk_id"):
        values.append(record.get("modifier_chunk_id"))
    extra = record.get("modifier_chunk_ids")
    if isinstance(extra, list):
        values.extend(extra)
    ids: list[uuid.UUID] = []
    seen: set[uuid.UUID] = set()
    for value in values:
        try:
            identifier = uuid.UUID(str(value))
        except (ValueError, TypeError):
            continue
        if identifier in seen:
            continue
        seen.add(identifier)
        ids.append(identifier)
    return ids


def preceding_assistant(history: list[HistoryMessage]) -> HistoryMessage | None:
    """Return the latest assistant turn, if any."""
    return next((item for item in reversed(history) if item.role == "assistant"), None)


def saved_evidence_scope(citations: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the shared request-scope recorded on reused knowledge citations."""
    saved: dict[str, Any] | None = None
    for citation in citations:
        if citation.get("source_kind") == "web":
            continue
        if citation.get("evidence_provenance_version") != EVIDENCE_PROVENANCE_VERSION:
            continue
        metadata = citation.get("evidence_scope_metadata_filter")
        if metadata is None:
            metadata = {}
        if not isinstance(metadata, dict):
            return None
        current = {
            "document_id": citation.get("evidence_scope_document_id"),
            "metadata_filter": {str(key): str(value) for key, value in metadata.items()},
            "as_of": citation.get("evidence_scope_as_of"),
        }
        if saved is None:
            saved = current
            continue
        if (
            str(saved.get("document_id") or "") != str(current.get("document_id") or "")
            or dict(saved.get("metadata_filter") or {}) != current["metadata_filter"]
            or _as_of_instant(saved.get("as_of")) != _as_of_instant(current.get("as_of"))
        ):
            return None
    return saved


def _as_of_instant(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


async def retrieve_with_cited(
    retrieval: RetrievalPort,
    *,
    cited: list[uuid.UUID],
    request: dict[str, Any],
    drafted: list[uuid.UUID],
    presentation_only: bool,
) -> ContextRetrievalResult:
    """Search for this turn and keep the passages the previous answer cited.

    A presentation-only turn restates that answer, so it reads everything the answer was
    drafted from and searches only when a cited passage is no longer in the active index.
    """
    if not cited or getattr(retrieval, "supports_cited_retrieval", False) is not True:
        return await retrieval.retrieve(**request)
    if presentation_only:
        recalled = await retrieval.retrieve(
            **request, cited_chunk_ids=list(dict.fromkeys([*cited, *drafted]))
        )
        if set(cited) <= {chunk.chunk_id for chunk in recalled.chunks}:
            recalled.diagnostics["rewrite_recall"] = {
                "status": "cited_passages",
                "recalled_count": len(recalled.chunks),
            }
            return recalled
        return _with_carried(await retrieval.retrieve(**request), recalled, cited)
    searched = await retrieval.retrieve(**request)
    found = {chunk.chunk_id for chunk in searched.chunks}
    missing = [key for key in cited if key not in found]
    if not missing:
        return searched
    recalled = await retrieval.retrieve(**request, cited_chunk_ids=missing)
    return _with_carried(searched, recalled, missing)


def _with_carried(
    searched: ContextRetrievalResult,
    carried: ContextRetrievalResult,
    seeds: list[uuid.UUID],
) -> ContextRetrievalResult:
    """Add the previous answer's re-searched passages to this turn's own results.

    Both lists were reranked against this turn's query, so they merge by that score.
    This turn's own results are never displaced; admission still judges every passage.
    """
    known = {chunk.chunk_id for chunk in searched.chunks}
    added = [chunk for chunk in carried.chunks if chunk.chunk_id not in known]
    # Insert each carried passage before the first own result it outscores; the
    # turn's own results keep their order.
    chunks = list(searched.chunks)
    for chunk in sorted(added, key=lambda c: -(c.rerank_relevance_score or 0.0)):
        score = chunk.rerank_relevance_score or 0.0
        at = next(
            (i for i, own in enumerate(chunks) if (own.rerank_relevance_score or 0.0) < score),
            len(chunks),
        )
        chunks.insert(at, chunk)
    diagnostics = dict(searched.diagnostics)
    diagnostics["carried_citations"] = {
        "seed_count": len(seeds),
        "recalled_count": len(carried.chunks),
        "added_ids": [str(chunk.chunk_id) for chunk in added],
    }
    return ContextRetrievalResult(chunks=chunks, diagnostics=diagnostics)
