import { SourceDateInput } from "../sources/SourceDateInput";
import { ConversationSettings } from "./ConversationSettings";
import { EvidenceSummary } from "./EvidenceSummary";
import { verifySavedSourceDates } from "../sources/sourceUploadMetadata";
import { SourceModificationPicker } from "../sources/SourceModificationPicker";
import {
  Activity,
  Check,
  ChevronRight,
  Clipboard,
  Clock,
  Copy,
  FileText,
  FlaskConical,
  GitBranch,
  MessageSquare,
  Plus,
  Quote,
  Search,
  Send,
  Sparkles,
  UploadCloud,
  X,
} from "lucide-react";
import {
  type DragEvent,
  type FormEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  operatorApiClient,
  OperatorApiError,
  type ChatTurn,
  type Document,
  type Job,
  type Message,
  type Project,
  type SearchResponse,
  type SourceState,
  type StreamDeliveryTiming,
} from "../../api/operatorApiClient";
import {
  useCreateConversation,
  useConversations,
  useDocumentLifecycleAction,
  useDocuments,
  useIndexBuilds,
  useJobs,
  useMessages,
  useProjects,
  useSearch,
  useSendMessage,
  useSourceState,
  useStreamMessage,
  useUploadDocument,
} from "../../api/operatorConsoleQueries";
import { EmptyState, ErrorState, LoadingState } from "../../components/QueryStatePanel";
import { ProjectSelector } from "../../components/ProjectSelector";
import { StatusBadge } from "../../components/StatusBadge";
import { formatBytes, formatDate, formatDuration, shortId } from "../../shared/formatters";
import { CorpusLifecycleActions } from "../projects/CorpusLifecycleActions";
import {
  buildSourceUploadMetadata,
  sourceModifications,
  type SourceModification,
  buildSourceMetadataCorrection,
  hasInvalidEffectiveInterval,
  sourceMetadataDraftFromRevision,
  type SourceMetadataDraft,
  type SourceCorrectionTreatment,
  type SourceUploadMode,
} from "../sources/sourceUploadMetadata";

const tabs = ["journey", "documents", "search", "messages", "lifecycle"] as const;
type LabTab = (typeof tabs)[number];
const tabDetails = {
  journey: { label: "Journey", icon: FlaskConical },
  documents: { label: "Documents", icon: FileText },
  search: { label: "Search", icon: Search },
  messages: { label: "Messages", icon: MessageSquare },
  lifecycle: { label: "Lifecycle", icon: GitBranch },
} satisfies Record<LabTab, { label: string; icon: typeof FlaskConical }>;
type ActivityOutcome = "accepted" | "running" | "passed" | "failed" | "warning";

type LabActivity = {
  id: string;
  timestamp: string;
  name: string;
  outcome: ActivityOutcome;
  projectId: string;
  documentId?: string;
  jobId?: string;
  buildId?: string;
  conversationId?: string;
  code?: string;
  requestId?: string | null;
  detail?: string;
  result?: Record<string, unknown> | null;
  tab?: LabTab;
};

type SearchRun = {
  response: SearchResponse;
  expected: string;
  passed: boolean;
  elapsedMs: number;
  buildId: string | null;
};

type MessageRun = {
  turn: ChatTurn;
  expected: string;
  passed: boolean;
  usefulPartial?: boolean;
  elapsedMs: number;
  deliveryTiming?: StreamDeliveryTiming;
};

function answerStatus(message: Message, expected = "") {
  const terminal = message.terminal_outcome;
  const repair = message.metadata?.knowledge_repair as Record<string, unknown> | undefined;
  const inherited = message.metadata?.inherited_coverage as Record<string, unknown> | undefined;
  const legacyPartial = (message.metadata?.partial_answer ||
    repair?.partial_answer ||
    inherited?.partial_answer) as Record<string, unknown> | undefined;
  const scopeGap =
    terminal?.requested_scope?.applicability_requested !== false &&
    message.notices?.some((notice) => notice.kind === "unresolved_applicability");
  const partial = terminal
    ? scopeGap || terminal.outcome === "partial" || terminal.coverage === "partial"
    : Boolean(legacyPartial || inherited?.coverage_partial || inherited?.coverage === "partial");
  const supported = message.grounded === true && Boolean(message.citations?.length);
  const refusal = Boolean(message.insufficient_evidence_reason);
  const pending = Boolean(terminal?.unresolved_requirement_ids?.length);
  const complete = terminal?.coverage === "complete" && !pending && !partial;
  const expectedMatches =
    !expected.trim() ||
    message.content.toLocaleLowerCase().includes(expected.trim().toLocaleLowerCase());
  const delivery =
    scopeGap && terminal?.outcome === "answered"
      ? "Partial answer"
      : terminal
        ? {
            answered: "Answered",
            partial: "Partial answer",
            needs_input: "Needs input",
            insufficient_evidence: "Insufficient evidence",
            unresolved_authority: "Needs source review",
            verification_failed: "Verification failed",
            timed_out: "Timed out",
          }[terminal.outcome]
        : null;
  const failed =
    refusal ||
    message.notices?.some((notice) =>
      [
        "verification_failed",
        "insufficient_evidence",
        "unresolved_authority",
        "unfulfilled_requirements",
      ].includes(notice.kind),
    ) ||
    terminal?.failure_stage ||
    isCoverageVerificationFailure(message) ||
    message.claims?.some(
      (c) =>
        c.claim_kind !== "coverage_scope" &&
        (c.verification !== "supported" || c.grounded === false),
    );
  const usefulPartial =
    partial && supported && !refusal && (!terminal || delivery === "Partial answer");
  return {
    delivery,
    partial,
    legacyPartial,
    supported,
    expectedMatches,
    usefulPartial,
    grounding: supported ? "Supported" : message.grounded == null ? "Unknown" : "Unsupported",
    completeness: complete
      ? "Complete"
      : partial
        ? "Partial"
        : pending || terminal?.coverage === "incomplete"
          ? "Incomplete"
          : "Completeness unknown",
    passed: Boolean(
      terminal?.outcome === "answered" && complete && supported && !failed && expectedMatches,
    ),
  };
}

function errorFacts(error: unknown) {
  return error instanceof OperatorApiError
    ? { code: error.code, requestId: error.requestId, detail: error.message }
    : { code: "request_failed", requestId: null, detail: (error as Error).message };
}

function isStreamCancellation(error: unknown): boolean {
  return error instanceof OperatorApiError && error.code === "stream_cancelled";
}

const pipelineStages = [
  { status: "uploaded", label: "Upload" },
  { status: "parsing", label: "Parse" },
  { status: "chunking", label: "Chunk" },
  { status: "embedding", label: "Embed" },
  { status: "indexing", label: "Index" },
  { status: "ready", label: "Ready" },
] as const;

const pipelineIndex: Record<string, number> = {
  uploaded: 0,
  queued: 0,
  parsing: 1,
  chunking: 2,
  chunked: 2,
  embedding: 3,
  embedded: 3,
  indexing: 4,
  ready: 5,
  failed: -1,
  deleting: -1,
  purging: -1,
};

function pickLabDocument(documents: Document[], selectedId: string) {
  if (!documents.length) return undefined;
  const explicit = documents.find((document) => document.id === selectedId);
  if (explicit) return explicit;
  return (
    documents.find((document) => document.status === "ready") ??
    documents.find((document) => !["failed", "deleting", "purging"].includes(document.status)) ??
    documents[0]
  );
}

function filenamesMatch(typed: string, stored: string) {
  return typed.normalize("NFC") === stored.normalize("NFC");
}

function filenameLang(name: string) {
  return /[\u0980-\u09FF]/.test(name) ? "bn" : undefined;
}

function Filename({ name }: { name: string }) {
  return (
    <span className="lab-filename" dir="auto" lang={filenameLang(name)} title={name}>
      {name}
    </span>
  );
}

function sourceForDocument(sourceState: SourceState | undefined, documentId: string) {
  return sourceState?.items.find((item) => item.document_id === documentId);
}

function CopyableId({ value, label }: { value: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="lab-id"
      title={`${label ? `${label}: ` : ""}${value}`}
      onClick={() => {
        void navigator.clipboard.writeText(value).then(() => {
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1200);
        });
      }}
    >
      <code>{shortId(value)}</code>
      {copied ? <Check size={11} aria-hidden="true" /> : <Copy size={11} aria-hidden="true" />}
      <span className="sr-only">{copied ? "Copied" : `Copy ${label ?? "id"}`}</span>
    </button>
  );
}

function CopyFilename({ filename }: { filename: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="button button--secondary button--compact"
      onClick={() => {
        void navigator.clipboard.writeText(filename).then(() => {
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1200);
        });
      }}
    >
      {copied ? "Copied" : "Copy filename"}
    </button>
  );
}

function ApiFailure({ error }: { error: Error }) {
  const typed = error instanceof OperatorApiError ? error : null;
  return (
    <div className="failure-box lab-failure" role="alert">
      <strong>{error.message}</strong>
      <span>Code: {typed?.code ?? "request_failed"}</span>
      <span>Request ID: {typed?.requestId ?? "Not provided"}</span>
    </div>
  );
}

export function TestLab() {
  const projects = useProjects();
  const [params, setParams] = useSearchParams();
  const requestedProjectId = params.get("project") ?? "";
  const requestedTab = params.get("tab") as LabTab | null;
  const requestedConversationId = params.get("conversation") ?? "";
  const requestedDocumentId = params.get("document") ?? "";
  const requestedJobId = params.get("job") ?? "";
  const tab = requestedTab && tabs.includes(requestedTab) ? requestedTab : "journey";
  const [activities, setActivities] = useState<LabActivity[]>([]);
  const [activityOpen, setActivityOpen] = useState(false);
  const [selectedDocumentId, setSelectedDocumentId] = useState(requestedDocumentId);
  const [latestJobId, setLatestJobId] = useState(requestedJobId);
  const [conversationId, setConversationId] = useState(requestedConversationId);
  const [searchRun, setSearchRun] = useState<SearchRun | null>(null);
  const [messageRun, setMessageRun] = useState<MessageRun | null>(null);

  const projectId = useMemo(() => {
    const items = projects.data?.items ?? [];
    return items.some((project) => project.id === requestedProjectId)
      ? requestedProjectId
      : (items[0]?.id ?? "");
  }, [projects.data, requestedProjectId]);

  useEffect(() => {
    if (!projectId || projectId === requestedProjectId) return;
    setParams(
      (current) => {
        current.set("project", projectId);
        if (!current.get("tab")) current.set("tab", "journey");
        return current;
      },
      { replace: true },
    );
  }, [projectId, requestedProjectId, setParams]);

  useEffect(() => {
    setConversationId(requestedConversationId);
    setMessageRun(null);
  }, [requestedConversationId]);

  useEffect(() => setSelectedDocumentId(requestedDocumentId), [requestedDocumentId]);
  useEffect(() => setLatestJobId(requestedJobId), [requestedJobId]);

  const pollCorpus = tab === "documents" || tab === "journey" || tab === "lifecycle";
  const documents = useDocuments(projectId, pollCorpus);
  const jobs = useJobs(projectId, "", "", pollCorpus);
  const builds = useIndexBuilds(projectId, tab === "lifecycle" || tab === "journey");
  const selectedProject = projects.data?.items.find((project) => project.id === projectId);
  const selectedDocument = pickLabDocument(documents.data?.items ?? [], selectedDocumentId);
  const latestJob = jobs.data?.items.find((job) => job.id === latestJobId) ?? jobs.data?.items[0];
  const activeBuild = builds.data?.items.find((build) => build.id === builds.data.active_build_id);
  const hasActiveCorpus = Boolean(activeBuild && activeBuild.chunk_count > 0);

  const addActivity = useCallback((item: Omit<LabActivity, "id" | "timestamp">) => {
    setActivities((current) => [
      { ...item, id: crypto.randomUUID(), timestamp: new Date().toISOString() },
      ...current,
    ]);
  }, []);

  useEffect(() => {
    if (!jobs.data?.items.length) return;
    setActivities((current) => {
      let changed = false;
      const next = current.map((item) => {
        if (!item.jobId) return item;
        const job = jobs.data.items.find((candidate) => candidate.id === item.jobId);
        if (!job) return item;
        const outcome: ActivityOutcome = ["queued", "running", "retry_scheduled"].includes(
          job.state,
        )
          ? "running"
          : job.state === "succeeded"
            ? "passed"
            : "failed";
        if (
          outcome === item.outcome &&
          job.failure_code === item.code &&
          job.result === item.result
        )
          return item;
        changed = true;
        return {
          ...item,
          outcome,
          code: job.failure_code ?? item.code,
          detail: job.failure_message ?? item.detail,
          result: job.result,
        };
      });
      return changed ? next : current;
    });
  }, [jobs.data]);

  const chooseTab = (next: LabTab) => {
    setParams((current) => {
      if (projectId) current.set("project", projectId);
      current.set("tab", next);
      return current;
    });
  };

  const chooseProject = (next: string) => {
    setSelectedDocumentId("");
    setLatestJobId("");
    setConversationId("");
    setSearchRun(null);
    setMessageRun(null);
    setParams((current) => {
      current.set("project", next);
      current.set("tab", tab);
      current.delete("conversation");
      current.delete("document");
      current.delete("job");
      return current;
    });
  };

  const chooseConversation = useCallback(
    (next: string) => {
      setConversationId(next);
      setMessageRun(null);
      setParams((current) => {
        if (projectId) current.set("project", projectId);
        current.set("tab", "messages");
        if (next) current.set("conversation", next);
        else current.delete("conversation");
        return current;
      });
    },
    [projectId, setParams],
  );

  if (projects.isPending) return <LoadingState label="Loading Test Lab projects" />;
  if (projects.isError)
    return <ErrorState error={projects.error} retry={() => void projects.refetch()} />;

  return (
    <div className="lab-shell">
      <LabHeader
        projects={projects.data.items}
        projectId={projectId}
        selectedProjectName={selectedProject?.name}
        document={selectedDocument}
        job={latestJob}
        activeBuildId={builds.data?.active_build_id ?? null}
        conversationId={conversationId}
        activityCount={activities.length}
        onProjectChange={chooseProject}
        onActivity={() => setActivityOpen(true)}
      />
      {projectId ? (
        <>
          <nav className="lab-tabs" aria-label="Test Lab sections">
            {tabs.map((name) => {
              const Icon = tabDetails[name].icon;
              return (
                <button
                  key={name}
                  type="button"
                  title={tabDetails[name].label}
                  aria-current={tab === name ? "page" : undefined}
                  className={tab === name ? "lab-tab lab-tab--active" : "lab-tab"}
                  onClick={() => chooseTab(name)}
                >
                  <Icon size={15} aria-hidden="true" />
                  <span>{tabDetails[name].label}</span>
                </button>
              );
            })}
          </nav>
          {tab === "journey" && (
            <JourneyTab
              document={selectedDocument}
              latestJob={latestJob}
              searchRun={searchRun}
              messageRun={messageRun}
              builds={builds.data}
              activities={activities.filter((item) => item.projectId === projectId)}
              onNavigate={chooseTab}
            />
          )}
          {tab === "documents" && (
            <DocumentsTab
              projectId={projectId}
              documents={documents.data?.items ?? []}
              isLoading={documents.isPending}
              error={documents.error}
              selectedId={selectedDocument?.id ?? ""}
              jobs={jobs.data?.items ?? []}
              onSelect={setSelectedDocumentId}
              onJob={setLatestJobId}
              onActivity={addActivity}
            />
          )}
          {tab === "search" && (
            <SearchTab
              projectId={projectId}
              activeBuildId={builds.data?.active_build_id ?? null}
              documents={documents.data?.items ?? []}
              onRun={setSearchRun}
              onActivity={addActivity}
            />
          )}
          {tab === "messages" && (
            <MessagesTab
              projectId={projectId}
              conversationId={conversationId}
              hasActiveCorpus={hasActiveCorpus}
              onConversation={chooseConversation}
              onRun={setMessageRun}
              onNavigate={chooseTab}
              onActivity={addActivity}
            />
          )}
          {tab === "lifecycle" && (
            <CorpusLifecycleActions
              projectId={projectId}
              onNotice={(notice) => {
                if (notice.jobId) setLatestJobId(notice.jobId);
                addActivity({ projectId, tab: "lifecycle", ...notice });
              }}
            />
          )}
        </>
      ) : (
        <EmptyState
          title="Select a Project from administration"
          detail="Project creation now lives in canonical Project administration. Lab remains a diagnostic surface."
        />
      )}
      <ActivityDrawer
        open={activityOpen}
        activities={activities}
        projectName={selectedProject?.name ?? "No project"}
        onClose={() => setActivityOpen(false)}
      />
    </div>
  );
}

function LabHeader({
  projects,
  projectId,
  selectedProjectName,
  document,
  job,
  activeBuildId,
  conversationId,
  activityCount,
  onProjectChange,
  onActivity,
}: {
  projects: Project[];
  projectId: string;
  selectedProjectName?: string;
  document?: Document;
  job?: Job;
  activeBuildId: string | null;
  conversationId: string;
  activityCount: number;
  onProjectChange: (id: string) => void;
  onActivity: () => void;
}) {
  return (
    <section className="panel lab-header">
      <div className="lab-header__controls">
        {projects.length > 0 && (
          <ProjectSelector projects={projects} value={projectId} onChange={onProjectChange} />
        )}
        <Link
          className="button button--secondary button--compact"
          to={`/projects?project=${encodeURIComponent(projectId)}`}
        >
          Manage Projects
        </Link>
        <button
          className="button button--secondary button--compact lab-activity-button"
          type="button"
          onClick={onActivity}
        >
          <Activity size={15} aria-hidden="true" /> Activity
          {activityCount > 0 && <span>{activityCount}</span>}
        </button>
      </div>
      <div className="lab-session-summary">
        <SummaryFact label="Project" value={selectedProjectName ?? "None"} />
        <SummaryFact
          label="Document"
          value={document?.filename ?? "None"}
          badge={document?.status}
        />
        <SummaryFact
          label="Latest job"
          value={job ? shortId(job.id) : "None"}
          badge={job?.state}
          idValue={job?.id}
        />
        <SummaryFact label="Active build" value={activeBuildId ? shortId(activeBuildId) : "None"} />
        <SummaryFact
          label="Conversation"
          value={conversationId ? shortId(conversationId) : "None"}
        />
      </div>
    </section>
  );
}

function SummaryFact({
  label,
  value,
  badge,
  idValue,
}: {
  label: string;
  value: string;
  badge?: string;
  idValue?: string;
}) {
  return (
    <span>
      <small>{label}</small>
      <span className="lab-session-summary__value">
        {idValue ? <CopyableId value={idValue} label={label} /> : value}
        {badge && <StatusBadge status={badge} />}
      </span>
    </span>
  );
}

function JourneyTab({
  document,
  latestJob,
  searchRun,
  messageRun,
  builds,
  activities,
  onNavigate,
}: {
  document?: Document;
  latestJob?: Job;
  searchRun: SearchRun | null;
  messageRun: MessageRun | null;
  builds?: ReturnType<typeof useIndexBuilds>["data"];
  activities: LabActivity[];
  onNavigate: (tab: LabTab) => void;
}) {
  const jobActive = latestJob && ["queued", "running", "retry_scheduled"].includes(latestJob.state);
  const uploadState = document ? "passed" : "not_started";
  const processingState = !document
    ? "not_started"
    : jobActive
      ? "in_progress"
      : latestJob?.state === "failed" || document.status === "failed"
        ? "needs_attention"
        : document.status === "ready"
          ? "passed"
          : "in_progress";
  const retrievalState = searchRun
    ? searchRun.passed
      ? "passed"
      : "needs_attention"
    : "not_started";
  const chatState = messageRun ? (messageRun.passed ? "passed" : "needs_attention") : "not_started";
  const resultsState =
    !searchRun && !messageRun
      ? "not_started"
      : searchRun?.passed === false || messageRun?.passed === false
        ? "needs_attention"
        : searchRun && messageRun
          ? "passed"
          : "in_progress";
  const lifecyclePassed = activities.some(
    (item) => item.tab === "lifecycle" && item.outcome === "passed",
  );
  const steps: Array<{
    title: string;
    detail: string;
    state: string;
    tab: LabTab;
    action: string;
  }> = [
    {
      title: "Project",
      detail: "The Lab is scoped to one ordinary project.",
      state: "passed",
      tab: "documents",
      action: "Continue to documents",
    },
    {
      title: "Upload",
      detail: document
        ? `${document.filename} is in the project.`
        : "Drop a supported file to start the pipeline.",
      state: uploadState,
      tab: "documents",
      action: document ? "Inspect document" : "Upload document",
    },
    {
      title: "Processing",
      detail: document
        ? `${document.filename} is ${document.status}${latestJob ? `; job ${shortId(latestJob.id)} is ${latestJob.state}` : ""}.`
        : "Parse, chunk, embed, and index until the document is ready.",
      state: processingState,
      tab: "documents",
      action: "Inspect processing",
    },
    {
      title: "Retrieval",
      detail: searchRun
        ? `${searchRun.response.results.length} results in ${searchRun.elapsedMs} ms${searchRun.expected ? `; expected words ${searchRun.passed ? "found" : "not found"}` : ""}.`
        : "Run a real retrieval query against the active build.",
      state: retrievalState,
      tab: "search",
      action: "Open search test",
    },
    {
      title: "Chat",
      detail: messageRun
        ? messageRun.turn.assistant_message.insufficient_evidence_reason
          ? isCoverageVerificationFailure(messageRun.turn.assistant_message)
            ? "Coverage verification failed after retrieval."
            : `Answer withheld: ${messageRun.turn.assistant_message.insufficient_evidence_reason.replaceAll("_", " ")}.`
          : `${answerStatus(messageRun.turn.assistant_message).completeness} · ${messageRun.turn.assistant_message.citations?.length ?? 0} durable citations returned.`
        : "Send a grounded message and inspect citation snapshots.",
      state: chatState,
      tab: "messages",
      action: "Open message test",
    },
    {
      title: "Results",
      detail: [searchRun, messageRun].filter(Boolean).length
        ? `${searchRun ? `${searchRun.response.results.length} hits` : "No search yet"} · ${
            messageRun
              ? `${messageRun.turn.assistant_message.citations?.length ?? 0} citations, ${messageRun.elapsedMs} ms`
              : "no chat yet"
          }.`
        : "Search hits, citations, timing, and failures collect here after you run the path.",
      state: resultsState,
      tab: messageRun ? "messages" : searchRun ? "search" : "documents",
      action: "Review evidence",
    },
  ];
  return (
    <section className="panel lab-journey">
      <div className="panel__heading">
        <div>
          <h2>End-to-end verification</h2>
          <p>Project → Upload → Processing → Retrieval → Chat → Results. Jump to any step.</p>
        </div>
      </div>
      <ol className="journey-steps">
        {steps.map((step, index) => (
          <li key={step.title}>
            <button
              className={`journey-card journey-card--${step.state}`}
              type="button"
              onClick={() => onNavigate(step.tab)}
            >
              <span className={`journey-number journey-number--${step.state}`}>
                {step.state === "passed" ? <Check aria-hidden="true" /> : index + 1}
              </span>
              <div className="journey-title">
                <h3>{step.title}</h3>
                <StatusBadge status={step.state} />
              </div>
              <p>{step.detail}</p>
              <span className="journey-card__action">
                {step.action} <ChevronRight size={14} aria-hidden="true" />
              </span>
            </button>
          </li>
        ))}
      </ol>
      <div className="journey-corpus">
        <span>
          {builds?.active_build_id
            ? `Active build is ${shortId(builds.active_build_id)}${builds.previous_build_id ? `; rollback target is ${shortId(builds.previous_build_id)}` : ""}.`
            : "No active searchable build yet."}
        </span>
        <button className="table-link" type="button" onClick={() => onNavigate("lifecycle")}>
          {lifecyclePassed ? "Corpus already refreshed" : "Open lifecycle controls"}
        </button>
      </div>
    </section>
  );
}

function DocumentsTab({
  projectId,
  documents,
  isLoading,
  error,
  selectedId,
  jobs,
  onSelect,
  onJob,
  onActivity,
}: {
  projectId: string;
  documents: Document[];
  isLoading: boolean;
  error: Error | null;
  selectedId: string;
  jobs: Job[];
  onSelect: (id: string) => void;
  onJob: (id: string) => void;
  onActivity: (item: Omit<LabActivity, "id" | "timestamp">) => void;
}) {
  const upload = useUploadDocument(projectId);
  const sourceState = useSourceState(projectId);
  const lifecycle = useDocumentLifecycleAction(projectId);
  const [dragging, setDragging] = useState(false);
  const [ocrLang, setOcrLang] = useState("");
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [sourceTitle, setSourceTitle] = useState("");
  const [sourceType, setSourceType] = useState("");
  const [sourceWorkKey, setSourceWorkKey] = useState("");
  const [sourceLifecycle, setSourceLifecycle] =
    useState<SourceMetadataDraft["lifecycle"]>("active");
  const [sourceRole, setSourceRole] = useState<SourceMetadataDraft["role"]>("primary");
  const [sourcePublished, setSourcePublished] = useState("");
  const [sourceEffectiveFrom, setSourceEffectiveFrom] = useState("");
  const [sourceEffectiveTo, setSourceEffectiveTo] = useState("");
  const [sourceChangeReason, setSourceChangeReason] = useState("");
  const [uploadMode, setUploadMode] = useState<SourceUploadMode>("independent");
  const [uploadTarget, setUploadTarget] = useState("");
  const [uploadModifications, setUploadModifications] = useState<SourceModification[]>([]);
  const [metadataError, setMetadataError] = useState("");
  const [correctionOpen, setCorrectionOpen] = useState(false);
  const [correctionTreatment, setCorrectionTreatment] = useState<SourceCorrectionTreatment>("keep");
  const [correctionTarget, setCorrectionTarget] = useState("");
  const [correctionModifications, setCorrectionModifications] = useState<SourceModification[]>([]);
  const [correctionDraft, setCorrectionDraft] = useState<SourceMetadataDraft | null>(null);
  const [correctionError, setCorrectionError] = useState("");
  const [savingCorrection, setSavingCorrection] = useState(false);
  const [purgeText, setPurgeText] = useState("");
  const [actionAccepted, setActionAccepted] = useState<{
    action: string;
    document: Document;
  } | null>(null);
  const selected = pickLabDocument(documents, selectedId);
  const selectedSource = selected ? sourceForDocument(sourceState.data, selected.id) : undefined;
  const correctionTargets = sourceState.data?.items.filter(
    (item) => item.document_id !== selected?.id,
  );
  const relatedJobs = jobs
    .filter((job) => job.document_id === selected?.id || job.id === selected?.job_id)
    .slice(0, 6);
  const terminalJob = relatedJobs.find((job) => ["succeeded", "failed"].includes(job.state));
  const activeJob = relatedJobs.find((job) =>
    ["queued", "running", "retry_scheduled"].includes(job.state),
  );
  const purgeConfirmed = Boolean(selected && filenamesMatch(purgeText, selected.filename));
  const purgeBusy = lifecycle.isPending || selected?.status === "purging";
  const destructiveBusy = ["deleting", "purging"].includes(selected?.status ?? "");

  const uploadFile = async (file?: File) => {
    if (!file) return;
    setMetadataError("");
    const target = sourceState.data?.items.find((item) => item.revision.id === uploadTarget);
    if (
      (uploadMode === "revision" && !target) ||
      (uploadMode === "modifies" && !uploadModifications.length)
    ) {
      setMetadataError("Select the existing source revision this upload relates to.");
      return;
    }
    const draft: SourceMetadataDraft = {
      title: sourceTitle,
      sourceType,
      workKey: sourceWorkKey,
      lifecycle: sourceLifecycle,
      role: sourceRole,
      publishedDate: sourcePublished,
      effectiveFrom: sourceEffectiveFrom,
      effectiveTo: sourceEffectiveTo,
      changeReason: sourceChangeReason,
    };
    if (hasInvalidEffectiveInterval(draft)) {
      setMetadataError("Effective to must be on or after effective from.");
      return;
    }
    try {
      const sourceMetadata = buildSourceUploadMetadata({
        filename: file.name,
        mode: uploadMode,
        target: target?.revision,
        modifications: uploadModifications,
        draft,
        defaultReason: "Governed Test Lab upload",
      });
      const document = await upload.mutateAsync({
        file,
        ocrLang: ocrLang || undefined,
        sourceMetadata,
      });
      setSelectedFile(null);
      setSourceTitle("");
      setSourceType("");
      setSourceLifecycle("active");
      setSourcePublished("");
      setSourceEffectiveFrom("");
      setSourceEffectiveTo("");
      setSourceChangeReason("");
      setUploadMode("independent");
      setUploadTarget("");
      setUploadModifications([]);
      setSourceRole("primary");
      onSelect(document.id);
      if (document.job_id) onJob(document.job_id);
      onActivity({
        name: `Upload ${document.filename}`,
        outcome: "accepted",
        projectId,
        documentId: document.id,
        jobId: document.job_id ?? undefined,
        detail: "Request accepted; waiting for the processing job.",
        tab: "documents",
      });
    } catch (uploadError) {
      onActivity({
        name: `Upload ${file.name}`,
        outcome: "failed",
        projectId,
        ...errorFacts(uploadError),
        tab: "documents",
      });
    }
  };

  const runAction = async (action: "reprocess" | "embed" | "index" | "delete" | "purge") => {
    if (!selected) return;
    try {
      const document = await lifecycle.mutateAsync({
        documentId: selected.id,
        action,
        ocrLang: action === "reprocess" ? ocrLang || undefined : undefined,
      });
      setActionAccepted({ action, document });
      if (document.job_id) onJob(document.job_id);
      onActivity({
        name: `${action[0]!.toUpperCase()}${action.slice(1)} ${selected.filename}`,
        outcome: document.job_id ? "accepted" : "warning",
        projectId,
        documentId: selected.id,
        jobId: document.job_id ?? undefined,
        detail: document.job_id
          ? "Request accepted; waiting for the durable job."
          : "Backend accepted the action without returning a job identifier.",
        tab: "documents",
      });
      setPurgeText("");
    } catch (actionError) {
      onActivity({
        name: `${action} ${selected.filename}`,
        outcome: "failed",
        projectId,
        documentId: selected.id,
        ...errorFacts(actionError),
        tab: "documents",
      });
    }
  };

  const startCorrection = () => {
    if (!selectedSource) return;
    setCorrectionDraft(sourceMetadataDraftFromRevision(selectedSource.revision));
    setCorrectionTreatment("keep");
    setCorrectionTarget("");
    setCorrectionModifications(sourceModifications(selectedSource?.revision));
    setCorrectionError("");
    setCorrectionOpen(true);
  };

  const saveCorrection = async (event: FormEvent) => {
    event.preventDefault();
    if (!selected || !selectedSource || !correctionDraft) return;
    setCorrectionError("");
    const target = correctionTargets?.find(
      (item) => item.revision.id === correctionTarget,
    )?.revision;
    if (
      (correctionTreatment === "revision" && !target) ||
      (correctionTreatment === "modifies" && !correctionModifications.length)
    ) {
      setCorrectionError("Select the existing source this correction relates to.");
      return;
    }
    if (hasInvalidEffectiveInterval(correctionDraft)) {
      setCorrectionError("Effective to must be on or after effective from.");
      return;
    }
    const revision = buildSourceMetadataCorrection({
      current: selectedSource.revision,
      treatment: correctionTreatment,
      target,
      modifications: correctionModifications,
      draft: correctionDraft,
    });
    if (!revision) return;
    setSavingCorrection(true);
    try {
      const created = await operatorApiClient.createSourceRevision(
        projectId,
        selected.id,
        revision,
      );
      await sourceState.refetch();
      verifySavedSourceDates(revision, created.revision);
      setCorrectionOpen(false);
      onActivity({
        name: `Correct source metadata for ${selected.filename}`,
        outcome: "passed",
        projectId,
        documentId: selected.id,
        detail: `Activated source metadata revision ${created.revision.revision_number}; document processing was unchanged.`,
        tab: "documents",
      });
    } catch (correctionSaveError) {
      setCorrectionError((correctionSaveError as Error).message);
    } finally {
      setSavingCorrection(false);
    }
  };

  if (isLoading) return <LoadingState label="Loading project documents" />;
  if (error) return <ErrorState error={error} retry={() => window.location.reload()} />;
  return (
    <div className="lab-two-column">
      <section className="panel">
        <div className="panel__heading">
          <div>
            <h2>Upload</h2>
            <p>PDF, DOCX, TXT/Markdown, PNG, JPEG, TIFF, or WebP.</p>
          </div>
        </div>
        <label
          className={`lab-dropzone${dragging ? " lab-dropzone--active" : ""}`}
          onDragEnter={() => setDragging(true)}
          onDragLeave={() => setDragging(false)}
          onDragOver={(event) => event.preventDefault()}
          onDrop={(event: DragEvent<HTMLLabelElement>) => {
            event.preventDefault();
            setDragging(false);
            setSelectedFile(event.dataTransfer.files[0] ?? null);
          }}
        >
          <UploadCloud aria-hidden="true" />
          <strong>
            {selectedFile ? <Filename name={selectedFile.name} /> : "Drop a document here"}
          </strong>
          <span>{selectedFile ? "Ready to submit" : "or choose a file"}</span>
          <input
            type="file"
            disabled={upload.isPending}
            accept=".pdf,.docx,.txt,.md,.png,.jpg,.jpeg,.tif,.tiff,.webp"
            onChange={(event) => setSelectedFile(event.target.files?.[0] ?? null)}
          />
        </label>
        <details className="lab-advanced lab-source-versioning">
          <summary>Source versioning</summary>
          <div>
            <label className="field-control">
              <span>Source treatment</span>
              <select
                aria-label="Source treatment"
                value={uploadMode}
                onChange={(event) => {
                  setUploadMode(event.target.value as SourceUploadMode);
                  setUploadTarget("");
                  setUploadModifications([]);
                }}
              >
                <option value="independent">Independent account or new source</option>
                <option value="revision">
                  Whole-document replacement (excludes the earlier edition)
                </option>
                <option value="modifies">Modifies one or more sources</option>
              </select>
            </label>
            {uploadMode === "revision" && (
              <label className="field-control">
                <span>Existing source</span>
                <select
                  aria-label="Existing source"
                  required
                  value={uploadTarget}
                  onChange={(event) => {
                    setUploadTarget(event.target.value);
                    setUploadModifications(
                      sourceModifications(
                        sourceState.data?.items.find(
                          (item) => item.revision.id === event.target.value,
                        )?.revision,
                      ),
                    );
                  }}
                >
                  <option value="">Select current source</option>
                  {(sourceState.data?.items ?? []).map((item) => (
                    <option key={item.revision.id} value={item.revision.id}>
                      {item.revision.title} · r{item.revision.revision_number} ·{" "}
                      {item.revision.source_role}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {uploadMode !== "independent" && (
              <SourceModificationPicker
                projectId={projectId}
                sources={(sourceState.data?.items ?? [])
                  .map((item) => item.revision)
                  .filter((revision) => revision.id !== uploadTarget)}
                value={uploadModifications}
                onChange={setUploadModifications}
              />
            )}
            <label className="field-control">
              <span>Source role</span>
              <select
                aria-label="Source role"
                value={sourceRole}
                onChange={(event) =>
                  setSourceRole(event.target.value as SourceMetadataDraft["role"])
                }
              >
                <option value="primary">Primary source</option>
                <option value="supporting">Supporting</option>
                <option value="reference">Reference</option>
                <option value="unspecified">Unspecified</option>
              </select>
            </label>
            <label className="field-control">
              <span>Lifecycle</span>
              <select
                aria-label="Source lifecycle"
                value={sourceLifecycle}
                onChange={(event) =>
                  setSourceLifecycle(event.target.value as SourceMetadataDraft["lifecycle"])
                }
              >
                <option value="active">Active</option>
                <option value="draft">Draft</option>
                <option value="retired">Retired</option>
                <option value="unspecified">Unspecified</option>
              </select>
            </label>
            <label className="field-control">
              <span>Source title (optional)</span>
              <input
                aria-label="Source title"
                value={sourceTitle}
                onChange={(event) => setSourceTitle(event.target.value)}
                placeholder="Defaults to the filename"
              />
            </label>
            <label className="field-control">
              <span>Source type</span>
              <input
                aria-label="Source type"
                value={sourceType}
                placeholder="e.g. Act, regulation, guidance"
                onChange={(event) => setSourceType(event.target.value)}
              />
            </label>
            <label className="field-control">
              <span>Work identity (optional)</span>
              <input
                aria-label="Work identity"
                value={sourceWorkKey}
                onChange={(event) => setSourceWorkKey(event.target.value)}
              />
              <small>
                Use the same key for translations or reprints of one work. This does not replace
                another source.
              </small>
            </label>
            <label className="field-control">
              <span>Published</span>
              <SourceDateInput
                aria-label="Published"
                type="date"
                value={sourcePublished}
                onChange={(event) => setSourcePublished(event.target.value)}
              />
            </label>
            <label className="field-control">
              <span>Effective from</span>
              <SourceDateInput
                aria-label="Effective from"
                type="date"
                value={sourceEffectiveFrom}
                max={sourceEffectiveTo || undefined}
                onChange={(event) => setSourceEffectiveFrom(event.target.value)}
              />
            </label>
            <label className="field-control">
              <span>Effective to</span>
              <SourceDateInput
                aria-label="Effective to"
                type="date"
                value={sourceEffectiveTo}
                min={sourceEffectiveFrom || undefined}
                onChange={(event) => setSourceEffectiveTo(event.target.value)}
              />
            </label>
            <label className="field-control lab-source-versioning__reason">
              <span>Change reason (optional)</span>
              <input
                aria-label="Change reason"
                value={sourceChangeReason}
                placeholder="Why this source was added or revised"
                onChange={(event) => setSourceChangeReason(event.target.value)}
              />
            </label>
          </div>
          <p className="lab-help">
            Source metadata is optional: defaults create a neutral initial record. Entering any
            metadata saves it with this upload. Validity dates affect retrieval only when source
            policy is enforced. Full source history lives on Projects → Sources.
          </p>
        </details>
        {metadataError && (
          <div className="failure-box lab-request-card" role="alert">
            {metadataError}
          </div>
        )}
        <div className="lab-upload-submit">
          <label className="field-control lab-ocr-control">
            <span>OCR language</span>
            <select
              aria-label="OCR language"
              value={ocrLang}
              onChange={(event) => setOcrLang(event.target.value)}
            >
              <option value="">Auto / deployment default</option>
              <option value="bn">Bangla (Bengali)</option>
              <option value="en">English</option>
            </select>
          </label>
          <button
            className="button button--primary"
            type="button"
            disabled={
              !selectedFile ||
              upload.isPending ||
              (uploadMode === "revision" && !uploadTarget) ||
              (uploadMode === "modifies" && !uploadModifications.length)
            }
            onClick={() => void uploadFile(selectedFile ?? undefined)}
          >
            {upload.isPending ? "Submitting…" : "Submit document"}
          </button>
        </div>
        {upload.isSuccess && (
          <div className="notice-card lab-request-card" role="status">
            <Check aria-hidden="true" />
            <div>
              <strong>Request accepted</strong>
              <p>
                Document <Filename name={upload.data.filename} /> was accepted. Processing is not
                complete until job{" "}
                {upload.data.job_id ? (
                  <Link to={`/jobs?project=${projectId}&job=${upload.data.job_id}`}>
                    {shortId(upload.data.job_id)}
                  </Link>
                ) : (
                  "(identifier unavailable)"
                )}{" "}
                reaches a terminal state.
              </p>
            </div>
          </div>
        )}
        {upload.isError && <ApiFailure error={upload.error} />}
        <div className="lab-document-list-heading">
          <h3>Project documents</h3>
          <small>{documents.length} in this project</small>
        </div>
        {documents.length === 0 ? (
          <div className="inline-empty">No documents have been uploaded to this project.</div>
        ) : (
          <ul className="lab-document-list">
            {documents.map((document) => {
              const source = sourceForDocument(sourceState.data, document.id);
              return (
                <li key={document.id} className={document.id === selected?.id ? "selected" : ""}>
                  <button type="button" onClick={() => onSelect(document.id)}>
                    <FileText aria-hidden="true" />
                    <span>
                      <strong>
                        <Filename name={document.filename} />
                      </strong>
                      <small>
                        processing v{document.version} · {formatBytes(document.size_bytes)}
                        {source
                          ? ` · ${source.revision.source_role} r${source.revision.revision_number}`
                          : ""}
                      </small>
                    </span>
                    <StatusBadge status={document.status} />
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </section>
      <section className="panel lab-document-detail">
        <div className="panel__heading">
          <div>
            <h2>{selected ? <Filename name={selected.filename} /> : "Select a document"}</h2>
            <p>
              {selected
                ? `Processing version ${selected.version} · updated ${formatDate(selected.updated_at)}`
                : "Upload or select a document to inspect it."}
            </p>
          </div>
          {selected && <StatusBadge status={selected.status} />}
        </div>
        {selected ? (
          <div className="lab-panel-body">
            <ProcessingPipeline status={selected.status} />
            {activeJob && (
              <div className="lab-job-progress" role="status">
                <div>
                  <strong>
                    {activeJob.job_type.replaceAll(".", " ")} · {activeJob.state}
                  </strong>
                  <span>
                    Job{" "}
                    <Link to={`/jobs?project=${projectId}&job=${activeJob.id}`}>
                      {shortId(activeJob.id)}
                    </Link>
                    {typeof activeJob.progress === "number" ? ` · ${activeJob.progress}%` : ""}
                  </span>
                </div>
                {typeof activeJob.progress === "number" && (
                  <div className="progress-track" aria-hidden="true">
                    <span style={{ width: `${Math.max(4, activeJob.progress)}%` }} />
                  </div>
                )}
              </div>
            )}
            {selected.error_message && (
              <div className="failure-box">
                <strong>Processing failure</strong>
                <p>{selected.error_message}</p>
              </div>
            )}
            <details className="lab-advanced">
              <summary>Document facts and IDs</summary>
              <dl className="detail-list">
                <div>
                  <dt>Document ID</dt>
                  <dd>
                    <CopyableId value={selected.id} label="Document ID" />
                  </dd>
                </div>
                <div>
                  <dt>Processing job</dt>
                  <dd>
                    {selected.job_id ? (
                      <Link to={`/jobs?project=${projectId}&job=${selected.job_id}`}>
                        {shortId(selected.job_id)}
                      </Link>
                    ) : (
                      "See job history below"
                    )}
                  </dd>
                </div>
                <div>
                  <dt>Parser</dt>
                  <dd>{selected.accepted_parser ?? selected.parser_name ?? "—"}</dd>
                </div>
                <div>
                  <dt>Pages / language</dt>
                  <dd>
                    {selected.page_count ?? "—"} / {selected.language ?? "—"}
                  </dd>
                </div>
                <div>
                  <dt>OCR override</dt>
                  <dd>{selected.ocr_lang ?? "Auto / deployment default"}</dd>
                </div>
                <div>
                  <dt>Source role</dt>
                  <dd>
                    {selectedSource
                      ? `${selectedSource.revision.source_role} · ${selectedSource.revision.lifecycle_status} · r${selectedSource.revision.revision_number}`
                      : "Neutral defaults until source metadata is set"}
                  </dd>
                </div>
                {selectedSource && (
                  <div>
                    <dt>Source title</dt>
                    <dd>
                      <Filename name={selectedSource.revision.title} />
                    </dd>
                  </div>
                )}
              </dl>
            </details>
            {selectedSource && (
              <section className="lab-source-correction">
                <div className="section-heading">
                  <div>
                    <h3>Source metadata</h3>
                    <p>Correct a source choice or its retrieval metadata without reprocessing.</p>
                  </div>
                  {!correctionOpen && (
                    <button
                      className="button button--secondary"
                      type="button"
                      onClick={startCorrection}
                    >
                      Correct metadata
                    </button>
                  )}
                </div>
                {selectedSource.revision.warnings?.includes(
                  "modifies_requires_effective_from_for_retrieval",
                ) && (
                  <p role="status">
                    This amendment has no effective-from date. Its effect on current rules cannot be
                    established. Verify commencement from the document; publication alone is not
                    enough.
                  </p>
                )}
                {correctionOpen && correctionDraft && (
                  <form
                    className="stack-form source-revision-form"
                    onSubmit={(event) => void saveCorrection(event)}
                  >
                    <div className="form-grid">
                      <label className="field-control">
                        <span>Correct treatment</span>
                        <select
                          aria-label="Correct treatment"
                          value={correctionTreatment}
                          onChange={(event) => {
                            setCorrectionTreatment(event.target.value as SourceCorrectionTreatment);
                            setCorrectionTarget("");
                            setCorrectionModifications(
                              sourceModifications(selectedSource?.revision),
                            );
                          }}
                        >
                          <option value="keep">Keep this source's current treatment</option>
                          <option value="independent">Independent account or new source</option>
                          <option value="revision">
                            Whole-document replacement (excludes the earlier edition)
                          </option>
                          <option value="modifies">Modifies one or more sources</option>
                        </select>
                      </label>
                      {correctionTreatment === "revision" && (
                        <label className="field-control">
                          <span>Existing source</span>
                          <select
                            aria-label="Correction target source"
                            required
                            value={correctionTarget}
                            onChange={(event) => {
                              setCorrectionTarget(event.target.value);
                              setCorrectionModifications(
                                sourceModifications(
                                  correctionTargets?.find(
                                    (item) => item.revision.id === event.target.value,
                                  )?.revision,
                                ),
                              );
                            }}
                          >
                            <option value="">Select source</option>
                            {correctionTargets?.map((item) => (
                              <option key={item.revision.id} value={item.revision.id}>
                                {item.revision.title} · r{item.revision.revision_number}
                              </option>
                            ))}
                          </select>
                        </label>
                      )}
                      {correctionTreatment !== "independent" && (
                        <SourceModificationPicker
                          projectId={projectId}
                          sources={(correctionTargets ?? [])
                            .map((item) => item.revision)
                            .filter((revision) => revision.id !== correctionTarget)}
                          value={correctionModifications}
                          onChange={setCorrectionModifications}
                        />
                      )}
                      <label className="field-control">
                        <span>Source title</span>
                        <input
                          required
                          value={correctionDraft.title}
                          onChange={(event) =>
                            setCorrectionDraft({ ...correctionDraft, title: event.target.value })
                          }
                        />
                      </label>
                      <label className="field-control">
                        <span>Source type</span>
                        <input
                          value={correctionDraft.sourceType}
                          onChange={(event) =>
                            setCorrectionDraft({
                              ...correctionDraft,
                              sourceType: event.target.value,
                            })
                          }
                        />
                      </label>
                      <label className="field-control">
                        <span>Work identity (optional)</span>
                        <input
                          aria-label="Correction work identity"
                          value={correctionDraft.workKey ?? ""}
                          onChange={(event) =>
                            setCorrectionDraft({ ...correctionDraft, workKey: event.target.value })
                          }
                        />
                      </label>
                      <label className="field-control">
                        <span>Source role</span>
                        <select
                          aria-label="Correction source role"
                          value={correctionDraft.role}
                          onChange={(event) =>
                            setCorrectionDraft({
                              ...correctionDraft,
                              role: event.target.value as SourceMetadataDraft["role"],
                            })
                          }
                        >
                          <option value="primary">Primary</option>
                          <option value="supporting">Supporting</option>
                          <option value="reference">Reference</option>
                          <option value="unspecified">Unspecified</option>
                        </select>
                      </label>
                      <label className="field-control">
                        <span>Lifecycle</span>
                        <select
                          aria-label="Correction lifecycle"
                          value={correctionDraft.lifecycle}
                          onChange={(event) =>
                            setCorrectionDraft({
                              ...correctionDraft,
                              lifecycle: event.target.value as SourceMetadataDraft["lifecycle"],
                            })
                          }
                        >
                          <option value="active">Active</option>
                          <option value="draft">Draft</option>
                          <option value="retired">Retired</option>
                          <option value="unspecified">Unspecified</option>
                        </select>
                      </label>
                      <label className="field-control">
                        <span>Published</span>
                        <SourceDateInput
                          type="date"
                          value={correctionDraft.publishedDate}
                          onChange={(event) =>
                            setCorrectionDraft({
                              ...correctionDraft,
                              publishedDate: event.target.value,
                            })
                          }
                        />
                      </label>
                      <label className="field-control">
                        <span>Effective from</span>
                        <SourceDateInput
                          type="date"
                          value={correctionDraft.effectiveFrom}
                          max={correctionDraft.effectiveTo || undefined}
                          onChange={(event) =>
                            setCorrectionDraft({
                              ...correctionDraft,
                              effectiveFrom: event.target.value,
                            })
                          }
                        />
                      </label>
                      <label className="field-control">
                        <span>Effective to</span>
                        <SourceDateInput
                          type="date"
                          value={correctionDraft.effectiveTo}
                          min={correctionDraft.effectiveFrom || undefined}
                          onChange={(event) =>
                            setCorrectionDraft({
                              ...correctionDraft,
                              effectiveTo: event.target.value,
                            })
                          }
                        />
                      </label>
                    </div>
                    <label className="field-control">
                      <span>Change reason (optional)</span>
                      <textarea
                        rows={2}
                        value={correctionDraft.changeReason}
                        placeholder="Why this metadata was corrected"
                        onChange={(event) =>
                          setCorrectionDraft({
                            ...correctionDraft,
                            changeReason: event.target.value,
                          })
                        }
                      />
                    </label>
                    {correctionError && (
                      <div className="failure-box" role="alert">
                        {correctionError}
                      </div>
                    )}
                    <div className="button-row">
                      <button className="button button--primary" disabled={savingCorrection}>
                        {savingCorrection ? "Saving…" : "Save metadata correction"}
                      </button>
                      <button
                        className="button button--secondary"
                        type="button"
                        disabled={savingCorrection}
                        onClick={() => setCorrectionOpen(false)}
                      >
                        Cancel
                      </button>
                    </div>
                    <p className="lab-help">
                      “Newer edition” joins the selected source’s history and replaces it.
                      “Modifies” stays separate and records the link. The file and index are
                      unchanged.
                    </p>
                  </form>
                )}
              </section>
            )}
            <section>
              <h3>Processing actions</h3>
              <div className="button-row">
                <ActionButton
                  label="Reprocess"
                  disabled={lifecycle.isPending || destructiveBusy}
                  reason="Unavailable while deletion or purge is running."
                  onClick={() => void runAction("reprocess")}
                />
                <ActionButton
                  label="Build search index"
                  disabled={
                    lifecycle.isPending ||
                    !["chunked", "embedded", "ready"].includes(selected.status)
                  }
                  reason="Indexing requires a chunked document. Reprocess first if parsing is incomplete."
                  onClick={() => void runAction("embed")}
                />
              </div>
              <p className="lab-help">
                Build search index writes vectors and keywords together. Reprocess starts from parse
                and chunk when the source text needs to change.
              </p>
            </section>
            <section>
              <h3>Remove from corpus</h3>
              <div className="button-row">
                <ActionButton
                  label="Delete"
                  disabled={lifecycle.isPending || destructiveBusy}
                  reason="Delete is already running or the document is being purged."
                  onClick={() => void runAction("delete")}
                />
              </div>
              <p className="lab-help">
                Delete is reversible at the corpus level: retained artifacts remain available for
                rollback. Purge permanently removes the file, chunks, embeddings, and storage
                artifacts.
              </p>
            </section>
            <section className="lab-danger-zone">
              <h3>Purge permanently</h3>
              <p>
                Type the exact filename{" "}
                <strong>
                  <Filename name={selected.filename} />
                </strong>{" "}
                to enable complete deletion. Copy it first if the name uses Bangla or other
                combining characters. The backend will then remove related chunks, embeddings, and
                stored files.
              </p>
              <div className="lab-confirm-row">
                <input
                  aria-label="Purge confirmation"
                  value={purgeText}
                  onChange={(event) => setPurgeText(event.target.value)}
                  placeholder="Type filename to enable Purge"
                  dir="auto"
                  lang={filenameLang(selected.filename)}
                  spellCheck={false}
                  autoComplete="off"
                />
                <CopyFilename filename={selected.filename} />
                <button
                  className="danger-button"
                  type="button"
                  disabled={!purgeConfirmed || purgeBusy}
                  title={
                    selected.status === "purging"
                      ? "Purge is already running."
                      : lifecycle.isPending
                        ? "Another lifecycle action is running."
                        : purgeConfirmed
                          ? "Irreversibly purge this document and every retained artifact."
                          : "Type the exact filename to enable irreversible purge."
                  }
                  onClick={() => void runAction("purge")}
                >
                  Purge
                </button>
              </div>
              <small
                className={
                  purgeConfirmed ? "lab-confirm-hint lab-confirm-hint--ready" : "lab-confirm-hint"
                }
              >
                {selected.status === "purging"
                  ? "Purge is already running."
                  : purgeConfirmed
                    ? "Filename confirmed. This cannot be undone."
                    : "Type the exact filename to enable Purge. This permanently deletes the document, embeddings, and stored files."}
              </small>
            </section>
            {lifecycle.isError && <ApiFailure error={lifecycle.error} />}
            {actionAccepted && (
              <div className="notice-card lab-request-card" role="status">
                <Check aria-hidden="true" />
                <div>
                  <strong>Request accepted</strong>
                  <p>
                    {actionAccepted.action} was accepted. Processing is not complete until job{" "}
                    {actionAccepted.document.job_id ? (
                      <Link to={`/jobs?project=${projectId}&job=${actionAccepted.document.job_id}`}>
                        {shortId(actionAccepted.document.job_id)}
                      </Link>
                    ) : (
                      "(identifier unavailable)"
                    )}{" "}
                    reaches a terminal state.
                  </p>
                </div>
              </div>
            )}
            {terminalJob && !activeJob && (
              <div
                className={`lab-verification ${terminalJob.state === "succeeded" ? "lab-verification--pass" : "lab-verification--warning"}`}
              >
                <StatusBadge status={terminalJob.state} />
                <strong>
                  {terminalJob.state === "succeeded"
                    ? "Processing finished successfully"
                    : "Processing job failed"}
                </strong>
                <span>
                  Job{" "}
                  <Link to={`/jobs?project=${projectId}&job=${terminalJob.id}`}>
                    {terminalJob.id}
                  </Link>
                  {terminalJob.failure_code
                    ? ` · ${terminalJob.failure_code}: ${terminalJob.failure_message}`
                    : " reached a terminal state."}
                </span>
              </div>
            )}
            <details className="lab-advanced" open={Boolean(relatedJobs.length)}>
              <summary>Related durable jobs</summary>
              {relatedJobs.length ? (
                <ul className="lab-job-list">
                  {relatedJobs.map((job) => (
                    <li key={job.id}>
                      <Link to={`/jobs?project=${projectId}&job=${job.id}`}>
                        {job.job_type} · {shortId(job.id)}
                      </Link>
                      <StatusBadge status={job.state} />
                      {job.failure_code && (
                        <small>
                          {job.failure_code}: {job.failure_message}
                        </small>
                      )}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="lab-help">No related jobs are visible yet.</p>
              )}
            </details>
          </div>
        ) : (
          <div className="inline-empty">No document selected.</div>
        )}
      </section>
    </div>
  );
}

function ProcessingPipeline({ status }: { status: string }) {
  const activeIndex = pipelineIndex[status] ?? 0;
  const failed = status === "failed";
  return (
    <ol className="lab-pipeline" aria-label="Document processing pipeline">
      {pipelineStages.map((stage, index) => {
        const completed = !failed && (activeIndex > index || status === "ready");
        const active = !failed && activeIndex === index && status !== "ready";
        return (
          <li
            key={stage.status}
            className={failed ? "failed" : completed ? "completed" : active ? "active" : "pending"}
          >
            <span>{completed ? <Check size={11} aria-hidden="true" /> : index + 1}</span>
            <small>{stage.label}</small>
          </li>
        );
      })}
    </ol>
  );
}

function ActionButton({
  label,
  disabled,
  reason,
  onClick,
}: {
  label: string;
  disabled: boolean;
  reason: string;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      disabled={disabled}
      title={disabled ? reason : undefined}
      onClick={onClick}
    >
      {label}
    </button>
  );
}

function SearchTab({
  projectId,
  activeBuildId,
  documents,
  onRun,
  onActivity,
}: {
  projectId: string;
  activeBuildId: string | null;
  documents: Document[];
  onRun: (run: SearchRun) => void;
  onActivity: (item: Omit<LabActivity, "id" | "timestamp">) => void;
}) {
  const search = useSearch(projectId);
  const [query, setQuery] = useState("");
  const [expected, setExpected] = useState("");
  const [documentId, setDocumentId] = useState("");
  const [strategy, setStrategy] = useState<"" | "semantic" | "hybrid">("");
  const [run, setRun] = useState<SearchRun | null>(null);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const started = performance.now();
    try {
      const response = await search.mutateAsync({
        query,
        document_id: documentId || null,
        strategy: strategy || null,
      });
      const words = expected.trim().toLocaleLowerCase();
      const passed =
        response.results.length > 0 &&
        (!words ||
          response.results.some((result) => result.content.toLocaleLowerCase().includes(words)));
      const next = {
        response,
        expected,
        passed,
        elapsedMs: Math.round(performance.now() - started),
        buildId: activeBuildId,
      };
      setRun(next);
      onRun(next);
      onActivity({
        name: `Search: ${query}`,
        outcome: passed ? "passed" : "warning",
        projectId,
        buildId: activeBuildId ?? undefined,
        detail: `${response.results.length} results; ${next.elapsedMs} ms.`,
        tab: "search",
      });
    } catch (searchError) {
      onActivity({
        name: `Search: ${query}`,
        outcome: "failed",
        projectId,
        buildId: activeBuildId ?? undefined,
        ...errorFacts(searchError),
        tab: "search",
      });
    }
  };
  return (
    <section className="panel lab-focused-panel">
      <div className="panel__heading">
        <div>
          <h2>Retrieval test</h2>
          <p>Query the active immutable build and inspect ranked chunks, scores, and timing.</p>
        </div>
      </div>
      <form
        className="lab-test-form lab-test-form--search"
        onSubmit={(event) => void submit(event)}
      >
        <label className="field-control field-control--grow">
          <span>Query</span>
          <textarea
            required
            rows={4}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="What phrase should this document contain?"
          />
        </label>
        <div className="lab-search-side">
          <label className="field-control">
            <span>Expected words (optional)</span>
            <input
              value={expected}
              onChange={(event) => setExpected(event.target.value)}
              placeholder="exact words"
            />
          </label>
          <button className="button button--primary" type="submit" disabled={search.isPending}>
            <Search size={16} aria-hidden="true" />
            {search.isPending ? "Searching…" : "Search"}
          </button>
        </div>
        <details className="lab-advanced">
          <summary>Advanced filters</summary>
          <div>
            <label className="field-control">
              <span>Document</span>
              <select value={documentId} onChange={(event) => setDocumentId(event.target.value)}>
                <option value="">All ready documents</option>
                {documents.map((document) => (
                  <option key={document.id} value={document.id}>
                    {document.filename}
                  </option>
                ))}
              </select>
            </label>
            <label className="field-control">
              <span>Strategy</span>
              <select
                value={strategy}
                onChange={(event) => setStrategy(event.target.value as typeof strategy)}
              >
                <option value="">Deployment default</option>
                <option value="hybrid">Hybrid</option>
                <option value="semantic">Semantic</option>
              </select>
            </label>
          </div>
        </details>
      </form>
      {search.isError && (
        <div className="lab-panel-body">
          <ApiFailure error={search.error} />
        </div>
      )}
      {run && <SearchResults run={run} projectId={projectId} />}
      {!run && !search.isPending && (
        <div className="inline-empty">Enter a query to inspect ranked retrieval results.</div>
      )}
    </section>
  );
}

function SearchResults({ run, projectId }: { run: SearchRun; projectId: string }) {
  return (
    <div className="lab-results">
      <div
        className={`lab-verification ${run.passed ? "lab-verification--pass" : "lab-verification--warning"}`}
      >
        <StatusBadge status={run.passed ? "passed" : "needs_attention"} />
        <strong>
          {run.response.results.length
            ? `${run.response.results.length} results returned`
            : "No results"}
        </strong>
        <span>
          {formatDuration(run.elapsedMs)} client ·{" "}
          {formatDuration(run.response.diagnostics?.duration_ms)} backend · active build{" "}
          {run.buildId ? shortId(run.buildId) : "none"}
          {run.response.diagnostics?.strategy ? ` · ${run.response.diagnostics.strategy}` : ""}
        </span>
        {run.expected && (
          <span>
            Expected words “{run.expected}” were {run.passed ? "found" : "not found"}.
          </span>
        )}
      </div>
      {run.response.diagnostics && (
        <details className="lab-advanced lab-results-advanced">
          <summary>Retrieval diagnostics</summary>
          <dl className="detail-list">
            <div>
              <dt>Strategy</dt>
              <dd>{run.response.diagnostics.strategy}</dd>
            </div>
            {(run.response.diagnostics.embedding_identity_status ||
              run.response.diagnostics.embedding_provider) && (
              <div>
                <dt>Embedding</dt>
                <dd>
                  {run.response.diagnostics.embedding_identity_status}
                  {run.response.diagnostics.embedding_provider
                    ? ` · ${run.response.diagnostics.embedding_provider}`
                    : ""}
                  {run.response.diagnostics.embedding_model
                    ? ` · ${run.response.diagnostics.embedding_model}`
                    : ""}
                </dd>
              </div>
            )}
            <div>
              <dt>Rerank</dt>
              <dd>
                {run.response.diagnostics.rerank_status}
                {run.response.diagnostics.reranker_provider
                  ? ` · ${run.response.diagnostics.reranker_provider}`
                  : ""}
                {run.response.diagnostics.reranker_model
                  ? ` · ${run.response.diagnostics.reranker_model}`
                  : ""}
                {run.response.diagnostics.reranker_latency_ms != null
                  ? ` · ${run.response.diagnostics.reranker_latency_ms} ms`
                  : ""}
              </dd>
            </div>
            {run.response.diagnostics.translation_status && (
              <div>
                <dt>Translation</dt>
                <dd>
                  {run.response.diagnostics.translation_status}
                  {run.response.diagnostics.translation_provider
                    ? ` · ${run.response.diagnostics.translation_provider}`
                    : ""}
                  {run.response.diagnostics.translation_source_language ||
                  run.response.diagnostics.query_language_profile
                    ? ` · ${run.response.diagnostics.translation_source_language ?? run.response.diagnostics.query_language_profile}`
                    : ""}
                  {run.response.diagnostics.translation_target_language
                    ? ` → ${run.response.diagnostics.translation_target_language}`
                    : ""}
                  {run.response.diagnostics.translation_model
                    ? ` · ${run.response.diagnostics.translation_model}`
                    : ""}
                  {run.response.diagnostics.translation_latency_ms != null
                    ? ` · ${run.response.diagnostics.translation_latency_ms} ms`
                    : ""}
                </dd>
              </div>
            )}
            {run.response.diagnostics.translated_query && (
              <div>
                <dt>Translated query</dt>
                <dd>{run.response.diagnostics.translated_query}</dd>
              </div>
            )}
            {run.response.diagnostics.query_language_profile && (
              <div>
                <dt>Query profile</dt>
                <dd>{run.response.diagnostics.query_language_profile}</dd>
              </div>
            )}
            {run.response.diagnostics.executed_branches &&
              run.response.diagnostics.executed_branches.length > 0 && (
                <div>
                  <dt>Branches</dt>
                  <dd>{run.response.diagnostics.executed_branches.join(", ")}</dd>
                </div>
              )}
            <div>
              <dt>Duplicates removed</dt>
              <dd>{run.response.diagnostics.duplicate_suppression_removed_count}</dd>
            </div>
            {run.response.diagnostics.index_build_id && (
              <div>
                <dt>Index build</dt>
                <dd>
                  <CopyableId value={run.response.diagnostics.index_build_id} label="Index build" />
                </dd>
              </div>
            )}
          </dl>
        </details>
      )}
      {run.response.results.length === 0 ? (
        <div className="inline-empty">
          The backend returned no matching chunks. This is a valid search outcome.
        </div>
      ) : (
        <ol className="search-result-list">
          {run.response.results.map((result, index) => {
            const trace = run.response.diagnostics?.selected_trace?.[index];
            return (
              <li key={result.chunk_id}>
                <div className="search-result-heading">
                  <span className="search-rank">#{index + 1}</span>
                  <div>
                    <strong>
                      <Filename name={result.filename} />
                    </strong>
                    <small>
                      Page {result.page_number ?? "—"} · chunk {result.chunk_index} · score{" "}
                      {result.score.toFixed(4)}
                    </small>
                  </div>
                  <Link
                    to={`/lab?project=${projectId}&tab=documents&document=${result.document_id}`}
                  >
                    Document
                  </Link>
                </div>
                <p>{result.content}</p>
                <BranchProvenanceList trace={trace} />
                <details className="lab-advanced">
                  <summary>
                    Chunk {shortId(result.chunk_id)} · chars {result.char_start ?? "—"}–
                    {result.char_end ?? "—"}
                  </summary>
                  <dl className="detail-list">
                    <div>
                      <dt>Chunk ID</dt>
                      <dd>
                        <CopyableId value={result.chunk_id} label="Chunk ID" />
                      </dd>
                    </div>
                    <div>
                      <dt>Document ID</dt>
                      <dd>
                        <CopyableId value={result.document_id} label="Document ID" />
                      </dd>
                    </div>
                    <div>
                      <dt>Source offsets</dt>
                      <dd>
                        {result.char_start ?? "—"}–{result.char_end ?? "—"}
                      </dd>
                    </div>
                  </dl>
                </details>
              </li>
            );
          })}
        </ol>
      )}
    </div>
  );
}

function MessagesTab({
  projectId,
  conversationId,
  hasActiveCorpus,
  onConversation,
  onRun,
  onNavigate,
  onActivity,
}: {
  projectId: string;
  conversationId: string;
  hasActiveCorpus: boolean;
  onConversation: (id: string) => void;
  onRun: (run: MessageRun) => void;
  onNavigate: (tab: LabTab) => void;
  onActivity: (item: Omit<LabActivity, "id" | "timestamp">) => void;
}) {
  const previewBuilds = useIndexBuilds(projectId, false);
  const [previewIndexBuildId, setPreviewIndexBuildId] = useState("");
  useEffect(() => setPreviewIndexBuildId(""), [projectId]);
  const create = useCreateConversation(projectId);
  const conversations = useConversations(projectId);
  const messages = useMessages(projectId, conversationId);
  const send = useSendMessage(projectId, conversationId);
  const stream = useStreamMessage(projectId, conversationId);
  const [content, setContent] = useState("");
  const [expected, setExpected] = useState("");
  const [delivery, setDelivery] = useState<"regular" | "stream">("stream");
  const [streamedContent, setStreamedContent] = useState("");
  const [progressMessage, setProgressMessage] = useState("Understanding request");
  const [progressElapsedMs, setProgressElapsedMs] = useState(0);
  const progressStartedAt = useRef(0);
  const streamAbort = useRef<AbortController | null>(null);
  const replayHref = conversationId
    ? `/lab?project=${encodeURIComponent(projectId)}&tab=messages&conversation=${encodeURIComponent(conversationId)}`
    : null;
  const historyRef = useRef<HTMLDivElement>(null);
  const [lastRun, setLastRun] = useState<MessageRun | null>(null);
  const [selectedAssistantId, setSelectedAssistantId] = useState("");
  const [activeCitation, setActiveCitation] = useState(0);
  const inspectAssistant = (id: string, citationIndex = 0) => {
    setSelectedAssistantId(id);
    setActiveCitation(citationIndex);
  };
  const newConversation = async () => {
    if (create.isPending || send.isPending || stream.isPending) return;
    try {
      const conversation = await create.mutateAsync(`Test Lab ${new Date().toLocaleString()}`);
      onConversation(conversation.id);
      setLastRun(null);
      onActivity({
        name: "New test conversation",
        outcome: "passed",
        projectId,
        conversationId: conversation.id,
        detail: conversation.title ?? "Untitled test conversation",
        tab: "messages",
      });
    } catch (error) {
      onActivity({
        name: "New test conversation",
        outcome: "failed",
        projectId,
        ...errorFacts(error),
        tab: "messages",
      });
    }
  };
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (create.isPending || send.isPending || stream.isPending || !hasActiveCorpus) return;
    const submittedContent = content;
    const started = performance.now();
    try {
      setStreamedContent("");
      setProgressMessage("Understanding request");
      progressStartedAt.current = performance.now();
      setProgressElapsedMs(0);
      let turn: ChatTurn;
      let deliveryTiming: StreamDeliveryTiming | undefined;
      if (delivery === "stream") {
        const controller = new AbortController();
        streamAbort.current = controller;
        const streamed = await stream.mutateAsync({
          content: submittedContent,
          previewIndexBuildId: previewIndexBuildId || undefined,
          onDelta: (delta) => setStreamedContent((current) => current + delta),
          onProgress: setProgressMessage,
          signal: controller.signal,
        });
        turn = {
          user_message: streamed.user_message,
          assistant_message: streamed.assistant_message,
        };
        deliveryTiming = streamed.timing;
      } else {
        turn = await send.mutateAsync({
          content: submittedContent,
          previewIndexBuildId: previewIndexBuildId || undefined,
        });
      }
      const assistant = turn.assistant_message;
      const refusal = Boolean(assistant.insufficient_evidence_reason);
      const {
        passed,
        usefulPartial,
        delivery: outcomeLabel,
        completeness,
      } = answerStatus(assistant, expected);
      const next = {
        turn,
        expected,
        passed,
        usefulPartial,
        elapsedMs: Math.round(performance.now() - started),
        deliveryTiming,
      };
      setLastRun(next);
      setSelectedAssistantId(turn.assistant_message.id);
      setActiveCitation(0);
      onRun(next);
      setContent("");
      setStreamedContent("");
      onActivity({
        name: "Grounded message",
        outcome: passed ? "passed" : "warning",
        projectId,
        conversationId,
        detail: refusal
          ? isCoverageVerificationFailure(assistant)
            ? "Coverage verification failed after retrieval."
            : `Answer withheld: ${assistant.insufficient_evidence_reason}`
          : usefulPartial
            ? `Useful partial answer (not complete); ${assistant.citations?.length ?? 0} citations; ${next.elapsedMs} ms.`
            : `${outcomeLabel ?? "Message received"} · ${completeness} · ${assistant.citations?.length ?? 0} citations · ${next.elapsedMs} ms.`,
        tab: "messages",
      });
    } catch (error) {
      setStreamedContent("");
      if (isStreamCancellation(error)) {
        onActivity({
          name: "Grounded message",
          outcome: "warning",
          projectId,
          conversationId,
          detail: "Stream cancelled by operator; no incomplete answer was accepted.",
          tab: "messages",
        });
        return;
      }
      onActivity({
        name: "Grounded message",
        outcome: "failed",
        projectId,
        conversationId,
        ...errorFacts(error),
        tab: "messages",
      });
    } finally {
      streamAbort.current = null;
    }
  };
  const history = messages.data?.items ?? [];
  const visibleMessages =
    lastRun && !history.some((message) => message.id === lastRun.turn.assistant_message.id)
      ? [
          ...history,
          ...[lastRun.turn.user_message, lastRun.turn.assistant_message].filter(
            (message) => !history.some((item) => item.id === message.id),
          ),
        ]
      : history;
  const assistantMessages = visibleMessages.filter((message) => message.role === "assistant");
  const inspectedMessage =
    assistantMessages.find((message) => message.id === selectedAssistantId) ??
    assistantMessages.at(-1) ??
    null;
  useEffect(() => {
    const historyElement = historyRef.current;
    if (historyElement) {
      historyElement.scrollTop = historyElement.scrollHeight;
    }
  }, [conversationId, streamedContent, visibleMessages.length]);
  useEffect(() => {
    setLastRun(null);
    setStreamedContent("");
    setSelectedAssistantId("");
    setActiveCitation(0);
  }, [conversationId]);
  useEffect(() => {
    if (!stream.isPending) return;
    const update = () => setProgressElapsedMs(performance.now() - progressStartedAt.current);
    update();
    const timer = window.setInterval(update, 1000);
    return () => window.clearInterval(timer);
  }, [stream.isPending]);
  return (
    <section className="panel lab-chat-shell">
      <div className="lab-chat-topbar">
        <div>
          <p className="eyebrow">Grounded chat</p>
          <h2>Ask the corpus</h2>
        </div>
        <div className="lab-chat-topbar__actions">
          {(conversations.data?.items.length ?? 0) > 0 && (
            <select
              aria-label="Recent project conversation"
              value={conversationId}
              onChange={(event) => onConversation(event.target.value)}
              disabled={create.isPending || send.isPending || stream.isPending}
            >
              <option value="">Select a recent conversation</option>
              {conversations.data?.items.map((conversation) => (
                <option key={conversation.id} value={conversation.id}>
                  {conversation.title || "Untitled conversation"} · {shortId(conversation.id)}
                </option>
              ))}
            </select>
          )}
          {conversationId && <CopyableId value={conversationId} label="Conversation ID" />}
          {replayHref && (
            <Link className="table-link" to={replayHref}>
              Replay link
            </Link>
          )}
          <button
            className="button button--secondary button--compact"
            type="button"
            onClick={() => void newConversation()}
            disabled={create.isPending || send.isPending || stream.isPending}
          >
            <Plus size={14} aria-hidden="true" />
            New test conversation
          </button>
        </div>
      </div>
      {!hasActiveCorpus && (
        <div className="degraded-banner lab-chat-banner">
          <FlaskConical aria-hidden="true" />
          <div>
            <strong>No active searchable corpus</strong>
            <p>
              Process and index a document, or activate a validated build.{" "}
              <button className="table-link" type="button" onClick={() => onNavigate("documents")}>
                Documents
              </button>{" "}
              ·{" "}
              <button className="table-link" type="button" onClick={() => onNavigate("lifecycle")}>
                Lifecycle
              </button>
            </p>
          </div>
        </div>
      )}
      {!conversationId ? (
        <div className="query-state lab-conversation-empty">
          <span className="lab-chat-mark" aria-hidden="true">
            <Sparkles size={22} />
          </span>
          <h2>No test conversation</h2>
          <p>Create one on demand or select a recent conversation for this project.</p>
          <button
            className="button button--primary"
            type="button"
            onClick={() => void newConversation()}
            disabled={create.isPending || send.isPending || stream.isPending}
          >
            New test conversation
          </button>
          {create.isError && <ApiFailure error={create.error} />}
        </div>
      ) : (
        <>
          <div className="lab-message-workspace">
            <section className="lab-chat-pane" aria-label="Test conversation">
              <div
                ref={historyRef}
                className={`message-history${visibleMessages.length ? "" : " message-history--idle"}`}
                aria-live="polite"
              >
                {messages.isPending ? (
                  <span className="spinner" />
                ) : messages.isError ? (
                  <ApiFailure error={messages.error} />
                ) : visibleMessages.length ? (
                  visibleMessages.map((message) => (
                    <MessageCard
                      key={message.id}
                      message={message}
                      selected={message.id === inspectedMessage?.id}
                      activeCitation={
                        message.id === inspectedMessage?.id ? activeCitation : undefined
                      }
                      onInspect={
                        message.role === "assistant"
                          ? (citationIndex) => inspectAssistant(message.id, citationIndex)
                          : undefined
                      }
                    />
                  ))
                ) : (
                  <div className="lab-chat-idle">
                    <span className="lab-chat-mark" aria-hidden="true">
                      <MessageSquare size={22} />
                    </span>
                    <p>No messages yet. Ask one focused validation question.</p>
                    <div className="lab-prompt-chips">
                      {["What is this document about?", "Quote the key requirement or policy."].map(
                        (prompt) => (
                          <button key={prompt} type="button" onClick={() => setContent(prompt)}>
                            {prompt}
                          </button>
                        ),
                      )}
                    </div>
                  </div>
                )}
                {stream.isPending && (
                  <article className="message-card message-card--assistant message-card--streaming">
                    <div>
                      <strong>Answer in progress</strong>
                      <span className="lab-streaming-status">Verification pending</span>
                    </div>
                    <div role="status">
                      <MessageContent
                        content={
                          streamedContent ||
                          `${progressMessage}… ${Math.max(1, Math.round(progressElapsedMs / 1000))}s`
                        }
                      />
                    </div>
                    {!streamedContent && (
                      <span className="lab-typing" aria-hidden="true">
                        <i />
                        <i />
                        <i />
                      </span>
                    )}
                  </article>
                )}
              </div>
              <form
                className="lab-message-form lab-message-form--chat"
                onSubmit={(event) => void submit(event)}
              >
                <div className="lab-composer">
                  <textarea
                    aria-label="Message"
                    required
                    rows={2}
                    value={content}
                    disabled={create.isPending}
                    onChange={(event) => setContent(event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === "Enter" && !event.shiftKey) {
                        event.preventDefault();
                        event.currentTarget.form?.requestSubmit();
                      }
                    }}
                    placeholder="Ask a question grounded in the active corpus…"
                  />
                  <div className="lab-composer__toolbar">
                    <div className="lab-mode-switch" role="group" aria-label="Reply mode">
                      <label>
                        Index preview
                        <select
                          aria-label="Index preview"
                          value={previewIndexBuildId}
                          onChange={(event) => setPreviewIndexBuildId(event.target.value)}
                          disabled={send.isPending || stream.isPending}
                        >
                          <option value="">Active build</option>
                          {(previewBuilds.data?.items ?? [])
                            .filter((build) => build.state === "validated" && build.validated_at)
                            .map((build) => (
                              <option key={build.id} value={build.id}>
                                Validated {shortId(build.id)}
                              </option>
                            ))}
                        </select>
                      </label>
                      {(["regular", "stream"] as const).map((mode) => (
                        <button
                          key={mode}
                          type="button"
                          className={delivery === mode ? "is-active" : undefined}
                          disabled={send.isPending || stream.isPending}
                          onClick={() => setDelivery(mode)}
                          aria-pressed={delivery === mode}
                        >
                          {mode === "regular" ? "Regular" : "Stream live"}
                        </button>
                      ))}
                    </div>
                    <label className="lab-expected-answer">
                      <span>Expected answer words</span>
                      <input
                        value={expected}
                        onChange={(event) => setExpected(event.target.value)}
                        placeholder="Optional check"
                      />
                    </label>
                    <span className="lab-composer__hint">Enter sends</span>
                    <button
                      className="lab-composer__send"
                      type="submit"
                      aria-label="Send message"
                      disabled={
                        create.isPending || send.isPending || stream.isPending || !hasActiveCorpus
                      }
                    >
                      <Send size={16} aria-hidden="true" />
                      <span>{send.isPending || stream.isPending ? "Sending" : "Send"}</span>
                    </button>
                    {stream.isPending && (
                      <button
                        className="button button--secondary button--compact"
                        type="button"
                        onClick={() => streamAbort.current?.abort()}
                      >
                        Cancel
                      </button>
                    )}
                  </div>
                </div>
              </form>
            </section>
            <MessageInspector
              message={inspectedMessage}
              run={lastRun}
              activeCitation={activeCitation}
              onCite={setActiveCitation}
            />
          </div>
          {stream.isError && isStreamCancellation(stream.error) && (
            <div className="lab-panel-body">
              <div className="notice-card" role="status">
                Stream cancelled. No incomplete answer was accepted.
              </div>
            </div>
          )}
          {(send.isError || (stream.isError && !isStreamCancellation(stream.error))) && (
            <div className="lab-panel-body">
              <ApiFailure error={(send.error ?? stream.error) as Error} />
            </div>
          )}
        </>
      )}
    </section>
  );
}

function MessageCard({
  message,
  selected = false,
  activeCitation,
  onInspect,
}: {
  message: Message;
  selected?: boolean;
  activeCitation?: number;
  onInspect?: (citationIndex?: number) => void;
}) {
  const refusal = message.insufficient_evidence_reason;
  const verificationFailure = isCoverageVerificationFailure(message);
  const citations = message.citations ?? [];
  const { citedIndexes, content } = citationProjection(message);
  const noticeTexts = new Set<string>([message.content]);
  const notices = (message.notices ?? []).filter((notice) => {
    if (!notice.text.trim() || noticeTexts.has(notice.text)) return false;
    noticeTexts.add(notice.text);
    return true;
  });
  return (
    <article
      className={`message-card message-card--${message.role}${selected ? " message-card--selected" : ""}`}
    >
      <div>
        <strong>{message.role === "assistant" ? "Assistant response" : "You"}</strong>
        <time>{formatDate(message.created_at)}</time>
      </div>
      {message.role === "assistant" ? (
        <MessageContent content={content} citations={citations} onCite={onInspect} />
      ) : (
        <p>{message.content}</p>
      )}
      {message.role === "assistant" && notices.length > 0 && (
        <div className="notice-card" role="status" aria-label="Answer notices">
          <ul>
            {notices.map((notice) => (
              <li key={notice.text} data-notice-kind={notice.kind}>
                {notice.text}
              </li>
            ))}
          </ul>
        </div>
      )}
      {message.role === "assistant" && (
        <div className="message-card__meta">
          {citations.length > 0 && (
            <div className="cite-chips" aria-label="Citations">
              {citedIndexes.map((index) => (
                <button
                  key={index}
                  type="button"
                  className={activeCitation === index ? "is-active" : undefined}
                  title={citations[index]?.web_title ?? citations[index]?.filename}
                  onClick={() => onInspect?.(index)}
                >
                  {index + 1}
                </button>
              ))}
            </div>
          )}
          <button className="message-card__inspect" type="button" onClick={() => onInspect?.(0)}>
            {refusal
              ? verificationFailure
                ? "View verification details"
                : "View refusal details"
              : message.metadata?.non_knowledge_turn === true
                ? "View response details"
                : `${citedIndexes.length} citation${citedIndexes.length === 1 ? "" : "s"} · view evidence`}
          </button>
        </div>
      )}
    </article>
  );
}

type MessageCitation = NonNullable<Message["citations"]>[number];

function isCoverageVerificationFailure(message: Message): boolean {
  const repair = message.metadata?.knowledge_repair as Record<string, unknown> | undefined;
  return Boolean(
    message.insufficient_evidence_reason === "claim_verification_failed" ||
    (repair?.status === "repair_unavailable" &&
      repair?.failure_reason === "invalid_model_response"),
  );
}

function citationProjection(message: Message) {
  const count = message.citations?.length ?? 0;
  const indexes = new Set<number>();
  // Reserve a delimiter for application markers before Markdown splits lines into blocks.
  const raw = message.content.replaceAll("\uE000", "\uFFFD");
  const mark = (number: number) => {
    if (number > 0 && number <= count) indexes.add(number - 1);
    return "\uE000" + number + "\uE000";
  };
  const claims = message.claims ?? [];
  let content = "";
  if (claims.some((claim) => claim.verification_method?.startsWith("direct_"))) {
    let cursor = 0;
    for (const claim of claims) {
      if (!claim.grounded || claim.verification !== "supported") continue;
      const numbers = [...new Set(claim.evidence?.map((item) => item.citation_index))];
      const suffix = numbers.map((number) => " [" + number + "]").join("");
      const start = raw.indexOf(claim.text + suffix, cursor);
      if (start < 0) continue;
      const end = start + claim.text.length;
      content += raw.slice(cursor, end) + numbers.map((number) => " " + mark(number)).join("");
      cursor = end + suffix.length;
    }
    content += raw.slice(cursor);
  } else {
    // Legacy free-text answers carry only inline markers.
    content = raw.replace(/\[(\d+)\]/g, (_, number) => mark(Number(number)));
  }
  return { content, citedIndexes: [...indexes].sort((a, b) => a - b) };
}

function citationLocation(citation: MessageCitation): string {
  if (citation.source_kind === "web") {
    return `Web · ${citation.web_provider ?? "external source"}`;
  }
  const parts: string[] = [];
  const textLike = /\.(?:md|markdown|txt|csv|tsv|json|html?)$/i.test(citation.filename);
  if (citation.page_number != null && !textLike) parts.push(`Page ${citation.page_number}`);
  if (citation.char_start != null && citation.char_end != null) {
    parts.push(
      `${citation.evidence_source_envelope === "reconstructed_context" ? "document envelope" : "characters"} ${citation.char_start}–${citation.char_end}`,
    );
  }
  if (
    citation.evidence_chunk_char_start != null &&
    citation.evidence_chunk_char_end != null &&
    citation.evidence_chunk_char_end > citation.evidence_chunk_char_start
  ) {
    parts.push(
      `evidence characters ${citation.evidence_chunk_char_start}–${citation.evidence_chunk_char_end}`,
    );
  }
  parts.push(`chunk ${citation.chunk_index ?? "—"}`);
  return parts.join(" · ");
}

function MessageContent({
  content,
  citations = [],
  onCite,
}: {
  content: string;
  citations?: MessageCitation[];
  onCite?: (citationIndex: number) => void;
}) {
  const lines = content.replaceAll("\r\n", "\n").split("\n");
  const blocks: ReactNode[] = [];
  let cursor = 0;

  while (cursor < lines.length) {
    const line = lines[cursor] ?? "";
    if (!line.trim()) {
      cursor += 1;
      continue;
    }

    const heading = /^(#{1,3})\s+(.+)$/.exec(line);
    if (heading) {
      const level = heading[1]!.length;
      const Tag = level === 1 ? "h2" : level === 2 ? "h3" : "h4";
      blocks.push(
        <Tag key={`heading-${cursor}`}>{inlineMessageContent(heading[2]!, citations, onCite)}</Tag>,
      );
      cursor += 1;
      continue;
    }

    if (isMarkdownTable(lines, cursor)) {
      const header = tableCells(lines[cursor] ?? "");
      cursor += 2;
      const rows: string[][] = [];
      while (cursor < lines.length && (lines[cursor] ?? "").trimStart().startsWith("|")) {
        rows.push(tableCells(lines[cursor] ?? ""));
        cursor += 1;
      }
      blocks.push(
        <div className="message-markdown__table-wrap" key={`table-${cursor}`}>
          <table>
            <thead>
              <tr>
                {header.map((cell, index) => (
                  <th key={index}>{inlineMessageContent(cell, citations, onCite)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, rowIndex) => (
                <tr key={rowIndex}>
                  {header.map((_, cellIndex) => (
                    <td key={cellIndex}>
                      {inlineMessageContent(row[cellIndex] ?? "", citations, onCite)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
      continue;
    }

    if (/^(?:[-*+]\s+|\d+[.)]\s+)\S/.test(line)) {
      const ordered = /^\d+[.)]\s+/.test(line);
      const items: string[] = [];
      while (cursor < lines.length) {
        const item = lines[cursor] ?? "";
        const match = ordered ? /^\d+[.)]\s+(.+)$/.exec(item) : /^[-*+]\s+(.+)$/.exec(item);
        if (!match) break;
        items.push(match[1]!);
        cursor += 1;
      }
      const List = ordered ? "ol" : "ul";
      blocks.push(
        <List key={`list-${cursor}`}>
          {items.map((item, index) => (
            <li key={index}>{inlineMessageContent(item, citations, onCite)}</li>
          ))}
        </List>,
      );
      continue;
    }

    const paragraph: string[] = [];
    while (cursor < lines.length && (lines[cursor] ?? "").trim()) {
      if (
        paragraph.length &&
        (isMarkdownTable(lines, cursor) ||
          /^(#{1,3}\s+|[-*+]\s+|\d+[.)]\s+)/.test(lines[cursor] ?? ""))
      )
        break;
      paragraph.push(lines[cursor] ?? "");
      cursor += 1;
    }
    blocks.push(
      <p key={`paragraph-${cursor}`}>
        {inlineMessageContent(paragraph.join(" "), citations, onCite)}
      </p>,
    );
  }
  return <div className="message-markdown">{blocks}</div>;
}

function isMarkdownTable(lines: string[], index: number) {
  const header = lines[index] ?? "";
  const divider = lines[index + 1] ?? "";
  return (
    header.trimStart().startsWith("|") &&
    /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(divider)
  );
}

function tableCells(line: string) {
  return line
    .trim()
    .replace(/^\||\|$/g, "")
    .split("|")
    .map((cell) => cell.trim());
}

function inlineMessageContent(
  value: string,
  citations: MessageCitation[],
  onCite?: (citationIndex: number) => void,
): ReactNode[] {
  const tokens = value.split(/(\uE000\d+\uE000|`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*)/g).filter(Boolean);
  return tokens.map((token, index) => {
    const citation = /^\uE000(\d+)\uE000$/.exec(token);
    if (citation) {
      const citationIndex = Number(citation[1]) - 1;
      const source = citations[citationIndex];
      if (source && onCite) {
        return (
          <button
            aria-label={`Open citation ${citation[1]}: ${source.web_title ?? source.filename}`}
            className="inline-citation"
            key={index}
            onClick={() => onCite(citationIndex)}
            title={source.web_title ?? source.filename}
            type="button"
          >
            {citation[1]}
          </button>
        );
      }
      return (
        <sup className="inline-citation inline-citation--unlinked" key={index}>
          {citation[1]}
        </sup>
      );
    }
    if (token.startsWith("**") && token.endsWith("**"))
      return <strong key={index}>{token.slice(2, -2)}</strong>;
    if (token.startsWith("`") && token.endsWith("`"))
      return <code key={index}>{token.slice(1, -1)}</code>;
    if (token.startsWith("*") && token.endsWith("*"))
      return <em key={index}>{token.slice(1, -1)}</em>;
    return token;
  });
}

const VERIFICATION_REASON_LABELS: Record<string, string> = {
  whole_corpus_absence_unproven:
    "This claims the whole corpus lacks a rule; a partial search does not prove that.",
  coverage_topic_not_matched:
    "This coverage statement does not match a missing topic in the structured verdict.",
  coverage_verdict_unavailable: "No structured coverage verdict was available for this statement.",
  duration_mismatch: "The stated duration contradicts the source.",
  duration_not_in_evidence: "The stated duration is not in the cited evidence.",
  embedding_unavailable: "Semantic comparison was unavailable, so this claim stayed unverified.",
  unresolved_authority: "Cited source authority is unresolved.",
  missing_citation: "No valid citation supports this claim.",
  unrelated_or_insufficient_evidence: "The cited evidence does not support this claim.",
  contested_generalization: "The evidence does not establish this generalization.",
  unparsed_calculation: "The calculation could not be verified.",
  derived_quantity: "The derived quantity is not established by the cited evidence.",
  unverified_amount: "The stated amount is not established by the cited evidence.",
  arithmetic_mismatch: "The arithmetic is inconsistent.",
  matches_coverage_verdict: "This limitation matches the structured coverage verdict.",
  coverage_statement_not_in_verdict:
    "This coverage statement is not present in the structured verdict.",
};

function deliveryTimingLabel(
  run: MessageRun | null,
  serverProcessingMs: number | null,
  isLatestRun: boolean,
): string {
  const timing = isLatestRun ? run?.deliveryTiming : undefined;
  if (timing) {
    const elapsed = (mark?: number) =>
      mark == null ? null : Math.round(mark - timing.requestStartedAt);
    const parts: string[] = [];
    if (serverProcessingMs != null) {
      parts.push(`${serverProcessingMs} ms server processing`);
    }
    const firstToken = elapsed(timing.firstAnswerTokenAt);
    if (firstToken != null) parts.push(`${firstToken} ms to first answer token`);
    const streamCompleted = elapsed(timing.doneReceivedAt ?? timing.streamClosedAt);
    if (streamCompleted != null) parts.push(`${streamCompleted} ms to stream completion`);
    if (timing.persistedMessageFetchedAt != null && timing.streamClosedAt != null) {
      parts.push(
        `${Math.round(timing.persistedMessageFetchedAt - timing.streamClosedAt)} ms message refresh`,
      );
    }
    return parts.length ? parts.join(" · ") : "Timing unavailable";
  }
  if (isLatestRun && run) {
    return `${run.elapsedMs} ms client round trip${serverProcessingMs == null ? "" : ` · ${serverProcessingMs} ms server processing`}`;
  }
  if (serverProcessingMs == null) return "Timing unavailable";
  return `${serverProcessingMs} ms server processing · client round trip was not persisted`;
}

export function MessageInspector({
  message,
  run,
  activeCitation = 0,
  onCite,
}: {
  message: Message | null;
  run: MessageRun | null;
  activeCitation?: number;
  onCite?: (index: number) => void;
}) {
  const isLatestRun = Boolean(run && message?.id === run.turn.assistant_message.id);
  if (!message) {
    return (
      <aside className="lab-message-inspector">
        <div className="lab-message-inspector__heading">
          <p className="eyebrow">Sources</p>
          <h3>Select an answer</h3>
        </div>
        <div className="lab-inspector-idle">
          <Quote size={18} aria-hidden="true" />
          <p>Grounding checks, response timing, and source citations appear here.</p>
        </div>
      </aside>
    );
  }
  const terminal = message.terminal_outcome;
  const status = answerStatus(message, isLatestRun ? run?.expected : undefined);
  const {
    delivery: terminalLabel,
    partial,
    legacyPartial,
    supported: groundingPassed,
    expectedMatches,
    usefulPartial,
  } = status;
  const refusal = message.insufficient_evidence_reason;
  const verificationFailure = isCoverageVerificationFailure(message);
  const citations = message.citations ?? [];
  const focused = citations[activeCitation] ?? citations[0];
  const { citedIndexes } = citationProjection(message);
  const lifecycle = message.metadata?.lifecycle as Record<string, unknown> | undefined;
  const summary = message.metadata?.evidence_summary as Record<string, unknown> | undefined;
  const funnel = message.metadata?.evidence_funnel as Record<string, unknown> | undefined;
  const supplied = [summary?.context_passages, funnel?.context_selected].find(
    (count): count is number => typeof count === "number" && Number.isInteger(count) && count >= 0,
  );
  const serverProcessingMs =
    typeof lifecycle?.processing_ms === "number" ? lifecycle.processing_ms : null;
  const timingLabel = deliveryTimingLabel(run, serverProcessingMs, isLatestRun);
  const repair = message.metadata?.knowledge_repair as Record<string, unknown> | undefined;
  const coverage = repair?.coverage as Record<string, unknown> | undefined;
  const requirementProgress = (repair?.requirement_progress ??
    (Array.isArray(repair?.requirement_attempts)
      ? { stop_reason: repair?.stop_reason }
      : undefined)) as Record<string, unknown> | undefined;
  const recoveryTimedOut =
    repair?.stop_reason === "recovery_deadline_exceeded" ||
    requirementProgress?.stop_reason === "recovery_deadline_exceeded";
  const attemptRecords = repair?.requirement_attempts ?? requirementProgress?.attempts;
  const recoveryAttempts = Array.isArray(attemptRecords)
    ? attemptRecords.filter(
        (item): item is Record<string, unknown> => typeof item === "object" && item !== null,
      )
    : [];
  const partialMissing = legacyPartial?.pending ?? legacyPartial?.exclusions;
  const missingSource = Array.isArray(coverage?.missing) ? coverage.missing : partialMissing;
  const missing = Array.isArray(missingSource)
    ? missingSource.filter((item): item is string => typeof item === "string")
    : [];
  const claims = message.claims ?? [];
  const factualClaims = claims.filter((claim) => claim.claim_kind !== "coverage_scope");
  const coverageClaims = claims.filter((claim) => claim.claim_kind === "coverage_scope");
  const supportedFactual = factualClaims.filter((claim) => claim.verification === "supported");
  const failedClaims = claims.filter((claim) => claim.verification !== "supported");
  const verificationLabel =
    terminalLabel ??
    (refusal
      ? "Needs attention"
      : groundingPassed && partial
        ? "Claims supported · partial coverage"
        : groundingPassed &&
            ["web", "knowledge_and_web"].includes(message.source_provenance ?? "none")
          ? "Claims supported · web sources"
          : groundingPassed
            ? "Claims supported"
            : "Needs attention");
  if (
    message.metadata?.non_knowledge_turn === true &&
    !refusal &&
    !partial &&
    !citations.length &&
    !claims.length
  ) {
    return (
      <aside className="lab-message-inspector" aria-label="Grounding details">
        <div className="lab-message-inspector__heading">
          <div>
            <p className="eyebrow">Conversation</p>
            <h3>Conversational reply</h3>
          </div>
        </div>
        <p>Source verification is not required for this non-knowledge response.</p>
        <p>{timingLabel}</p>
        {isLatestRun && run?.expected.trim() && !expectedMatches && (
          <p>The answer did not contain the expected words. This is separate from grounding.</p>
        )}
      </aside>
    );
  }
  return (
    <aside className="lab-message-inspector" aria-label="Grounding details">
      <div className="lab-message-inspector__heading">
        <div>
          <p className="eyebrow">Sources</p>
          <h3>
            {terminalLabel ??
              (refusal
                ? verificationFailure
                  ? "Verification failed"
                  : recoveryTimedOut
                    ? "Source review timed out"
                    : "Answer withheld"
                : partial
                  ? "Partial answer"
                  : groundingPassed
                    ? "Grounded answer"
                    : "Answer review")}
          </h3>
        </div>
        <StatusBadge
          status={status.passed ? "passed" : "needs_attention"}
          label={verificationLabel}
        />
      </div>
      <p aria-label="Answer checks">
        {status.delivery ??
          (refusal ? "Answer withheld" : partial ? "Partial answer" : "Message received")}{" "}
        · Grounding {status.grounding.toLowerCase()} · {status.completeness}
      </p>
      {terminal && (
        <p aria-label="Answer outcome">
          {terminal.reason_code}
          {terminal.failure_stage ? " · " + terminal.failure_stage : ""}
          {" · Next: " + terminal.next_action}
        </p>
      )}
      {Boolean(
        message.metadata?.rejected_draft &&
        typeof message.metadata.rejected_draft === "object" &&
        !Array.isArray(message.metadata.rejected_draft),
      ) && (
        <details>
          <summary>Rejected draft diagnostics</summary>
          <pre>{JSON.stringify(message.metadata?.rejected_draft, null, 2)}</pre>
        </details>
      )}
      {isLatestRun && run && (
        <div
          className={`lab-verification ${status.passed ? "lab-verification--pass" : "lab-verification--warning"}`}
        >
          <strong>
            {message.insufficient_evidence_reason
              ? verificationFailure
                ? "Task unanswered / verification failed"
                : recoveryTimedOut
                  ? "Task unanswered / source review timed out"
                  : "Task unanswered / insufficient evidence"
              : usefulPartial
                ? "Useful partial answer — not a complete-answer pass"
                : message.citations?.length
                  ? groundingPassed
                    ? "Answer with citations"
                    : "Cited answer — grounding incomplete"
                  : "Answer is not verifiably grounded"}
          </strong>
          <span>
            {timingLabel}
            {run.expected.trim()
              ? ` · expected words ${expectedMatches ? "matched" : "did not match"}`
              : ""}
          </span>
          {run.expected.trim() && !expectedMatches && (
            <p>The answer did not contain the expected words. This is separate from grounding.</p>
          )}
        </div>
      )}
      <div className="lab-inspector-metrics">
        <span>
          <Clock size={13} aria-hidden="true" />
          {timingLabel}
        </span>
        <span>
          <Sparkles size={13} aria-hidden="true" />
          {status.grounding}
        </span>
        <span>
          <Quote size={13} aria-hidden="true" />
          {citedIndexes.length} cited passages
          {supplied !== undefined && ` · ${supplied} supplied passages`}
        </span>
      </div>
      <TranslationDiagnostics metadata={message.metadata} />
      {message.metadata?.effective_behavior != null && (
        <ConversationSettings
          projectId={message.project_id}
          snapshot={message.metadata.effective_behavior as Record<string, unknown>}
        />
      )}
      {message.metadata?.evidence_summary != null && (
        <EvidenceSummary summary={message.metadata.evidence_summary as Record<string, unknown>} />
      )}
      {message.metadata?.lifecycle != null && (
        <details>
          <summary>Processing time and provider work</summary>
          <pre className="json-view">{JSON.stringify(message.metadata.lifecycle, null, 2)}</pre>
        </details>
      )}
      {message.metadata?.prompt_budget != null && (
        <details>
          <summary>Prompt tokens and capacity</summary>
          <p>
            Provider usage is measured after generation. Preflight counts use the model tokenizer
            when known, or a conservative UTF-8 byte bound, plus framing and output reserves.
          </p>
          <pre className="json-view">{JSON.stringify(message.metadata.prompt_budget, null, 2)}</pre>
        </details>
      )}
      <button
        type="button"
        onClick={() => {
          const exportData = {
            version: "rag.trace.export.v1",
            request: isLatestRun ? { content: run?.turn.user_message.content } : null,
            response: message,
            trace: message.metadata,
          };
          const blob = new Blob([JSON.stringify(exportData, null, 2)], {
            type: "application/json",
          });
          const url = URL.createObjectURL(blob);
          const link = document.createElement("a");
          link.href = url;
          link.download = `rag-response-${message.id}.json`;
          link.click();
          URL.revokeObjectURL(url);
        }}
      >
        Export response and trace
      </button>
      {message.metadata?.normalized_scope != null && (
        <details>
          <summary>Requested scope</summary>
          <pre className="json-view">
            {JSON.stringify(message.metadata.normalized_scope, null, 2)}
          </pre>
        </details>
      )}
      <RerankDiagnostics metadata={message.metadata} />
      {requirementProgress && (
        <details>
          <summary>
            Evidence recovery attempts ({recoveryAttempts.length})
            {typeof requirementProgress.stop_reason === "string"
              ? ` · ${requirementProgress.stop_reason.replaceAll("_", " ")}`
              : ""}
          </summary>
          {recoveryAttempts.length ? (
            <ol>
              {recoveryAttempts.map((attempt, index) => {
                const requirementIds = Array.isArray(attempt.requirement_ids)
                  ? attempt.requirement_ids.filter(
                      (item): item is string => typeof item === "string",
                    )
                  : [];
                const admitted = Array.isArray(attempt.admitted_ids)
                  ? attempt.admitted_ids.length
                  : 0;
                const route = typeof attempt.route === "string" ? attempt.route : "search";
                const query = typeof attempt.query === "string" ? attempt.query : "Unknown query";
                return (
                  <li key={`${route}-${index}`}>
                    <strong>{route.replaceAll("_", " ")}</strong>
                    {requirementIds.length ? ` · ${requirementIds.join(", ")}` : ""}
                    <p>{query}</p>
                    <small>
                      {admitted} passage{admitted === 1 ? "" : "s"} admitted
                    </small>
                  </li>
                );
              })}
            </ol>
          ) : (
            <p>No recovery query was executed.</p>
          )}
        </details>
      )}
      <details>
        <summary>Authority and evidence recovery</summary>
        <p>
          Recovery status is separate from citation support. Missing diagnostics do not confirm that
          recovery ran. Global expansion health is retrieval-wide and is not a verdict about every
          cited source. Citation authority is assessed per source, including incoming modifier
          edges.
        </p>
        <pre className="json-view">
          {JSON.stringify(
            {
              knowledge_repair: message.metadata?.knowledge_repair ?? { status: "not_reported" },
              current_authority: message.metadata?.current_authority ?? null,
              evidence_gate: message.metadata?.evidence_gate ?? null,
              source_metadata_generation: message.metadata?.source_metadata_generation ?? null,
            },
            null,
            2,
          )}
        </pre>
      </details>
      {!refusal && (
        <section className="notice-card" aria-label="Claim verification">
          <strong>
            {claims.length
              ? coverageClaims.length
                ? `${supportedFactual.length} of ${factualClaims.length} factual claims supported`
                : `${supportedFactual.length} of ${factualClaims.length} claims supported`
              : "No claim verdicts available"}
          </strong>
          {coverageClaims.length > 0 && (
            <p>
              Coverage statements are checked against the structured verdict, not as uncited legal
              duties.
            </p>
          )}
          {partial && missing.length > 0 && (
            <div>
              <strong>Missing coverage</strong>
              <ul>
                {missing.map((gap, index) => (
                  <li key={index}>{gap}</li>
                ))}
              </ul>
            </div>
          )}
          {!groundingPassed && (
            <p>
              {message.grounded == null
                ? "Grounding was not established for this response."
                : "The backend did not mark this answer as grounded."}{" "}
              Citations alone do not establish support. A statement that evidence is missing is not
              a backend-classified refusal.
            </p>
          )}
          {failedClaims.length > 0 && (
            <details>
              <summary>Inspect {failedClaims.length} claims needing review</summary>
              <ol>
                {failedClaims.map((claim) => (
                  <li key={claim.claim_id}>
                    <strong>
                      {claim.verification} · {claim.claim_kind ?? "source_assertion"}
                    </strong>
                    {claim.arithmetic_verification && (
                      <p>
                        Arithmetic: {claim.arithmetic_verification}. This does not establish the
                        governing rule.
                      </p>
                    )}
                    <p>{claim.text}</p>
                    {claim.verification_reason && (
                      <p>
                        Reason:{" "}
                        {VERIFICATION_REASON_LABELS[claim.verification_reason] ??
                          claim.verification_reason}
                      </p>
                    )}
                    {claim.authority_status === "unresolved" && (
                      <p>
                        Source authority is unresolved for this cited passage; retrieval-wide
                        warnings are not applied to unrelated sources.
                      </p>
                    )}
                  </li>
                ))}
              </ol>
            </details>
          )}
        </section>
      )}
      {refusal ? (
        <div className="notice-card">
          <strong>Task remains unanswered</strong>
          <p>
            The answer was withheld because evidence was insufficient. This is not successful task
            completion.
          </p>
          {missing.length ? (
            <ul>
              {missing.map((gap, index) => (
                <li key={index}>{gap}</li>
              ))}
            </ul>
          ) : (
            <p>{refusal.replaceAll("_", " ")}</p>
          )}
        </div>
      ) : citations.length ? (
        <ol className="citation-list" aria-label={`${citations.length} citations`}>
          {citations.map((citation, index) => {
            const localEvidenceLength =
              citation.evidence_chunk_char_start != null &&
              citation.evidence_chunk_char_end != null &&
              citation.evidence_chunk_char_start >= 0 &&
              citation.evidence_chunk_char_end > citation.evidence_chunk_char_start
                ? citation.evidence_chunk_char_end - citation.evidence_chunk_char_start
                : null;
            const spanLength =
              localEvidenceLength != null
                ? localEvidenceLength
                : citation.evidence_source_envelope !== "reconstructed_context" &&
                    citation.char_start != null &&
                    citation.char_end != null &&
                    citation.char_end > citation.char_start
                  ? citation.char_end - citation.char_start
                  : null;
            const clippedPreview = Boolean(
              citation.excerpt && spanLength != null && citation.excerpt.length < spanLength,
            );
            return (
              <li
                key={`${citation.chunk_id ?? citation.web_url ?? "source"}-${index}`}
                className={
                  focused?.chunk_id === citation.chunk_id && index === activeCitation
                    ? "is-active"
                    : undefined
                }
              >
                {citation.supporting_spans?.map((span, spanIndex) => (
                  <blockquote key={spanIndex}>
                    {typeof span.quote === "string" ? span.quote : ""}
                  </blockquote>
                ))}
                {!!citation.structural_context?.length && (
                  <details>
                    <summary>Source headings and context</summary>
                    <p>{citation.structural_context.join(" / ")}</p>
                  </details>
                )}
                <button type="button" onClick={() => onCite?.(index)}>
                  <strong>
                    [{index + 1}] <Filename name={citation.web_title ?? citation.filename} />
                  </strong>
                  <span>
                    {citedIndexes.includes(index)
                      ? "Cited in answer"
                      : "Supplied to generation; not cited"}
                  </span>
                  <span>
                    {citationLocation(citation)}
                    {citation.score == null ? "" : ` · score ${citation.score.toFixed(4)}`}
                    {citation.authority_status && citation.authority_status !== "not_assessed"
                      ? ` · authority ${citation.authority_status}`
                      : ""}
                  </span>
                  {citation.score != null && (
                    <span
                      className="cite-score"
                      aria-hidden="true"
                      style={{
                        ["--score" as string]: `${Math.round(Math.min(1, Math.max(0, citation.score)) * 100)}%`,
                      }}
                    >
                      <i />
                    </span>
                  )}
                  <p>
                    {citation.excerpt ??
                      (citation.source_kind === "web"
                        ? citation.web_url
                        : `Stable chunk reference ${citation.chunk_id}`)}
                  </p>
                  {clippedPreview && (
                    <small>
                      Preview shows {citation.excerpt?.length ?? 0} of {spanLength} source
                      characters.
                    </small>
                  )}
                  {citation.evidence_source_envelope === "reconstructed_context" &&
                    spanLength == null && <small>Evidence length unknown.</small>}
                </button>
                {citation.chunk_id ? (
                  <>
                    <CopyableId value={citation.chunk_id} label="Citation chunk ID" />
                    {citation.document_id && (
                      <Link
                        to={`/lab?project=${message.project_id}&tab=documents&document=${citation.document_id}`}
                      >
                        Open source record
                      </Link>
                    )}
                  </>
                ) : citation.web_url ? (
                  <a href={citation.web_url} target="_blank" rel="noreferrer">
                    Open web source
                  </a>
                ) : null}
              </li>
            );
          })}
        </ol>
      ) : (
        <div className="failure-box">
          <strong>No valid citations returned</strong>
          <p>Non-empty answer text alone does not pass grounding verification.</p>
        </div>
      )}
    </aside>
  );
}

function ActivityDrawer({
  open,
  activities,
  projectName,
  onClose,
}: {
  open: boolean;
  activities: LabActivity[];
  projectName: string;
  onClose: () => void;
}) {
  const [copied, setCopied] = useState(false);
  const summary = [
    `Test Lab: ${projectName}`,
    ...activities.map(
      (item) =>
        `${item.timestamp} | ${item.outcome} | ${item.name}${item.jobId ? ` | job ${item.jobId}` : ""}${item.code ? ` | ${item.code}` : ""}${item.requestId ? ` | request ${item.requestId}` : ""}`,
    ),
  ].join("\n");
  if (!open) return null;
  return (
    <>
      <button
        className="lab-drawer-scrim"
        aria-label="Close activity"
        type="button"
        onClick={onClose}
      />
      <aside className="lab-activity-drawer" aria-label="Test Lab activity">
        <header>
          <div>
            <p className="eyebrow">Current Lab session</p>
            <h2>Activity</h2>
          </div>
          <button
            className="icon-button"
            type="button"
            onClick={onClose}
            aria-label="Close activity"
          >
            <X aria-hidden="true" />
          </button>
        </header>
        <button
          className="button button--secondary button--full"
          type="button"
          onClick={() => void navigator.clipboard.writeText(summary).then(() => setCopied(true))}
        >
          <Clipboard size={15} aria-hidden="true" />
          {copied ? "Copied summary" : "Copy compact test summary"}
        </button>
        {activities.length === 0 ? (
          <div className="inline-empty">Actions from this browser session appear here.</div>
        ) : (
          <ol className="activity-timeline">
            {activities.map((item) => (
              <li key={item.id}>
                <StatusBadge status={item.outcome} />
                <div>
                  <strong>{item.name}</strong>
                  <time>{formatDate(item.timestamp)}</time>
                  {item.detail && <p>{item.detail}</p>}
                  <div className="activity-links">
                    {item.jobId && (
                      <Link to={`/jobs?project=${item.projectId}&job=${item.jobId}`}>Job</Link>
                    )}
                    {item.documentId && (
                      <Link
                        to={`/lab?project=${item.projectId}&tab=documents&document=${item.documentId}`}
                      >
                        Document
                      </Link>
                    )}
                    {item.buildId && (
                      <Link to={`/lab?project=${item.projectId}&tab=lifecycle`}>Build</Link>
                    )}
                    <Link to="/audit">Audit</Link>
                  </div>
                  <details>
                    <summary>Technical details</summary>
                    <dl className="detail-list">
                      <div>
                        <dt>Project</dt>
                        <dd>{item.projectId}</dd>
                      </div>
                      {item.documentId && (
                        <div>
                          <dt>Document</dt>
                          <dd>{item.documentId}</dd>
                        </div>
                      )}
                      {item.jobId && (
                        <div>
                          <dt>Job</dt>
                          <dd>{item.jobId}</dd>
                        </div>
                      )}
                      {item.buildId && (
                        <div>
                          <dt>Build</dt>
                          <dd>{item.buildId}</dd>
                        </div>
                      )}
                      {item.conversationId && (
                        <div>
                          <dt>Conversation</dt>
                          <dd>{item.conversationId}</dd>
                        </div>
                      )}
                      {item.code && (
                        <div>
                          <dt>Error code</dt>
                          <dd>{item.code}</dd>
                        </div>
                      )}
                      {item.requestId && (
                        <div>
                          <dt>Request ID</dt>
                          <dd>{item.requestId}</dd>
                        </div>
                      )}
                    </dl>
                    {item.result && (
                      <pre className="json-view">{JSON.stringify(item.result, null, 2)}</pre>
                    )}
                  </details>
                </div>
              </li>
            ))}
          </ol>
        )}
      </aside>
    </>
  );
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function displayText(value: unknown, fallback = "—"): string {
  if (typeof value === "string" || typeof value === "number") {
    return String(value);
  }
  return fallback;
}

function formatScore(value: unknown): string {
  return typeof value === "number" ? value.toFixed(4) : "—";
}

function BranchProvenanceList({ trace }: { trace?: { [key: string]: unknown } }) {
  const provenance = asRecord(trace?.branch_provenance);
  if (!provenance || Object.keys(provenance).length === 0) {
    return null;
  }
  const rows = Object.entries(provenance)
    .map(([branchId, value]) => [branchId, asRecord(value)] as const)
    .filter((entry): entry is [string, Record<string, unknown>] => entry[1] !== null);
  if (rows.length === 0) {
    return (
      <p className="muted">
        RRF rank {typeof trace?.rrf_rank === "number" ? trace.rrf_rank : "—"} · score{" "}
        {formatScore(trace?.rrf_score)}
      </p>
    );
  }
  return (
    <dl className="detail-list">
      <div>
        <dt>RRF</dt>
        <dd>
          rank {typeof trace?.rrf_rank === "number" ? trace.rrf_rank : "—"} · score{" "}
          {formatScore(trace?.rrf_score)}
        </dd>
      </div>
      {rows.map(([label, payload]) => (
        <div key={label}>
          <dt>{typeof payload.branch_id === "string" ? payload.branch_id : label}</dt>
          <dd>
            rank {typeof payload.rank === "number" ? payload.rank : "—"} · score{" "}
            {formatScore(payload.score)} · rrf {formatScore(payload.rrf)}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function TranslationDiagnostics({ metadata }: { metadata?: { [key: string]: unknown } }) {
  const trace = asRecord(metadata?.retrieval_trace);
  const translation = asRecord(trace?.translation);
  if (!translation?.status) {
    return null;
  }
  const candidates = Array.isArray(trace?.candidates)
    ? (trace.candidates as { [key: string]: unknown }[])
    : [];
  return (
    <details className="lab-advanced">
      <summary>Retrieval translation</summary>
      <dl className="detail-list">
        <div>
          <dt>Status</dt>
          <dd>
            {displayText(translation.status)}
            {typeof translation.source_language === "string"
              ? ` · ${translation.source_language}`
              : ""}
            {typeof translation.target_language === "string"
              ? ` → ${translation.target_language}`
              : ""}
            {typeof translation.model === "string" ? ` · ${translation.model}` : ""}
            {typeof translation.provider === "string" ? ` · ${translation.provider}` : ""}
            {typeof translation.latency_ms === "number" ? ` · ${translation.latency_ms} ms` : ""}
          </dd>
        </div>
        {typeof translation.translated_query === "string" && translation.translated_query && (
          <div>
            <dt>Translated query</dt>
            <dd>{translation.translated_query}</dd>
          </div>
        )}
        {Array.isArray(trace?.executed_branches) && trace.executed_branches.length > 0 && (
          <div>
            <dt>Branches</dt>
            <dd>{(trace.executed_branches as string[]).join(", ")}</dd>
          </div>
        )}
      </dl>
      {candidates.slice(0, 5).map((candidate, index) => (
        <div key={displayText(candidate.chunk_id, String(index))}>
          <small>
            #{index + 1} chunk {displayText(candidate.chunk_index)}
          </small>
          <BranchProvenanceList trace={candidate} />
        </div>
      ))}
    </details>
  );
}

function RerankDiagnostics({ metadata }: { metadata?: { [key: string]: unknown } }) {
  const trace = asRecord(metadata?.retrieval_trace);
  const rerank = asRecord(trace?.rerank);
  if (!rerank?.status) {
    return null;
  }
  return (
    <details className="lab-advanced">
      <summary>Rerank</summary>
      <dl className="detail-list">
        <div>
          <dt>Status</dt>
          <dd>
            {displayText(rerank.status)}
            {typeof rerank.provider === "string" ? ` · ${rerank.provider}` : ""}
            {typeof rerank.model === "string" ? ` · ${rerank.model}` : ""}
            {typeof rerank.latency_ms === "number" ? ` · ${rerank.latency_ms} ms` : ""}
          </dd>
        </div>
        {typeof rerank.skipped_reason === "string" && rerank.skipped_reason && (
          <div>
            <dt>Skip reason</dt>
            <dd>{rerank.skipped_reason}</dd>
          </div>
        )}
      </dl>
    </details>
  );
}
