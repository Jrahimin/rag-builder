"""Shared knowledge-context selection used by chat and evaluation."""

from __future__ import annotations

import re
import uuid
from dataclasses import replace
from datetime import date
from typing import Any

from app.core.config import ChatConfig, EvidenceGateMode, RetrievalConfig
from app.modules.conversations.context_builder import ContextBuilder
from app.modules.conversations.current_authority import (
    annotate_authority_limitations,
    remove_superseded_provisions,
)
from app.modules.conversations.grounding_service import (
    EvidenceDecision,
    GroundingService,
    _evidence_unit,
    _SelectedSpan,
    governing_periods,
    is_strict_corroboration,
)
from app.modules.conversations.ports import ContextChunk, EvidenceUnit, PrecedingIdentityPort
from app.modules.conversations.schemas.message import InsufficientEvidenceReason
from app.modules.conversations.turn_resolution import RequestScope
from app.platform.providers.errors import ProviderError


async def assess_and_select_knowledge(
    *,
    grounding: GroundingService,
    context_builder: ContextBuilder,
    chat_config: ChatConfig,
    question: str,
    chunks: list[ContextChunk],
    rerank_status: str | None,
    retrieval_config: RetrievalConfig | None = None,
    expansion_records: list[dict[str, object]] | None = None,
    reference_date: date | None = None,
    direct_scope: RequestScope | None = None,
    neighbors: PrecedingIdentityPort | None = None,
    neighbor_filters: dict[str, Any] | None = None,
    snapshot: dict[str, Any] | None = None,
) -> tuple[EvidenceDecision, list[ContextChunk]]:
    """Assess retrieved candidates, then select context the same way chat does.

    One admission path runs on the full retrieved set: candidate-wise when a
    reranker applied, otherwise the no-reranker fallback. Budgeting may omit an
    admitted unit but must not truncate it.

    Authority redaction is applied *before* admission using ``expansion_records``
    from the top-level retrieval diagnostics.  A chunk whose superseded provision
    spans the entire content is simply absent from the candidate set. After
    budgeting, authority is checked again against the retained context: dropping
    a required modifier must not make the surviving base rule usable.

    After the first assessment, high-confidence reranker candidates that only
    narrowly miss corroboration may receive bounded passage scoring and a
    reassessment. Always-on retrieval passage scoring already fills those
    fields, so rescue is skipped for those candidates. Rescue is additive: a
    later pass cannot drop a candidate that already satisfied the strict path.

    Observe uses the same selected admitted units as enforce. When nothing is
    admitted, observe can use ranked candidates for relevance misses. Known
    unresolved authority remains attached to the selected passages as limitations.
    """
    # --- Phase 3: redact superseded provisions before admission ---
    authority_safe_chunks = remove_superseded_provisions(
        chunks, expansion_records, reference_date=reference_date
    )

    evidence = grounding.assess(question, authority_safe_chunks, rerank_status=rerank_status)
    rescued_chunks = authority_safe_chunks
    rescue_ids = (
        grounding.passage_rescue_chunk_ids(authority_safe_chunks, evidence.candidate_assessments)
        if evidence.grounding_path == "candidate_wise"
        else []
    )
    rescue_status = "not_needed"
    if rescue_ids:
        window_tokens = retrieval_config.passage_window_tokens if retrieval_config else 96
        overlap_tokens = retrieval_config.passage_overlap_tokens if retrieval_config else 24
        min_tokens = retrieval_config.passage_min_tokens if retrieval_config else 32
        rescued_chunks, rescue_status = await grounding.apply_passage_rescue(
            question,
            authority_safe_chunks,
            rescue_ids,
            window_tokens=window_tokens,
            overlap_tokens=overlap_tokens,
            min_tokens=min_tokens,
        )
        rescued_evidence = grounding.assess_candidate_wise(
            question,
            rescued_chunks,
            rerank_status=rerank_status,
        )
        evidence = grounding.merge_monotonic_admissions(
            evidence,
            rescued_evidence,
        )
    evidence = replace(
        evidence,
        passage_rescue_status=rescue_status,
        passage_rescue_candidate_count=len(rescue_ids),
    )

    ordered_units = _monotonic_context_order(list(evidence.admitted_units))
    if direct_scope is not None and ordered_units:
        ordered_units = await _coherent_units(
            ordered_units,
            authority_safe_chunks,
            direct_scope,
            neighbors,
            chat_config.context_char_budget,
            neighbor_filters or {},
            snapshot or {},
        )
        ordered_units = context_builder.distinct_passages(ordered_units)
    records = expansion_records or []
    knowledge_selected = annotate_authority_limitations(
        context_builder.select(ordered_units),
        records,
        reference_date=reference_date,
    )
    if knowledge_selected:
        # Authority limitations travel with each selected passage, independently of
        # unrelated resolved sources. The verifier sees the same qualified evidence.
        return _align_winner_to_selected(evidence, knowledge_selected), knowledge_selected
    if chat_config.evidence_gate_mode is EvidenceGateMode.OBSERVE:
        ranked_selected = context_builder.select(rescued_chunks)
        evidence = replace(evidence, observe_context="ranked_candidates")
        if ranked_selected:
            evidence = _align_winner_to_selected(
                evidence,
                ranked_selected,
                admitted=False,
            )
        return evidence, ranked_selected
    if evidence.admitted_units and not knowledge_selected:
        evidence = replace(
            evidence,
            sufficient=False,
            reason=InsufficientEvidenceReason.CONTEXT_SELECTION_EMPTY,
        )
    return evidence, knowledge_selected


async def _coherent_units(
    units: list[EvidenceUnit],
    sources: list[ContextChunk],
    scope: RequestScope,
    neighbors: PrecedingIdentityPort | None,
    budget: int,
    filters: dict[str, Any],
    snapshot: dict[str, Any],
) -> list[EvidenceUnit]:
    """Preserve the enclosing indexed passage, without borrowing another source's scope."""
    originals = {c.chunk_id: c for c in sources}
    targets = {(p.start_year, p.end_year) for p in scope.requested_periods}
    expanded = []
    for unit in units:
        source = originals[unit.chunk_id]
        if (
            unit.content != source.content
            and len(source.content) <= budget
            and (
                "|" in source.content
                or source.metadata.get("table_id")
                or source.metadata.get("proof_unit_chunk_ids")
                or unit.span_derivation == "match_local_sentence_v1"
            )
        ):
            unit = _evidence_unit(
                source,
                _SelectedSpan(
                    source.content, 0, len(source.content), "complete_chunk", None, False
                ),
                query_variant_id=unit.query_variant_id,
                corroboration_method=unit.corroboration_method,
            )
        expanded.append(unit)
    # A structural lookup is exact, not ranked. Do not bypass metadata filters,
    # version boundaries or the authority checks on the initial selection.
    # A proviso can continue a preserved table without repeating its heading, whether
    # or not the question names a period. Require a literal connective and the same page,
    # revision and indexed adjacency.
    provisos = {
        u.chunk_id
        for u in expanded
        if re.match(r"^\s*(?:provided(?: further)? that\b|তবে\s+শর্ত\s+থাকে\s+যে)", u.content, re.I)
        and u.page_number is not None
        and u.metadata.get("source_revision_id")
    }
    orphan_ids = [
        u.chunk_id
        for u in expanded
        if (
            u.chunk_id in provisos
            or (targets and "|" in u.content and not governing_periods(u.content.partition("|")[0]))
        )
        and not u.metadata.get("proof_unit_chunk_ids")
    ]
    preceding: dict[uuid.UUID, ContextChunk] = {}
    indexed = {(u.document_id, u.chunk_index): u for u in expanded} if orphan_ids else {}
    for unit in expanded:
        if unit.chunk_id in orphan_ids and (
            previous_unit := indexed.get((unit.document_id, unit.chunk_index - 1))
        ):
            preceding[unit.chunk_id] = previous_unit
    orphan_ids = [key for key in orphan_ids if key not in preceding]
    if orphan_ids and neighbors is not None and scope.index_build_id:
        try:
            ids = await neighbors.preceding_indexed_ids(
                orphan_ids, index_build_id=str(scope.index_build_id)
            )
            if ids:
                recalled = await neighbors.retrieve_exact(
                    chunk_ids=list(dict.fromkeys(ids.values())), **filters
                )
                if all(
                    recalled.diagnostics.get(key) == snapshot.get(key)
                    for key in (
                        "index_build_id",
                        "source_metadata_generation",
                        "configuration_hash",
                        "reference_date",
                    )
                ):
                    safe = remove_superseded_provisions(
                        recalled.chunks, snapshot.get("modifies_expansion_records") or []
                    )
                    by_id = {c.chunk_id: c for c in safe}
                    preceding.update(
                        {key: by_id[value] for key, value in ids.items() if value in by_id}
                    )
        except (ProviderError, TimeoutError):
            pass  # The optional heading cannot invalidate a separate admitted answer.
    priority: list[EvidenceUnit] = []
    others: list[EvidenceUnit] = []
    seen: set[tuple[int, int]] = set()
    for unit in expanded:
        body = unit.content
        previous = preceding.get(unit.chunk_id)
        # Require literal continuity across the boundary. Proximity alone
        # cannot identify a governing heading.
        prefix = body.partition("|")[0].splitlines()[:-1]
        overlap = "\n".join(prefix).strip()
        if (
            previous
            and (
                (overlap and previous.content.rstrip().endswith(overlap))
                or (
                    unit.chunk_id in provisos
                    and previous.page_number == unit.page_number
                    and previous.metadata.get("table_context_status") == "preserved"
                    and "|" in previous.content
                )
            )
            and previous.project_id == unit.project_id
            and previous.document_id == unit.document_id
            and previous.chunk_index + 1 == unit.chunk_index
            and previous.metadata.get("source_revision_id")
            == unit.metadata.get("source_revision_id")
            and previous.metadata.get("authority_status") != "unresolved"
            and previous.metadata.get("source_policy_applicable") is not False
        ):
            periods = governing_periods(previous.content)
            if targets and periods and periods.isdisjoint(targets):
                continue
            if periods & targets or (not targets and unit.chunk_id in provisos):
                heading = _evidence_unit(
                    previous,
                    _SelectedSpan(
                        previous.content, 0, len(previous.content), "complete_chunk", None, False
                    ),
                    query_variant_id=unit.query_variant_id,
                    corroboration_method="structural_continuation",
                )
                unit = replace(
                    unit,
                    metadata={**unit.metadata, "proof_unit_chunk_ids": [str(previous.chunk_id)]},
                )
                # With no period to rank by, the pair keeps the proviso's place.
                (priority if targets else others).extend([heading, unit])
                seen.update(periods)
                continue
        covered = governing_periods(body.partition("|")[0]) & targets
        if covered - seen and ("|" in body or unit.metadata.get("table_id")):
            priority.append(unit)
            seen.update(covered)
        else:
            others.append(unit)
    # Do not include the same heading twice when it was independently admitted.
    return list({u.chunk_id: u for u in [*priority, *others]}.values())


def select_exact_recalled_knowledge(
    *,
    context_builder: ContextBuilder,
    chunks: list[ContextChunk],
    expansion_records: list[dict[str, object]] | None = None,
    reference_date: date | None = None,
) -> list[ContextChunk]:
    """Select the previous answer's recalled passages without reapplying query admission.

    Presentation-only follow-ups can use the active passages behind the prior
    answer even when the new formatting request is lexically unrelated to those
    passages. Authority redaction still runs before budgeting, and a passage with
    unresolved authority keeps its stated limitation.
    """
    records = expansion_records or []
    authority_safe = remove_superseded_provisions(chunks, records, reference_date=reference_date)
    return annotate_authority_limitations(
        context_builder.select(authority_safe),
        records,
        reference_date=reference_date,
    )


def _monotonic_context_order(units: list[EvidenceUnit]) -> list[EvidenceUnit]:
    """Prefer strict admissions so balanced-only extras cannot crowd them out."""
    strict = [unit for unit in units if is_strict_corroboration(unit.corroboration_method)]
    additive = [unit for unit in units if not is_strict_corroboration(unit.corroboration_method)]
    return strict + additive


def _align_winner_to_selected(
    evidence: EvidenceDecision,
    selected: list[ContextChunk],
    *,
    admitted: bool = True,
) -> EvidenceDecision:
    winner = selected[0]
    matching = next(
        (item for item in evidence.candidate_assessments if item.chunk_id == winner.chunk_id),
        None,
    )
    unit = next(
        (item for item in evidence.admitted_units if item.chunk_id == winner.chunk_id),
        None,
    )
    best_score = evidence.best_score
    if matching is not None:
        best_score = (
            matching.reranker_score
            if matching.reranker_score is not None
            else matching.original_semantic_score
        )
    return replace(
        evidence,
        sufficient=True if admitted else evidence.sufficient,
        reason=None if admitted else evidence.reason,
        winning_chunk_id=winner.chunk_id,
        best_score=best_score,
        query_token_coverage=(
            max(
                [
                    matching.original_lexical_coverage,
                    *matching.translated_lexical_coverage.values(),
                ]
            )
            if matching is not None
            else evidence.query_token_coverage
        ),
        lexically_corroborated=(
            matching.corroboration_method in {"original_lexical", "translated_lexical"}
            if matching is not None
            else evidence.lexically_corroborated
        ),
        evidence_char_start=(
            unit.evidence_char_start if unit is not None else evidence.evidence_char_start
        ),
        evidence_char_end=(
            unit.evidence_char_end if unit is not None else evidence.evidence_char_end
        ),
        winning_semantic_score=(
            matching.original_semantic_score
            if matching is not None
            else evidence.winning_semantic_score
        ),
        winning_rank_score=(unit.rank_score if unit is not None else winner.rank_score),
    )
