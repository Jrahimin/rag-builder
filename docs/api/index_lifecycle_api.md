# Index Lifecycle API

**Prefix:** `/api/v1/projects/{project_id}/index-builds`

Every endpoint is authenticated and Project-scoped. Long-running actions return
`202` with a durable `job_id`; inspect progress and structured results through
the [Jobs API](./jobs_api.md).

## GET ``

Lists recent immutable builds and the Project's active/previous pointer state.
Only `validated` or `retained` builds may be activated.
This read-only listing does not resolve the Project's current generation model;
a stale model selection cannot prevent inspection of its existing build state.

## POST `/reembed`

Stages a full vector and keyword snapshot. The completed build remains
`validated` until explicitly activated. Activation marks included documents
`ready`. This is the operator Rebuild index action.

## POST `/reindex`

Compatibility alias for `/reembed`. Both jobs run the same full snapshot
workflow; they differ only in the stored operation label.

## POST `/{build_id}/activate`

Atomically activates a complete validated/retained build and retains the former
active build as the rollback target. Returns `400` when the build is partial,
failed, active, superseded, or otherwise ineligible.

## POST `/rollback`

Atomically restores the retained previous build. Returns `400` when no verified
rollback target exists.

## POST `/reconcile-storage`

Stages a read-only comparison of Project document storage keys with the object
store. The completed Job `result` includes `expected`, `actual`, `missing`,
`orphan`, and `consistent`.

## Related document actions

- `POST /documents/{document_id}/reprocess` — durable parse/chunk/full-build flow.
- `DELETE /documents/{document_id}` — durable reversible delete; returns `202`.
- `DELETE /documents/{document_id}/purge` — durable irreversible purge; returns
  `202`.

Private structural reprocessing: POST `/api/v1/projects/{project_id}/index-builds/reprocess-private`; see [private structural builds](../features/private_structural_builds.md). Migration0035 isolates chunk generations; it never automatically activates.

Private structural builds use persisted `structure.v1` intent and durable `corpus.structure.v1`. POST `index-builds/{build_id}/revalidate-private` copies exact final rows and compatible vectors into a new private build; preview/replay/activation verify the structural manifest and vector input identity. Apply migration0036 before use. See [private structural acceptance](../features/private_structural_builds.md).


## Project staging and reversible batches

Migration `20261213_0043` defaults existing and new projects to production.
Deploy the API and worker together. Super admins can use the index lifecycle
panel or PUT `/api/v1/projects/{project_id}/index-builds/activation-policy`
with `{"staging":true,"reason":"Prepare a private staging corpus"}` and the
normal admin session and CSRF header. The change is audited. Set staging to
false before production certification. Changing policy does not move a pointer,
evaluate answers, or certify an already active staging snapshot. Keep public
traffic off staging projects. Certify and activate a fresh production build
before release.

GET index-builds returns staging and receipt_build_ids. Receipt presence is
provisional. The server verifies current evidence before a production move.
Staging replaces only the quality gate with live manifest, version, membership,
vector identity, input hash and index configuration checks. New snapshots bind
source generation. Older snapshots lack that field and undergo current membership
checks. Retained staging builds require the exact previous-pointer rollback.
To resume waiting_acceptance, activate the job's exact validated build under
the applicable policy, then let the dispatcher and worker finish. Do not retry
a suspended job or submit another removal while it is completing.

POST `/api/v1/projects/{project_id}/documents/bulk-delete` with
`{"document_ids":["<uuid>","<uuid>"]}` accepts 2 to 100 distinct scoped IDs
and returns HTTP 202 with one job UUID in data. Sources remain in place while
the version-bound job builds a single excluding snapshot. Repeating the same
set and versions reuses the job. Inspect Jobs for failure or suspension.
Use normal job retry after correcting transient failures. No raw objects or
chunks are purged. Staging rollback restores matching tombstones from the
active deletion job only for documents listed in the previous manifest.
Rollback cannot restore files that were never indexed. Keep the originals
and verify the active manifest and job completion after each operation.
