"""Budget trimming for retrieved context chunks."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Sequence
from dataclasses import replace

from app.core.config import ChatConfig
from app.modules.conversations.ports import ContextChunk, EvidenceUnit


class ContextBuilder:
    """Dedupe and trim already-ranked chunks; does not re-sort or build citations."""

    def __init__(
        self, config: ChatConfig, *, evidence_approach: str = "authoritative", question: str = ""
    ) -> None:
        self._config = config
        self._evidence_approach = evidence_approach
        self._question = question.casefold()

    @staticmethod
    def distinct_passages(units: list[EvidenceUnit]) -> list[EvidenceUnit]:
        """A shorter overlapping copy adds no support under the same heading."""
        retained: list[EvidenceUnit] = []
        linked = {str(i) for u in units for i in u.metadata.get("proof_unit_chunk_ids", [])}
        for unit in units:
            if (
                not unit.metadata.get("proof_unit_chunk_ids")
                and str(unit.chunk_id) not in linked
                and any(
                    other.document_id == unit.document_id
                    and all(
                        other.metadata.get(key) == unit.metadata.get(key)
                        for key in (
                            "source_revision_id",
                            "heading_path",
                            "table_id",
                            "section_title",
                            "subject_category",
                            "applicable_period",
                        )
                    )
                    and unit.content.strip() in other.content
                    for other in retained
                )
            ):
                continue
            retained.append(unit)
        return retained

    def select(self, chunks: Sequence[ContextChunk]) -> list[ContextChunk]:
        seen_hashes: set[tuple[str, str]] = set()
        selected: list[ContextChunk] = []
        char_budget = self._config.context_char_budget

        if self._evidence_approach == "multi_perspective":
            groups: dict[str, list[ContextChunk]] = {}
            identities = reviewed_work_identities(chunks)
            for chunk in chunks:
                groups.setdefault(identities[chunk.chunk_id], []).append(chunk)

            def requested(group: list[ContextChunk]) -> bool:
                return any(
                    str(c.metadata.get("source_title") or c.filename)
                    .casefold()
                    .removesuffix(".pdf")
                    in self._question
                    for c in group
                )

            groups = dict(sorted(groups.items(), key=lambda item: not requested(item[1])))
            chunks = [
                group[i]
                for i in range(max((len(g) for g in groups.values()), default=0))
                for group in groups.values()
                if len(group) > i
            ]
        # Proof links need not be symmetric. Build the connected components
        # before committing any member, including a heading that appears first.
        by_id: dict[str, ContextChunk] = {}
        links: dict[str, set[str]] = {}
        for chunk in chunks:
            key = str(chunk.chunk_id)
            if key in by_id:
                continue
            by_id[key] = chunk
            for linked in chunk.metadata.get("proof_unit_chunk_ids") or []:
                links.setdefault(key, set()).add(str(linked))
                links.setdefault(str(linked), set()).add(key)
        visited: set[str] = set()
        for key, chunk in by_id.items():
            if key in visited:
                continue
            unit = {key}
            pending = [key]
            while pending:
                additions = links.get(pending.pop(), set()) - unit
                unit.update(additions)
                pending.extend(additions)
            visited.update(unit)
            if (
                not unit.issubset(by_id)
                or len(selected) + len(unit) > self._config.max_context_chunks
            ):
                continue
            members = [by_id[i] for i in by_id if i in unit] if len(unit) > 1 else [chunk]
            cost = sum(len(member.content) for member in members)
            if char_budget <= 0:
                break
            indivisible = (
                key in links
                or isinstance(chunk, EvidenceUnit)
                or any(
                    chunk.metadata.get(field)
                    for field in ("table_id", "table_context_status", "reviewed_proof")
                )
            )
            if cost > char_budget and indivisible:
                continue
            # Equal rows remain distinct under different headings, periods, or
            # reviewed links. Ordinary unscoped duplicate text still collapses.
            scope = json.dumps(
                [
                    chunk.metadata.get(field)
                    for field in (
                        "table_id",
                        "table_row_group",
                        "heading_path",
                        "applicable_period",
                        "subject_category",
                    )
                ],
                default=str,
                sort_keys=True,
            )
            signature = (chunk.chunk_hash, scope)
            if (
                key not in links
                and not chunk.metadata.get("reviewed_proof")
                and signature in seen_hashes
            ):
                continue
            seen_hashes.add(signature)
            selected.extend(member.restore_applied_rerank_scores() for member in members)
            if cost > char_budget:
                selected[-1] = replace(selected[-1], content=selected[-1].content[:char_budget])
            char_budget -= cost

        return selected


def work_identity(chunk: ContextChunk) -> str:
    """Work identity does not assert independent authorship or create replacement edges."""
    return str(
        chunk.metadata.get("work_key")
        or chunk.metadata.get("source_work_key")
        or chunk.metadata.get("source_group_id")
        or chunk.document_id
    )


def reviewed_work_identities(chunks: Sequence[ContextChunk]) -> dict[uuid.UUID, str]:
    # Union identical document copies even when registered with different work keys.
    parents: dict[str, str] = {}
    copies: dict[str, str] = {}

    def root(identity: str) -> str:
        parents.setdefault(identity, identity)
        while parents[identity] != identity:
            parents[identity] = parents[parents[identity]]
            identity = parents[identity]
        return identity

    for chunk in chunks:
        identity = work_identity(chunk)
        root(identity)
        exact_copy = chunk.metadata.get("source_content_hash")
        if exact_copy:
            other = copies.setdefault(str(exact_copy), identity)
            left, right = sorted((root(identity), root(other)))
            parents[right] = left
    return {chunk.chunk_id: root(work_identity(chunk)) for chunk in chunks}


def reviewed_work_count(chunks: Sequence[ContextChunk]) -> int:
    return len(set(reviewed_work_identities(chunks).values()))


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


def historical_scope_requested(question: str, evidence_approach: str) -> bool:
    """Use the existing resolver for an explicit first-turn historical cutoff.

    A publication year in an ordinary factual question is not a source cutoff.
    The resolver, not this cue, validates the exact date or requests clarification.
    """
    if not re.search(r"\b(?:19|20)\d{2}\b|[\u09e7\u09e8][\u09e6-\u09ef]{3}", question):
        return False
    # Past tense in a supplied scenario is not an instruction to reconstruct
    # historical knowledge. Preserve explicit cutoff and historical-rule cues.
    return bool(re.search(r"\bas of\b|তারিখ পর্যন্ত|তৎকালীন", question, re.IGNORECASE)) or (
        evidence_approach == "authoritative"
        and bool(
            re.search(
                r"\b(historical|previous|formerly|applied|known (?:on|by)|published by)\b|"
                r"\b(?:what|which|when|how|who|where)\s+(?:was|were)\b|"
                r"^\s*(?:was|were)\b|পূর্বে|পূর্ববর্তী",
                question,
                re.IGNORECASE,
            )
        )
    )
