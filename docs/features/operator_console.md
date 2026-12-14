# Operator Console and Test Lab

## Purpose

The responsive React console operates and validates one trusted dedicated deployment without routine terminal, database, or Postman access. It is mounted at `/operator/`; the browser-based end-to-end verification surface is `/operator/lab`.

The Test Lab is one connected product-testing workflow, not an admin/developer split or a generic test platform. It adds no authentication, RBAC, customer administration, billing, connector management, or separate frontend application.

## Architecture

```text
React feature screens
        ↓ TanStack Query (cache, polling, invalidation)
typed operatorApiClient
        ↓ API envelopes + generated OpenAPI types
existing operator and project-scoped FastAPI APIs
        ↓
durable jobs, immutable index builds, retrieval, grounded conversations
```

Feature components never call `fetch`. `operatorApiClient.ts` owns multipart upload, JSON requests, envelope decoding, stable backend error codes, trace IDs, and backend-unavailable errors. The Lab stores only its current activity timeline in frontend state; it does not add a backend test-run model.

## Routes

| Route                     | Purpose                                          |
| ------------------------- | ------------------------------------------------ |
| `/operator/`              | Deployment overview                              |
| `/operator/lab`           | Test Lab journey and direct testing tabs         |
| `/operator/jobs`          | Project/all-project durable job list and details |
| `/operator/organizations` | Client records, credentials, and Project ownership |
| `/operator/admins`        | Operator accounts: create Admin, disable, restore |
| `/operator/projects`      | Project, document, and corpus inspection         |
| `/operator/configuration` | Sanitized active configuration                   |
| `/operator/metrics`       | Queue, latency, usage, and corpus measurements   |
| `/operator/quality`       | Versioned evidence-quality results               |
| `/operator/audit`         | Immutable operator and durable-job events        |
| `/operator/health`        | Dependencies and worker heartbeats               |

Job deep links accept `project` and `job` query parameters. The Test Lab persists `project` and `tab` in its query string, so a selected project and direct tab survive refresh and can be shared.

## Test Lab journey

The persistent Lab header contains the primary project selector, an ordinary **Create test project** action, a compact document/job/build/conversation session summary, and the Activity drawer button.

The default Journey tab derives six states from actual project data and the current browser session:

1. Project.
2. Upload a document.
3. Process until the document is ready.
4. Verify retrieval.
5. Verify a grounded chat/generation reply and citations, or a valid insufficient-evidence refusal.
6. Inspect results (hits, citations, timing, and failures).

A compact corpus strip links to Lifecycle. Journey status never treats an accepted request as completed work. Document and lifecycle requests first show **Request accepted**, then follow the returned durable `job_id`; only a terminal job or authoritative build/document state can pass a processing step.

Purge is irreversible complete deletion of the document, related chunks, embeddings, and stored files. The backend accepts purge without extra confirmation; the Lab keeps the Purge button disabled until the operator types the exact filename.

## Direct tabs

### Documents

- Drag/drop and picker upload for the backend-supported PDF, DOCX, text/Markdown, and image formats.
- Optional **Source versioning** on upload: new independent source, latest revision of an existing source (`replaces` in the same source group), or a modifying source. Source role (primary / supporting / reference) and title map to the existing `source_metadata` upload field. Processing `document.version` is separate and increments only on reprocess.
- Filenames keep Unicode scripts such as Bangla. Purge stays disabled until the typed name matches the stored filename (Unicode NFC); Copy filename fills the clipboard for exact confirmation.
- Real document status, processing version, parser, page/language facts, active source role/revision, error detail, and related durable jobs.
- State-guarded Reprocess, Build search index, Delete, and Purge actions.
  Build search index writes vectors and keywords in one full snapshot.
- Delete explains retained corpus-level reversibility. Purge requires the exact filename; browser confirmation alone is not accepted.
- Every accepted action links to the generated job and distinguishes running, succeeded, and failed outcomes.

### Search

- One multi-line query, optional expected-word assertion, and collapsed safe document/strategy filters.
- Ranked real hits with score, filename, page/source offsets, excerpt, chunk identifier, request/backend timing, and the active build captured for that run.
- No results are a valid outcome. Expected words pass only when at least one returned chunk contains the entered phrase.

### Messages

- Creates a normal project conversation on demand and uses the non-streaming grounded-message API.
- Shows persisted history, answer timing, explicit insufficient-evidence reasons, and durable citation snapshots with document, page/source metadata, score, and excerpt or stable chunk reference.
- Test Lab shows delivery, grounding and completeness separately for new and saved answers. A factual pass requires an answered terminal result with complete coverage, no unresolved requirements or failure signals, and `grounded=true` with citations. Older factual messages without a terminal record show partial coverage when recorded and unknown completeness otherwise. Expected words can flag a mismatch independently. A supported partial answer stays visible with a warning. Conversational replies keep their existing exemption.
- Missing active corpus state links directly to Documents and Lifecycle.

### Lifecycle

- Rebuild index, Activate validated build, Rollback, and Reconcile storage reuse
  the existing Phase 5 lifecycle component. Rebuild writes vectors and keywords
  together; Re-embed and Reindex are not separate operator actions.
- A lifecycle guide (info control on the heading) explains actions, build states, operations, and when Activate is required.
- Active and previous pointers, build state/operation/counts/times, validation readiness, and failure details are visible together.
- Activation is enabled only for validated/retained builds. Rollback names the exact build that will become active.
- Lifecycle jobs appear immediately and remain linked to full Jobs details. Reconciliation `expected`, `actual`, `missing`, `orphan`, and `consistent` results render as a structured report.

After an OCR/parser or chunker version change (`parser_version` 2.0.0,
`chunker_version` 3.0.0, or later), reprocess the affected documents with the
same `ocr_lang`, wait until they are `ready`, and inspect chunk `element_type`
plus page metadata. If the reprocess job did not auto-activate a build, use
**Activate** on the validated snapshot. Run the versioned `ocr-gazette-grounding`
dataset against that corpus fingerprint before trusting chat. Create a new
conversation, or refresh the snapshot with
`POST /api/v1/projects/{project_id}/conversations/{conversation_id}/config`, so
historical snapshots do not keep the previous evidence mode or thresholds.

The Jobs type filter includes `corpus.reembed`, `corpus.reindex`, `document.delete`, `document.purge`, and `storage.reconcile`.

## Activity drawer

The desktop right drawer becomes a full-width mobile sheet. Newest actions appear first with accepted/running/passed/failed/warning outcome, relevant project/document/job/build/conversation identifiers, stable backend error code and trace ID, and deep links to Jobs, Documents, Lifecycle, and Audit.

Raw JSON is not the default presentation. Structured facts and friendly outcomes lead; a collapsed Technical details section exposes identifiers and structured result data. A compact session summary is copyable.

## Query, error, and polling behavior

- Job lists poll every 3 seconds while active and every 15 seconds otherwise; an opened job detail polls every 2 seconds while active.
- In Test Lab, document and job polling runs on Journey/Documents, and build
  polling runs on Journey/Lifecycle. Messages and Search fetch the summary once
  but do not keep those lists on an idle interval. A `400` stops repeated job or
  build polling until a relevant query refetch or setting change.
- Documents and builds refetch after relevant mutations; projects, jobs, audit, and conversations are invalidated through shared TanStack Query keys.
- Backend envelope failures retain stable error `code` and `trace_id`. The UI separately identifies backend-unavailable failures.
- Loading, empty, no-results, insufficient-evidence, failure, and unavailable states are all explicit.

## Testing and intentional limits

Vitest and Testing Library cover Lab routing/project selection, Journey derivation, accepted versus terminal uploads, expected-word pass/fail, grounded citations and refusal, lifecycle job links and active-pointer change, structured reconciliation, typed purge confirmation, and error code/trace visibility. Existing overview, jobs, health, quality, and lifecycle tests remain in place.

`pnpm test` runs files sequentially to bound jsdom worker contention during the combined frontend gate. This trades parallel wall-time speed for more timing margin within the existing test waits.

The console remains an internal trusted-deployment surface. Operator accounts are cookie-session Super Admin and Admin roles with the same access today. It does not add customer-facing users, RBAC, a generic test-run backend, long-term Lab-session persistence, billing, connectors, or a second admin/developer console.


## Proof inspection and exports

The Messages inspector displays reviewed proof spans before source headings/context and provides a JSON response/trace export from already authenticated message data. It exports no request headers or credentials. Regular POST completion fills the message cache directly; SSE uses one reconciliation GET and reuses its page. Build polling slows to 30 seconds when no build is building and remains tab-aware.


### Test Lab answer outcomes

The inspector reads persisted terminal_outcome and displays Supported answer,
Partial answer, Needs input, Insufficient evidence, Needs source review,
Verification failed or Timed out. It shows the reason code, failing stage, next
action and sanitized rejected-draft paths/counts. These diagnostics are available
under the existing authenticated operator/project access and message retention.
They contain no raw unverified answer. Normal and timed-out turns both expose
metadata.lifecycle; a successful HTTP message delivery does not imply the factual
answer passed verification. A material unresolved applicability warning
prevents a full pass at submit and after reload. A grounded partial still shows
its citations. Older records with contradictory notices require review. Expected
words are an independent check and cannot upgrade an incomplete result.


Test Lab renders rejected-draft diagnostics only when metadata is a record; absent,
null, scalar and array payloads are ignored. Public diagnostics do not include rejected
assertion text. A typed timeout displays its actual cause and phase consistently with
the persisted message, rather than an unrelated amendment or verification notice.
