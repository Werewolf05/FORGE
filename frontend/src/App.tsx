import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertCircle,
  ArrowDownToLine,
  ArrowUpRight,
  Bot,
  Boxes,
  Check,
  ChevronRight,
  CircleHelp,
  Clock3,
  Code2,
  Database,
  FileCode2,
  GitBranch,
  Gauge,
  History,
  LayoutDashboard,
  LoaderCircle,
  LockKeyhole,
  Menu,
  Plus,
  RefreshCw,
  Search,
  Server,
  Settings2,
  ShieldCheck,
  Sparkles,
  TerminalSquare,
  X,
  XCircle,
} from "lucide-react";

type TaskStatus =
  | "CREATED"
  | "WORKTREE_READY"
  | "PATCH_GENERATED"
  | "PATCH_APPLIED"
  | "VERIFYING"
  | "VERIFIED"
  | "FAILED"
  | "INCOMPLETE"
  | "BLOCKED"
  | "REJECTED"
  | "HUMAN_REVIEW_REQUIRED";

type Task = {
  task_id: string;
  title: string;
  description: string;
  repository_name: string;
  status: TaskStatus;
  base_commit_sha: string | null;
  created_at: string;
  metadata: Record<string, unknown>;
};

type Check = {
  check_id: string;
  check_name: string;
  status: "PASS" | "FAIL" | "ERROR" | "SKIPPED";
  mandatory: boolean;
  duration_ms: number | null;
  stderr: string;
};

type Evidence = {
  task: Task;
  patch: {
    summary: string;
    explanation: string;
    diff: string;
    provider_id: string;
    model_id: string;
  } | null;
  patch_history: Array<{ patch_id: string; summary: string; diff: string }>;
  verification: { status: string; summary: string; checks: Check[] } | null;
  verification_history: Array<{ status: string; summary: string; generated_at: string }>;
  latest_vgro_decision: {
    decision: string;
    explanation: string;
    reason_codes: string[];
    reasons: Array<{ code: string; explanation: string }>;
  } | null;
  generation_attempts: Array<{
    provider_id: string;
    model_id: string;
    execution_status: string;
    proposal_outcome: string;
    error_category: string | null;
  }>;
  recovery_attempts: Array<{
    attempt_number: number;
    attempt_type: string;
    result: string;
    triggering_reason_codes: string[];
  }>;
  execution_events: Array<{ stage: string; status: string; created_at: string }>;
};

type Metrics = {
  task_count: number;
  task_status_counts: Record<string, number>;
  vgro_decision_counts: Record<string, number>;
  verification_report_count: number;
  verification_success_rate: number | null;
  provider_attempt_count: number;
  provider_failure_rate: number | null;
  recovery_attempt_count: number;
  recovery_success_rate: number | null;
  false_accept_rate: number | null;
  false_rejection_rate: number | null;
  metric_source: string;
};

type ProviderStatus = {
  provider: string;
  model: string;
  version?: string;
  available: boolean;
};

type SystemStatus = {
  docker_available: boolean;
  verification_image_available: boolean;
  database: string;
};

type Page = "Overview" | "Tasks" | "Repositories" | "VGRO" | "Settings";

const emptyMetrics: Metrics = {
  task_count: 0,
  task_status_counts: {},
  vgro_decision_counts: {},
  verification_report_count: 0,
  verification_success_rate: null,
  provider_attempt_count: 0,
  provider_failure_rate: null,
  recovery_attempt_count: 0,
  recovery_success_rate: null,
  false_accept_rate: null,
  false_rejection_rate: null,
  metric_source: "",
};

const navItems: Array<{ label: Page; icon: typeof LayoutDashboard }> = [
  { label: "Overview", icon: LayoutDashboard },
  { label: "Tasks", icon: Boxes },
  { label: "Repositories", icon: GitBranch },
  { label: "VGRO", icon: ShieldCheck },
  { label: "Settings", icon: Settings2 },
];

function apiUrl(path: string) {
  return `${import.meta.env.VITE_API_BASE_URL ?? ""}${path}`;
}

function getToken() {
  return sessionStorage.getItem("asep-api-token") ?? "";
}

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  headers.set("Accept", "application/json");
  if (init?.body) headers.set("Content-Type", "application/json");
  const token = getToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const response = await fetch(apiUrl(path), { ...init, headers });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail ?? `Request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}

function formatRelative(date: string) {
  const seconds = Math.max(0, Math.floor((Date.now() - new Date(date).getTime()) / 1000));
  if (seconds < 60) return `${seconds}s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  return new Date(date).toLocaleDateString();
}

function percent(value: number | null) {
  return value === null ? "—" : `${Math.round(value * 100)}%`;
}

function StatusBadge({ value }: { value: string }) {
  const normalized = value.toLowerCase().replaceAll("_", " ");
  return <span className={`badge badge-${normalized.replaceAll(" ", "-")}`}>{normalized}</span>;
}

function App() {
  const [page, setPage] = useState<Page>("Overview");
  const [tasks, setTasks] = useState<Task[]>([]);
  const [metrics, setMetrics] = useState<Metrics>(emptyMetrics);
  const [provider, setProvider] = useState<ProviderStatus | null>(null);
  const [systemStatus, setSystemStatus] = useState<SystemStatus | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [evidence, setEvidence] = useState<Evidence | null>(null);
  const [loading, setLoading] = useState(true);
  const [detailLoading, setDetailLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("");
  const [showForm, setShowForm] = useState(false);
  const [taskTitle, setTaskTitle] = useState("");
  const [taskDescription, setTaskDescription] = useState("");
  const [repositoryPath, setRepositoryPath] = useState("");
  const [inspectPath, setInspectPath] = useState("");
  const [repositoryInfo, setRepositoryInfo] = useState<Record<string, unknown> | null>(null);
  const [token, setToken] = useState(getToken());
  const [tokenSaved, setTokenSaved] = useState(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [taskData, metricData, providerData, statusData] = await Promise.all([
        api<Task[]>("/api/v1/tasks"),
        api<Metrics>("/api/v1/metrics"),
        api<ProviderStatus>("/api/v1/task-generation/status"),
        api<{ docker_available: boolean; verification_image_available: boolean; database: string }>(
          "/api/v1/system/status",
        ),
      ]);
      setTasks(taskData);
      setMetrics(metricData);
      setProvider(providerData);
      setSystemStatus(statusData);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not load ASEP data.");
    } finally {
      setLoading(false);
    }
  }, []);

  const loadEvidence = useCallback(async (taskId: string, silent = false) => {
    setSelectedId(taskId);
    if (!silent) setDetailLoading(true);
    setError("");
    try {
      setEvidence(await api<Evidence>(`/api/v1/tasks/${taskId}/evidence`));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not load task evidence.");
    } finally {
      if (!silent) setDetailLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (!selectedId) return;
    const interval = window.setInterval(() => void loadEvidence(selectedId, true), 5000);
    return () => window.clearInterval(interval);
  }, [selectedId, loadEvidence]);

  const visibleTasks = useMemo(() => {
    const query = filter.trim().toLowerCase();
    return tasks.filter((task) =>
      `${task.title} ${task.repository_name} ${task.status}`.toLowerCase().includes(query),
    );
  }, [tasks, filter]);

  async function submitTask(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSubmitting(true);
    setError("");
    try {
      const result = await api<{ task: Task }>("/api/v1/tasks/execute", {
        method: "POST",
        body: JSON.stringify({
          title: taskTitle,
          description: taskDescription,
          repository_path: repositoryPath,
        }),
      });
      setShowForm(false);
      setTaskTitle("");
      setTaskDescription("");
      setRepositoryPath("");
      setPage("Tasks");
      await refresh();
      await loadEvidence(result.task.task_id);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Task submission failed.");
    } finally {
      setSubmitting(false);
    }
  }

  async function inspectRepository(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setRepositoryInfo(null);
    setError("");
    try {
      const result = await api<{ repository: Record<string, unknown> }>(
        "/api/v1/repositories/inspect",
        { method: "POST", body: JSON.stringify({ repository_path: inspectPath }) },
      );
      setRepositoryInfo(result.repository);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Repository inspection failed.");
    }
  }

  function saveToken(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (token) sessionStorage.setItem("asep-api-token", token);
    else sessionStorage.removeItem("asep-api-token");
    setTokenSaved(true);
    window.setTimeout(() => setTokenSaved(false), 2500);
    void refresh();
  }

  const activeCount = (metrics.task_status_counts.CREATED ?? 0)
    + (metrics.task_status_counts.WORKTREE_READY ?? 0)
    + (metrics.task_status_counts.PATCH_GENERATED ?? 0)
    + (metrics.task_status_counts.PATCH_APPLIED ?? 0)
    + (metrics.task_status_counts.VERIFYING ?? 0);
  const completedCount = metrics.task_status_counts.VERIFIED ?? 0;
  const failedCount = (metrics.task_status_counts.FAILED ?? 0)
    + (metrics.task_status_counts.REJECTED ?? 0)
    + (metrics.task_status_counts.BLOCKED ?? 0);

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark"><Code2 size={21} strokeWidth={2.5} /></div>
          <div><strong>ASEP</strong><span>ENGINEERING CONTROL PLANE</span></div>
        </div>
        <div className="workspace-label">WORKSPACE</div>
        <nav aria-label="Main navigation">
          {navItems.map(({ label, icon: Icon }) => (
            <button
              className={`nav-link ${page === label ? "active" : ""}`}
              key={label}
              aria-label={label}
              title={label}
              onClick={() => { setPage(label); setSelectedId(null); setEvidence(null); }}
            >
              <Icon size={17} />
              <span>{label}</span>
              {label === "Tasks" && tasks.length > 0 && <small>{tasks.length}</small>}
            </button>
          ))}
        </nav>
        <div className="sidebar-bottom">
          <div className="service-state">
            <span className={`pulse ${provider?.available ? "online" : "offline"}`} />
            <div><strong>{provider?.available ? "Provider ready" : "Provider unavailable"}</strong>
              <span>{provider?.provider ?? "Checking connection"}</span></div>
          </div>
          <div className="sidebar-version"><span>ASEP Platform</span><span>v0.1.0</span></div>
        </div>
      </aside>

      <main className="main-area">
        <header className="topbar">
          <div className="breadcrumbs"><span>ASEP</span><ChevronRight size={14} /><strong>{page}</strong>
            {evidence && <><ChevronRight size={14} /><span className="mono">{evidence.task.task_id.slice(0, 15)}</span></>}
          </div>
          <div className="top-actions">
            <span className="api-state"><span className={`pulse ${systemStatus ? "online" : "offline"}`} />{systemStatus ? "API connected" : "API unavailable"}</span>
            <button className="icon-button" aria-label="Refresh data" onClick={() => void refresh()}><RefreshCw size={16} /></button>
            <div className="avatar">A</div>
          </div>
        </header>

        <div className="content">
          {error && <div className="alert"><AlertCircle size={17} /><span>{error}</span><button aria-label="Dismiss error" onClick={() => setError("")}><X size={15} /></button></div>}
          {loading && tasks.length === 0 ? <LoadingState /> : (
            <>
              {page === "Overview" && <Overview
                activeCount={activeCount}
                completedCount={completedCount}
                failedCount={failedCount}
                metrics={metrics}
                tasks={tasks.slice(0, 6)}
                provider={provider}
                systemStatus={systemStatus}
                onSelect={(id) => { setPage("Tasks"); void loadEvidence(id); }}
                onNew={() => setShowForm(true)}
                onViewAll={() => setPage("Tasks")}
              />}
              {page === "Tasks" && <TaskPage
                tasks={visibleTasks}
                filter={filter}
                setFilter={setFilter}
                selectedId={selectedId}
                evidence={evidence}
                detailLoading={detailLoading}
                onSelect={(id) => void loadEvidence(id)}
                onNew={() => setShowForm(true)}
              />}
              {page === "Repositories" && <RepositoryPage
                path={inspectPath}
                setPath={setInspectPath}
                info={repositoryInfo}
                onInspect={inspectRepository}
              />}
              {page === "VGRO" && <VgroPage metrics={metrics} tasks={tasks} onSelect={(id) => { setPage("Tasks"); void loadEvidence(id); }} />}
              {page === "Settings" && <SettingsPage
                provider={provider}
                token={token}
                setToken={setToken}
                onSave={saveToken}
                saved={tokenSaved}
              />}
            </>
          )}
        </div>
      </main>

      {showForm && <TaskModal
        title={taskTitle}
        description={taskDescription}
        repositoryPath={repositoryPath}
        setTitle={setTaskTitle}
        setDescription={setTaskDescription}
        setRepositoryPath={setRepositoryPath}
        submitting={submitting}
        onSubmit={submitTask}
        onClose={() => setShowForm(false)}
      />}
    </div>
  );
}

function PageHeader({ eyebrow, title, description, action }: {
  eyebrow: string;
  title: string;
  description: string;
  action?: React.ReactNode;
}) {
  return <div className="page-header">
    <div><div className="eyebrow">{eyebrow}</div><h1>{title}</h1><p>{description}</p></div>
    {action}
  </div>;
}

function Overview(props: {
  activeCount: number;
  completedCount: number;
  failedCount: number;
  metrics: Metrics;
  tasks: Task[];
  provider: ProviderStatus | null;
  systemStatus: SystemStatus | null;
  onSelect: (id: string) => void;
  onNew: () => void;
  onViewAll: () => void;
}) {
  const cards = [
    { label: "Active tasks", value: props.activeCount, icon: Activity, tone: "blue", note: "In execution pipeline" },
    { label: "Completed", value: props.completedCount, icon: Check, tone: "green", note: "Verification passed" },
    { label: "Failed / blocked", value: props.failedCount, icon: XCircle, tone: "red", note: "Review required" },
    { label: "VGRO decisions", value: Object.values(props.metrics.vgro_decision_counts).reduce((a, b) => a + b, 0), icon: ShieldCheck, tone: "violet", note: "Evidence-based outcomes" },
  ];
  return <>
    <PageHeader eyebrow="ENGINEERING OVERVIEW" title="Execution overview" description="A clear view of your autonomous engineering work." action={<button className="button button-primary" onClick={props.onNew}><Plus size={16} /> New task</button>} />
    <div className="metric-grid">
      {cards.map(({ label, value, icon: Icon, tone, note }) => <div className="metric-card" key={label}>
        <div className="metric-top"><span>{label}</span><span className={`metric-icon ${tone}`}><Icon size={17} /></span></div>
        <strong className="metric-value">{value}</strong><span className="metric-note">{note}</span>
      </div>)}
    </div>
    <div className="overview-grid">
      <section className="panel recent-panel">
        <div className="panel-heading"><div><h2>Recent tasks</h2><p>Latest execution activity</p></div><button className="text-button" onClick={props.onViewAll}>View all <ArrowUpRight size={14} /></button></div>
        {props.tasks.length ? <div className="task-table">
          <div className="table-head"><span>Task</span><span>Repository</span><span>Status</span><span>Created</span></div>
          {props.tasks.map((task) => <button className="table-row" key={task.task_id} onClick={() => props.onSelect(task.task_id)}>
            <span className="task-cell"><span className="task-type-icon"><FileCode2 size={16} /></span><span><strong>{task.title}</strong><small>{task.task_id.slice(0, 18)}</small></span></span>
            <span className="repo-name"><GitBranch size={13} />{task.repository_name}</span>
            <span><StatusBadge value={task.status} /></span>
            <span className="muted">{formatRelative(task.created_at)}</span>
          </button>)}
        </div> : <EmptyState icon={Boxes} title="No tasks yet" text="Submit a task to begin the autonomous workflow." />}
      </section>
      <section className="panel health-panel">
        <div className="panel-heading"><div><h2>System health</h2><p>Current service configuration</p></div><Gauge size={18} className="heading-icon" /></div>
        <HealthRow icon={Bot} label="Task provider" value={props.provider?.provider ?? "Unavailable"} ok={props.provider?.available ?? false} detail={props.provider?.model ?? "No model selected"} />
        <HealthRow icon={Database} label="Persistence" value={props.systemStatus?.database ?? "Unknown"} ok={props.systemStatus?.database === "available"} detail="Configured SQLAlchemy database" />
        <HealthRow icon={TerminalSquare} label="Docker daemon" value={props.systemStatus?.docker_available ? "Available" : "Unavailable"} ok={props.systemStatus?.docker_available ?? false} detail="Verification requires daemon and image" />
        <HealthRow icon={Boxes} label="Verification image" value={props.systemStatus?.verification_image_available ? "Available" : "Unavailable"} ok={props.systemStatus?.verification_image_available ?? false} detail="No substitute image is pulled automatically" />
        <div className="health-foot"><CircleHelp size={14} /><span>Provider status does not indicate Copilot authentication unless SDK readiness has been checked.</span></div>
      </section>
    </div>
    <div className="lower-grid">
      <section className="panel compact-panel"><div className="panel-heading"><div><h2>Execution quality</h2><p>Measured from stored records</p></div><Activity size={17} className="heading-icon" /></div>
        <RateRow label="Verification pass rate" value={percent(props.metrics.verification_success_rate)} />
        <RateRow label="Provider failure rate" value={percent(props.metrics.provider_failure_rate)} />
        <RateRow label="Recovery success rate" value={percent(props.metrics.recovery_success_rate)} />
        <small className="metric-source">{props.metrics.metric_source || "No execution records available."}</small>
      </section>
      <section className="panel compact-panel">
        <div className="panel-heading"><div><h2>VGRO outcomes</h2><p>Latest persisted decisions</p></div><ShieldCheck size={17} className="heading-icon" /></div>
        <div className="decision-chips">{Object.entries(props.metrics.vgro_decision_counts).length
          ? Object.entries(props.metrics.vgro_decision_counts).map(([name, count]) => <div key={name}><StatusBadge value={name} /><strong>{count}</strong></div>)
          : <p className="muted">No decisions recorded yet.</p>}</div>
        <div className="guardrail-note"><ShieldCheck size={15} /><span>False acceptance and rejection rates need labeled ground truth; they are not estimated.</span></div>
      </section>
    </div>
  </>;
}

function HealthRow({ icon: Icon, label, value, ok, detail }: {
  icon: typeof Bot; label: string; value: string; ok: boolean; detail: string;
}) {
  return <div className="health-row"><span className="health-icon"><Icon size={16} /></span><div className="health-copy"><strong>{label}</strong><small>{detail}</small></div><span className={`health-value ${ok ? "good" : "warn"}`}><i />{value}</span></div>;
}

function RateRow({ label, value }: { label: string; value: string }) {
  return <div className="rate-row"><span>{label}</span><strong>{value}</strong></div>;
}

function TaskPage(props: {
  tasks: Task[];
  filter: string;
  setFilter: (value: string) => void;
  selectedId: string | null;
  evidence: Evidence | null;
  detailLoading: boolean;
  onSelect: (id: string) => void;
  onNew: () => void;
}) {
  return <>
    <PageHeader eyebrow="TASK MANAGEMENT" title="Engineering tasks" description="Submit work and inspect actual execution evidence." action={<button className="button button-primary" onClick={props.onNew}><Plus size={16} /> New task</button>} />
    <div className="task-workspace">
      <section className="panel task-list-panel">
        <div className="list-toolbar"><div className="search-field"><Search size={15} /><input value={props.filter} onChange={(event) => props.setFilter(event.target.value)} placeholder="Search tasks..." /></div><button className="icon-button" aria-label="Task history"><History size={16} /></button></div>
        {props.tasks.length ? props.tasks.map((task) => <button className={`task-list-item ${props.selectedId === task.task_id ? "selected" : ""}`} key={task.task_id} onClick={() => props.onSelect(task.task_id)}>
          <div className="list-item-top"><strong>{task.title}</strong><ChevronRight size={15} /></div>
          <div className="list-item-bottom"><span><GitBranch size={12} />{task.repository_name}</span><StatusBadge value={task.status} /><time>{formatRelative(task.created_at)}</time></div>
        </button>) : <EmptyState icon={Search} title="No matching tasks" text="Try another search or submit a new task." />}
      </section>
      <section className="panel detail-panel">
        {props.detailLoading ? <LoadingState /> : props.evidence ? <TaskDetail evidence={props.evidence} /> : <div className="detail-placeholder"><div className="placeholder-icon"><FileCode2 size={24} /></div><h2>Select a task</h2><p>Choose an execution from the list to inspect its patch, verification evidence, recovery history, and VGRO decision.</p></div>}
      </section>
    </div>
  </>;
}

function TaskDetail({ evidence }: { evidence: Evidence }) {
  const [tab, setTab] = useState<"summary" | "diff" | "evidence">("summary");
  const { task } = evidence;
  const meta = task.metadata;
  return <div className="task-detail">
    <div className="detail-title"><div><div className="eyebrow">TASK EXECUTION</div><h2>{task.title}</h2><div className="detail-meta"><span><GitBranch size={13} />{task.repository_name}</span><span><Clock3 size={13} />{formatRelative(task.created_at)}</span><StatusBadge value={task.status} /></div></div><button className="icon-button" aria-label="More task actions"><Menu size={17} /></button></div>
    <p className="task-description">{task.description}</p>
    <div className="stage-banner"><div className={`stage-icon ${task.status === "VERIFIED" ? "done" : ""}`}><Activity size={17} /></div><div><strong>{String(meta.execution_stage ?? task.status).replaceAll("_", " ")}</strong><small>{String(meta.failure ?? "Task lifecycle evidence is persisted and refreshed periodically.")}</small></div><span className="live-tag"><i />POLLING</span></div>
    <div className="detail-tabs">
      {(["summary", "diff", "evidence"] as const).map((value) => <button key={value} className={tab === value ? "active" : ""} onClick={() => setTab(value)}>{value}</button>)}
    </div>
    {tab === "summary" && <div className="detail-tab-content">
      <div className="detail-section-title"><div><Sparkles size={16} /><h3>Implementation proposal</h3></div><StatusBadge value={String(meta.proposal_status ?? "unavailable")} /></div>
      {evidence.patch ? <><strong className="proposal-summary">{evidence.patch.summary}</strong><p className="muted paragraph">{evidence.patch.explanation}</p><div className="provider-line"><Bot size={14} /><span>{evidence.patch.provider_id}</span><span className="dot">·</span><code>{evidence.patch.model_id}</code></div></> : <EmptyState icon={Bot} title="No patch generated" text={String(meta.failure ?? "Provider did not return an accepted proposal.")} />}
      <div className="detail-section-title spaced"><div><ShieldCheck size={16} /><h3>VGRO decision</h3></div>{evidence.latest_vgro_decision && <StatusBadge value={evidence.latest_vgro_decision.decision} />}</div>
      {evidence.latest_vgro_decision ? <><p className="muted paragraph">{evidence.latest_vgro_decision.explanation}</p><div className="reason-list">{evidence.latest_vgro_decision.reasons.map((reason, index) => <div key={`${reason.code}-${index}`}><code>{reason.code}</code><span>{reason.explanation}</span></div>)}</div></> : <p className="muted">Decision not yet recorded.</p>}
      <div className="detail-section-title spaced"><div><History size={16} /><h3>Recovery attempts</h3></div><span className="count-pill">{evidence.recovery_attempts.length}</span></div>
      {evidence.recovery_attempts.length ? evidence.recovery_attempts.map((attempt) => <div className="history-row" key={attempt.attempt_number}><span className="history-dot" /><strong>{attempt.attempt_type}</strong><span>Attempt {attempt.attempt_number}</span><StatusBadge value={attempt.result} /></div>) : <p className="muted">No recovery was executed.</p>}
    </div>}
    {tab === "diff" && <div className="detail-tab-content">
      <div className="diff-toolbar"><span><FileCode2 size={14} />Current patch</span><span>{evidence.patch_history.length} version(s)</span></div>
      {evidence.patch ? <pre className="diff-viewer">{evidence.patch.diff || "No textual diff available."}</pre> : <EmptyState icon={FileCode2} title="No patch to preview" text="Patch diff becomes available after a proposal is validated and applied." />}
    </div>}
    {tab === "evidence" && <div className="detail-tab-content">
      <div className="detail-section-title"><div><TerminalSquare size={16} /><h3>Verification checks</h3></div>{evidence.verification && <StatusBadge value={evidence.verification.status} />}</div>
      {evidence.verification ? <><p className="muted paragraph">{evidence.verification.summary}</p><div className="check-list">{evidence.verification.checks.map((check) => <div className="check-row" key={check.check_id}><span className={`check-mark ${check.status.toLowerCase()}`}>{check.status === "PASS" ? <Check size={13} /> : check.status === "FAIL" ? <X size={13} /> : <AlertCircle size={13} />}</span><span><strong>{check.check_name}</strong><small>{check.mandatory ? "Mandatory" : "Optional"}{check.duration_ms !== null ? ` · ${check.duration_ms}ms` : ""}</small></span><StatusBadge value={check.status} /></div>)}</div></> : <EmptyState icon={TerminalSquare} title="Verification pending" text="Docker verification evidence will appear here." />}
      <div className="detail-section-title spaced"><div><Activity size={16} /><h3>Execution timeline</h3></div></div>
      <div className="timeline">{evidence.execution_events.map((event, index) => <div className="timeline-item" key={`${event.stage}-${index}`}><span className="timeline-point" /><div><strong>{event.stage.replaceAll("_", " ")}</strong><small>{new Date(event.created_at).toLocaleString()}</small></div></div>)}</div>
    </div>}
  </div>;
}

function RepositoryPage(props: {
  path: string;
  setPath: (value: string) => void;
  info: Record<string, unknown> | null;
  onInspect: (event: React.FormEvent<HTMLFormElement>) => void;
}) {
  return <>
    <PageHeader eyebrow="REPOSITORY INTELLIGENCE" title="Repositories" description="Inspect an allowed local Git repository and see the evidence returned by ASEP." />
    <section className="panel repo-panel">
      <div className="panel-heading"><div><h2>Inspect repository</h2><p>Repository paths are constrained by ASEP_ALLOWED_REPO_ROOTS.</p></div><GitBranch size={18} className="heading-icon" /></div>
      <form className="inline-form" onSubmit={props.onInspect}><label className="form-field grow"><span>Local repository path</span><input required value={props.path} onChange={(event) => props.setPath(event.target.value)} placeholder="/path/to/repository" /></label><button className="button button-primary"><Search size={15} /> Inspect</button></form>
      {props.info ? <div className="repo-result">
        <div className="repo-result-title"><div className="repo-symbol"><GitBranch size={19} /></div><div><h3>{String(props.info.repository_name ?? "Repository")}</h3><span>{String(props.info.display_path ?? "")}</span></div></div>
        <p>{String(props.info.summary ?? "")}</p>
        <div className="repo-stats"><div><span>Git initialized</span><strong>{String(props.info.git_initialized)}</strong></div><div><span>Tracked files</span><strong>{Array.isArray(props.info.tracked_files) ? props.info.tracked_files.length : "—"}</strong></div><div><span>Test files</span><strong>{Array.isArray(props.info.test_files) ? props.info.test_files.length : "—"}</strong></div></div>
        <div className="repo-file-list">{(Array.isArray(props.info.tracked_files) ? props.info.tracked_files.slice(0, 12) : []).map((file) => <div key={String(file)}><FileCode2 size={14} /><code>{String(file)}</code></div>)}</div>
      </div> : <div className="repo-empty"><GitBranch size={23} /><strong>No repository inspected</strong><span>Enter an allowed local path to inspect repository metadata.</span></div>}
    </section>
    <div className="notice-card"><LockKeyhole size={17} /><div><strong>Repository access is locally scoped</strong><span>Inspection does not add permanent repository records. Allowed roots and filesystem controls are configured on the backend.</span></div></div>
  </>;
}

function VgroPage({ metrics, tasks, onSelect }: { metrics: Metrics; tasks: Task[]; onSelect: (id: string) => void }) {
  const total = Object.values(metrics.vgro_decision_counts).reduce((a, b) => a + b, 0);
  return <>
    <PageHeader eyebrow="EVIDENCE-BASED GOVERNANCE" title="VGRO decisions" description="Independent verification decisions derived from persisted execution evidence." />
    <div className="vgro-summary">
      <div className="panel vgro-stat"><span>Recorded decisions</span><strong>{total}</strong><small>Latest decision per task</small></div>
      <div className="panel vgro-stat"><span>Verified report rate</span><strong>{percent(metrics.verification_success_rate)}</strong><small>Of stored verification reports</small></div>
      <div className="panel vgro-stat"><span>Recovery success rate</span><strong>{percent(metrics.recovery_success_rate)}</strong><small>Of recorded recovery attempts</small></div>
    </div>
    <section className="panel decision-panel"><div className="panel-heading"><div><h2>Decision history</h2><p>Task details include reason codes and linked evidence.</p></div><ShieldCheck size={18} className="heading-icon" /></div>
      {tasks.length ? <div className="task-table"><div className="table-head"><span>Task</span><span>Repository</span><span>Task status</span><span>Updated</span></div>{tasks.map((task) => <button className="table-row" key={task.task_id} onClick={() => onSelect(task.task_id)}><span className="task-cell"><span className="task-type-icon"><ShieldCheck size={15} /></span><span><strong>{task.title}</strong><small>{String(task.metadata.vgro_decision ?? "Decision pending")}</small></span></span><span className="repo-name"><GitBranch size={13} />{task.repository_name}</span><span><StatusBadge value={String(task.metadata.vgro_decision ?? task.status)} /></span><span className="muted">{formatRelative(task.created_at)}</span></button>)}</div> : <EmptyState icon={ShieldCheck} title="No VGRO evidence" text="Decisions appear here after task execution has evidence to evaluate." />}
      <div className="guardrail-note"><ShieldCheck size={15} /><span>False-positive/false-negative rates are unavailable without an independently labeled evaluation dataset.</span></div>
    </section>
  </>;
}

function SettingsPage(props: {
  provider: ProviderStatus | null;
  token: string;
  setToken: (value: string) => void;
  onSave: (event: React.FormEvent<HTMLFormElement>) => void;
  saved: boolean;
}) {
  return <>
    <PageHeader eyebrow="PLATFORM CONFIGURATION" title="Settings" description="Read-only provider and service configuration. Change secrets through the backend environment." />
    <div className="settings-grid">
      <section className="panel settings-panel"><div className="panel-heading"><div><h2>Task generation</h2><p>Selected provider health</p></div><Bot size={18} className="heading-icon" /></div>
        <SettingRow label="Provider" value={props.provider?.provider ?? "—"} />
        <SettingRow label="Model" value={props.provider?.model ?? "—"} />
        <SettingRow label="Provider version" value={props.provider?.version ?? "—"} />
        <SettingRow label="Availability" value={props.provider?.available ? "Available" : "Unavailable"} />
        <div className="notice-card inline-notice"><CircleHelp size={16} /><span>Provider selection is configured using ASEP_TASK_PROVIDER and ASEP_TASK_MODEL on the backend.</span></div>
      </section>
      <section className="panel settings-panel"><div className="panel-heading"><div><h2>API access</h2><p>Bearer token is held in this browser session only.</p></div><LockKeyhole size={18} className="heading-icon" /></div>
        <form onSubmit={props.onSave}><label className="form-field"><span>ASEP API token</span><input type="password" autoComplete="current-password" value={props.token} onChange={(event) => props.setToken(event.target.value)} placeholder="Optional outside authenticated deployments" /></label><button className="button button-primary settings-save">{props.saved ? <Check size={15} /> : <LockKeyhole size={15} />}{props.saved ? "Saved for this session" : "Save in this session"}</button></form>
        <div className="notice-card inline-notice"><AlertCircle size={16} /><span>For production, configure a strong ASEP_API_TOKEN on the backend. Settings are not written to server configuration.</span></div>
      </section>
      <section className="panel settings-panel"><div className="panel-heading"><div><h2>Execution safety</h2><p>Controls enforced by the backend</p></div><ShieldCheck size={18} className="heading-icon" /></div>
        <SettingRow label="Repository execution" value="Docker only" />
        <SettingRow label="Provider host tools" value="Disabled" />
        <SettingRow label="VGRO authority" value="Independent" />
        <SettingRow label="Production deployment" value="Not configured" />
      </section>
      <section className="panel settings-panel"><div className="panel-heading"><div><h2>Storage and health</h2><p>Backend operational state</p></div><Server size={18} className="heading-icon" /></div>
        <SettingRow label="Persistence" value="SQLAlchemy" />
        <SettingRow label="Database URL" value="Hidden" />
        <SettingRow label="Readiness endpoint" value="/ready" />
        <SettingRow label="Rate limiting" value="Configured on API" />
      </section>
    </div>
  </>;
}

function SettingRow({ label, value }: { label: string; value: string }) {
  return <div className="setting-row"><span>{label}</span><strong>{value}</strong></div>;
}

function TaskModal(props: {
  title: string;
  description: string;
  repositoryPath: string;
  setTitle: (value: string) => void;
  setDescription: (value: string) => void;
  setRepositoryPath: (value: string) => void;
  submitting: boolean;
  onSubmit: (event: React.FormEvent<HTMLFormElement>) => void;
  onClose: () => void;
}) {
  return <div className="modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget && !props.submitting) props.onClose(); }}>
    <section className="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title">
      <div className="modal-header"><div><div className="eyebrow">NEW EXECUTION</div><h2 id="modal-title">Create engineering task</h2></div><button className="icon-button" aria-label="Close dialog" disabled={props.submitting} onClick={props.onClose}><X size={17} /></button></div>
      <div className="modal-callout"><Sparkles size={16} /><span>ASEP will generate a proposal, validate it, apply it in an isolated worktree, then verify using Docker and evaluate with VGRO.</span></div>
      <form onSubmit={props.onSubmit} className="task-form">
        <label className="form-field"><span>Task title</span><input required maxLength={200} value={props.title} onChange={(event) => props.setTitle(event.target.value)} placeholder="e.g. Add validation to account registration" /></label>
        <label className="form-field"><span>Repository path</span><input required value={props.repositoryPath} onChange={(event) => props.setRepositoryPath(event.target.value)} placeholder="/path/to/local/git/repository" /></label>
        <label className="form-field"><span>Task description</span><textarea required minLength={10} maxLength={12000} rows={5} value={props.description} onChange={(event) => props.setDescription(event.target.value)} placeholder="Describe the requested change and expected behavior..." /></label>
        <div className="form-safety"><LockKeyhole size={14} /><span>Submission runs synchronously. Do not close this window until ASEP returns the final result.</span></div>
        <div className="modal-footer"><button type="button" className="button button-secondary" disabled={props.submitting} onClick={props.onClose}>Cancel</button><button className="button button-primary" disabled={props.submitting}>{props.submitting ? <><LoaderCircle className="spin" size={16} /> Executing task</> : <><ArrowDownToLine size={15} /> Run task</>}</button></div>
      </form>
    </section>
  </div>;
}

function EmptyState({ icon: Icon, title, text }: { icon: typeof Boxes; title: string; text: string }) {
  return <div className="empty-state"><div><Icon size={19} /></div><strong>{title}</strong><span>{text}</span></div>;
}

function LoadingState() {
  return <div className="loading-state"><LoaderCircle size={20} className="spin" /><span>Loading persisted ASEP data...</span></div>;
}

export default App;
