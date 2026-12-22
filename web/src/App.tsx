import { useCallback, useEffect, useMemo, useState } from "react";
import {
  api, fmtTime, STATUS,
   type Action, type Metrics, type RunDetail, type RunSummary, type Status, type User,
   type Writeback,
} from "./api";

type View = "dash" | "runs" | "actions" | "audit";

/** 登录页。演示账号写在提示里——面试时"点开就能进"比背密码重要。 */
function Login({ onLogin }: { onLogin: (u: User) => void }) {
  const [email, setEmail] = useState("demo@voc.local");
  const [password, setPassword] = useState("demo1234");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true); setErr(null);
    try {
      const r = await api.login({ email, password });
      onLogin(r.user);
    } catch (x) {
      setErr(String(x).replace(/^Error: /, "").replace(/^\{.*"detail":"(.*?)".*\}$/, "$1") || "登录失败");
    } finally { setBusy(false); }
  };

  return (
    <div className="flex min-h-screen items-center justify-center px-6">
      <form onSubmit={submit} className="w-full max-w-sm space-y-4 rounded-2xl border border-line bg-panel/70 p-7 backdrop-blur">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-gradient-to-br from-emerald-400 to-teal-600 text-sm font-bold text-emerald-950">V</div>
          <div>
            <div className="text-sm font-semibold text-slate-100">VOC Agent</div>
            <div className="text-[11px] text-slate-500">差评归因 · 改版闭环 · 多租户</div>
          </div>
        </div>

        <label className="block text-[11px] text-slate-400">邮箱
          <input value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="username"
            className="mt-1 w-full rounded-lg border border-line bg-ink px-3 py-2 text-sm text-slate-200 outline-none focus:border-sky-500/60" />
        </label>
        <label className="block text-[11px] text-slate-400">密码
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password"
            className="mt-1 w-full rounded-lg border border-line bg-ink px-3 py-2 text-sm text-slate-200 outline-none focus:border-sky-500/60" />
        </label>

        {err && <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-[12px] text-rose-300">{err}</div>}

        <button disabled={busy} className="w-full rounded-lg bg-emerald-500 py-2 text-sm font-medium text-emerald-950 hover:bg-emerald-400 disabled:opacity-50">
          {busy ? "登录中…" : "登录"}
        </button>

        <div className="space-y-1 border-t border-line/60 pt-3 text-[11px] leading-relaxed text-slate-600">
          <div>演示账号（同一实例、两个租户，互相看不到对方数据）：</div>
          <div className="font-mono text-slate-500">demo@voc.local / demo1234（租户 demo，owner）</div>
          <div className="font-mono text-slate-500">acme@voc.local / demo1234（租户 acme，owner）</div>
        </div>
      </form>
    </div>
  );
}

const NAV: { id: View; label: string; icon: string }[] = [
  { id: "dash", label: "总览", icon: "◧" },
  { id: "runs", label: "运行记录", icon: "☰" },
  { id: "actions", label: "改版动作", icon: "✓" },
  { id: "audit", label: "审计日志", icon: "◷" },
];

const NODE_COLOR: Record<string, string> = {
  planner: "bg-slate-400", act: "bg-sky-400", analyze: "bg-violet-400",
  propose: "bg-amber-400", approve: "bg-amber-300", execute: "bg-emerald-400",
  observe: "bg-teal-400", report: "bg-emerald-300", step: "bg-slate-500",
};

function Badge({ status }: { status: Status }) {
  const m = STATUS[status] ?? STATUS.done;
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-md px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${m.cls}`}>
      <span className={`h-1.5 w-1.5 rounded-full ${m.dot}`} />
      {m.label}
    </span>
  );
}

function Kpi({ label, value, hint, accent }: { label: string; value: string | number; hint?: string; accent?: string }) {
  return (
    <div className="card p-5">
      <div className="text-xs font-medium text-slate-500">{label}</div>
      <div className={`mt-2 text-3xl font-semibold tracking-tight ${accent ?? "text-slate-100"}`}>{value}</div>
      {hint && <div className="mt-1 text-xs text-slate-500">{hint}</div>}
    </div>
  );
}

export default function App() {
  const hashRun = () => {
    const m = window.location.hash.match(/^#\/run\/([0-9a-f-]{36})$/i);
    return m ? m[1] : null;
  };
  const [view, setView] = useState<View>("dash");
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [metrics, setMetrics] = useState<Metrics | null>(null);
  const [health, setHealth] = useState<{ db: boolean; model: string } | null>(null);
  const [selected, setSelected] = useState<string | null>(hashRun);
  const [showNew, setShowNew] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  // ---- 会话：cookie 里是 JWT，前端不存 token（XSS 拿不到 localStorage 里的东西）
  const [user, setUser] = useState<User | null>(null);
  const [booting, setBooting] = useState(true);

  useEffect(() => {
    api.me().then(setUser).catch(() => setUser(null)).finally(() => setBooting(false));
    const onUnauth = () => setUser(null);
    window.addEventListener("voc:unauth", onUnauth);
    return () => window.removeEventListener("voc:unauth", onUnauth);
  }, []);

  const refresh = useCallback(async () => {
    if (!user) return;
    try {
      const [r, m] = await Promise.all([api.runs(), api.metrics()]);
      setRuns(r); setMetrics(m); setErr(null);
    } catch (e) { setErr(String(e)); }
  }, [user]);

  useEffect(() => {
    if (!user) return;
    api.health().then(setHealth).catch(() => setHealth(null));
    refresh();
    const t = setInterval(refresh, 4000);
    return () => clearInterval(t);
  }, [refresh, user]);

  const open = (id: string) => {
    setSelected(id); setView("runs");
    history.replaceState(null, "", `#/run/${id}`);
  };
  const back = () => { setSelected(null); history.replaceState(null, "", "#/"); };

  useEffect(() => {
    const onHash = () => setSelected(hashRun());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  if (booting) {
    return <div className="flex min-h-screen items-center justify-center text-xs text-slate-500">载入中…</div>;
  }
  if (!user) {
    return <Login onLogin={setUser} />;
  }

  return (
    <div className="flex min-h-screen">
      <aside className="fixed inset-y-0 left-0 flex w-60 flex-col border-r border-line bg-panel/60 px-4 py-5 backdrop-blur">
        <div className="flex items-center gap-2.5 px-2">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-gradient-to-br from-emerald-400 to-teal-600 text-sm font-bold text-emerald-950">V</div>
          <div>
            <div className="text-sm font-semibold text-slate-100">VOC Agent</div>
            <div className="text-[11px] text-slate-500">差评归因 · 改版闭环</div>
          </div>
        </div>

        <nav className="mt-7 space-y-1">
          {NAV.map((n) => (
            <button key={n.id} onClick={() => { setView(n.id); back(); }}
              className={`flex w-full items-center gap-3 rounded-lg px-3 py-2 text-sm transition-colors ${
                view === n.id ? "bg-white/[0.06] font-medium text-slate-100" : "text-slate-400 hover:bg-white/[0.03] hover:text-slate-200"
              }`}>
              <span className="w-4 text-center text-xs text-slate-500">{n.icon}</span>{n.label}
              {n.id === "runs" && metrics?.awaiting ? (
                <span className="ml-auto rounded bg-amber-500/15 px-1.5 text-[11px] font-medium text-amber-300">{metrics.awaiting}</span>
              ) : null}
            </button>
          ))}
        </nav>

        <div className="mt-auto space-y-2 rounded-lg border border-line/70 p-3 text-[11px] text-slate-500">
          <div className="flex items-center justify-between"><span>数据库</span>
            <span className={health?.db ? "text-emerald-400" : "text-rose-400"}>{health?.db ? "Postgres 已连接" : "未连接"}</span></div>
          <div className="flex items-center justify-between"><span>模型</span><span className="truncate text-slate-400" title={health?.model}>{health?.model ?? "—"}</span></div>
          <div className="flex items-center justify-between border-t border-line/60 pt-2">
            <span className="truncate text-slate-400" title={user.email}>{user.tenant_id} · {user.role_label}</span>
            <button onClick={async () => { await api.logout().catch(() => {}); setUser(null); }}
              className="shrink-0 rounded border border-line px-1.5 py-0.5 text-slate-500 hover:text-slate-300">退出</button>
          </div>
          <div className="text-slate-600">v2.1 · LangGraph + PG + RLS</div>
        </div>
      </aside>

      <main className="ml-60 flex-1 px-8 py-6">
        <header className="mb-6 flex items-center justify-between">
          <div>
            <h1 className="text-xl font-semibold tracking-tight text-slate-100">
              {selected ? "运行详情" : NAV.find((n) => n.id === view)?.label}
            </h1>
            <p className="mt-0.5 text-xs text-slate-500">
              {selected ? "时间线 · 改版动作审批 · 产物 · 审计" : "亚马逊差评 → 归因 → 动作 → 审批 → 执行 → 回看"}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button className="btn-ghost" onClick={() => refresh()}>刷新</button>
            <button className="btn-primary" onClick={() => setShowNew(true)}>+ 新建运行</button>
          </div>
        </header>

        {err && <div className="mb-4 rounded-lg border border-rose-500/30 bg-rose-500/10 px-4 py-2 text-sm text-rose-300">{err}</div>}

        {selected ? (
          <RunDetailView key={selected} id={selected} onBack={back} role={user.role} />
        ) : view === "dash" ? (
          <Dashboard metrics={metrics} runs={runs} onOpen={open} />
        ) : view === "runs" ? (
          <RunsTable runs={runs} onOpen={open} />
        ) : view === "actions" ? (
          <ActionsPage />
        ) : (
          <AuditPage />
        )}
      </main>

      {showNew && <NewRunModal onClose={() => setShowNew(false)} onCreated={(id) => { setShowNew(false); refresh(); open(id); }} />}
    </div>
  );
}

/* ------------------------------------------------------------------ 总览 */
function Dashboard({ metrics, runs, onOpen }: { metrics: Metrics | null; runs: RunSummary[]; onOpen: (id: string) => void }) {
  const max = Math.max(1, ...(metrics?.top_roots ?? []).map((t) => t.n));
  return (
    <div className="space-y-5">
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Kpi label="运行总数" value={metrics?.runs ?? 0} hint={`${metrics?.asins ?? 0} 个 ASIN`} />
        <Kpi label="待人工审批" value={metrics?.awaiting ?? 0} hint="动作必须人工批准才执行" accent="text-amber-300" />
        <Kpi label="已执行" value={metrics?.executed ?? 0} hint={`${metrics?.approved ?? 0} 条动作被批准`} accent="text-emerald-300" />
        <Kpi label="证据命中率" value={`${metrics?.avg_evidence ?? 0}%`} hint="evidence 逐字出现在原文" accent="text-sky-300" />
      </div>

      <div className="grid gap-5 lg:grid-cols-5">
        <section className="card lg:col-span-3">
          <div className="flex items-center justify-between border-b border-line px-5 py-3.5">
            <h2 className="text-sm font-semibold text-slate-200">根因分布（全部已执行动作）</h2>
            <span className="text-xs text-slate-500">{metrics?.actions ?? 0} 条动作</span>
          </div>
          <div className="space-y-3 px-5 py-4">
            {(metrics?.top_roots ?? []).length === 0 && <Empty text="还没有动作。先新建一次运行。" />}
            {(metrics?.top_roots ?? []).map((t) => (
              <div key={t.root_cause} className="flex items-center gap-3">
                <div className="w-40 shrink-0 truncate text-xs text-slate-400" title={t.root_cause}>{t.root_cause}</div>
                <div className="h-2 flex-1 overflow-hidden rounded-full bg-white/5">
                  <div className="h-full rounded-full bg-gradient-to-r from-emerald-500/70 to-teal-400"
                       style={{ width: `${(t.n / max) * 100}%` }} />
                </div>
                <div className="w-6 text-right text-xs tabular-nums text-slate-500">{t.n}</div>
              </div>
            ))}
          </div>
        </section>

        <section className="card lg:col-span-2">
          <div className="border-b border-line px-5 py-3.5"><h2 className="text-sm font-semibold text-slate-200">最近回看（代理指标）</h2></div>
          <div className="divide-y divide-line/60">
            {(metrics?.recent_observations ?? []).length === 0 && <div className="px-5 py-6"><Empty text="执行一次改版后才有回看数据。" /></div>}
            {(metrics?.recent_observations ?? []).map((o, i) => (
              <div key={i} className="px-5 py-3">
                <div className="flex items-center justify-between text-xs">
                  <span className="truncate text-slate-300">{o.root_cause}</span>
                  <span className={`tabular-nums ${(o.delta_pct ?? 0) > 0 ? "text-rose-400" : "text-emerald-400"}`}>
                    {o.delta_pct == null ? "—" : `${o.delta_pct > 0 ? "+" : ""}${o.delta_pct}%`}
                  </span>
                </div>
                <div className="mt-1 text-[11px] text-slate-500">
                  {o.asin} · 近90天 {((o.recent_rate ?? 0) * 100).toFixed(1)}% vs 前90天 {((o.prior_rate ?? 0) * 100).toFixed(1)}%
                  {o.small_sample && <span className="ml-1 text-amber-400/80">样本小</span>}
                </div>
              </div>
            ))}
          </div>
        </section>
      </div>

      <section className="card">
        <div className="flex items-center justify-between border-b border-line px-5 py-3.5">
          <h2 className="text-sm font-semibold text-slate-200">最近运行</h2>
          <span className="text-xs text-slate-500">每 4 秒自动刷新</span>
        </div>
        <RunsTable runs={runs.slice(0, 8)} onOpen={onOpen} bare />
      </section>
    </div>
  );
}

function Empty({ text }: { text: string }) {
  return <div className="rounded-lg border border-dashed border-line px-4 py-6 text-center text-sm text-slate-500">{text}</div>;
}

/* ------------------------------------------------------------------ 列表 */
function RunsTable({ runs, onOpen, bare }: { runs: RunSummary[]; onOpen: (id: string) => void; bare?: boolean }) {
  return (
    <div className={bare ? "" : "card"}>
      <div className="overflow-x-auto">
        <table className="w-full">
          <thead className={bare ? "" : "border-b border-line"}>
            <tr>
              <th className="th">ASIN / 商品</th><th className="th">状态</th><th className="th">步数</th>
              <th className="th">Tokens</th><th className="th">分析/痛点</th><th className="th">证据</th>
              <th className="th">动作</th><th className="th">创建时间</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line/50">
            {runs.length === 0 && <tr><td className="td text-slate-500" colSpan={8}>暂无运行记录</td></tr>}
            {runs.map((r) => (
              <tr key={r.id} onClick={() => onOpen(r.id)} className="cursor-pointer transition-colors hover:bg-white/[0.03]">
                <td className="td">
                  <div className="font-mono text-xs text-slate-300">{r.asin}</div>
                  <div className="mt-0.5 max-w-[260px] truncate text-[11px] text-slate-500">{r.title ?? "—"}</div>
                </td>
                <td className="td"><Badge status={r.status} /></td>
                <td className="td tabular-nums text-slate-400">{r.hops}</td>
                <td className="td tabular-nums text-slate-400">{r.tokens.toLocaleString()}</td>
                <td className="td tabular-nums text-slate-400">{r.analyzed_count} / {r.pain_count}</td>
                <td className="td tabular-nums">{r.evidence_hit_pct == null ? <span className="text-slate-600">—</span> : <span className="text-sky-300">{r.evidence_hit_pct}%</span>}</td>
                <td className="td tabular-nums text-slate-400">{r.approved_n}/{r.actions_n}</td>
                <td className="td whitespace-nowrap text-xs text-slate-500">{fmtTime(r.created_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ 详情 */
function RunDetailView({ id, onBack, role }: {
  id: string; onBack: () => void; role: User["role"];
}) {
  const [run, setRun] = useState<RunDetail | null>(null);
  const [checked, setChecked] = useState<Record<string, boolean>>({});
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [report, setReport] = useState<string | null>(null);
  const [wbs, setWbs] = useState<Writeback[]>([]);
  const [wbBusy, setWbBusy] = useState(false);
  const [wbMsg, setWbMsg] = useState<string | null>(null);

  const load = useCallback(async () => {
    try { setRun(await api.run(id)); } catch (e) { setMsg(String(e)); }
  }, [id]);

  useEffect(() => { load(); }, [load]);
  const canWriteback = ["executed", "done"].includes(run?.status ?? "");
  const loadWb = useCallback(async () => {
    if (!canWriteback) return;
    try { setWbs(await api.writebacks(id)); } catch { /* 列表失败不打扰主流程 */ }
  }, [id, canWriteback]);
  useEffect(() => { loadWb(); }, [loadWb]);

  const doWriteback = async (dry: boolean) => {
    setWbBusy(true); setWbMsg(null);
    try {
      const r = await api.writeback(id, dry);
      setWbMsg(`${dry ? "已生成改版单（dry-run）" : "已写入沙箱"}：overall=${r.overall}` +
        ` · applied=${r.applied} · skipped=${r.skipped}`);
      await loadWb();
    } catch (e) { setWbMsg(String(e)); } finally { setWbBusy(false); }
  };
  const doRollback = async () => {
    setWbBusy(true); setWbMsg(null);
    try {
      const r = await api.rollback(id);
      setWbMsg(`已回滚：${r.items.map((i) => `${i.code}→${i.status}`).join("，") || "没有可回滚的记录"}`);
      await loadWb();
    } catch (e) { setWbMsg(String(e)); } finally { setWbBusy(false); }
  };
  useEffect(() => {
    if (!run) return;
    if (!["queued", "running", "awaiting_approval"].includes(run.status)) return;
    const t = setInterval(load, 2500);
    return () => clearInterval(t);
  }, [run?.status, load]);

  const proposed = useMemo(() => (run?.actions ?? []).filter((a) => a.status === "proposed"), [run]);
  const approvedCodes = Object.keys(checked).filter((k) => checked[k]);

  const submit = async () => {
    if (!run || approvedCodes.length === 0) return;
    setBusy(true); setMsg(null);
    try {
      const rejected = proposed.filter((a) => !checked[a.code]).map((a) => a.code);
      await api.approve(run.id, { approved: approvedCodes, rejected, note });
      setMsg("已提交审批，worker 正在执行…");
      setTimeout(load, 1200);
    } catch (e) { setMsg(String(e)); } finally { setBusy(false); }
  };

  if (!run) return <div className="text-sm text-slate-500">加载中…</div>;

  const planned = run.artifacts.find((a) => a.kind === "action_plan");

  return (
    <div className="space-y-5">
      <button onClick={onBack} className="text-xs text-slate-500 hover:text-slate-300">← 返回列表</button>

      <div className="card p-5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <div className="flex items-center gap-3">
              <span className="font-mono text-lg font-semibold text-slate-100">{run.asin}</span>
              <Badge status={run.status} />
            </div>
            <div className="mt-1 max-w-2xl text-sm text-slate-400">{run.title ?? "（未知商品）"}</div>
            <div className="mt-3 flex flex-wrap gap-x-6 gap-y-1 text-xs text-slate-500">
              <span>运行 <span className="font-mono text-slate-400">{run.id.slice(0, 8)}</span></span>
              <span>步数 <span className="tabular-nums text-slate-300">{run.hops}</span></span>
              <span>Tokens <span className="tabular-nums text-slate-300">{run.tokens.toLocaleString()}</span></span>
              <span>分析 <span className="tabular-nums text-slate-300">{run.analyzed_count}</span> 条 / <span className="tabular-nums text-slate-300">{run.pain_count}</span> 痛点</span>
              <span>证据 <span className="tabular-nums text-sky-300">{run.evidence_hit_pct ?? "—"}%</span></span>
              <span>{fmtTime(run.created_at)} → {fmtTime(run.finished_at)}</span>
            </div>
          </div>
          <div className="flex gap-2">
            <button className="btn-ghost" onClick={async () => {
              try { setReport(await api.file(`${run.asin}-agent.md`)); } catch { setReport("（报告还没生成）"); }
            }}>查看报告</button>
            {planned && <span className="btn-ghost cursor-default text-emerald-300">改版单已生成</span>}
          </div>
        </div>
        {run.error && <div className="mt-3 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">{run.error}</div>}
        {msg && <div className="mt-3 rounded-lg border border-line bg-white/[0.03] px-3 py-2 text-xs text-slate-300">{msg}</div>}
      </div>

      <div className="grid gap-5 lg:grid-cols-5">
        <section className="card lg:col-span-2">
          <div className="border-b border-line px-5 py-3.5"><h2 className="text-sm font-semibold text-slate-200">时间线</h2></div>
          <ol className="space-y-0 px-5 py-4">
            {run.steps.map((s, i) => (
              <li key={s.seq} className="relative flex gap-3 pb-4 last:pb-0">
                {i < run.steps.length - 1 && <span className="absolute left-[5px] top-3 h-full w-px bg-line" />}
                <span className={`mt-1.5 h-2.5 w-2.5 shrink-0 rounded-full ${NODE_COLOR[s.node] ?? "bg-slate-500"}`} />
                <div className="min-w-0">
                  <div className="text-[11px] font-medium uppercase tracking-wide text-slate-500">{s.node}</div>
                  <div className="text-sm text-slate-300">{s.title}</div>
                </div>
              </li>
            ))}
            {run.steps.length === 0 && <Empty text="等待 worker 领任务…" />}
          </ol>
        </section>

        <section className="card lg:col-span-3">
          <div className="flex items-center justify-between border-b border-line px-5 py-3.5">
            <h2 className="text-sm font-semibold text-slate-200">改版动作</h2>
            <span className="text-xs text-slate-500">{run.actions.length} 条 · 人工审批后才执行</span>
          </div>
          <div className="divide-y divide-line/60">
            {run.actions.map((a) => (
              <div key={a.code} className="px-5 py-3.5">
                <div className="flex items-start gap-3">
                  {a.status === "proposed" ? (
                    <input type="checkbox" className="mt-1 h-4 w-4 accent-emerald-500"
                      checked={!!checked[a.code]}
                      onChange={(e) => setChecked({ ...checked, [a.code]: e.target.checked })} />
                  ) : (
                    <span className={`mt-1 flex h-4 w-4 items-center justify-center rounded-sm text-[10px] ${
                      a.status === "rejected" ? "bg-rose-500/15 text-rose-300" : "bg-emerald-500/15 text-emerald-300"}`}>
                      {a.status === "rejected" ? "✕" : "✓"}
                    </span>
                  )}
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-xs text-slate-500">{a.code}</span>
                      <span className="text-sm font-medium text-slate-200">{a.root_cause}</span>
                      {a.needs_human && <span className="rounded bg-amber-500/10 px-1.5 text-[10px] text-amber-300">需人工确认</span>}
                    </div>
                    <p className="mt-1 text-xs leading-relaxed text-slate-400">{a.why}</p>
                    <ul className="mt-2 space-y-1">
                      {a.steps.slice(0, 4).map((s, i) => (
                        <li key={i} className="flex gap-1.5 text-xs text-slate-400"><span className="text-slate-600">{i + 1}.</span>{s}</li>
                      ))}
                    </ul>
                    <div className="mt-2 flex flex-wrap gap-3 text-[11px] text-slate-500">
                      <span>验收：{a.acceptance}</span>
                      {a.effort && <span>成本：{a.effort}</span>}
                      {a.risk && <span>风险：{a.risk}</span>}
                    </div>
                    {!!a.citations?.length && (
                      <div className="mt-2 flex flex-wrap items-center gap-1.5">
                        <span className="text-[10px] uppercase tracking-wider text-slate-500">依据</span>
                        {a.citations.map((c) => (
                          <span key={c.id}
                            className="rounded border border-brand/30 bg-brand/5 px-1.5 py-0.5 text-[10.5px] text-brand/90"
                            title={`${c.kind} · 相关度 ${c.score}｜${c.title}`}>
                            {c.id} · {c.title.length > 18 ? c.title.slice(0, 18) + "…" : c.title}
                          </span>
                        ))}
                      </div>
                    )}
                    {a.decided_note && (
                      <div className="mt-1.5 rounded border border-line bg-white/[0.02] px-2 py-1 text-[11px] text-slate-400">
                        审批备注：{a.decided_note}（{a.decided_by}）
                      </div>
                    )}
                    {!!a.evidence?.length && (
                      <div className="mt-2 space-y-1">
                        <div className="text-[10px] uppercase tracking-wider text-slate-500">原文证据</div>
                        {a.evidence.map((e, i) => (
                          <div key={i} className="border-l-2 border-brand/50 pl-2 text-[11.5px] leading-relaxed text-slate-300/90">
                            <span className="text-slate-500">{e.sub}{e.rating ? ` · ${e.rating}★` : ""}</span>
                            <br />“{e.quote}”
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              </div>
            ))}
            {run.actions.length === 0 && <div className="px-5 py-6"><Empty text="还没有生成动作（可能在等归因）" /></div>}
          </div>

          {proposed.length > 0 && (
            <div className="border-t border-line px-5 py-4">
              <label className="label">审批备注（会进审计日志）</label>
              <textarea className="input h-16 resize-none" value={note} onChange={(e) => setNote(e.target.value)}
                placeholder="例如：尺寸优先，包装成本暂不动" />
              <div className="mt-3 flex items-center justify-between">
                <span className="text-xs text-slate-500">已选 {approvedCodes.length} / {proposed.length} 条，其余记为拒绝</span>
                <button className="btn-primary" disabled={busy || approvedCodes.length === 0} onClick={submit}>
                  {busy ? "提交中…" : "批准并执行"}
                </button>
              </div>
            </div>
          )}
        </section>
      </div>

      {canWriteback && (
        <section className="card">
          <div className="flex items-center justify-between border-b border-line px-5 py-3.5">
            <h2 className="text-sm font-semibold text-slate-200">写回（执行层）</h2>
            <span className="text-xs text-slate-500">沙箱适配器 · 幂等 · 可回滚</span>
          </div>
          <div className="space-y-3 px-5 py-4">
            <p className="text-xs leading-relaxed text-slate-400">
              把已批准的动作落到外部系统。默认 <span className="font-mono text-slate-300">dry-run</span>：
              只生成改版单、不写后台；写入之后可以回滚（仅 owner）。
            </p>
            <div className="flex flex-wrap gap-2">
              <button className="btn-ghost" disabled={wbBusy} onClick={() => doWriteback(true)}>生成改版单（dry-run）</button>
              <button className="btn-ghost" disabled={wbBusy} onClick={() => doWriteback(false)}>写入沙箱</button>
              {role === "owner" && (
                <button className="btn-ghost !text-rose-300" disabled={wbBusy} onClick={doRollback}>回滚</button>
              )}
            </div>
            {wbMsg && <div className="rounded-lg border border-line bg-white/[0.03] px-3 py-2 text-xs text-slate-300">{wbMsg}</div>}
            <div className="divide-y divide-line/60">
              {wbs.map((w) => (
                <div key={w.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-2 text-xs">
                  <span className="font-mono text-slate-400">{w.action_code}</span>
                  <span className={w.status === "failed" ? "text-rose-300" : w.status === "rolled_back" ? "text-slate-400" : "text-emerald-300"}>{w.status}</span>
                  <span className="text-slate-500">{w.mode} · {w.adapter}</span>
                  {w.external_id && <span className="font-mono text-slate-500">{w.external_id}</span>}
                </div>
              ))}
              {wbs.length === 0 && <Empty text="还没有写回记录（先审批，再点上面的按钮）" />}
            </div>
          </div>
        </section>
      )}

      <div className="grid gap-5 lg:grid-cols-2 xl:grid-cols-4">
        <section className="card">
          <div className="border-b border-line px-5 py-3.5"><h2 className="text-sm font-semibold text-slate-200">产物</h2></div>
          <div className="divide-y divide-line/60">
            {run.artifacts.map((a, i) => (
              <div key={i} className="px-5 py-3 text-xs">
                <div className="flex items-center justify-between">
                  <span className="text-slate-300">{a.kind}</span>
                  <span className="flex items-center gap-2">
                    <span className="text-slate-600">{(a.bytes / 1024).toFixed(1)} KB</span>
                    {a.name && (
                      <a
                        href={`/api/files/${encodeURIComponent(a.name)}`}
                        target="_blank"
                        rel="noreferrer"
                        className="rounded border border-line px-2 py-0.5 text-[11px] text-sky-300 hover:border-sky-500/50"
                      >
                        打开
                      </a>
                    )}
                  </span>
                </div>
                {/* 只给文件名，不把服务器绝对路径贴到浏览器 —— 路径本身是信息泄露 */}
                <div className="mt-1 truncate font-mono text-[11px] text-slate-500" title={a.name}>{a.name}</div>
                <div className="mt-0.5 truncate font-mono text-[10px] text-slate-600">sha256 {a.sha256.slice(0, 16)}…</div>
              </div>
            ))}
            {run.artifacts.length === 0 && <div className="px-5 py-5"><Empty text="执行后生成改版单" /></div>}
          </div>
        </section>

        <section className="card">
          <div className="border-b border-line px-5 py-3.5">
            <h2 className="text-sm font-semibold text-slate-200">回看</h2>
            <p className="mt-0.5 text-[10px] text-slate-500">近 90 天 vs 前 90 天提及率</p>
          </div>
          <div className="divide-y divide-line/60">
            {run.observations.map((o, i) => (
              <div key={i} className="px-5 py-3 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate text-slate-300">{o.root_cause}</span>
                  {o.small_sample && (
                    <span className="shrink-0 rounded-full border border-amber-400/25 bg-amber-400/10 px-1.5 py-0.5 text-[10px] text-amber-300/90">样本小</span>
                  )}
                </div>
                <div className="mt-1 font-mono text-[11px] text-slate-500">
                  {o.prior_rate == null ? "—" : `${(o.prior_rate * 100).toFixed(1)}%`}
                  {" → "}
                  {o.recent_rate == null ? "—" : `${(o.recent_rate * 100).toFixed(1)}%`}
                  {o.delta_pct != null && (
                    <span className={o.delta_pct < 0 ? "ml-1 text-brand" : "ml-1 text-rose-300"}>
                      {o.delta_pct > 0 ? "+" : ""}{Number(o.delta_pct).toFixed(1)}%
                    </span>
                  )}
                </div>
              </div>
            ))}
            {run.observations.length === 0 && <div className="px-5 py-5"><Empty text="执行后自动回看" /></div>}
          </div>
        </section>

        <section className="card">
          <div className="border-b border-line px-5 py-3.5"><h2 className="text-sm font-semibold text-slate-200">工具调用</h2></div>
          <div className="divide-y divide-line/60">
            {run.findings.map((f) => (
              <div key={f.id} className="flex items-start justify-between gap-2 px-5 py-2.5 text-xs">
                <div className="min-w-0">
                  <span className="text-slate-400">{f.node}</span>
                  <span className="ml-2 font-mono text-slate-300">{f.tool ?? "—"}</span>
                  {f.error && <div className="mt-1 truncate text-rose-400/80">{f.error}</div>}
                </div>
                <span className={f.ok ? "text-emerald-400" : "text-rose-400"}>{f.ok ? "ok" : "fail"}</span>
              </div>
            ))}
            {run.findings.length === 0 && <div className="px-5 py-5"><Empty text="暂无工具调用" /></div>}
          </div>
        </section>

        <section className="card">
          <div className="border-b border-line px-5 py-3.5"><h2 className="text-sm font-semibold text-slate-200">审计</h2></div>
          <div className="divide-y divide-line/60">
            {run.audit.map((a, i) => (
              <div key={i} className="px-5 py-2.5 text-xs">
                <div className="flex items-center justify-between">
                  <span className="text-slate-300">{a.action}</span>
                  <span className="text-slate-600">{fmtTime(a.at)}</span>
                </div>
                <div className="mt-0.5 text-slate-500">by {a.actor}</div>
              </div>
            ))}
            {run.audit.length === 0 && <div className="px-5 py-5"><Empty text="无" /></div>}
          </div>
        </section>
      </div>

      {report && (
        <section className="card p-5">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-200">Agent 报告</h2>
            <button className="text-xs text-slate-500 hover:text-slate-300" onClick={() => setReport(null)}>收起</button>
          </div>
          <Markdown text={report} />
        </section>
      )}
    </div>
  );
}

function Markdown({ text }: { text: string }) {
  const clean = (s: string) => s.replace(/\*\*/g, "").replace(/`/g, "");
  return (
    <div className="max-h-[520px] space-y-1.5 overflow-y-auto pr-2 text-sm">
      {text.split("\n").map((raw, i) => {
        const l = clean(raw);
        if (l.startsWith("### ")) return <h4 key={i} className="pt-2 text-sm font-semibold text-slate-100">{l.slice(4)}</h4>;
        if (l.startsWith("## ")) return <h3 key={i} className="pt-3 text-[15px] font-semibold text-slate-100">{l.slice(3)}</h3>;
        if (l.startsWith("# ")) return <h2 key={i} className="text-base font-semibold text-white">{l.slice(2)}</h2>;
        if (l.startsWith("- ") || l.startsWith("* ")) return <div key={i} className="flex gap-2 pl-3 text-slate-300"><span className="text-slate-600">•</span><span>{l.slice(2)}</span></div>;
        if (l.startsWith("> ")) return <div key={i} className="text-xs text-slate-500">{l.slice(2)}</div>;
        if (l.startsWith("|")) return <div key={i} className="font-mono text-[11px] text-slate-500">{l}</div>;
        if (!l.trim()) return <div key={i} className="h-1.5" />;
        return <p key={i} className="leading-relaxed text-slate-300">{l}</p>;
      })}
    </div>
  );
}

/* ------------------------------------------------------------------ 动作 / 审计 */
function ActionsPage() {
  const [rows, setRows] = useState<(Action & { asin: string })[]>([]);
  useEffect(() => { api.actions().then(setRows).catch(() => setRows([])); }, []);
  return (
    <div className="card overflow-x-auto">
      <table className="w-full">
        <thead className="border-b border-line"><tr>
          <th className="th">ASIN</th><th className="th">编号</th><th className="th">根因</th>
          <th className="th">为什么改</th><th className="th">状态</th><th className="th">审批人</th>
        </tr></thead>
        <tbody className="divide-y divide-line/50">
          {rows.length === 0 && <tr><td className="td text-slate-500" colSpan={6}>暂无动作</td></tr>}
          {rows.map((a) => (
            <tr key={a.id}>
              <td className="td font-mono text-xs text-slate-400">{a.asin}</td>
              <td className="td font-mono text-xs text-slate-500">{a.code}</td>
              <td className="td text-slate-200">{a.root_cause}</td>
              <td className="td max-w-md truncate text-xs text-slate-400" title={a.why}>{a.why}</td>
              <td className="td">
                <span className={`rounded px-1.5 py-0.5 text-[11px] ${
                  a.status === "rejected" ? "bg-rose-500/10 text-rose-300"
                    : a.status === "proposed" ? "bg-slate-500/10 text-slate-400"
                      : "bg-emerald-500/10 text-emerald-300"}`}>{a.status}</span>
              </td>
              <td className="td text-xs text-slate-500">{a.decided_by ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function AuditPage() {
  const [rows, setRows] = useState<{ actor: string; action: string; entity: string; entity_id: string; at: string }[]>([]);
  useEffect(() => { api.audit().then(setRows).catch(() => setRows([])); }, []);
  return (
    <div className="card overflow-x-auto">
      <table className="w-full">
        <thead className="border-b border-line"><tr>
          <th className="th">时间</th><th className="th">操作者</th><th className="th">动作</th><th className="th">对象</th>
        </tr></thead>
        <tbody className="divide-y divide-line/50">
          {rows.length === 0 && <tr><td className="td text-slate-500" colSpan={4}>暂无日志</td></tr>}
          {rows.map((r, i) => (
            <tr key={i}>
              <td className="td whitespace-nowrap text-xs text-slate-500">{fmtTime(r.at)}</td>
              <td className="td text-xs text-slate-400">{r.actor}</td>
              <td className="td text-sm text-slate-200">{r.action}</td>
              <td className="td font-mono text-[11px] text-slate-500">{r.entity} {r.entity_id.slice(0, 18)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/* ------------------------------------------------------------------ 新建 */
function NewRunModal({ onClose, onCreated }: { onClose: () => void; onCreated: (id: string) => void }) {
  const [asin, setAsin] = useState("B07PYB8F1G");
  const [limit, setLimit] = useState(120);
  const [months, setMonths] = useState(24);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const submit = async () => {
    setBusy(true); setErr(null);
    try {
      const r = await api.createRun({ asin: asin.trim().toUpperCase(), limit, months });
      onCreated(r.run_id);
    } catch (e) { setErr(String(e)); } finally { setBusy(false); }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4" onClick={onClose}>
      <div className="card w-full max-w-md p-6" onClick={(e) => e.stopPropagation()}>
        <h3 className="text-base font-semibold text-slate-100">新建运行</h3>
        <p className="mt-1 text-xs text-slate-500">入队后由 worker 执行：规划 → 工具 → 归因 → 提案 → 中断等人审批。</p>
        <div className="mt-5 space-y-4">
          <div>
            <label className="label">ASIN（父体，10 位）</label>
            <input className="input font-mono uppercase" value={asin} onChange={(e) => setAsin(e.target.value)} />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="label">分析条数上限</label>
              <input type="number" className="input" value={limit} min={10} max={3000}
                onChange={(e) => setLimit(Number(e.target.value))} />
            </div>
            <div>
              <label className="label">时间窗口（月）</label>
              <input type="number" className="input" value={months} min={1} max={120}
                onChange={(e) => setMonths(Number(e.target.value))} />
            </div>
          </div>
          {err && <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">{err}</div>}
        </div>
        <div className="mt-6 flex justify-end gap-2">
          <button className="btn-ghost" onClick={onClose}>取消</button>
          <button className="btn-primary" disabled={busy || asin.trim().length !== 10} onClick={submit}>
            {busy ? "提交中…" : "开始运行"}
          </button>
        </div>
      </div>
    </div>
  );
}
