# Knowledge — Document Ingestion (Phases 1–3)

## Purpose

Project-scoped file upload and ingestion pipeline: store raw bytes, extract text asynchronously, split into chunks for retrieval. **Knowledge v1** completes at `status=chunked` — embeddings and indexing are owned by the `retrieval` module.

## Architecture

```text
Client → documents_router → DocumentService → PostgreSQL (documents, document_chunks)
                          ↘ BaseStorageProvider (raw + parsed text)
                          ↘ JobRun + outbox → Redis/Taskiq → leased DocumentProcessingWorkflow
                                                    ↘ Parser providers
                                                    ↘ ChunkingService
                          ↘ (on delete) RetrievalCleanupService — native vectors + keyword rows
```

Upload hashes stream through a spooled temp file (`SpooledTemporaryFile`) so large
files are not fully buffered in memory. Exceeding `APE_KNOWLEDGE__MAX_UPLOAD_BYTES`
raises `413 Payload Too Large`.

## Ingestion lifecycle

| Status | Meaning |
| ------ | ------- |
| `uploaded` | Bytes stored (brief) |
| `queued` | Processing has been accepted; durable job state records dispatch/execution |
| `parsing` | Worker reading/parsing file; expired leases recover automatically |
| `chunking` | Transient marker only — persisted in the same commit as the terminal status |
| `chunked` | **Ingestion complete** for Knowledge v1 |
| `failed` | Safe `error_message` on document |

Owned by the retrieval module: `embedding`, `embedded`, `indexing`, `ready`.

## Configuration

| Variable | Default | Description |
| -------- | ------- | ----------- |
| `APE_STORAGE__BACKEND` | `local` | Object storage backend |
| `APE_JOBS__BACKEND` | `taskiq` | `taskiq` or `inline` (tests) |
| `APE_JOBS__LEASE_SECONDS` | `300` | Worker lease duration |
| `APE_JOBS__HEARTBEAT_SECONDS` | `30` | Lease heartbeat cadence |
| `APE_JOBS__MAX_ATTEMPTS` | `3` | Durable attempt budget |
| `APE_KNOWLEDGE__MAX_UPLOAD_BYTES` | `52428800` (50 MB) | Upload size limit (413 when exceeded) |
| `APE_CHUNKING__STRATEGY` | `auto` | Chunking strategy (`auto`, `markdown`, `heading`, `structure`, `semantic`, `recursive_fallback`) |
| `APE_CHUNKING__TARGET_TOKENS` | `250` | Approximate target tokens per chunk |
| `APE_CHUNKING__MAX_TOKENS` | `400` | Approximate maximum tokens per chunk |
| `APE_CHUNKING__MIN_TOKENS` | `50` | Minimum tokens before adjacent merge |
| `APE_CHUNKING__OVERLAP_TOKENS` | `50` | Reserved compatibility setting; current recursive fallback does not overlap chunks |
| `APE_CHUNKING__STRUCTURE_SCORE_THRESHOLD` | `0.55` | Minimum structure score for structure-first chunking |
| `APE_CHUNKING__SIMILARITY_DROP_THRESHOLD` | `0.35` | Semantic boundary threshold for weakly structured docs |
| `APE_CHUNKING__TOKEN_COUNT_METHOD` | `unicode_property_v1` | Unicode-property token counting |
| `APE_OCR__ENABLED` | `false` | Enable OCR for image uploads and scanned PDF pages |
| `APE_OCR__BACKEND` | `noop` | General page-fallback backend (`paddle` when enabled) |
| `APE_OCR__BANGLA_BACKEND` | `noop` | Opt-in Bengali backend (`google_vision`) |
| `APE_OCR__LANG` | `en` | Deployment fallback after explicit language and PDF script detection |
| `APE_PARSING__PDF_TEXT_PARSERS` | `pymupdf,pdfium` | PDF text parser order before OCR fallback |
| `APE_PARSING__MIN_PAGE_QUALITY_SCORE` | `0.55` | Minimum Unicode parse quality score to accept a page |
| `APE_PARSING__MIN_DOCUMENT_SUCCESS_RATIO` | `0.2` | Minimum accepted-page ratio before failing a document |

See [multilingual_support.md](multilingual_support.md) for Bangla/multilingual processing and OCR language overrides.

### Bangla OCR

Bangla documents use an opt-in Google Vision OCR-first route. Unicode Bangla PDFs can auto-route;
scans, images, and custom-font/Bijoy documents need explicit `ocr_lang=bn` or deployment default
`bn`. The route OCRs every page and skips native/PDFium candidate selection. Details:
[multilingual support](multilingual_support.md#bangla-bengali-ocr-routing-and-limitations).

### OCR layout and table chunks

The OCR contract can carry provider-neutral blocks, paragraphs, words, confidence, and normalized
page coordinates. Google Vision maps `fullTextAnnotation.pages` into that contract. The PDF
workflow preserves the selected candidate's parsed elements instead of flattening and re-splitting
page text.

Conservative aligned-column inference emits `TABLE` only for runs of at least four geometric rows.
Structure chunking keeps ordinary tables intact and splits oversized tables by bounded row groups,
repeating the caption and header. `chunker_version=3.0.0` also enforces the tiny-fragment invariant:
no sub-`min_tokens` chunk survives unless the complete document is smaller than the minimum.

A table carries its headings and the source lines before it into indexed content. That lead-in
is bounded by size only (half of `max_tokens`), dropping the oldest line first: OCR layouts store
each printed line separately, so a line count cut headings in mid-sentence and could lose the
year a rate table applies to (`chunker_version=3.6.0`). Reprocess documents to apply it.

### Inferred structure and unit packing (`chunker_version=3.5.0`)

OCR parsers emit only paragraphs and tables, so a statute or guidance note arrives without
headings. When the parser supplied none, `structure_inference.infer_structure` marks the structure
that is visible in the text, before span binding and strategy selection:

- A short **label row** (`Part 9`, `Schedule 2`, any script's digits) becomes a level-1 heading,
  with at most one short title row folded in. A label word counts only when it recurs with at
  least two distinct ordinals, and a number that tracks the page (`Report 12` footers) is not one.
- A title row directly before a numbered unit that continues a count (`165.`, `166.`, …) becomes a
  level-3 heading; rows before it become a level-2 group heading (a chapter). Rows after an
  unfinished sentence are wrapped text and never titles. Unit titles are kept only when they
  precede at least 35% of the numbered units; otherwise only label headings are kept.
- Numbered units are flagged `unit_start`. Rows are never merged, and heading text is the exact
  source slice, so span binding, table context and citations behave as for parser headings.
- Short rows repeated on many pages are marked `role=header` and skipped in indexed text.
- When no heading can be inferred, the document is returned unchanged and the existing strategy
  selection runs (low-structure documents still use semantic chunking).

The thresholds are heuristics (`structure_inference.py` constants), validated on a few documents.

`chunk_by_sections` then packs by unit: a unit that fits is never split, a unit larger than the
target is cut at its clause starts (`(1)`, `(a)`), and the packing budget leaves room for the heading
prefix. Consecutive small sections merge up to `target_tokens` only when they share the same parent
heading and depth, the next is not a level-1 heading, and they do not name different periods; each
merged chunk keeps every section's title inline, its exact source spans, and a `merged_sections`
record (title, heading path, character range). Validation never merges a tiny chunk past
`max_tokens`. Reprocess documents to apply the new chunker; the active index is unchanged until a
new build is activated.

## API

| Method | Path | Description |
| ------ | ---- | ----------- |
| `POST` | `/documents` | Upload + enqueue processing (optional `ocr_lang` form field) |
| `GET` | `/documents` | List documents |
| `GET` | `/documents/{id}` | Document metadata |
| `GET` | `/documents/{id}/chunks` | Paginated chunks |
| `POST` | `/documents/{id}/reprocess` | Re-run pipeline (bumps `version`; optional `ocr_lang` query) |
| `DELETE` | `/documents/{id}` | Soft-delete + remove raw/parsed storage + chunks + retrieval artifacts |

Async action responses include `job_id`; use the
[Jobs API](../api/jobs_api.md) for execution progress and failed-job retry.

## Design decisions

| Decision | Rationale |
| -------- | --------- |
| Database lease, not Document status, admits work | Duplicate/stale Taskiq delivery cannot run the same job concurrently |
| Version fence + advisory lock + transactional replace | Retry after interruption cannot append duplicate chunks or publish stale output |
| `RetrievalCleanupService` on delete | Knowledge owns the delete API; PostgreSQL retrieval artifacts and BM25 statistics are updated through a lightweight transactional composition callback |
| `ChunkingStrategy` config seam | Auto-selects markdown/heading/structure/semantic strategies from parser elements and structure signals; recursive fallback for oversized sections |

## Worker

```bash
python worker.py
# or: taskiq worker app.worker.entrypoint:broker
```

## Testing

- Unit: `tests/unit/modules/knowledge/` (upload, dedup, size limit, reprocess)
- Integration: `tests/integration/test_documents_api.py` (upload, reprocess version bump, 413 on oversized file)

## Related

- [Retrieval](./retrieval_module.md) — embed → index → search (`chunked` → `ready`)
- [API reference](../api/knowledge_api.md)
- [Plan](../plans/knowledge_module_plan.md)


Governed source selection treats assessment/fiscal labels as exact typed identities.
An explicitly attested legal-period range is distinct from a single-year label.
Multi-period replacement matching operates across pinned chunks within one document;
only a replacement covering every requested period may suppress the previous edition.
Known-at publication availability is checked independently of legal applicability.
See [source governance](source_governance.md) for activation history and proof limits.
