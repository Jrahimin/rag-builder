"""Provider-independent inspection of project corpus snapshots."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.index_acceptance import IndexAcceptance
from app.models.project import Project
from app.modules.retrieval.repositories.index_build_repository import IndexBuildRepository
from app.modules.retrieval.schemas.index_lifecycle import IndexBuildListResponse, IndexBuildResponse


class IndexBuildReadService:
    def __init__(self, session: AsyncSession, project_id: uuid.UUID) -> None:
        self.session = session
        self.project_id = project_id
        self.repository = IndexBuildRepository(session, project_id)

    async def list(self) -> IndexBuildListResponse:
        pointer = await self.repository.get_pointer()
        builds = await self.repository.list_recent()
        project = await self.session.get(Project, self.project_id)
        receipts = await self.session.scalars(
            select(IndexAcceptance.build_id)
            .where(
                IndexAcceptance.project_id == self.project_id,
                IndexAcceptance.build_id.in_([item.id for item in builds]),
            )
            .distinct()
        )
        return IndexBuildListResponse(
            staging=bool(project and project.staging_index_activation),
            receipt_build_ids=list(receipts),
            items=[IndexBuildResponse.model_validate(item) for item in builds],
            active_build_id=pointer.active_build_id if pointer else None,
            previous_build_id=pointer.previous_build_id if pointer else None,
        )
