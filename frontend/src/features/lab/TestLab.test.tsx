import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import {
  OperatorApiError,
  operatorApiClient,
  type Conversation,
  type Document,
  type IndexBuild,
  type Job,
  type Message,
  type SourceState,
} from "../../api/operatorApiClient";
import { OperatorConsoleApp } from "../../app/OperatorConsoleApp";
import { renderOperatorComponent } from "../../test/renderOperatorComponent";
import { jobFixture, now, projectFixture } from "../../test/operatorTestFixtures";
import { MessageInspector } from "./TestLab";

const documentFixture: Document = {
  id: "33333333-3333-3333-3333-333333333333",
  project_id: projectFixture.id,
  filename: "policy.txt",
  content_type: "text/plain",
  size_bytes: 120,
  storage_key: "raw/policy.txt",
  content_sha256: "a".repeat(64),
  status: "ready",
  version: 1,
  error_message: null,
  parser_name: "text",
  parser_version: "1",
  accepted_parser: "text",
  parse_quality_score: 1,
  extraction_method: "native",
  page_count: 1,
  language: "en",
  ocr_lang: null,
  parsed_text_storage_key: "parsed/policy.txt",
  deleted_at: null,
  created_at: now,
  updated_at: now,
  job_id: jobFixture.id,
};

const buildFixture: IndexBuild = {
  id: "88888888-8888-8888-8888-888888888888",
  project_id: projectFixture.id,
  job_id: jobFixture.id,
  state: "active",
  operation: "reindex",
  embedding_set_version: 1,
  configuration_hash: "b".repeat(64),
  artifact_fingerprint: null,
  artifact_fingerprint_version: null,
  index_profile_id: null,
  index_profile_hash: null,
  corpus_fingerprint: "c".repeat(64),
  document_count: 1,
  chunk_count: 2,
  vector_count: 2,
  keyword_count: 2,
  manifest: {},
  validated_at: now,
  activated_at: now,
  failure_code: null,
  failure_message: null,
  created_at: now,
  updated_at: now,
};

const succeededJob: Job = {
  ...jobFixture,
  state: "succeeded",
  stage: "completed",
  progress: 100,
  failure_code: null,
  failure_message: null,
};

const conversationFixture: Conversation = {
  id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
  project_id: projectFixture.id,
  title: "Measured rewrite flow",
  provider: null,
  model: null,
  temperature: null,
  system_prompt_version: null,
  active_config_snapshot_id: null,
  last_message_at: now,
  is_active: true,
  deleted_at: null,
  deleted_by: null,
  created_at: now,
  updated_at: now,
};

function mockLabBase({
  documents = [documentFixture],
  jobs = [succeededJob],
  conversations = [],
}: { documents?: Document[]; jobs?: Job[]; conversations?: Conversation[] } = {}) {
  vi.spyOn(operatorApiClient, "getProjects").mockResolvedValue({
    items: [projectFixture],
    total: 1,
    limit: 100,
    offset: 0,
  });
  vi.spyOn(operatorApiClient, "getDocuments").mockResolvedValue({
    items: documents,
    total: documents.length,
    limit: 100,
    offset: 0,
  });
  vi.spyOn(operatorApiClient, "getJobs").mockResolvedValue({
    items: jobs,
    total: jobs.length,
    limit: 100,
    offset: 0,
  });
  vi.spyOn(operatorApiClient, "getIndexBuilds").mockResolvedValue({
    items: [buildFixture],
    active_build_id: buildFixture.id,
    previous_build_id: null,
  });
  vi.spyOn(operatorApiClient, "getSourceState").mockResolvedValue({
    project_id: projectFixture.id,
    generation: 1,
    current_generation: 1,
    items: [],
  });
  vi.spyOn(operatorApiClient, "getConversations").mockResolvedValue({
    items: conversations,
    total: conversations.length,
    limit: 100,
    offset: 0,
  });
}

test("restores a selected Test Lab conversation and exposes a replayable URL", async () => {
  const second = {
    ...conversationFixture,
    id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
    title: "Second measured flow",
  };
  mockLabBase({ conversations: [conversationFixture, second] });
  const getMessages = vi.spyOn(operatorApiClient, "getMessages").mockResolvedValue({
    items: [],
    total: 0,
    limit: 200,
    offset: 0,
  });
  renderOperatorComponent(
    <OperatorConsoleApp />,
    `/lab?project=${projectFixture.id}&tab=messages&conversation=${conversationFixture.id}`,
  );

  const selector = await screen.findByRole(
    "combobox",
    { name: "Recent project conversation" },
    { timeout: 5_000 },
  );
  expect(selector).toHaveValue(conversationFixture.id);
  expect(getMessages).toHaveBeenCalledWith(projectFixture.id, conversationFixture.id);
  expect(screen.getByRole("link", { name: "Replay link" })).toHaveAttribute(
    "href",
    `/lab?project=${projectFixture.id}&tab=messages&conversation=${conversationFixture.id}`,
  );

  await userEvent.selectOptions(selector, second.id);
  await waitFor(() => expect(getMessages).toHaveBeenCalledWith(projectFixture.id, second.id));
  expect(screen.getByRole("link", { name: "Replay link" })).toHaveAttribute(
    "href",
    `/lab?project=${projectFixture.id}&tab=messages&conversation=${second.id}`,
  );
});

test.each(["regular response", "saved GET"])(
  "shows structured answer notices from %s without exposing diagnostic source fields",
  async (path) => {
    mockLabBase({ conversations: [conversationFixture] });
    const assistant: Message = {
      id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
      project_id: projectFixture.id,
      conversation_id: conversationFixture.id,
      role: "assistant",
      content: "## Supported source text\n\nAn independently verified portion.",
      finish_reason: "stop",
      input_tokens: null,
      output_tokens: null,
      prompt_version: null,
      embedding_set_version: null,
      provider: null,
      model: null,
      metadata: {},
      source_provenance: "none",
      citations: [],
      claims: [],
      grounded: null,
      insufficient_evidence_reason: null,
      notices: [
        {
          kind: "unfulfilled_requirements",
          text: "The earlier year's governing source is still unverified.",
          language: "en",
          source: { private_trace: "MUST NOT BE RENDERED" },
        },
        {
          kind: "recovery_timeout",
          text: "The remaining source review reached its time limit.",
          language: "en",
        },
        {
          kind: "request_timeout",
          text: "The remaining source review reached its time limit.",
          language: "en",
        },
        { kind: "recovery_timeout", text: "A different limitation remains.", language: "en" },
        { kind: "unresolved_authority", text: "<img src=x onerror=alert(1)>", language: "en" },
      ],
      created_at: now,
      updated_at: now,
    };
    const userMessage: Message = {
      ...assistant,
      id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
      role: "user",
      content: "Compare the indexed evidence.",
      notices: [],
    };
    vi.spyOn(operatorApiClient, "getMessages").mockResolvedValue({
      items: path === "saved GET" ? [assistant] : [],
      total: path === "saved GET" ? 1 : 0,
      limit: 200,
      offset: 0,
    });
    const send = vi.spyOn(operatorApiClient, "sendMessage").mockResolvedValue({
      user_message: userMessage,
      assistant_message: assistant,
    });
    renderOperatorComponent(
      <OperatorConsoleApp />,
      `/lab?project=${projectFixture.id}&tab=messages&conversation=${conversationFixture.id}`,
    );
    if (path === "regular response") {
      await userEvent.type(await screen.findByLabelText("Message"), userMessage.content);
      await userEvent.click(screen.getByRole("button", { name: "Regular" }));
      await userEvent.click(screen.getByRole("button", { name: "Send message" }));
      await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    }
    const notices = await screen.findByRole("status", { name: "Answer notices" });
    expect(within(notices).getAllByRole("listitem")).toHaveLength(4);
    expect(
      within(notices).getByText("The earlier year's governing source is still unverified."),
    ).toBeInTheDocument();
    expect(
      within(notices).getByText("The remaining source review reached its time limit."),
    ).toBeInTheDocument();
    expect(within(notices).getByText("A different limitation remains.")).toBeInTheDocument();
    expect(within(notices).getByText("<img src=x onerror=alert(1)>")).toBeInTheDocument();
    expect(notices.querySelector("img")).toBeNull();
    expect(screen.queryByText("MUST NOT BE RENDERED")).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Supported source text" })).toBeInTheDocument();
  },
);

test("labels persisted server processing separately from unavailable client round trip", () => {
  const message: Message = {
    id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
    project_id: projectFixture.id,
    conversation_id: conversationFixture.id,
    role: "assistant",
    content: "Refunds are accepted within thirty days. [1]",
    finish_reason: "stop",
    input_tokens: 10,
    output_tokens: 8,
    prompt_version: "v17",
    embedding_set_version: 1,
    provider: "test",
    model: "test",
    metadata: { lifecycle: { processing_ms: 321 } },
    source_provenance: "knowledge",
    citations: [],
    claims: [],
    grounded: false,
    insufficient_evidence_reason: null,
    created_at: now,
    updated_at: now,
  };

  renderOperatorComponent(<MessageInspector message={message} run={null} />);

  expect(screen.getByText(/321 ms server processing/)).toBeInTheDocument();
  expect(screen.getByText(/client round trip was not persisted/)).toBeInTheDocument();
});

test("reports grounded partial output as useful without counting it as complete", () => {
  const message: Message = {
    id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
    project_id: projectFixture.id,
    conversation_id: conversationFixture.id,
    role: "assistant",
    content: "The filing duty is supported. [1]",
    finish_reason: "stop",
    input_tokens: 1,
    output_tokens: 1,
    prompt_version: "v17",
    embedding_set_version: 1,
    provider: "test",
    model: "test",
    metadata: {
      knowledge_repair: {
        partial_answer: { scope: ["filing duty"], pending: ["penalty schedule"] },
        coverage: { missing: ["penalty schedule"] },
      },
    },
    source_provenance: "knowledge",
    citations: [
      {
        source_kind: "knowledge",
        chunk_id: "77777777-7777-7777-7777-777777777777",
        document_id: documentFixture.id,
        project_id: projectFixture.id,
        filename: documentFixture.filename,
        chunk_index: 0,
        page_number: 1,
        char_start: 0,
        char_end: 29,
        score: 1,
        chunk_hash: "d".repeat(64),
        excerpt: "The filing duty is supported.",
      },
    ],
    claims: [],
    grounded: true,
    insufficient_evidence_reason: null,
    created_at: now,
    updated_at: now,
  };

  renderOperatorComponent(
    <MessageInspector
      message={message}
      run={{
        turn: { user_message: { ...message, role: "user" }, assistant_message: message },
        expected: "filing duty",
        passed: false,
        usefulPartial: true,
        elapsedMs: 100,
      }}
    />,
  );

  expect(screen.getByText("Partial answer")).toBeInTheDocument();
  expect(
    screen.getByText("Useful partial answer — not a complete-answer pass"),
  ).toBeInTheDocument();
  expect(screen.getByText("penalty schedule")).toBeInTheDocument();
});

test("reports an inherited rewrite scope as useful partial", () => {
  const message: Message = {
    id: "dddddddd-dddd-dddd-dddd-dddddddddddd",
    project_id: projectFixture.id,
    conversation_id: conversationFixture.id,
    role: "assistant",
    content: "The filing duty is supported. [1]",
    finish_reason: "stop",
    input_tokens: 1,
    output_tokens: 1,
    prompt_version: "v17",
    embedding_set_version: 1,
    provider: "test",
    model: "test",
    metadata: {
      knowledge_repair: { status: "not_needed" },
      inherited_coverage: {
        coverage: "partial",
        coverage_partial: true,
        partial_answer: { scope: "filing duty", exclusions: ["penalty schedule"] },
      },
    },
    source_provenance: "knowledge",
    citations: [
      {
        source_kind: "knowledge",
        chunk_id: "77777777-7777-7777-7777-777777777777",
        document_id: documentFixture.id,
        project_id: projectFixture.id,
        filename: documentFixture.filename,
        chunk_index: 0,
        page_number: 1,
        char_start: 0,
        char_end: 29,
        score: 1,
        chunk_hash: "d".repeat(64),
        excerpt: "The filing duty is supported.",
      },
    ],
    claims: [],
    grounded: true,
    insufficient_evidence_reason: null,
    created_at: now,
    updated_at: now,
  };

  renderOperatorComponent(
    <MessageInspector
      message={message}
      run={{
        turn: { user_message: { ...message, role: "user" }, assistant_message: message },
        expected: "filing duty",
        passed: false,
        usefulPartial: true,
        elapsedMs: 100,
      }}
    />,
  );

  expect(screen.getByText("Partial answer")).toBeInTheDocument();
  expect(
    screen.getByText("Useful partial answer — not a complete-answer pass"),
  ).toBeInTheDocument();
  expect(screen.getByText("penalty schedule")).toBeInTheDocument();
});

test("distinguishes server processing, first token, stream completion, and message refresh", () => {
  const message: Message = {
    id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
    project_id: projectFixture.id,
    conversation_id: conversationFixture.id,
    role: "assistant",
    content: "Refunds are accepted within thirty days. [1]",
    finish_reason: "stop",
    input_tokens: 10,
    output_tokens: 8,
    prompt_version: "v17",
    embedding_set_version: 1,
    provider: "test",
    model: "test",
    metadata: { lifecycle: { processing_ms: 321, version: "turn.v1" } },
    source_provenance: "knowledge",
    citations: [],
    claims: [],
    grounded: false,
    insufficient_evidence_reason: null,
    created_at: now,
    updated_at: now,
  };

  renderOperatorComponent(
    <MessageInspector
      message={message}
      run={{
        turn: { user_message: { ...message, role: "user" }, assistant_message: message },
        expected: "",
        passed: false,
        elapsedMs: 1800,
        deliveryTiming: {
          requestStartedAt: 1000,
          responseHeadersAt: 1100,
          firstAnswerTokenAt: 1400,
          doneReceivedAt: 1700,
          streamClosedAt: 1710,
          persistedMessageFetchedAt: 1900,
        },
      }}
    />,
  );

  expect(screen.getAllByText(/321 ms server processing/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/400 ms to first answer token/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/700 ms to stream completion/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/190 ms message refresh/).length).toBeGreaterThan(0);
  expect(screen.queryByText(/first useful answer/i)).not.toBeInTheDocument();
});

test("routes to Test Lab, keeps project selection, and derives Journey progress from backend state", async () => {
  mockLabBase();
  renderOperatorComponent(<OperatorConsoleApp />, `/lab?project=${projectFixture.id}&tab=journey`);
  expect(await screen.findByRole("heading", { name: "Test Lab", level: 1 })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Test Lab" })).toHaveClass("nav-link--active");
  expect(
    await screen.findByText(/policy.txt is ready/, {}, { timeout: 5_000 }),
  ).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Processing" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Retrieval" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Chat" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Results" })).toBeInTheDocument();
  expect(screen.getByRole("combobox", { name: "Project" })).toHaveValue(projectFixture.id);
  expect(screen.getByText(/Active build is 88888888/)).toBeInTheDocument();
});

test("distinguishes an accepted upload from terminal processing success", async () => {
  mockLabBase();
  const upload = vi.spyOn(operatorApiClient, "uploadDocument").mockResolvedValue({
    ...documentFixture,
    status: "queued",
  });
  renderOperatorComponent(
    <OperatorConsoleApp />,
    `/lab?project=${projectFixture.id}&tab=documents`,
  );
  await userEvent.selectOptions(await screen.findByLabelText("OCR language"), "bn");
  const picker = (await screen.findByText("Drop a document here")).closest("label")!;
  const fileInput = picker.querySelector("input[type=file]") as HTMLInputElement;
  await userEvent.upload(
    fileInput,
    new File(["refund policy"], "policy.txt", { type: "text/plain" }),
  );
  expect(upload).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Submit document" }));
  expect(await screen.findByText("Request accepted")).toBeInTheDocument();
  expect(upload).toHaveBeenCalledWith(projectFixture.id, expect.any(File), "bn");
  expect(screen.getByText("Processing finished successfully")).toBeInTheDocument();
  expect(
    screen
      .getAllByRole("link", { name: jobFixture.id })
      .some(
        (link) =>
          link.getAttribute("href") === `/jobs?project=${projectFixture.id}&job=${jobFixture.id}`,
      ),
  ).toBe(true);
});

test("forwards the selected OCR language when reprocessing", async () => {
  mockLabBase();
  const reprocess = vi.spyOn(operatorApiClient, "reprocessDocument").mockResolvedValue({
    ...documentFixture,
    status: "queued",
  });
  renderOperatorComponent(
    <OperatorConsoleApp />,
    `/lab?project=${projectFixture.id}&tab=documents`,
  );

  await userEvent.selectOptions(await screen.findByLabelText("OCR language"), "bn");
  await userEvent.click(screen.getByRole("button", { name: "Reprocess" }));

  expect(reprocess).toHaveBeenCalledWith(projectFixture.id, documentFixture.id, "bn");
});

test("marks expected search words pass and exposes active build and result metadata", async () => {
  mockLabBase();
  vi.spyOn(operatorApiClient, "search").mockResolvedValue({
    query: "refund",
    top_k: 5,
    diagnostics: {
      strategy: "hybrid",
      duration_ms: 14,
      rerank_requested: false,
      rerank_status: "not_requested",
      duplicate_suppression_input_count: 1,
      duplicate_suppression_removed_count: 0,
      diversity_backfilled_count: 0,
      source_metadata_generation: 0,
      source_policy_configured_mode: "off",
      source_policy_deployment_cap: "enforce",
      source_policy_effective_mode: "off",
      source_policy_status: "off",
    },
    results: [
      {
        chunk_id: "77777777-7777-7777-7777-777777777777",
        document_id: documentFixture.id,
        chunk_index: 0,
        content: "Refund requests are accepted within thirty days.",
        score: 0.91,
        filename: documentFixture.filename,
        page_number: 1,
        char_start: 0,
        char_end: 51,
        metadata: {},
      },
    ],
  } as never);
  renderOperatorComponent(<OperatorConsoleApp />, `/lab?project=${projectFixture.id}&tab=search`);
  await userEvent.type(await screen.findByLabelText("Query"), "refund");
  await userEvent.type(screen.getByLabelText("Expected words (optional)"), "thirty days");
  await userEvent.click(screen.getAllByRole("button", { name: "Search" }).at(-1)!);
  expect(await screen.findByText(/Expected words “thirty days” were found/)).toBeInTheDocument();
  expect(screen.getByText(/active build 88888888/)).toBeInTheDocument();
  expect(screen.getByText(/Page 1 · chunk 0 · score 0.9100/)).toBeInTheDocument();
});

test("marks expected search words as needs attention when no returned chunk contains them", async () => {
  mockLabBase();
  vi.spyOn(operatorApiClient, "search").mockResolvedValue({
    query: "refund",
    top_k: 5,
    diagnostics: {
      strategy: "hybrid",
      duration_ms: 8,
      rerank_requested: false,
      rerank_status: "not_requested",
      duplicate_suppression_input_count: 1,
      duplicate_suppression_removed_count: 0,
      diversity_backfilled_count: 0,
      source_metadata_generation: 0,
      source_policy_configured_mode: "off",
      source_policy_deployment_cap: "enforce",
      source_policy_effective_mode: "off",
      source_policy_status: "off",
    },
    results: [
      {
        chunk_id: "77777777-7777-7777-7777-777777777777",
        document_id: documentFixture.id,
        chunk_index: 0,
        content: "A returned chunk without the assertion phrase.",
        score: 0.5,
        filename: documentFixture.filename,
        page_number: null,
        char_start: null,
        char_end: null,
        metadata: {},
      },
    ],
  } as never);
  renderOperatorComponent(<OperatorConsoleApp />, `/lab?project=${projectFixture.id}&tab=search`);
  await userEvent.type(await screen.findByLabelText("Query"), "refund");
  await userEvent.type(screen.getByLabelText("Expected words (optional)"), "thirty days");
  await userEvent.click(screen.getAllByRole("button", { name: "Search" }).at(-1)!);
  expect(
    await screen.findByText(/Expected words “thirty days” were not found/),
  ).toBeInTheDocument();
  expect(screen.getByText("needs attention")).toBeInTheDocument();
});

test.each([
  ["", ""],
  ["Use items[0], field [1] and [1, 2].", "field"],
  ["Tk 400,000", "400,000"],
  ["৪,০০,০০০ টাকা", "different"],
])("renders grounded citations and checks applicability on submit %s", async (amount, expected) => {
  mockLabBase();
  const conversationId = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa";
  vi.spyOn(operatorApiClient, "createConversation").mockResolvedValue({
    id: conversationId,
    project_id: projectFixture.id,
    title: "Test Lab",
    provider: null,
    model: null,
    temperature: null,
    system_prompt_version: null,
    active_config_snapshot_id: null,
    last_message_at: null,
    is_active: true,
    deleted_at: null,
    deleted_by: null,
    created_at: now,
    updated_at: now,
  });
  vi.spyOn(operatorApiClient, "getMessages").mockResolvedValue({
    items: [],
    total: 0,
    limit: 200,
    offset: 0,
  });
  const userMessage: Message = {
    id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
    project_id: projectFixture.id,
    conversation_id: conversationId,
    role: "user",
    content: "What is the policy?",
    finish_reason: null,
    input_tokens: null,
    output_tokens: null,
    prompt_version: null,
    embedding_set_version: null,
    provider: null,
    model: null,
    metadata: {},
    source_provenance: "none",
    citations: [],
    claims: [],
    grounded: null,
    insufficient_evidence_reason: null,
    created_at: now,
    updated_at: now,
  };
  vi.spyOn(operatorApiClient, "sendMessage").mockResolvedValue({
    user_message: userMessage,
    assistant_message: {
      ...userMessage,
      id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
      role: "assistant",
      claims: amount.includes("items[0]")
        ? ["## Refund policy", "| Refund request | Thirty days"].map((text, index) => ({
            claim_id: String(index + 1),
            text,
            grounded: true,
            verification: "supported" as const,
            verification_method: "direct_source_entailment",
            evidence: [{ filename: documentFixture.filename, citation_index: 1 }],
          }))
        : [],
      content: [
        "## Refund policy [1]",
        amount,
        "",
        "Refunds are accepted within **thirty days**.",
        "",
        "| Requirement | Deadline |",
        "| --- | --- |",
        "| Refund request | Thirty days [1] |",
        "",
        "- ",
      ].join("\n"),
      grounded: true,
      terminal_outcome: amount
        ? {
            outcome: "answered",
            reason_code: "verified_answer",
            coverage: "complete",
            unresolved_requirement_ids: [],
          }
        : null,
      notices: amount
        ? [{ kind: "unresolved_applicability", language: "en", text: "Applicability unresolved" }]
        : [],
      citations: [
        {
          source_kind: "knowledge",
          chunk_id: "77777777-7777-7777-7777-777777777777",
          document_id: documentFixture.id,
          project_id: projectFixture.id,
          filename: documentFixture.filename,
          chunk_index: 0,
          page_number: 1,
          char_start: 0,
          char_end: 51,
          score: 0.91,
          chunk_hash: "d".repeat(64),
          excerpt: "Refund requests are accepted within thirty days.",
        },
      ],
    },
  });
  renderOperatorComponent(<OperatorConsoleApp />, `/lab?project=${projectFixture.id}&tab=messages`);
  await userEvent.click(
    (await screen.findAllByRole("button", { name: "New test conversation" })).at(-1)!,
  );
  await userEvent.type(await screen.findByLabelText("Message"), "What is the policy?");
  expect(screen.getByRole("button", { name: "Stream live" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await userEvent.click(screen.getByRole("button", { name: "Regular" }));
  if (expected) await userEvent.type(screen.getByLabelText("Expected answer words"), expected);
  await userEvent.click(screen.getByRole("button", { name: "Send message" }));
  if (amount) {
    expect(await screen.findByLabelText("Answer checks")).toHaveTextContent(
      "Partial answer · Grounding supported · Partial",
    );
    expect(document.querySelector(".lab-verification--pass")).toBeNull();
    expect(screen.getByText(/expected words (matched|did not match)/)).toHaveTextContent(
      expected === "different" ? "did not match" : "matched",
    );
  } else expect(await screen.findByText("Answer with citations")).toBeInTheDocument();
  expect(screen.getByLabelText("1 citations")).toHaveTextContent("[1] policy.txt");
  expect(screen.getByRole("heading", { name: /Refund policy/ })).toBeInTheDocument();
  expect(screen.getByRole("table")).toHaveTextContent("Refund request");
  if (amount.includes("items[0]")) expect(screen.getByText(amount)).toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: "Open citation 1: policy.txt" })).toHaveLength(2);
  expect(screen.getByText(/characters 0–51 · chunk 0/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open source record" })).toHaveAttribute(
    "href",
    `/lab?project=${projectFixture.id}&tab=documents&document=${documentFixture.id}`,
  );
});

test("allows grounded chat when an active build exists even if documents are still chunked", async () => {
  mockLabBase({ documents: [{ ...documentFixture, status: "chunked" }] });
  renderOperatorComponent(<OperatorConsoleApp />, `/lab?project=${projectFixture.id}&tab=messages`);
  expect(await screen.findByRole("heading", { name: "Ask the corpus" })).toBeInTheDocument();
  await waitFor(() => {
    expect(screen.queryByText("No active searchable corpus")).not.toBeInTheDocument();
  });
});

test("cannot send into the previous conversation while a new one is being created", async () => {
  mockLabBase();
  const conversation = {
    id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    project_id: projectFixture.id,
    title: "First test",
  };
  let finishCreate!: (value: never) => void;
  vi.spyOn(operatorApiClient, "createConversation")
    .mockResolvedValueOnce(conversation as never)
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finishCreate = resolve;
        }),
    );
  vi.spyOn(operatorApiClient, "getMessages").mockResolvedValue({
    items: [],
    total: 0,
    limit: 200,
    offset: 0,
  });
  const send = vi.spyOn(operatorApiClient, "sendMessage");
  renderOperatorComponent(<OperatorConsoleApp />, `/lab?project=${projectFixture.id}&tab=messages`);
  await userEvent.click(
    (await screen.findAllByRole("button", { name: "New test conversation" })).at(-1)!,
  );
  const composer = await screen.findByLabelText("Message");
  await userEvent.type(composer, "Calculate my tax");
  await userEvent.click(screen.getByRole("button", { name: "New test conversation" }));
  expect(composer).toBeDisabled();
  expect(screen.getByRole("button", { name: "Send message" })).toBeDisabled();
  fireEvent.submit(composer.closest("form")!);
  expect(send).not.toHaveBeenCalled();
  finishCreate({ ...conversation, id: "dddddddd-dddd-dddd-dddd-dddddddddddd" } as never);
  await waitFor(() => expect(screen.getByLabelText("Message")).toBeEnabled());
  expect(send).not.toHaveBeenCalled();
});

test("renders an explicit valid refusal when retrieval evidence is insufficient", async () => {
  mockLabBase();
  const conversationId = "dddddddd-dddd-dddd-dddd-dddddddddddd";
  vi.spyOn(operatorApiClient, "createConversation").mockResolvedValue({
    id: conversationId,
    project_id: projectFixture.id,
    title: "Refusal test",
    provider: null,
    model: null,
    temperature: null,
    system_prompt_version: null,
    active_config_snapshot_id: null,
    last_message_at: null,
    is_active: true,
    deleted_at: null,
    deleted_by: null,
    created_at: now,
    updated_at: now,
  });
  vi.spyOn(operatorApiClient, "getMessages").mockResolvedValue({
    items: [],
    total: 0,
    limit: 200,
    offset: 0,
  });
  const userMessage: Message = {
    id: "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee",
    project_id: projectFixture.id,
    conversation_id: conversationId,
    role: "user",
    content: "What is not in the corpus?",
    finish_reason: null,
    input_tokens: null,
    output_tokens: null,
    prompt_version: null,
    embedding_set_version: null,
    provider: null,
    model: null,
    metadata: {},
    source_provenance: "none",
    citations: [],
    claims: [],
    grounded: null,
    insufficient_evidence_reason: null,
    created_at: now,
    updated_at: now,
  };
  vi.spyOn(operatorApiClient, "sendMessage").mockResolvedValue({
    user_message: userMessage,
    assistant_message: {
      ...userMessage,
      id: "ffffffff-ffff-ffff-ffff-ffffffffffff",
      role: "assistant",
      content: "I do not have enough evidence to answer.",
      finish_reason: "insufficient_evidence",
      grounded: false,
      insufficient_evidence_reason: "no_retrieval_results",
    },
  });
  renderOperatorComponent(<OperatorConsoleApp />, `/lab?project=${projectFixture.id}&tab=messages`);
  await userEvent.click(
    (await screen.findAllByRole("button", { name: "New test conversation" })).at(-1)!,
  );
  await userEvent.type(await screen.findByLabelText("Message"), "What is not in the corpus?");
  await userEvent.click(screen.getByRole("button", { name: "Regular" }));
  await userEvent.click(screen.getByRole("button", { name: "Send message" }));
  expect(await screen.findByText("Task unanswered / insufficient evidence")).toBeInTheDocument();
  expect(screen.getByText("no retrieval results")).toBeInTheDocument();
});

test("requires the exact filename before enabling irreversible purge and shows API request facts", async () => {
  mockLabBase();
  renderOperatorComponent(
    <OperatorConsoleApp />,
    `/lab?project=${projectFixture.id}&tab=documents`,
  );
  const purge = await screen.findByRole("button", { name: "Purge" });
  expect(purge).toBeDisabled();
  expect(screen.getByText(/Type the exact filename to enable Purge/)).toBeInTheDocument();
  await userEvent.type(screen.getByLabelText("Purge confirmation"), "wrong.txt");
  expect(purge).toBeDisabled();
  await userEvent.clear(screen.getByLabelText("Purge confirmation"));
  await userEvent.type(screen.getByLabelText("Purge confirmation"), documentFixture.filename);
  expect(purge).toBeEnabled();
  expect(screen.getByText("Filename confirmed. This cannot be undone.")).toBeInTheDocument();

  vi.spyOn(operatorApiClient, "purgeDocument").mockRejectedValue(
    new OperatorApiError("Purge was rejected.", 409, "document_purge_conflict", "req-123"),
  );
  await userEvent.click(purge);
  const alert = await screen.findByRole("alert");
  expect(within(alert).getByText("Code: document_purge_conflict")).toBeInTheDocument();
  expect(within(alert).getByText("Request ID: req-123")).toBeInTheDocument();
});

test("keeps Bangla filenames matchable for purge confirmation", async () => {
  const banglaName = "অর্থ সংক্রান্ত কতিপয় আইন (দ্বিতীয় সংশোধন) অধ্যাদেশ, ২০২৫.pdf";
  mockLabBase({ documents: [{ ...documentFixture, filename: banglaName }] });
  const user = userEvent.setup();
  const writeText = vi.spyOn(navigator.clipboard, "writeText");
  renderOperatorComponent(
    <OperatorConsoleApp />,
    `/lab?project=${projectFixture.id}&tab=documents`,
  );
  expect(await screen.findByRole("heading", { name: banglaName })).toBeInTheDocument();
  const purge = await screen.findByRole("button", { name: "Purge" });
  expect(purge).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Copy filename" }));
  expect(writeText).toHaveBeenCalledWith(banglaName);
  await user.click(screen.getByLabelText("Purge confirmation"));
  await user.paste();
  expect(screen.getByLabelText("Purge confirmation")).toHaveValue(banglaName);
  expect(purge).toBeEnabled();
});

test("uploads a file as the latest revision of an existing source", async () => {
  mockLabBase();
  const user = userEvent.setup();
  const revisionId = "55555555-5555-5555-5555-555555555555";
  vi.spyOn(operatorApiClient, "getSourceState").mockResolvedValue({
    project_id: projectFixture.id,
    generation: 1,
    current_generation: 1,
    items: [
      {
        document_id: documentFixture.id,
        activation: {
          id: "44444444-4444-4444-4444-444444444444",
          project_id: projectFixture.id,
          document_id: documentFixture.id,
          source_revision_id: revisionId,
          generation: 1,
          activated_by: "test-admin",
          reason: "Initial",
          created_at: now,
        },
        revision: {
          id: revisionId,
          project_id: projectFixture.id,
          document_id: documentFixture.id,
          source_group_id: "66666666-6666-6666-6666-666666666666",
          revision_number: 1,
          revision_label: "Initial",
          title: "Existing ordinance",
          source_type: null,
          published_date: null,
          effective_from: null,
          effective_to: null,
          lifecycle_status: "active",
          source_role: "primary",
          change_reason: "Initial",
          created_by: "test-admin",
          content_hash: "d".repeat(64),
          created_at: now,
          relationships: [],
          warnings: [],
        },
      },
    ],
  });
  const upload = vi.spyOn(operatorApiClient, "uploadDocument").mockResolvedValue({
    ...documentFixture,
    id: "99999999-9999-9999-9999-999999999999",
    status: "queued",
  });
  renderOperatorComponent(
    <OperatorConsoleApp />,
    `/lab?project=${projectFixture.id}&tab=documents`,
  );
  await user.click(await screen.findByText("Source versioning"));
  await user.selectOptions(
    screen.getByLabelText("Source treatment"),
    "Whole-document replacement (excludes the earlier edition)",
  );
  await user.selectOptions(screen.getByLabelText("Existing source"), revisionId);
  await user.selectOptions(screen.getByLabelText("Source role"), "supporting");
  await user.selectOptions(screen.getByLabelText("Source lifecycle"), "draft");
  await user.click(screen.getByLabelText("Source type"));
  await user.paste("Ordinance");
  fireEvent.change(screen.getByLabelText("Published"), { target: { value: "2023-07-01" } });
  fireEvent.change(screen.getByLabelText("Effective from"), { target: { value: "2023-07-01" } });
  fireEvent.change(screen.getByLabelText("Effective to"), { target: { value: "2024-06-30" } });
  await user.click(screen.getByLabelText("Change reason"));
  await user.paste("Annual update");
  const picker = screen.getByText("Drop a document here").closest("label")!;
  const fileInput = picker.querySelector("input[type=file]") as HTMLInputElement;
  await user.upload(
    fileInput,
    new File(["revised ordinance"], "ordinance-v2.pdf", { type: "application/pdf" }),
  );
  await user.click(screen.getByRole("button", { name: "Submit document" }));
  expect(upload).toHaveBeenCalledWith(
    projectFixture.id,
    expect.any(File),
    undefined,
    expect.objectContaining({
      activate: true,
      create_new_group: false,
      source_group_id: "66666666-6666-6666-6666-666666666666",
      source_role: "supporting",
      lifecycle_status: "draft",
      source_type: "Ordinance",
      published_date: "2023-07-01",
      effective_from: "2023-07-01",
      effective_to: "2024-06-30",
      change_reason: "Annual update",
      relationships: [
        {
          relationship_type: "replaces",
          target_revision_id: revisionId,
          review_provenance: { whole_document_replacement: "declared" },
        },
      ],
    }),
  );
});

test("corrects source treatment in Test Lab without triggering document processing", async () => {
  mockLabBase();
  const user = userEvent.setup();
  const sourceState: SourceState = {
    project_id: projectFixture.id,
    generation: 1,
    current_generation: 1,
    items: [
      {
        document_id: documentFixture.id,
        activation: {
          id: "44444444-4444-4444-4444-444444444444",
          project_id: projectFixture.id,
          document_id: documentFixture.id,
          source_revision_id: "55555555-5555-5555-5555-555555555555",
          generation: 1,
          activated_by: "test-admin",
          reason: "Initial",
          created_at: now,
        },
        revision: {
          id: "55555555-5555-5555-5555-555555555555",
          project_id: projectFixture.id,
          document_id: documentFixture.id,
          source_group_id: "66666666-6666-6666-6666-666666666666",
          revision_number: 1,
          revision_label: "Initial",
          title: "Existing ordinance",
          source_type: "Ordinance",
          published_date: "2023-07-01",
          effective_from: "2023-07-01",
          effective_to: null,
          lifecycle_status: "active",
          source_role: "primary",
          change_reason: "Initial",
          created_by: "test-admin",
          content_hash: "d".repeat(64),
          created_at: now,
          relationships: [],
          warnings: [],
        },
      },
    ],
  };
  vi.mocked(operatorApiClient.getSourceState).mockResolvedValue(sourceState);
  const createRevision = vi.spyOn(operatorApiClient, "createSourceRevision").mockResolvedValue({
    revision: sourceState.items[0]!.revision,
    activation: sourceState.items[0]!.activation,
  });
  const reprocess = vi.spyOn(operatorApiClient, "reprocessDocument");

  renderOperatorComponent(
    <OperatorConsoleApp />,
    `/lab?project=${projectFixture.id}&tab=documents`,
  );

  await user.click(await screen.findByRole("button", { name: "Correct metadata" }));
  await user.click(screen.getByPlaceholderText("Why this metadata was corrected"));
  await user.paste("Correct treatment");
  await user.click(screen.getByRole("button", { name: "Save metadata correction" }));

  await waitFor(() => expect(createRevision).toHaveBeenCalledTimes(1));
  expect(createRevision).toHaveBeenCalledWith(
    projectFixture.id,
    documentFixture.id,
    expect.objectContaining({
      create_new_group: false,
      change_reason: "Correct treatment",
      relationships: [],
    }),
  );
  expect(reprocess).not.toHaveBeenCalled();
});
