"""Recheck sealed membership for staging, including ordinary non-structural snapshots."""

import hashlib
import json
from collections import Counter

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.core.config import get_settings
from app.models.chunk_embedding import EMBEDDING_SCHEMA_VERSION, ChunkEmbedding
from app.models.chunk_keyword_index import ChunkKeywordIndex
from app.models.document import Document, DocumentStatus
from app.models.document_chunk import DocumentChunk
from app.models.index_build import (
    IndexBuild,
    IndexBuildOperation,
    IndexBuildState,
    ProjectIndexPointer,
)
from app.models.job_run import JobRun
from app.models.project import Project
from app.platform.domain.content_hash import content_hash
from app.platform.jobs.configuration import build_job_configuration
from app.platform.jobs.errors import PermanentJobError


async def verify_staging_integrity(
    session: AsyncSession, project: Project, build: IndexBuild, *, rollback: bool
) -> None:
    def invalid() -> PermanentJobError:
        return PermanentJobError(
            "Staging snapshot identity or membership changed. Rebuild before activation.",
            code="index_build_manifest_invalid",
        )

    pid = project.id
    manifest = build.manifest
    entries = manifest.get("documents")
    if (
        build.project_id != pid
        or project.deleted_at is not None
        or not isinstance(entries, list)
        or len(entries) != build.document_count
        or hashlib.sha256(
            json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        != build.corpus_fingerprint
        or build.embedding_set_version != manifest.get("embedding_set_version")
        or not manifest.get("embedding_model")
        or not manifest.get("embedding_provider")
        or not manifest.get("embedding_dimensions")
        or (
            not rollback
            and build.configuration_hash
            != build_job_configuration(get_settings()).index_output_digest()
        )
        or (
            not rollback
            and manifest.get("source_generation", project.source_metadata_generation)
            != project.source_metadata_generation
        )
        or (build.state == IndexBuildState.RETAINED and not rollback)
    ):
        raise invalid()
    expected = {e["document_id"]: e for e in entries}
    if len(expected) != len(entries):
        raise invalid()
    restore_job = None
    if rollback:
        pointer = await session.get(ProjectIndexPointer, pid)
        active = (
            await session.scalar(
                select(IndexBuild).where(
                    IndexBuild.project_id == pid, IndexBuild.id == pointer.active_build_id
                )
            )
            if pointer
            else None
        )
        if active and active.operation == IndexBuildOperation.DELETE:
            restore_job = active.job_id
    docs = {
        str(doc.id): doc
        for doc in await session.scalars(
            select(Document)
            .where(
                Document.project_id == pid,
                (Document.deleted_at.is_(None) | (Document.deleted_by == restore_job))
                if restore_job
                else Document.deleted_at.is_(None),
            )
            .order_by(Document.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }
    excluded = {}
    if build.job_id and not rollback:
        job = await session.scalar(
            select(JobRun).where(JobRun.project_id == pid, JobRun.id == build.job_id)
        )
        if job is None:
            raise invalid()
        excluded = dict(job.payload.get("delete_versions", {}))
        if job.payload.get("exclude_document_id"):
            excluded[job.payload["exclude_document_id"]] = job.payload["document_version"]
        if any(
            key in expected or key not in docs or docs[key].version != v
            for key, v in excluded.items()
        ):
            raise invalid()
    for key, entry in expected.items():
        doc = docs.get(key)
        if (
            doc is None
            or doc.version != entry["document_version"]
            or (
                doc.deleted_at is None
                and doc.status in (DocumentStatus.DELETING, DocumentStatus.PURGING)
            )
        ):
            raise invalid()
        if (
            not rollback
            and not build.structural_contract_version
            and entry.get("chunk_generation_id")
            != (str(doc.chunk_generation_id) if doc.chunk_generation_id else None)
        ):
            raise invalid()
    if not rollback and any(
        key not in expected
        and key not in excluded
        and doc.status
        in (
            DocumentStatus.READY,
            DocumentStatus.CHUNKED,
            DocumentStatus.EMBEDDED,
            DocumentStatus.EMBEDDING,
            DocumentStatus.INDEXING,
            DocumentStatus.DELETING,
            DocumentStatus.PURGING,
        )
        for key, doc in docs.items()
    ):
        raise invalid()
    keywords = list(
        await session.scalars(
            select(ChunkKeywordIndex).where(
                ChunkKeywordIndex.project_id == pid, ChunkKeywordIndex.index_build_id == build.id
            )
        )
    )
    vectors = list(
        await session.scalars(
            select(ChunkEmbedding)
            .options(defer(ChunkEmbedding.embedding))
            .where(ChunkEmbedding.project_id == pid, ChunkEmbedding.index_build_id == build.id)
        )
    )
    chunks = {
        c.id: c
        for c in await session.scalars(
            select(DocumentChunk)
            .join(ChunkKeywordIndex, ChunkKeywordIndex.chunk_id == DocumentChunk.id)
            .where(
                DocumentChunk.project_id == pid,
                ChunkKeywordIndex.project_id == pid,
                ChunkKeywordIndex.index_build_id == build.id,
            )
        )
    }
    if (
        len(chunks) != build.chunk_count
        or len(keywords) != len(chunks)
        or len(vectors) != len(chunks)
        or {v.chunk_id for v in vectors} != set(chunks)
        or Counter(str(c.document_id) for c in chunks.values())
        != {k: e["chunk_count"] for k, e in expected.items()}
    ):
        raise invalid()
    members: list[ChunkEmbedding | ChunkKeywordIndex] = [*keywords, *vectors]
    for row in members:
        chunk = chunks[row.chunk_id]
        entry = expected[str(chunk.document_id)]
        if (
            row.document_id != chunk.document_id
            or row.document_version != chunk.document_version
            or chunk.document_version != entry["document_version"]
            or (str(chunk.generation_id) if chunk.generation_id else None)
            != entry.get("chunk_generation_id")
            or row.embedding_set_version != build.embedding_set_version
        ):
            raise invalid()
    for v in vectors:
        if (
            v.provider != manifest["embedding_provider"]
            or v.model != manifest["embedding_model"]
            or v.dimensions != manifest["embedding_dimensions"]
            or v.embedding_schema_version != EMBEDDING_SCHEMA_VERSION
            or v.input_content_hash != content_hash(chunks[v.chunk_id].content)
        ):
            raise invalid()

    if restore_job:
        for key in expected:
            doc = docs[key]
            if doc.deleted_at is not None and doc.deleted_by == restore_job:
                doc.deleted_at = None
                doc.deleted_by = None
                doc.status = DocumentStatus.READY
        await session.flush()
