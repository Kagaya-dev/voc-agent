export type Status =
  | "queued" | "running" | "awaiting_approval" | "executed" | "done" | "failed" | "cancelled";

export interface RunSummary {
  id: string;
  asin: string;
  title: string | null;
  status: Status;
  hops: number;
  tokens: number;
  analyzed_count: number;
  pain_count: number;
  evidence_hit_pct: number | null;
  approved_n: number;
  actions_n: number;
  observations_n: number;
  created_at: string;
  finished_at: string | null;
  error: string | null;
}

export interface Step { seq: number; node: string; title: string; status: string; created_at: string }
export interface Quote { sub: string; quote: string; severity: number; rating: number | null; title: string }
export interface Action {
  id: number; code: string; root_cause: string; why: string; steps: string[];
  acceptance: string; effort: string | null; risk: string | null; needs_human: boolean;
  citations?: { id: string; title: string; kind: string; score: number }[];
  precedent?: string | null;
  status: "proposed" | "approved" | "rejected" | "executed"; decided_by: string | null; decided_note: string | null;
  evidence?: Quote[];
}
export interface Artifact { kind: string; name: string; path: string; bytes: number; sha256: string }
export interface AuditRow { actor: string; action: string; at: string; detail: unknown }
export interface Observation {
  asin: string; root_cause: string; recent_rate: number | null; prior_rate: number | null;
  delta_pct: number | null; small_sample: boolean; created_at: string;
}
export interface RunDetail extends RunSummary {
  steps: Step[]; actions: Action[]; artifacts: Artifact[]; audit: AuditRow[];
  observations: Observation[]; findings: { id: number; node: string; tool: string | null; ok: boolean; error: string | null }[];
}
export interface Metrics {
  runs: number; executed: number; awaiting: number; failed: number;
  actions: number; approved: number; tokens: number; avg_evidence: number; asins: number;
  top_roots: { root_cause: string; n: number }[];
  recent_observations: Observation[];
}

export interface User { email: string; role: "owner" | "operator" | "viewer"; tenant_id: string; role_label: string }

export interface Writeback {
  id: number; action_code: string; adapter: string; mode: string; status: string;
  external_id: string | null; diff_preview: string; created_at?: string;
}

async function j<T>(r: Response): Promise<T> {
  if (r.status === 401) {
    // 会话过期/未登录：交给 App 统一退回登录页，别让每个页面各写一遍
    window.dispatchEvent(new Event("voc:unauth"));
    throw new Error("未登录");
  }
  if (!r.ok) throw new Error((await r.text()) || `HTTP ${r.status}`);
  return (await r.json()) as T;
}

const post = (url: string, body: unknown) =>
  fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

export const api = {
  health: () => fetch("/api/health").then(j<{ ok: boolean; db: boolean; model: string }>),
  me: () => fetch("/api/auth/me").then(j<User>),
  login: (b: { email: string; password: string }) =>
    post("/api/auth/login", b).then(j<{ user: User }>),
  logout: () => post("/api/auth/logout", {}).then(j<{ ok: boolean }>),
  metrics: () => fetch("/api/metrics").then(j<Metrics>),
  runs: () => fetch("/api/runs").then(j<RunSummary[]>),
  run: (id: string) => fetch(`/api/runs/${id}`).then(j<RunDetail>),
  createRun: (b: { asin: string; limit: number; months: number }) => post("/api/runs", b).then(j<{ run_id: string; job_id: string }>),
  approve: (id: string, b: { approved: string[]; rejected: string[]; note: string }) =>
    post(`/api/runs/${id}/approve`, b).then(j<{ job_id: string }>),
  writebacks: (id: string) => fetch(`/api/runs/${id}/writeback`).then(j<Writeback[]>),
  writeback: (id: string, dry_run: boolean) =>
    post(`/api/runs/${id}/writeback`, { dry_run }).then(j<{
      overall: string; mode: string; applied: number; failed: number; skipped: number;
    }>),
  rollback: (id: string) => post(`/api/runs/${id}/rollback`, {}).then(j<{
    adapter: string; items: { code: string; status: string }[];
  }>),
  actions: (status = "") => fetch(`/api/actions?status=${status}`).then(j<(Action & { asin: string })[]>),
  audit: () => fetch("/api/audit").then(j<{ actor: string; action: string; entity: string; entity_id: string; at: string }[]>),
  file: (name: string) => fetch(`/api/files/${name}`).then((r) => (r.ok ? r.text() : Promise.reject(new Error("文件不存在")))),
};

export const STATUS: Record<Status, { label: string; cls: string; dot: string }> = {
  queued: { label: "排队中", cls: "bg-slate-500/10 text-slate-400 ring-slate-500/20", dot: "bg-slate-400" },
  running: { label: "运行中", cls: "bg-sky-500/10 text-sky-300 ring-sky-500/30", dot: "bg-sky-400 animate-pulse" },
  awaiting_approval: { label: "待审批", cls: "bg-amber-500/10 text-amber-300 ring-amber-500/30", dot: "bg-amber-400" },
  executed: { label: "已执行", cls: "bg-emerald-500/10 text-emerald-300 ring-emerald-500/30", dot: "bg-emerald-400" },
  done: { label: "已完成", cls: "bg-emerald-500/10 text-emerald-300 ring-emerald-500/30", dot: "bg-emerald-400" },
  failed: { label: "失败", cls: "bg-rose-500/10 text-rose-300 ring-rose-500/30", dot: "bg-rose-400" },
  cancelled: { label: "已取消", cls: "bg-slate-500/10 text-slate-400 ring-slate-500/20", dot: "bg-slate-500" },
};

export const fmtTime = (s: string | null) =>
  s ? new Date(s).toLocaleString("zh-CN", { hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) : "—";
