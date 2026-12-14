"""Document API and service schemas — no FastAPI types."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.document import DocumentStatus
from app.modules.knowledge.schemas.source_metadata import SourceRevisionCreate


@dataclass(frozen=True, slots=True)
class DocumentIngestInput:
    """Framework-agnostic upload payload for :class:`DocumentService`."""

    filename: str
    content_type: str | None
    stream: AsyncIterator[bytes]
    ocr_lang: str | None = None
    source_metadata: SourceRevisionCreate | None = None


class BulkDeleteRequest(BaseModel):
    document_ids: list[uuid.UUID] = Field(min_length=2, max_length=100)


class DocumentResponse(BaseModel):
    """Serialized document metadata returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    filename: str
    content_type: str | None
    size_bytes: int
    storage_key: str
    content_sha256: str
    status: DocumentStatus
    version: int
    error_message: str | None = None
    parser_name: str | None = None
    parser_version: str | None = None
    accepted_parser: str | None = None
    parse_quality_score: float | None = None
    extraction_method: str | None = None
    page_count: int | None = None
    language: str | None = None
    ocr_lang: str | None = None
    parsed_text_storage_key: str | None = None
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime
    job_id: uuid.UUID | None = None


class DocumentListParams(BaseModel):
    """List query parameters (mirrors router query args)."""

    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)
    include_deleted: bool = False
