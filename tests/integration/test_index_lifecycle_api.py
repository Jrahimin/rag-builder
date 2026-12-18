"""Integration coverage for isolated builds, activation, rollback, and reconciliation."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.models.document_chunk import DocumentChunk
from app.models.index_build import IndexBuild
from app.platform.jobs.contracts import JobDefinition
from tests.integration.build_acceptance_helpers import attest_fixture_build
from tests.integration.knowledge_helpers import (
    run_captured_document_jobs,
    run_captured_embed_jobs,
    run_captured_lifecycle_jobs,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _ready_document(
    client: AsyncClient,
    connection: AsyncConnection,
    jobs: list[JobDefinition],
) -> tuple[str, str]:
    project = await client.post(
        "/api/v1/projects", json={"name": f"Lifecycle {uuid.uuid4().hex[:8]}"}
    )
    project_id = project.json()["data"]["id"]
    upload = await client.post(
        f"/api/v1/projects/{project_id}/documents",
        files={"file": ("lifecycle.txt", b"safe active corpus zephyr", "text/plain")},
    )
    document_id = upload.json()["data"]["id"]
    await run_captured_document_jobs(connection, jobs)
    await client.post(f"/api/v1/projects/{project_id}/documents/{document_id}/embed")
    await run_captured_embed_jobs(connection, jobs)
    return project_id, document_id


async def test_private_preview_reprocesses_and_validates_without_changing_active_build(
    db_client: AsyncClient,
    integration_connection: AsyncConnection,
    captured_jobs: list[JobDefinition],
) -> None:
    project_id, _ = await _ready_document(db_client, integration_connection, captured_jobs)
    path = f"/api/v1/projects/{project_id}/index-builds"
    active = (await db_client.get(path)).json()["data"]["active_build_id"]
    response = await db_client.post(f"{path}/reprocess-private")
    assert response.status_code == 202, response.text
    build_id = response.json()["data"]["build_id"]
    await run_captured_lifecycle_jobs(integration_connection, captured_jobs)
    builds = (await db_client.get(path)).json()["data"]
    assert builds["active_build_id"] == active
    preview = next(item for item in builds["items"] if item["id"] == build_id)
    assert preview["state"] == "validated", preview
    assert preview["document_count"] == 1
    assert preview["chunk_count"] > 0
    assert preview["vector_count"] == preview["chunk_count"]
    assert preview["keyword_count"] == preview["chunk_count"]
    async with AsyncSession(bind=integration_connection, expire_on_commit=False) as session:
        build = await session.get(IndexBuild, uuid.UUID(build_id))
        chunks = (
            await session.scalars(
                select(DocumentChunk).where(DocumentChunk.generation_id == uuid.UUID(build_id))
            )
        ).all()
        assert build is not None and build.structural_contract_version == "structure.v1"
        assert chunks
        assert all(c.chunk_metadata["structure_version"] == "structure.v2" for c in chunks)
    activation = await db_client.post(f"{path}/{build_id}/activate")
    assert activation.status_code == 400
    assert activation.json()["error"]["code"] == "index_acceptance_missing"


async def test_bad_build_isolated_then_activation_and_rollback_are_atomic(
    db_client: AsyncClient,
    integration_connection: AsyncConnection,
    captured_jobs: list[JobDefinition],
) -> None:
    project_id, _ = await _ready_document(db_client, integration_connection, captured_jobs)
    builds_path = f"/api/v1/projects/{project_id}/index-builds"
    initial = (await db_client.get(builds_path)).json()["data"]
    original_active = initial["active_build_id"]
    assert original_active

    staged = await db_client.post(f"{builds_path}/reindex")
    assert staged.status_code == 202
    new_build = staged.json()["data"]["build_id"]

    rejected = await db_client.post(f"{builds_path}/{new_build}/activate")
    assert rejected.status_code == 400
    assert rejected.json()["error"]["code"] == "index_build_not_activatable"
    assert (await db_client.get(builds_path)).json()["data"]["active_build_id"] == original_active

    search_during_build = await db_client.post(
        f"/api/v1/projects/{project_id}/search", json={"query": "zephyr"}
    )
    assert len(search_during_build.json()["data"]["results"]) == 1

    await run_captured_lifecycle_jobs(integration_connection, captured_jobs)
    validated = (await db_client.get(builds_path)).json()["data"]
    assert validated["active_build_id"] == original_active
    assert (
        next(item for item in validated["items"] if item["id"] == new_build)["state"] == "validated"
    )

    unaccepted = await db_client.post(f"{builds_path}/{new_build}/activate")
    assert unaccepted.status_code == 400
    assert unaccepted.json()["error"]["code"] == "index_acceptance_missing"
    async with AsyncSession(
        bind=integration_connection,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    ) as session:
        await attest_fixture_build(session, uuid.UUID(project_id), uuid.UUID(new_build))
    activated = await db_client.post(f"{builds_path}/{new_build}/activate")
    assert activated.status_code == 200
    after_activation = (await db_client.get(builds_path)).json()["data"]
    assert after_activation["active_build_id"] == new_build
    assert after_activation["previous_build_id"] == original_active

    search_after_rollback = await db_client.post(
        f"/api/v1/projects/{project_id}/search", json={"query": "zephyr"}
    )
    assert search_after_rollback.status_code == 200
    body = search_after_rollback.json()["data"]
    assert len(body["results"]) == 1
    assert body["diagnostics"]["embedding_identity_status"] == "matched"
    assert body["diagnostics"]["embedding_provider"]
    assert body["diagnostics"]["embedding_set_version"]


async def test_storage_reconciliation_persists_structured_result(
    db_client: AsyncClient,
    integration_connection: AsyncConnection,
    captured_jobs: list[JobDefinition],
) -> None:
    project_id, _ = await _ready_document(db_client, integration_connection, captured_jobs)
    staged = await db_client.post(f"/api/v1/projects/{project_id}/index-builds/reconcile-storage")
    assert staged.status_code == 202
    job_id = staged.json()["data"]["job_id"]
    await run_captured_lifecycle_jobs(integration_connection, captured_jobs)

    job = await db_client.get(f"/api/v1/projects/{project_id}/jobs/{job_id}")
    assert job.status_code == 200
    result = job.json()["data"]["result"]
    assert result["consistent"] is True
    assert result["missing"] == []
    assert result["orphan"] == []


async def test_staging_bulk_activation_and_return_to_production(
    db_client: AsyncClient,
    integration_connection: AsyncConnection,
    captured_jobs: list[JobDefinition],
) -> None:
    pid, first = await _ready_document(db_client, integration_connection, captured_jobs)
    base = f"/api/v1/projects/{pid}"
    path = f"{base}/index-builds"
    assert (await db_client.get(path)).json()["data"]["staging"] is False
    csrf = {"X-CSRF-Token": "fixture", "Cookie": "ape_admin_csrf=fixture"}

    async def policy(staging: bool) -> None:
        response = await db_client.put(
            f"{path}/activation-policy",
            headers=csrf,
            json={"staging": staging, "reason": "test staging activation"},
        )
        assert response.status_code == 200, response.text

    await policy(True)
    others = []
    for name in ("two", "three"):
        response = await db_client.post(
            f"{base}/documents", files={"file": (name + ".txt", name.encode(), "text/plain")}
        )
        others.append(response.json()["data"]["id"])
    await run_captured_document_jobs(integration_connection, captured_jobs)
    initial = await db_client.post(f"{path}/reindex")
    await run_captured_lifecycle_jobs(integration_connection, captured_jobs)
    activate = await db_client.post(f"{path}/{initial.json()['data']['build_id']}/activate")
    assert activate.status_code == 200, activate.text
    before = (await db_client.get(path)).json()["data"]
    batch = f"{base}/documents/bulk-delete"
    assert (
        await db_client.post(batch, json={"document_ids": [first, str(uuid.uuid4())]})
    ).status_code == 409
    staged = await db_client.post(batch, json={"document_ids": others})
    assert staged.status_code == 202, staged.text
    repeat = await db_client.post(batch, json={"document_ids": others[::-1]})
    assert repeat.json()["data"] == staged.json()["data"]
    await run_captured_lifecycle_jobs(integration_connection, captured_jobs)
    after = (await db_client.get(path)).json()["data"]
    assert len(after["items"]) == len(before["items"]) + 1
    current = next(item for item in after["items"] if item["id"] == after["active_build_id"])
    assert current["job_id"] == staged.json()["data"], after
    assert after["active_build_id"] not in after["receipt_build_ids"]
    assert [entry["document_id"] for entry in current["manifest"]["documents"]] == [first]
    assert (await db_client.get(f"{base}/documents")).json()["data"]["total"] == 1
    assert (await db_client.get(f"{base}/documents?include_deleted=true")).json()["data"][
        "total"
    ] == 3
    restored = await db_client.post(f"{path}/rollback")
    assert restored.status_code == 200, restored.text
    assert (await db_client.get(f"{base}/documents")).json()["data"]["total"] == 3
    await policy(False)
    staged = await db_client.post(f"{path}/reindex")
    await run_captured_lifecycle_jobs(integration_connection, captured_jobs)
    denied = await db_client.post(f"{path}/{staged.json()['data']['build_id']}/activate")
    assert denied.json()["error"]["code"] == "index_acceptance_missing"
