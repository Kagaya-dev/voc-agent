"""服务层：把 LangGraph 图接上 PostgreSQL + 作业队列。

架构（面试时这张图比代码好看）：

    web (React)  ──HTTP──>  api (FastAPI)  ──INSERT──>  jobs 表
                                  │                        │
                                  └── 只读查询 runs ──┐     ▼
                                                      └── worker 进程（独立）
                                                            │  FOR UPDATE SKIP LOCKED
                                                            ▼
                                                    LangGraph 图 + PostgresSaver
                                                            │
                                                            └── 写 runs/run_steps/actions/...

三个"企业级"理由：
1. **重活不进 HTTP 进程**：一次归因 2~6 分钟，占着请求线程就是事故；
2. **作业可恢复**：worker 挂了，jobs 里还是 running/queued，重启还能捞起来查；
3. **图的状态在库里**：`thread_id = run_id`，审批这一步换个进程也能 resume（`Command(resume=...)`）。
"""

from __future__ import annotations

import re
import subprocess
import sys
import uuid
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg
from langgraph.types import Command

from voc_agent import graph as graphmod
from voc_agent import pg, ratelimit

ROOT = Path(__file__).resolve().parents[2]


class AlreadyRunning(RuntimeError):
    """同一个 ASIN 已有排队/在跑的分析（由数据库唯一索引兜底）。"""


# ---------------------------------------------------------------- 入队 / 审批
def start_run(asin: str, limit: int = 120, months: int = 24, *,
              created_by: str = "web", tenant_id: str = "demo",
              priority: int = 0) -> dict[str, Any]:
    if not pg.available():
        raise RuntimeError("数据库不可用：先 `docker compose up -d db`")
    pg.ensure_asin(asin)
    try:
        run_id = pg.create_run(asin, limit_n=limit, months=months,
                               thread_id="pending", created_by=created_by,
                               tenant_id=tenant_id)
    except psycopg.errors.UniqueViolation as e:
        # 并发下重复提交是真实事故：双倍 token、两份动作单。挡在数据库层。
        raise AlreadyRunning(f"{asin} 已有排队/在跑的分析，请等它结束") from e
    pg.update_run(run_id, thread_id=run_id)
    job_id = f"job-{uuid.uuid4().hex[:10]}"
    pg.create_job(job_id, "run", {"run_id": run_id, "asin": asin,
                                  "limit": limit, "months": months},
                  priority=priority, tenant_id=tenant_id)
    pg.audit(created_by, "run.create", "run", run_id,
             {"asin": asin, "limit": limit, "months": months, "tenant": tenant_id})
    return {"run_id": run_id, "job_id": job_id, "thread_id": run_id, "status": "queued"}


def approve(run_id: str, approved: list[str], rejected: list[str] | None = None, *,
            note: str = "", by: str = "web") -> dict[str, Any]:
    rejected = rejected or []
    run = pg.q1("SELECT * FROM runs WHERE id = %s", (run_id,))
    if not run:
        raise KeyError(f"run 不存在：{run_id}")
    if run["status"] not in ("awaiting_approval", "queued"):
        raise RuntimeError(f"当前状态 {run['status']} 不能审批")
    if not approved:
        raise RuntimeError("至少批一条，全部拒绝请用 reject 接口")
    pg.decide(run_id, approved, rejected, by=by, note=note)
    job_id = f"job-{uuid.uuid4().hex[:10]}"
    pg.create_job(job_id, "resume", {"run_id": run_id, "asin": run["asin"],
                                    "approved": approved, "rejected": rejected,
                                    "note": note})
    pg.update_run(run_id, status="queued")
    return {"run_id": run_id, "job_id": job_id, "status": "queued"}


# ---------------------------------------------------------------- worker
def claim_job(worker_id: str = "local", *, lease_seconds: int = 120) -> dict | None:
    """一条 UPDATE 完成"取任务 + 置 running + 盖租约"，SKIP LOCKED 支持多 worker。"""
    return pg.claim_job(worker_id, lease_seconds=lease_seconds)


def work_once(worker_id: str = "local", *, lease_seconds: int = 120) -> dict | None:
    job = claim_job(worker_id, lease_seconds=lease_seconds)
    if not job:
        return None
    execute_job(job)
    return job


def execute_job(job: dict) -> None:
    """执行已领取的作业并落状态。与"领取"分开，worker 可以并发跑多个。

    租户上下文在这里切入：作业行带着 tenant_id，整段执行（图、检查点之外的读写）
    都走该租户的应用连接池，RLS 保证它一行也看不见别人。
    """
    payload = job.get("payload") or {}
    before = ratelimit.stats()
    try:
        with pg.tenant(job.get("tenant_id")):
            if job["kind"] == "run":
                _handle_run(job["id"], payload)
            elif job["kind"] == "resume":
                _handle_resume(job["id"], payload)
            else:
                raise ValueError(f"未知作业类型 {job['kind']}")
        # 每个作业的限流/重试增量：压测时"限流到底生效没有"靠这个数说话
        after = ratelimit.stats()
        delta = {k: round(after[k] - before[k], 3) for k in after}
        pg.update_job(job["id"], status="done",
                      result={"ok": True, "llm": delta, "worker": job.get("worker_id")},
                      finished_at=datetime.now(timezone.utc), lease_expires_at=None)
    except Exception as e:  # noqa: BLE001  失败要落库，不然前端只看到"卡住"
        msg = f"{type(e).__name__}: {e}"[:800]
        pg.update_job(job["id"], status="failed", error=msg,
                      finished_at=datetime.now(timezone.utc), lease_expires_at=None)
        if payload.get("run_id"):
            pg.update_run(payload["run_id"], status="failed", error=msg,
                          finished_at=datetime.now(timezone.utc))
        pg.audit("worker", "job.failed", "job", job["id"], {"error": msg})


def _handle_run(job_id: str, p: dict) -> None:
    run_id, asin = p["run_id"], p["asin"]
    pg.update_run(run_id, status="running", started_at=datetime.now(timezone.utc))
    app = graphmod.build_graph(checkpointer=pg.saver())
    cfg = {"configurable": {"thread_id": run_id}}
    st = app.invoke({"asin": asin, "months": p.get("months", 24),
                     "limit": p.get("limit", 120), "hops": 0}, cfg)
    _persist(run_id, asin, st, limit=p.get("limit", 120),
             ask_human=bool(st.get("__interrupt__")))
    pg.update_job(job_id, progress=50)


def _handle_resume(job_id: str, p: dict) -> None:
    run_id, asin = p["run_id"], p["asin"]
    pg.update_run(run_id, status="running")
    app = graphmod.build_graph(checkpointer=pg.saver())
    cfg = {"configurable": {"thread_id": run_id}}
    st = app.invoke(Command(resume={"approved": p["approved"], "note": p.get("note", "")}), cfg)
    _persist(run_id, asin, st, limit=p.get("limit", 120),
             ask_human=bool(st.get("__interrupt__")))
    _maybe_writeback(run_id, st)
    pg.update_job(job_id, progress=100)


# ---------------------------------------------------------------- 落库
def _persist(run_id: str, asin: str, st: dict, *, limit: int, ask_human: bool) -> None:
    a = st.get("analysis") or {}
    sample = a.get("sample") or {}
    cost = st.get("cost") or {}
    executed = bool(st.get("executed"))

    # 规划/分析失败必须落成 failed：以前这里一律 done，
    # 模型网关不通的 run 会显示"成功但 0 条分析"——压测时就是这么被骗了一轮。
    fatal = next(
        (f for f in (st.get("findings") or [])
         if not f.get("ok") and f.get("node") in ("planner",)),
        None,
    )

    if fatal:
        status = "failed"
    elif ask_human:
        status = "awaiting_approval"
    elif executed:
        status = "executed"
    else:
        status = "done"

    pg.update_run(
        run_id,
        status=status,
        hops=int(st.get("hops") or 0),
        tokens_prompt=int(cost.get("prompt") or 0),
        tokens_completion=int(cost.get("completion") or 0),
        analyzed_count=int(sample.get("reviews") or 0),
        pain_count=int(sample.get("points") or 0),
        evidence_hit_pct=_evidence_hit(asin, limit),
        finished_at=datetime.now(timezone.utc),
        error=(str(fatal.get("error"))[:300] if fatal else None),
    )
    pg.add_steps(run_id, st.get("steps") or [])
    pg.add_findings(run_id, st.get("findings") or [])
    if st.get("actions"):
        pg.save_actions(run_id, st["actions"])

    report = ROOT / "reports" / f"{asin}-agent.md"
    if report.exists():
        pg.register_artifact(run_id, asin, "agent_report", report)
    if st.get("plan_path"):
        pg.register_artifact(run_id, asin, "action_plan", ROOT / str(st["plan_path"]))

    obs = st.get("observation") or {}
    for item in obs.get("items") or []:
        t = item.get("trend") or {}
        if "recent" in t and "prior" in t:
            pg.add_observation(asin, run_id, item["root"], t)

    pg.audit("worker", f"run.{status}", "run", run_id,
             {"hops": st.get("hops"), "tokens": cost.get("total")})


def _maybe_writeback(run_id: str, st: dict) -> None:
    """审批通过并执行后，可选地自动写回（默认关）。

    为什么不默认开：写回是**有副作用**的一步，只有在明确配置了适配器和模式时
    才该自动发生。演示/开发环境默认 dry-run，真实环境要 Owner 显式打开。
    """
    if os.getenv("WRITEBACK_ON_EXECUTE", "0") != "1" or not st.get("executed"):
        return
    try:
        from voc_agent import writeback

        summary = writeback.apply_run(run_id, actor="worker")
        pg.audit("worker", "writeback.auto", "run", run_id,
                 {"overall": summary["overall"], "mode": summary["mode"]})
    except Exception as e:  # noqa: BLE001  自动写回失败不能把已完成的 run 判死
        pg.audit("worker", "writeback.auto_failed", "run", run_id,
                 {"error": f"{type(e).__name__}: {e}"[:300]})


def _evidence_hit(asin: str, limit: int) -> float | None:
    """复用独立审计脚本的口径；拿不到就留 NULL，不编数字。"""
    try:
        p = subprocess.run(
            [sys.executable, "scripts/verify_evidence.py",
             "--parent-asin", asin, "--limit", str(limit)],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=180,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
        )
        m = re.search(r"证据命中率：([\d.]+)%", p.stdout or "")
        return float(m.group(1)) if m else None
    except Exception:  # noqa: BLE001
        return None
