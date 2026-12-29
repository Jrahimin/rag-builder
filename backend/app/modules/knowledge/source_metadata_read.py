"""Public read-only source metadata contract implemented by Knowledge."""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import String, Uuid, and_, any_, case, cast, exists, func, literal, or_, select
from sqlalchemy.dialects.postgresql import ARRAY, JSONPATH
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import FromClause

from app.core.exceptions import BadRequestError, NotFoundError
from app.models.chunk_keyword_index import ChunkKeywordIndex
from app.models.document import Document
from app.models.document_chunk import DocumentChunk
from app.models.index_scope_review import IndexScopeReview
from app.models.project import Project
from app.models.source_metadata import (
    SourceActivationEvent,
    SourceLifecycleStatus,
    SourceMetadataRevision,
    SourceRelationshipType,
    SourceRevisionRelationship,
)
from app.platform.domain.request_scope import request_scope_hash


@dataclass(frozen=True, slots=True)
class KnowledgeSourceMetadataScope:
    """Knowledge-owned canonical SQL scope plus immutable capture facts."""

    selectable: FromClause
    generation: int
    reference_date: date
    explicit_as_of: datetime | None
    exclusion_counts: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class KnowledgeIncomingModifier:
    """Knowledge-owned governance decision for one incoming MODIFIES edge."""

    relationship_id: uuid.UUID
    base_revision_id: uuid.UUID
    base_document_id: uuid.UUID
    modifier_revision_id: uuid.UUID
    modifier_document_id: uuid.UUID
    modifier_effective_from: str | None
    modifier_effective_to: str | None
    modifier_published_date: str | None
    modifier_revision_number: int | None
    base_effective_from: str | None
    base_effective_to: str | None
    outcome: str
    target_provisions: tuple[str, ...] = ()
    provision_effect: str = "unknown"
    replacement_scope_verified: bool = False
    supporting_spans: tuple[dict[str, Any], ...] = ()
    scope_hash: str | None = None
    applicable: bool | None = None


class KnowledgeSourceMetadataReader:
    """Capture source state and build the one selectable used by all retrieval paths."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def capture(
        self,
        *,
        project_id: uuid.UUID,
        generation: int | None,
        as_of: datetime | None,
        enforce: bool,
        period_lookup: bool = False,
        request_scope: dict[str, Any] | None = None,
    ) -> KnowledgeSourceMetadataScope:
        current_generation = await self._session.scalar(
            select(Project.source_metadata_generation).where(
                Project.id == project_id,
                Project.deleted_at.is_(None),
            )
        )
        if current_generation is None:
            raise NotFoundError(message="Project not found.", code="project_not_found")
        resolved_generation = current_generation if generation is None else generation
        if resolved_generation < 0 or resolved_generation > current_generation:
            raise BadRequestError(
                message="The source metadata generation is outside the Project history.",
                code="source_generation_invalid",
            )

        resolved_as_of = as_of
        if resolved_as_of is None and (request_scope or {}).get("temporal_basis") == "known_at":
            cutoff = (request_scope or {}).get("exact_as_of")
            if cutoff:
                resolved_as_of = datetime.fromisoformat(str(cutoff).replace("Z", "+00:00"))
        reference_date = (
            resolved_as_of.date() if resolved_as_of is not None else datetime.now(UTC).date()
        )
        base = _canonical_source_scope(
            project_id=project_id,
            generation=resolved_generation,
            reference_date=reference_date,
            historical=resolved_as_of is not None,
            period_lookup=period_lookup,
            request_scope=request_scope,
        )
        decisions = (
            await self._session.execute(
                select(
                    base.c.source_document_id,
                    base.c.source_policy_applicable,
                    base.c.source_policy_exclusion_reason,
                )
            )
        ).all()
        exclusion_counts = dict(
            Counter(
                str(row.source_policy_exclusion_reason or "not_applicable")
                for row in decisions
                if row.source_policy_applicable is False
            )
        )
        selectable = (
            _decided_source_scope(
                [row.source_document_id for row in decisions if row.source_policy_applicable],
                project_id=project_id,
                generation=resolved_generation,
                reference_date=reference_date,
                historical=resolved_as_of is not None,
            )
            if enforce
            else base
        )
        return KnowledgeSourceMetadataScope(
            selectable=selectable,
            generation=resolved_generation,
            reference_date=reference_date,
            explicit_as_of=resolved_as_of,
            exclusion_counts=exclusion_counts,
        )

    async def incoming_modifiers(
        self,
        *,
        project_id: uuid.UUID,
        base_revision_ids: tuple[uuid.UUID, ...],
        generation: int,
        as_of: datetime | None,
        index_build_id: uuid.UUID,
        request_scope: dict[str, Any] | None = None,
    ) -> list[KnowledgeIncomingModifier]:
        """Resolve depth-one incoming MODIFIES edges under one captured snapshot."""
        if not base_revision_ids:
            return []
        modifier = aliased(SourceMetadataRevision, name="modifier_revision")
        base = aliased(SourceMetadataRevision, name="base_revision")
        declared_base = aliased(SourceMetadataRevision, name="declared_base_revision")
        edge_rows = (
            await self._session.execute(
                select(
                    SourceRevisionRelationship.id.label("relationship_id"),
                    SourceRevisionRelationship.target_provisions.label("target_provisions"),
                    SourceRevisionRelationship.provision_effect,
                    SourceRevisionRelationship.replacement_scope_verified,
                    SourceRevisionRelationship.supporting_spans,
                    SourceRevisionRelationship.project_id.label("relationship_project_id"),
                    SourceRevisionRelationship.source_revision_id.label("modifier_revision_id"),
                    base.id.label("base_revision_id"),
                    modifier.project_id.label("modifier_project_id"),
                    modifier.document_id.label("modifier_document_id"),
                    modifier.source_group_id.label("modifier_source_group_id"),
                    modifier.revision_number.label("modifier_revision_number"),
                    modifier.revision_label.label("modifier_revision_label"),
                    modifier.title.label("modifier_title"),
                    modifier.published_date.label("modifier_published_date"),
                    modifier.effective_from.label("modifier_effective_from"),
                    modifier.effective_to.label("modifier_effective_to"),
                    modifier.lifecycle_status.label("modifier_lifecycle_status"),
                    base.project_id.label("base_project_id"),
                    base.document_id.label("base_document_id"),
                    base.effective_from.label("base_effective_from"),
                    base.effective_to.label("base_effective_to"),
                )
                .join(modifier, modifier.id == SourceRevisionRelationship.source_revision_id)
                .join(
                    declared_base, declared_base.id == SourceRevisionRelationship.target_revision_id
                )
                # A metadata-only correction must not disconnect incoming amendments.
                # Do not transfer edges to a different document, source group or content.
                .join(
                    base,
                    and_(
                        base.document_id == declared_base.document_id,
                        base.project_id == declared_base.project_id,
                        base.source_group_id == declared_base.source_group_id,
                        base.content_hash == declared_base.content_hash,
                    ),
                )
                .where(
                    SourceRevisionRelationship.relationship_type == SourceRelationshipType.MODIFIES,
                    base.id.in_(base_revision_ids),
                )
            )
        ).all()
        if not edge_rows:
            return []

        modifier_document_ids = tuple(
            {row.modifier_document_id for row in edge_rows if row.modifier_document_id is not None}
        )
        reference_date = (as_of or datetime.now(UTC)).date()
        indexed_rows = await self._session.execute(
            select(ChunkKeywordIndex.document_id)
            .where(
                ChunkKeywordIndex.project_id == project_id,
                ChunkKeywordIndex.index_build_id == index_build_id,
                ChunkKeywordIndex.document_id.in_(modifier_document_ids),
            )
            .distinct()
        )
        indexed_documents = set(indexed_rows.scalars().all())

        canonical = _canonical_source_scope(
            project_id=project_id,
            generation=generation,
            reference_date=reference_date,
            historical=as_of is not None,
            request_scope={**(request_scope or {}), "index_build_id": str(index_build_id)},
        )
        canonical_rows = (
            await self._session.execute(
                select(
                    canonical.c.source_document_id,
                    canonical.c.source_revision_id,
                    canonical.c.source_policy_applicable,
                )
            )
        ).all()
        active_revision_by_document = {
            row.source_document_id: row.source_revision_id for row in canonical_rows
        }
        applicable_ids = {
            row.source_revision_id for row in canonical_rows if row.source_policy_applicable
        }
        records: list[KnowledgeIncomingModifier] = []
        for row in edge_rows:
            selected_revision = active_revision_by_document.get(row.modifier_document_id)
            outcome = _modifier_outcome(
                row,
                project_id=project_id,
                selected_revision=selected_revision,
                indexed=row.modifier_document_id in indexed_documents,
                reference_date=reference_date,
                period_lookup=True,  # Eligibility comes from the canonical scope below.
            )
            if outcome == "expanded" and row.modifier_revision_id not in applicable_ids:
                outcome = "outside_as_of"
            records.append(
                KnowledgeIncomingModifier(
                    relationship_id=row.relationship_id,
                    base_revision_id=row.base_revision_id,
                    base_document_id=row.base_document_id,
                    modifier_revision_id=row.modifier_revision_id,
                    modifier_document_id=row.modifier_document_id,
                    modifier_effective_from=_isoformat(row.modifier_effective_from),
                    modifier_effective_to=_isoformat(row.modifier_effective_to),
                    modifier_published_date=_isoformat(row.modifier_published_date),
                    modifier_revision_number=row.modifier_revision_number,
                    base_effective_from=_isoformat(row.base_effective_from),
                    base_effective_to=_isoformat(row.base_effective_to),
                    outcome=outcome,
                    target_provisions=tuple(row.target_provisions or ()),
                    provision_effect=row.provision_effect,
                    replacement_scope_verified=row.replacement_scope_verified,
                    supporting_spans=tuple(row.supporting_spans or ()),
                    scope_hash=request_scope_hash(request_scope or {}),
                    applicable=row.modifier_revision_id in applicable_ids,
                )
            )
        return records


def _isoformat(value: object) -> str | None:
    return value.isoformat() if hasattr(value, "isoformat") else None


def _modifier_outcome(
    row: Any,
    *,
    project_id: uuid.UUID,
    selected_revision: uuid.UUID | None,
    indexed: bool,
    reference_date: date,
    period_lookup: bool = False,
) -> str:
    """Return the single fail-closed governance outcome for an incoming edge."""
    if not (
        row.relationship_project_id == project_id
        and row.modifier_project_id == project_id
        and row.base_project_id == project_id
    ):
        return "cross_project_or_generation"
    # Old revisions may have incomplete metadata precisely because a correction
    # fixed it. They must not poison the currently selected modifier's authority.
    if selected_revision is not None and selected_revision != row.modifier_revision_id:
        return "stale_or_replaced_revision"
    required_metadata = (
        row.modifier_document_id,
        row.modifier_source_group_id,
        row.modifier_revision_number,
        str(row.modifier_revision_label or "").strip(),
        str(row.modifier_title or "").strip(),
        row.modifier_lifecycle_status,
        row.modifier_effective_from,
    )
    if not all(required_metadata):
        return "ungoverned_or_incomplete_metadata"
    if row.modifier_lifecycle_status != SourceLifecycleStatus.ACTIVE:
        return "inactive"
    effective_from = row.modifier_effective_from
    effective_to = row.modifier_effective_to
    if not period_lookup and (
        effective_from > reference_date
        or (effective_to is not None and effective_to < reference_date)
    ):
        return "outside_as_of"
    if selected_revision is None:
        return "ungoverned_or_incomplete_metadata"
    if selected_revision != row.modifier_revision_id:
        return "stale_or_replaced_revision"
    if not indexed:
        return "not_in_active_index"
    return "expanded"


def _decided_source_scope(
    applicable_document_ids: list[uuid.UUID],
    *,
    project_id: uuid.UUID,
    generation: int,
    reference_date: date,
    historical: bool,
) -> FromClause:
    """Source facts for documents already decided to apply.

    Every search joins this. Deciding again there would reread each passage of the
    build whenever the question names a period.
    """
    facts = _canonical_source_scope(
        project_id=project_id,
        generation=generation,
        reference_date=reference_date,
        historical=historical,
    )
    decided = ("source_policy_applicable", "source_policy_exclusion_reason")
    return (
        select(
            *(column for column in facts.c if column.key not in decided),
            literal(True).label("source_policy_applicable"),
            literal(None, String).label("source_policy_exclusion_reason"),
        )
        .where(facts.c.source_document_id == any_(literal(applicable_document_ids, ARRAY(Uuid))))
        .cte("canonical_source_scope_enforced")
        .prefix_with("MATERIALIZED")
    )


def _canonical_source_scope(
    *,
    project_id: uuid.UUID,
    generation: int,
    reference_date: date,
    historical: bool,
    period_lookup: bool = False,
    request_scope: dict[str, Any] | None = None,
) -> FromClause:
    governed_documents = (
        select(SourceActivationEvent.document_id)
        .join(
            SourceMetadataRevision,
            and_(
                SourceMetadataRevision.id == SourceActivationEvent.source_revision_id,
                SourceMetadataRevision.project_id == project_id,
            ),
        )
        .where(
            SourceActivationEvent.project_id == project_id,
            SourceActivationEvent.generation <= generation,
            SourceMetadataRevision.lifecycle_status != SourceLifecycleStatus.UNSPECIFIED,
        )
        .distinct()
        .cte("governed_source_documents")
    )
    activation_candidates = (
        select(
            SourceActivationEvent.document_id.label("document_id"),
            SourceActivationEvent.source_revision_id.label("source_revision_id"),
            SourceMetadataRevision.source_group_id,
            SourceMetadataRevision.title,
            SourceMetadataRevision.source_type,
            SourceMetadataRevision.work_key,
            SourceMetadataRevision.edition_key,
            SourceActivationEvent.generation.label("activation_generation"),
            SourceActivationEvent.created_at.label("activation_created_at"),
            SourceActivationEvent.id.label("activation_id"),
            SourceMetadataRevision.content_hash,
            SourceMetadataRevision.revision_number,
            SourceMetadataRevision.revision_label,
            SourceMetadataRevision.published_date,
            SourceMetadataRevision.effective_from,
            SourceMetadataRevision.effective_to,
            SourceMetadataRevision.lifecycle_status,
            SourceMetadataRevision.source_role,
            func.row_number()
            .over(
                partition_by=SourceActivationEvent.document_id,
                order_by=(
                    SourceActivationEvent.generation.desc(),
                    SourceActivationEvent.created_at.desc(),
                    SourceActivationEvent.id.desc(),
                ),
            )
            .label("position"),
            func.row_number()
            .over(
                partition_by=(
                    SourceActivationEvent.document_id,
                    SourceMetadataRevision.source_group_id,
                    SourceMetadataRevision.edition_key,
                ),
                order_by=(
                    SourceActivationEvent.generation.desc(),
                    SourceActivationEvent.created_at.desc(),
                    SourceActivationEvent.id.desc(),
                ),
            )
            .label("edition_position"),
        )
        .where(
            SourceActivationEvent.project_id == project_id,
            SourceActivationEvent.generation <= generation,
        )
        .join(
            SourceMetadataRevision,
            and_(
                SourceMetadataRevision.id == SourceActivationEvent.source_revision_id,
                SourceMetadataRevision.project_id == project_id,
            ),
        )
    )
    # Correct each explicitly declared edition before choosing its legal interval.
    # Null legacy identity remains latest-only; dates/labels never invent editions.
    ranked_activations = activation_candidates.cte("ranked_source_activations")
    if historical:
        latest = ranked_activations.alias("latest_declared_edition")
        has_declared_current_edition = exists(
            select(literal(1)).where(
                latest.c.document_id == ranked_activations.c.document_id,
                latest.c.position == 1,
                latest.c.edition_key.is_not(None),
            )
        )
        corrected = (
            select(*ranked_activations.c)
            .where(
                ranked_activations.c.edition_position == 1,
                or_(
                    and_(
                        ranked_activations.c.edition_key.is_not(None), has_declared_current_edition
                    ),
                    ranked_activations.c.position == 1,
                ),
            )
            .cte("corrected_source_editions")
        )
        eligible_edition = and_(
            corrected.c.lifecycle_status.in_(
                [SourceLifecycleStatus.ACTIVE, SourceLifecycleStatus.RETIRED]
            ),
            or_(corrected.c.effective_from.is_(None), corrected.c.effective_from <= reference_date),
            or_(corrected.c.effective_to.is_(None), corrected.c.effective_to >= reference_date),
        )
        selected = select(
            *corrected.c,
            func.row_number()
            .over(
                partition_by=corrected.c.document_id,
                order_by=(
                    case((eligible_edition, 0), else_=1),
                    corrected.c.activation_generation.desc(),
                    corrected.c.activation_created_at.desc(),
                    corrected.c.activation_id.desc(),
                ),
            )
            .label("historical_position"),
        ).cte("historical_source_editions")
        selection = selected.c.historical_position == 1
        ranked_activations = selected
    else:
        selection = ranked_activations.c.position == 1
    state = (
        select(
            ranked_activations.c.document_id,
            ranked_activations.c.source_revision_id,
            ranked_activations.c.source_group_id,
            ranked_activations.c.title,
            ranked_activations.c.source_type,
            ranked_activations.c.work_key,
            ranked_activations.c.edition_key,
            ranked_activations.c.content_hash,
            ranked_activations.c.revision_number,
            ranked_activations.c.revision_label,
            ranked_activations.c.published_date,
            ranked_activations.c.effective_from,
            ranked_activations.c.effective_to,
            ranked_activations.c.lifecycle_status,
            ranked_activations.c.source_role,
        )
        .where(selection)
        .cte("active_source_state")
    )
    outgoing_relationships = (
        select(
            SourceRevisionRelationship.source_revision_id,
            func.jsonb_agg(
                func.jsonb_build_object(
                    "id",
                    SourceRevisionRelationship.id,
                    "relationship_type",
                    SourceRevisionRelationship.relationship_type,
                    "source_revision_id",
                    SourceRevisionRelationship.source_revision_id,
                    "target_revision_id",
                    SourceRevisionRelationship.target_revision_id,
                    "target_provisions",
                    SourceRevisionRelationship.target_provisions,
                    "provision_effect",
                    SourceRevisionRelationship.provision_effect,
                    "replacement_scope_verified",
                    SourceRevisionRelationship.replacement_scope_verified,
                    "supporting_spans",
                    SourceRevisionRelationship.supporting_spans,
                    "review_provenance",
                    SourceRevisionRelationship.review_provenance,
                    "direction",
                    literal("outgoing"),
                )
            ).label("relationships"),
        )
        .where(SourceRevisionRelationship.project_id == project_id)
        .group_by(SourceRevisionRelationship.source_revision_id)
        .cte("outgoing_source_relationships")
    )
    target_revision = aliased(SourceMetadataRevision)
    incoming_relationships = (
        select(
            target_revision.source_group_id,
            func.jsonb_agg(
                func.jsonb_build_object(
                    "id",
                    SourceRevisionRelationship.id,
                    "relationship_type",
                    SourceRevisionRelationship.relationship_type,
                    "source_revision_id",
                    SourceRevisionRelationship.source_revision_id,
                    "target_revision_id",
                    SourceRevisionRelationship.target_revision_id,
                    "target_provisions",
                    SourceRevisionRelationship.target_provisions,
                    "provision_effect",
                    SourceRevisionRelationship.provision_effect,
                    "replacement_scope_verified",
                    SourceRevisionRelationship.replacement_scope_verified,
                    "supporting_spans",
                    SourceRevisionRelationship.supporting_spans,
                    "review_provenance",
                    SourceRevisionRelationship.review_provenance,
                    "direction",
                    literal("incoming"),
                )
            ).label("relationships"),
        )
        .join(
            target_revision,
            and_(
                target_revision.id == SourceRevisionRelationship.target_revision_id,
                target_revision.project_id == project_id,
            ),
        )
        .where(SourceRevisionRelationship.project_id == project_id)
        .group_by(target_revision.source_group_id)
        .cte("incoming_source_relationships")
    )
    relationships = func.coalesce(
        outgoing_relationships.c.relationships, func.jsonb_build_array()
    ).op("||")(func.coalesce(incoming_relationships.c.relationships, func.jsonb_build_array()))

    interval_applies = and_(
        or_(state.c.effective_from.is_(None), state.c.effective_from <= reference_date),
        or_(state.c.effective_to.is_(None), state.c.effective_to >= reference_date),
    )
    scope = request_scope or {}
    requested = scope.get("requested_periods", [])
    replacement_interval_applies = interval_applies
    availability: ColumnElement[bool] = literal(True)
    if scope.get("temporal_basis") == "known_at" and scope.get("exact_as_of"):
        cutoff_date = datetime.fromisoformat(
            str(scope["exact_as_of"]).replace("Z", "+00:00")
        ).date()
        availability = (
            state.c.published_date <= cutoff_date
            if scope.get("known_at_inclusive", True)
            else state.c.published_date < cutoff_date
        )
    if requested and (not historical or scope.get("temporal_basis") == "known_at"):
        # Calendar intervals are coarse recall only for legal AY/FY. When a
        # source attests typed legal periods, those facts take precedence over
        # the calendar publication/effective interval. No AY date is invented.
        overlaps = [
            and_(
                or_(
                    state.c.effective_from.is_(None),
                    func.extract("year", state.c.effective_from) <= period["end_year"],
                ),
                or_(
                    state.c.effective_to.is_(None),
                    func.extract("year", state.c.effective_to) >= period["start_year"],
                ),
            )
            for period in requested
        ]
        period_interval = or_(*overlaps)
        replacement_interval_applies = and_(*overlaps)
        pinned_build = scope.get("index_build_id")
        if pinned_build:
            reviewed_envelope = (
                select(IndexScopeReview.envelope)
                .where(
                    IndexScopeReview.project_id == project_id,
                    IndexScopeReview.build_id == uuid.UUID(str(pinned_build)),
                    IndexScopeReview.chunk_id == DocumentChunk.id,
                    IndexScopeReview.source_generation == generation,
                )
                .correlate(DocumentChunk)
                .scalar_subquery()
            )
            envelope = func.coalesce(reviewed_envelope, DocumentChunk.chunk_metadata)
            facts = envelope["scope_facts"]
            # Mentions and legacy facts are recall hints, never exhaustive scope.
            governing = (
                '@.version == "scope.v2" && @.kind == "period" && '
                '@.scope == "governing" && @.locality == "document" && '
                '@.effect == "operative" && @.exhaustive == true && '
                '@.status == "reviewed" && '
                '(@.legal_kind == "assessment" || @.legal_kind == "fiscal" || '
                '@.legal_kind == "calendar") && '
                "exists(@.review_provenance.reviewer) && "
                "exists(@.review_provenance.evidence_hash) && "
                "exists(@.review_provenance.reason) && "
                '@.source_span.provenance == "exact_source_span"'
            )
            matches = [
                facts.op("@?")(
                    cast(
                        "$[*] ? ("
                        + governing
                        + ' && @.legal_kind == "'
                        + str(period["kind"])
                        + '" && ((@.start_year == '
                        + str(int(period["start_year"]))
                        + " && @.end_year == "
                        + str(int(period["end_year"]))
                        + ') || (@.period_mode == "range" && @.start_year <= '
                        + str(int(period["start_year"]))
                        + " && @.end_year >= "
                        + str(int(period["end_year"]))
                        + "))"
                        + ")",
                        JSONPATH,
                    )
                )
                for period in requested
            ]

            def period_documents(predicate: ColumnElement[bool]) -> FromClause:
                return (
                    select(DocumentChunk.document_id)
                    .join(
                        ChunkKeywordIndex,
                        and_(
                            ChunkKeywordIndex.chunk_id == DocumentChunk.id,
                            ChunkKeywordIndex.project_id == project_id,
                            ChunkKeywordIndex.index_build_id == uuid.UUID(str(pinned_build)),
                        ),
                    )
                    .where(
                        DocumentChunk.project_id == project_id,
                        predicate,
                        func.valid_source_scope_envelope(envelope, DocumentChunk.content),
                    )
                    .distinct()
                    .cte()
                )

            # Inventory presence is independent of the request's legal kind.
            # A reviewed exhaustive FY-only scope is affirmative AY incompatibility;
            # missing/malformed/local/unreviewed facts are still unknown.
            inventory_documents = period_documents(
                facts.op("@?")(cast("$[*] ? (" + governing + ")", JSONPATH))
            )
            matching_documents = period_documents(or_(*matches))
            per_period_documents = [period_documents(match) for match in matches]
            replacing_documents = (
                select(per_period_documents[0].c.document_id)
                .where(
                    *[
                        per_period_documents[0].c.document_id.in_(select(period_set.c.document_id))
                        for period_set in per_period_documents[1:]
                    ]
                )
                .cte()
            )
            replacement_interval_applies = or_(
                state.c.document_id.in_(select(replacing_documents.c.document_id)),
                and_(
                    ~state.c.document_id.in_(select(inventory_documents.c.document_id)),
                    replacement_interval_applies,
                ),
            )
            period_interval = or_(
                state.c.document_id.in_(select(matching_documents.c.document_id)),
                ~state.c.document_id.in_(select(inventory_documents.c.document_id)),
            )
        interval_applies = period_interval
    replaced_revision = aliased(SourceMetadataRevision)
    replacing_document = aliased(Document)
    applicable_replacements = (
        select(
            replaced_revision.document_id.label("target_document_id"),
            replaced_revision.source_group_id.label("target_group_id"),
            replaced_revision.content_hash.label("target_content_hash"),
            state.c.document_id.label("replacing_document_id"),
        )
        .select_from(SourceRevisionRelationship)
        .join(
            state,
            state.c.source_revision_id == SourceRevisionRelationship.source_revision_id,
        )
        .join(
            replaced_revision, replaced_revision.id == SourceRevisionRelationship.target_revision_id
        )
        .join(replacing_document, replacing_document.id == state.c.document_id)
        .where(
            SourceRevisionRelationship.project_id == project_id,
            replaced_revision.project_id == project_id,
            replacing_document.deleted_at.is_(None),
            SourceRevisionRelationship.relationship_type == SourceRelationshipType.REPLACES,
            state.c.lifecycle_status == SourceLifecycleStatus.ACTIVE,
            replacement_interval_applies,
            availability,
        )
        .cte("applicable_source_replacements")
    )
    has_replacement = exists(
        select(literal(1)).where(
            applicable_replacements.c.target_document_id == state.c.document_id,
            applicable_replacements.c.target_group_id == state.c.source_group_id,
            applicable_replacements.c.target_content_hash == state.c.content_hash,
            # A metadata revision replacing an earlier revision of the same file
            # must not suppress its own current content.
            applicable_replacements.c.replacing_document_id != state.c.document_id,
        )
    )

    # A governed document can have no candidate state for a historical date (for
    # example, its first active revision starts in the future).  The outer join
    # below must not turn that absence into legacy/neutral applicability.
    document_has_governed_revision = exists(
        select(literal(1)).where(governed_documents.c.document_id == Document.id)
    )
    neutral = or_(
        state.c.lifecycle_status == SourceLifecycleStatus.UNSPECIFIED,
        and_(
            state.c.source_revision_id.is_(None),
            ~document_has_governed_revision,
        ),
    )
    not_draft = state.c.lifecycle_status != SourceLifecycleStatus.DRAFT
    applicable: ColumnElement[bool]
    if historical:
        applicable = func.coalesce(
            or_(
                neutral,
                and_(
                    not_draft,
                    state.c.lifecycle_status.in_(
                        [SourceLifecycleStatus.ACTIVE, SourceLifecycleStatus.RETIRED]
                    ),
                    interval_applies,
                ),
            ),
            literal(False),
        )
    else:
        applicable = func.coalesce(
            or_(
                neutral,
                and_(state.c.lifecycle_status == SourceLifecycleStatus.ACTIVE, interval_applies),
                and_(
                    state.c.lifecycle_status == SourceLifecycleStatus.RETIRED,
                    interval_applies,
                    ~has_replacement,
                ),
            ),
            literal(False),
        )

    # Complete replacements govern even when the old file was left active.
    # Otherwise relevance ranking could choose the obsolete edition. The same
    # date-scoped rule applies to an explicit historical assessment date.
    applicable = and_(applicable, ~has_replacement)
    if requested and (not historical or scope.get("temporal_basis") == "known_at"):
        applicable = and_(
            or_(
                neutral,
                and_(
                    state.c.lifecycle_status.in_(
                        [SourceLifecycleStatus.ACTIVE, SourceLifecycleStatus.RETIRED]
                    ),
                    interval_applies,
                ),
            ),
            ~has_replacement,
        )
    applicable = and_(applicable, or_(neutral, availability))
    exclusion_reason = case(
        (applicable, None),
        (state.c.lifecycle_status == SourceLifecycleStatus.DRAFT, "draft"),
        (~interval_applies, "outside_effective_interval"),
        (
            and_(
                state.c.lifecycle_status == SourceLifecycleStatus.RETIRED,
                has_replacement,
                literal(not historical),
            ),
            "retired_replaced",
        ),
        (has_replacement, "source_replaced"),
        else_="not_applicable",
    )
    return (
        select(
            Document.id.label("source_document_id"),
            state.c.source_revision_id,
            state.c.source_group_id,
            state.c.title.label("source_title"),
            state.c.source_type.label("source_type"),
            state.c.work_key.label("source_work_key"),
            state.c.edition_key.label("source_edition_key"),
            state.c.content_hash.label("source_content_hash"),
            state.c.revision_number.label("source_revision_number"),
            state.c.revision_label.label("source_revision_label"),
            state.c.published_date.label("source_published_date"),
            state.c.effective_from.label("source_effective_from"),
            state.c.effective_to.label("source_effective_to"),
            state.c.lifecycle_status.label("source_lifecycle_status"),
            state.c.source_role.label("source_role"),
            relationships.label("source_relationships"),
            applicable.label("source_policy_applicable"),
            exclusion_reason.label("source_policy_exclusion_reason"),
        )
        .select_from(Document)
        .outerjoin(
            state,
            state.c.document_id == Document.id,
        )
        .outerjoin(
            outgoing_relationships,
            outgoing_relationships.c.source_revision_id == state.c.source_revision_id,
        )
        .outerjoin(
            incoming_relationships,
            incoming_relationships.c.source_group_id == state.c.source_group_id,
        )
        .where(Document.project_id == project_id)
        .cte("canonical_source_scope")
        .prefix_with("MATERIALIZED")
    )
