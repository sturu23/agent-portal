import type { components } from "./api-types";

type Schemas = components["schemas"];
export type Project = Schemas["ProjectOut"];
export type ProjectCreate = Schemas["ProjectCreate"];
export type ProjectUpdate = Schemas["ProjectUpdate"];
export type Agent = Schemas["AgentOut"];
export type AgentCreate = Schemas["AgentCreate"];
export type AgentUpdate = Schemas["AgentUpdate"];
export type Account = Schemas["AccountOut"];
export type ClaudeCodeStatus = Schemas["ClaudeCodeStatusOut"];
export type PortalEvent = Schemas["EventOut"];
export type SettingsMap = Record<string, unknown>;
export type Task = Schemas["TaskOut"];
export type Usage = Schemas["UsageOut"];
export type UsageWindow = Schemas["UsageWindow"];
export type TaskCreate = Schemas["TaskCreate"];
export type TaskUpdate = Schemas["TaskUpdate"];
export type TaskStatus = Schemas["TaskStatus"];
export type Run = Schemas["RunOut"];
export type RunDetail = Schemas["RunDetailOut"];
export type RunStep = Schemas["RunStepOut"];
export type WorkerStatus = Schemas["WorkerStatusOut"];
export type Plan = Schemas["PlanOut"];
export type PlanStatus = Schemas["PlanStatus"];
export type Approval = Schemas["ApprovalOut"];
export type ApprovalKind = Schemas["ApprovalKind"];
export type ApprovalStatus = Schemas["ApprovalStatus"];
export type ActivityOverview = Schemas["ActivityOverview"];
export type AgentActivity = Schemas["AgentActivity"];
export type PipelineTask = Schemas["PipelineTask"];
export type LiveStepFrame = Schemas["LiveStepFrame"];
export type Demo = Schemas["DemoOut"];
export type QuickTask = Schemas["QuickOut"];
export type WikiPage = Schemas["PageOut"];
export type WikiRevision = Schemas["RevisionOut"];
export type ProjectKnowledge = Schemas["ProjectKnowledge"];
export type Efficiency = Schemas["EfficiencyOut"];
export type Overview = Schemas["OverviewOut"];

/** Shapes of the JSON fields of a demo (built by the backend, see app/core/demos.py). */
export type DemoScreenshot = { app: string; path: string; file: string; title?: string };
export type DemoEndpoint = { app: string; method: string; path: string; summary?: string };
export type DemoExample = {
  app: string;
  method: string;
  path: string;
  status: number;
  content_type?: string;
  body: string;
};
export type DemoCheck = { name: string; kind: "check" | "test"; passed: boolean; note?: string };
export type DemoTaskResult = { id: number; title: string; agent?: string | null; checks: DemoCheck[] };
export type DemoPreview = {
  state?: "requested" | "starting" | "running" | "stop_requested" | "stopped" | "failed";
  url?: string | null;
  /** FastAPI's interactive API docs (secondary link). */
  docs_url?: string | null;
  expires_at?: string;
  error?: string;
  stopped_reason?: string;
};

/** Shape of `Plan.plan` (the CTO's JSON; validated by the backend). */
export type PlanTask = {
  key: string;
  title: string;
  description?: string;
  acceptance_criteria?: string[];
  agent: string;
  milestone?: string | null;
  depends_on?: string[];
  priority?: number;
  complexity: number;
  risk: "low" | "medium" | "high";
  reason?: string;
  labels?: string[];
};
export type PlanBody = {
  status?: string;
  summary?: string;
  milestones?: { key: string; title: string; description?: string }[];
  tasks?: PlanTask[];
};

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000";

export const MODELS = ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"] as const;

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

function errorMessage(body: unknown, fallback: string): string {
  if (body && typeof body === "object" && "detail" in body) {
    const detail = (body as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      return detail
        .map((d: { loc?: unknown[]; msg?: string }) => {
          const field = d.loc?.filter((x) => x !== "body").join(".");
          return field ? `${field}: ${d.msg}` : d.msg;
        })
        .join("; ");
    }
  }
  return fallback;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...init?.headers },
    });
  } catch {
    throw new ApiError(0, `API not reachable at ${API_URL}. Is the backend running?`);
  }
  if (res.status === 204) return undefined as T;
  const body = await res.json().catch(() => null);
  if (!res.ok) throw new ApiError(res.status, errorMessage(body, `${res.status} ${res.statusText}`));
  return body as T;
}

const json = (method: string, body: unknown): RequestInit => ({
  method,
  body: JSON.stringify(body),
});

export const api = {
  health: () => request<Record<string, string>>("/health"),
  projects: {
    list: () => request<Project[]>("/api/projects"),
    defaults: () => request<{ projects_root: string | null }>("/api/projects/defaults"),
    get: (id: number) => request<Project>(`/api/projects/${id}`),
    create: (body: ProjectCreate) => request<Project>("/api/projects", json("POST", body)),
    update: (id: number, body: ProjectUpdate) =>
      request<Project>(`/api/projects/${id}`, json("PATCH", body)),
    remove: (id: number) => request<void>(`/api/projects/${id}`, { method: "DELETE" }),
  },
  agents: {
    list: () => request<Agent[]>("/api/agents"),
    get: (id: number) => request<Agent>(`/api/agents/${id}`),
    create: (body: AgentCreate) => request<Agent>("/api/agents", json("POST", body)),
    update: (id: number, body: AgentUpdate) =>
      request<Agent>(`/api/agents/${id}`, json("PATCH", body)),
    resetPrompt: (id: number) =>
      request<Agent>(`/api/agents/${id}/reset-prompt`, { method: "POST" }),
    remove: (id: number) => request<void>(`/api/agents/${id}`, { method: "DELETE" }),
  },
  settings: {
    all: () => request<SettingsMap>("/api/settings"),
    put: (key: string, value: unknown) =>
      request<SettingsMap>(`/api/settings/${key}`, json("PUT", value)),
    budgets: () =>
      request<{ daily_token_budget: number; daily_opus_token_budget: number }>(
        "/api/settings/effective-budgets",
      ),
  },
  accounts: {
    list: () => request<Account[]>("/api/accounts"),
    claudeCode: (refresh = false) =>
      request<ClaudeCodeStatus>(`/api/accounts/claude-code${refresh ? "?refresh=true" : ""}`),
    apiKey: () => request<{ configured: boolean }>("/api/accounts/api-key"),
  },
  events: {
    list: (params: { project_id?: number; limit?: number } = {}) => {
      const q = new URLSearchParams();
      if (params.project_id) q.set("project_id", String(params.project_id));
      q.set("limit", String(params.limit ?? 100));
      return request<PortalEvent[]>(`/api/events?${q}`);
    },
    streamUrl: () => `${API_URL}/api/events/stream`,
  },
  tasks: {
    list: (params: { project_id?: number; status?: TaskStatus[] } = {}) => {
      const q = new URLSearchParams();
      if (params.project_id) q.set("project_id", String(params.project_id));
      params.status?.forEach((s) => q.append("status", s));
      return request<Task[]>(`/api/tasks?${q}`);
    },
    get: (id: number) => request<Task>(`/api/tasks/${id}`),
    create: (body: TaskCreate) => request<Task>("/api/tasks", json("POST", body)),
    update: (id: number, body: TaskUpdate) => request<Task>(`/api/tasks/${id}`, json("PATCH", body)),
    run: (id: number) => request<Task>(`/api/tasks/${id}/run`, { method: "POST" }),
    cancel: (id: number) => request<Task>(`/api/tasks/${id}/cancel`, { method: "POST" }),
    transition: (id: number, status: TaskStatus) =>
      request<Task>(`/api/tasks/${id}/transition`, json("POST", { status })),
    runs: (id: number) => request<Run[]>(`/api/tasks/${id}/runs`),
    retry: (id: number, note: string) =>
      request<Schemas["RetryOut"]>(`/api/tasks/${id}/retry`, json("POST", { note })),
  },
  quick: {
    create: (projectId: number, instruction: string) =>
      request<QuickTask>(`/api/projects/${projectId}/quick`, json("POST", { instruction })),
    list: (projectId?: number) =>
      request<QuickTask[]>(`/api/quick${projectId ? `?project_id=${projectId}` : ""}`),
    get: (id: number) => request<QuickTask>(`/api/quick/${id}`),
  },
  runs: {
    get: (id: number) => request<RunDetail>(`/api/runs/${id}`),
    cancel: (id: number) => request<{ requested: boolean }>(`/api/runs/${id}/cancel`, { method: "POST" }),
  },
  activity: {
    overview: () => request<ActivityOverview>("/api/activity/overview"),
  },
  plans: {
    list: (projectId?: number) =>
      request<Plan[]>(`/api/plans${projectId ? `?project_id=${projectId}` : ""}`),
    get: (id: number) => request<Plan>(`/api/plans/${id}`),
    create: (projectId: number, goal: string) =>
      request<Plan>(`/api/projects/${projectId}/plans`, json("POST", { goal })),
    retry: (id: number) => request<Plan>(`/api/plans/${id}/retry`, { method: "POST" }),
  },
  approvals: {
    list: (params: { status?: ApprovalStatus; kind?: ApprovalKind; project_id?: number } = {}) => {
      const q = new URLSearchParams();
      Object.entries(params).forEach(([k, v]) => v != null && q.set(k, String(v)));
      return request<Approval[]>(`/api/approvals?${q}`);
    },
    decide: (id: number, approve: boolean, note?: string) =>
      request<Approval>(`/api/approvals/${id}/decide`, json("POST", { approve, note: note || null })),
    approveAll: (kind: ApprovalKind = "merge", projectId?: number) =>
      request<{ approved: number[] }>(
        "/api/approvals/approve-all",
        json("POST", { kind, project_id: projectId ?? null }),
      ),
  },
  demos: {
    list: (params: { project_id?: number; plan_id?: number } = {}) => {
      const q = new URLSearchParams();
      Object.entries(params).forEach(([k, v]) => v != null && q.set(k, String(v)));
      return request<Demo[]>(`/api/demos?${q}`);
    },
    get: (id: number) => request<Demo>(`/api/demos/${id}`),
    counts: () => request<{ unseen: number }>("/api/demos/counts"),
    seen: (id: number) => request<Demo>(`/api/demos/${id}/seen`, { method: "POST" }),
    feedback: (id: number, text: string) =>
      request<Demo>(`/api/demos/${id}/feedback`, json("POST", { text })),
    preview: (id: number) => request<Demo>(`/api/demos/${id}/preview`, { method: "POST" }),
    stopPreview: (id: number) => request<Demo>(`/api/demos/${id}/preview/stop`, { method: "POST" }),
    regenerate: (id: number, screenshots: boolean) =>
      request<Demo>(`/api/demos/${id}/regenerate`, json("POST", { screenshots })),
    screenshotUrl: (id: number, file: string) =>
      `${API_URL}/api/demos/${id}/screenshots/${encodeURIComponent(file)}`,
  },
  knowledge: {
    pages: (projectId: number | null, q: string) => {
      const p = new URLSearchParams({ q });
      if (projectId !== null) p.set("project_id", String(projectId));
      return request<WikiPage[]>(`/api/knowledge/pages?${p}`);
    },
    save: (id: number, body: Schemas["PageWrite"]) =>
      request<WikiPage>(`/api/knowledge/pages/${id}`, json("PUT", body)),
    revisions: (id: number) => request<WikiRevision[]>(`/api/knowledge/pages/${id}/revisions`),
    explain: (body: Schemas["ExplainIn"]) =>
      request<WikiPage>("/api/knowledge/explain", json("POST", body)),
    project: (id: number) => request<ProjectKnowledge>(`/api/knowledge/projects/${id}`),
    addDecision: (id: number, body: Schemas["DecisionIn"]) =>
      request<unknown>(`/api/knowledge/projects/${id}/decisions`, json("POST", body)),
    forgetLesson: (id: number) =>
      request<void>(`/api/knowledge/lessons/${id}`, { method: "DELETE" }),
  },
  analytics: {
    efficiency: () => request<Efficiency>("/api/analytics/efficiency"),
    overview: () => request<Overview>("/api/analytics/overview"),
  },
  usage: () => request<Usage>("/api/usage"),
  worker: {
    status: () => request<WorkerStatus>("/api/worker"),
    pause: (body: { reason?: string; cancel_running?: boolean } = {}) =>
      request<WorkerStatus>("/api/worker/pause", json("POST", body)),
    resume: () => request<WorkerStatus>("/api/worker/resume", { method: "POST" }),
  },
};
