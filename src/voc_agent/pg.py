"""PostgreSQL 访问层：**所有写库都从这里走**。

为什么单独一层：
  1. 节点函数只管"算出什么"，不关心落库——换库、加字段不用改图；
  2. 每次写都带审计：`audit_log` 记谁在什么时候批了什么，这是企业里最容易漏的东西；
  3. LangGraph 的 checkpoint 也放同一个库（`langgraph-checkpoint-postgres`），
     服务重启后还能接着跑——内存 checkpointer 做不到这一点。

拿不到库时**不炸**：`available()` 返回 False，上层降级为只读内存（CLI/测试仍可跑）。
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from contextvars import ContextVar
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

ROOT = Path(__file__).resolve().parents[2]
# 属主连接（迁移/脚本/领取任务用）：能 DDL、可绕过 RLS
DSN = os.getenv("DATABASE_URL", "postgresql://voc:voc@127.0.0.1:55432/voc")
# 应用连接（API/执行）：非属主、NOBYPASSRLS，受 RLS 约束
APP_DSN = os.getenv("APP_DATABASE_URL", "postgresql://voc_app:voc_app@127.0.0.1:55432/voc")

_pool: ConnectionPool | None = None
_lock = threading.Lock()
# 当前请求/作业的租户。用 ContextVar 而不是全局变量：
# 一个进程里并发跑多个租户的请求时，互不串（这是多租户最容易埋的雷）。
_tenant: ContextVar[str | None] = ContextVar("voc_tenant", default=None)
_tenant_pools: dict[str, ConnectionPool] = {}


@contextmanager
def tenant(tenant_id: str | None) -> Iterator[None]:
    """把一段代码作用域内的所有查询切到某个租户（API 请求 / worker 作业）。"""
    token = _tenant.set(tenant_id)
    try:
        yield
    finally:
        _tenant.reset(token)


def current_tenant() -> str | None:
    return _tenant.get()


def _tenant_pool(tenant_id: str) -> ConnectionPool:
    p = _tenant_pools.get(tenant_id)
    if p is None:
        with _lock:
            p = _tenant_pools.get(tenant_id)
            if p is None:
                # 租户上下文放在连接参数里：这条连接上的每条 SQL 都带着 app.tenant_id，
                # RLS 策略直接读它。连接池按租户分池，杜绝"上一条请求的租户串到下一条"。
                dsn = make_conninfo(APP_DSN, options=f"-c app.tenant_id={tenant_id}")
                p = ConnectionPool(dsn, min_size=1, max_size=4, timeout=5,
                                   kwargs={"row_factory": dict_row})
                p.wait(timeout=5)
                _tenant_pools[tenant_id] = p
    return p


def pool() -> ConnectionPool:
    tid = _tenant.get()
    if tid:
        return _tenant_pool(tid)
    global _pool
    if _pool is None:
        with _lock:
            if _pool is None:
                _pool = ConnectionPool(DSN, min_size=1, max_size=8, timeout=5,
                                       kwargs={"row_factory": dict_row})
                _pool.wait(timeout=5)
    return _pool


@contextmanager
def conn() -> Iterator[psycopg.Connection]:
    with pool().connection() as c:
        yield c


def available() -> bool:
    try:
        with conn() as c:
            c.execute("SELECT 1")
        return True
    except Exception:  # noqa: BLE001
        return False


def q(sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
    with conn() as c:
        cur = c.execute(sql, params) if params else c.execute(sql)
        return list(cur.fetchall())


def q1(sql: str, params: tuple | list = ()) -> dict[str, Any] | None:
    rows = q(sql, params)
    return rows[0] if rows else None


def scalar(sql: str, params: tuple | list = (), default: Any = 0) -> Any:
    row = q1(sql, params)
    if not row:
        return default
    v = next(iter(row.values()))
    return default if v is None else v


def x(sql: str, params: tuple | list = ()) -> int:
    with conn() as c:
        return (c.execute(sql, params) if params else c.execute(sql)).rowcount


def migrate() -> list[str]:
    """版本化迁移：基线 schema.sql + db/migrations/*.sql（按文件名排序），sha256 记账。

    为什么不是"每次跑一遍 schema.sql 就完事"：
      增量结构变更（加列、加约束）写在 schema.sql 里会让"新库"和"老库"走到
      同一条路上，但**老库跑一遍 CREATE TABLE IF NOT EXISTS 是空操作**，加列根本
      不会生效。版本化之后，每个文件既知道自己跑没跑过，也知道内容有没有被偷改。
    """
    files = [ROOT / "db" / "schema.sql", *sorted((ROOT / "db" / "migrations").glob("*.sql"))]
    applied: list[str] = []
    with conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                       version    text PRIMARY KEY,
                       sha256     text NOT NULL,
                       applied_at timestamptz NOT NULL DEFAULT now())""")
        c.commit()
        for f in files:
            version = f.name
            sql = f.read_text(encoding="utf-8")
            sha = hashlib.sha256(sql.encode("utf-8")).hexdigest()
            row = c.execute("SELECT sha256 FROM schema_migrations WHERE version = %s",
                            (version,)).fetchone()
            if row and row["sha256"] == sha:
                applied.append(f"{version}：已应用（跳过）")
                continue
            # 基线只对"空库"执行：schema.sql 是建表脚本，不是幂等补丁。
            # 认账但不执行——否则在已有数据的库上重跑会撞 "relation already exists"。
            # 我就是这么在 CI 的空库上炸过一次：db/schema.sql 居然是 0 字节，
            # 老库能跑只是因为表是更早手工建的。
            if version == "schema.sql" and c.execute(
                "SELECT to_regclass('public.runs') AS t").fetchone()["t"]:
                c.execute("""INSERT INTO schema_migrations (version, sha256) VALUES (%s, %s)
                             ON CONFLICT (version) DO UPDATE
                             SET sha256 = EXCLUDED.sha256, applied_at = now()""", (version, sha))
                c.commit()
                applied.append(f"{version}：库非空，基线只记账不执行")
                continue
            c.execute(sql)
            c.execute("""INSERT INTO schema_migrations (version, sha256) VALUES (%s, %s)
                         ON CONFLICT (version) DO UPDATE
                         SET sha256 = EXCLUDED.sha256, applied_at = now()""", (version, sha))
            c.commit()
            applied.append(f"{version}：{'已更新' if row else '已应用'}")
    _setup_checkpointer()
    return applied


def _setup_checkpointer() -> None:
    from langgraph.checkpoint.postgres import PostgresSaver

    conn_ = psycopg.connect(DSN, autocommit=True, prepare_threshold=0, row_factory=dict_row)
    try:
        PostgresSaver(conn_).setup()
    finally:
        conn_.close()


def saver():
    """LangGraph 的 Postgres checkpointer（懒加载，进程内复用）。"""
    from langgraph.checkpoint.postgres import PostgresSaver

    conn_ = psycopg.connect(DSN, autocommit=True, prepare_threshold=0, row_factory=dict_row)
    return PostgresSaver(conn_)


# ---------------------------------------------------------------- 写入
def ensure_asin(asin: str, *, title: str | None = None, category: str | None = None,
                review_count: int = 0, neg_count: int = 0) -> None:
    x("""INSERT INTO asins (parent_asin, title, category, review_count, neg_count)
         VALUES (%s, %s, %s, %s, %s)
         ON CONFLICT (parent_asin) DO UPDATE SET
             title = COALESCE(EXCLUDED.title, asins.title),
             category = COALESCE(EXCLUDED.category, asins.category),
             review_count = GREATEST(asins.review_count, EXCLUDED.review_count),
             neg_count = GREATEST(asins.neg_count, EXCLUDED.neg_count)""",
      (asin, title, category, review_count, neg_count))


def create_run(asin: str, *, limit_n: int, months: int, thread_id: str,
               created_by: str = "local", tenant_id: str = "demo") -> str:
    row = q1("""INSERT INTO runs (asin, thread_id, limit_n, months, status, created_by, tenant_id)
                VALUES (%s, %s, %s, %s, 'queued', %s, %s) RETURNING id::text""",
             (asin, thread_id, limit_n, months, created_by, tenant_id))
    return row["id"]


def update_run(run_id: str, **fields: Any) -> None:
    if not fields:
        return
    # finished_at 只属于终态：awaiting_approval 不是"跑完了"，不该盖时间戳
    if "status" in fields:
        if fields["status"] in {"executed", "failed", "rejected"}:
            fields.setdefault("finished_at", datetime.now(timezone.utc))
        else:
            fields["finished_at"] = None
    cols, vals = [], []
    for k, v in fields.items():
        cols.append(f"{k} = %s")
        vals.append(Jsonb(v) if isinstance(v, (dict, list)) else v)
    x(f"UPDATE runs SET {', '.join(cols)} WHERE id = %s", (*vals, run_id))


def add_steps(run_id: str, steps: list[str], *, node_status: dict[str, str] | None = None) -> None:
    """把 state["steps"] 全量同步进时间线（幂等：先删后插，resume 不会重复）。"""
    node_status = node_status or {}
    x("DELETE FROM run_steps WHERE run_id = %s", (run_id,))
    for i, s in enumerate(steps, 1):
        node, _, rest = s.partition(":")
        title = rest.strip() or node
        status = "fail" if ("failed" in title or "失败" in title) else node_status.get(node, "ok")
        x("""INSERT INTO run_steps (run_id, seq, node, title, status, detail)
             VALUES (%s, %s, %s, %s, %s, %s)""",
          (run_id, i, node.strip() or "step", title[:400], status, Jsonb({})))


def add_findings(run_id: str, findings: list[dict]) -> None:
    x("DELETE FROM findings WHERE run_id = %s", (run_id,))
    for f in findings:
        data = f.get("data")
        x("""INSERT INTO findings (run_id, node, tool, ok, error, data)
             VALUES (%s, %s, %s, %s, %s, %s)""",
          (run_id, f.get("node", ""), f.get("tool"), bool(f.get("ok", True)),
           (f.get("error") or "")[:800] or None,
           Jsonb(data) if isinstance(data, (dict, list)) else None))


def save_actions(run_id: str, actions: list[dict]) -> None:
    for a in actions:
        x("""INSERT INTO actions (run_id, code, root_cause, why, steps, citations, acceptance,
                                  effort, risk, needs_human, status)
             VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'proposed')
             ON CONFLICT (run_id, code) DO UPDATE SET
                 why = EXCLUDED.why, steps = EXCLUDED.steps,
                 citations = EXCLUDED.citations,
                 acceptance = EXCLUDED.acceptance, effort = EXCLUDED.effort,
                 risk = EXCLUDED.risk, needs_human = EXCLUDED.needs_human""",
          (run_id, a["id"], a["root"], a["why"], Jsonb(a["steps"]),
           Jsonb(a.get("citations") or []), a["acceptance"],
           a.get("effort"), a.get("risk"), bool(a.get("needs_human"))))


def decide(run_id: str, approved: list[str], rejected: list[str], *,
           by: str, note: str = "") -> None:
    for code in approved:
        x("""UPDATE actions SET status = 'approved', decided_by = %s,
                    decided_at = now(), decided_note = %s
             WHERE run_id = %s AND code = %s""", (by, note, run_id, code))
        audit(by, "action.approve", "action", f"{run_id}:{code}", {"note": note})
    for code in rejected:
        x("""UPDATE actions SET status = 'rejected', decided_by = %s,
                    decided_at = now(), decided_note = %s
             WHERE run_id = %s AND code = %s""", (by, note, run_id, code))
        audit(by, "action.reject", "action", f"{run_id}:{code}", {"note": note})


def mark_executed(run_id: str, approved: list[str], plan_path: str) -> None:
    for code in approved:
        x("UPDATE actions SET status = 'executed' WHERE run_id = %s AND code = %s",
          (run_id, code))
    update_run(run_id, status="executed", error=None)
    audit("local", "run.execute", "run", run_id, {"plan": plan_path, "approved": approved})


def add_observation(asin: str, run_id: str | None, root_cause: str, trend: dict) -> None:
    x("""INSERT INTO observations (asin, run_id, root_cause, mode, recent_rate,
                                   prior_rate, delta_pct, small_sample)
         VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
      (asin, run_id, root_cause, "recent_90d_vs_prior_90d",
       (trend.get("recent") or {}).get("rate"), (trend.get("prior") or {}).get("rate"),
       trend.get("rate_delta_pct"), bool(trend.get("small_sample"))))


def register_artifact(run_id: str | None, asin: str, kind: str, path: str | Path) -> None:
    p = Path(path)
    if not p.exists():
        return
    # 只存相对文件名：绝对路径进库就是机器/容器强耦合（我踩过，库里有 4 条 /app/reports/* 找不到文件）。
    # 幂等靠唯一索引 (run_id, kind, path)；文件被重新生成过就刷新指纹，
    # 否则 sha256 会停在"上一次的样子"，审计账实不符。
    rel = p.name
    if run_id:
        data = p.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        updated = x("""UPDATE artifacts SET sha256 = %s, bytes = %s
                       WHERE run_id = %s AND kind = %s AND path = %s""",
                    (digest, len(data), run_id, kind, rel))
        if updated:
            return
    data = p.read_bytes()
    x("""INSERT INTO artifacts (run_id, asin, kind, path, sha256, bytes)
         VALUES (%s, %s, %s, %s, %s, %s)
         ON CONFLICT (run_id, kind, path) DO UPDATE
            SET sha256 = EXCLUDED.sha256, bytes = EXCLUDED.bytes""",
      (run_id, asin, kind, rel,
       hashlib.sha256(data).hexdigest(), len(data)))


def audit(actor: str, action: str, entity: str, entity_id: str, detail: dict | None = None) -> None:
    x("""INSERT INTO audit_log (actor, action, entity, entity_id, detail)
         VALUES (%s, %s, %s, %s, %s)""",
      (actor, action, entity, entity_id, Jsonb(detail or {})))


# ---------------------------------------------------------------- 作业队列
def create_job(job_id: str, kind: str, payload: dict, *,
               priority: int = 0, tenant_id: str = "demo") -> None:
    x("""INSERT INTO jobs (id, kind, status, payload, priority, tenant_id)
         VALUES (%s, %s, 'queued', %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
      (job_id, kind, Jsonb(payload), priority, tenant_id))


def update_job(job_id: str, **fields: Any) -> None:
    cols, vals = ["updated_at = now()"], []
    for k, v in fields.items():
        cols.append(f"{k} = %s")
        vals.append(Jsonb(v) if isinstance(v, (dict, list)) else v)
    x(f"UPDATE jobs SET {', '.join(cols)} WHERE id = %s", (*vals, job_id))


def get_job(job_id: str) -> dict | None:
    return q1("SELECT * FROM jobs WHERE id = %s", (job_id,))


# ---------------------------------------------------------------- 分布式队列语义
def claim_job(worker_id: str, *, lease_seconds: int = 120) -> dict | None:
    """原子领取：优先级 + FIFO + SKIP LOCKED，同时盖上**租约**。

    为什么必须有租约（这是分布式与"单机脚本"的分界线）：
      worker 被 kill -9 时不会有机会写 failed，job 永远卡在 running，
      前端看到"跑了一天"。租约到期由 reaper 收回重排，任务自愈；
      而 attempts 字段防止坏任务无限重试把队列拖死。
    """
    return q1("""
        WITH c AS (
            SELECT id FROM jobs
            WHERE status = 'queued'
            ORDER BY priority DESC, created_at
            LIMIT 1
            FOR UPDATE SKIP LOCKED
        )
        UPDATE jobs j SET
            status = 'running',
            worker_id = %s,
            attempts = j.attempts + 1,
            started_at = COALESCE(j.started_at, now()),
            lease_expires_at = now() + make_interval(secs => %s),
            updated_at = now()
        FROM c WHERE j.id = c.id
        RETURNING j.*""", (worker_id, lease_seconds))


def heartbeat(job_id: str, *, lease_seconds: int = 120) -> None:
    """续租：长任务必须主动证明"我还活着"，否则会被回收。"""
    x("""UPDATE jobs SET lease_expires_at = now() + make_interval(secs => %s),
                updated_at = now()
         WHERE id = %s AND status = 'running'""", (lease_seconds, job_id))


def reap_expired(*, max_attempts: int = 3) -> list[dict]:
    """僵尸回收：租约过期的 running → 重排；超过重试上限 → failed。

    返回被处理的 job（调用方打日志）。这是一个**幂等**的清理动作，
    多个 worker 同时 reap 也不会重复处理（UPDATE 本身的行锁保证）。
    """
    rows = q("""UPDATE jobs SET
                    status = CASE WHEN attempts >= %s THEN 'failed' ELSE 'queued' END,
                    worker_id = NULL,
                    lease_expires_at = NULL,
                    error = CASE WHEN attempts >= %s
                                 THEN COALESCE(error, '') || '[reaper] 租约过期且重试超限'
                                 ELSE error END,
                    updated_at = now()
                WHERE status = 'running'
                  AND (lease_expires_at IS NULL OR lease_expires_at < now())
                RETURNING id, kind, attempts, status""", (max_attempts, max_attempts))
    # 被重排的 run 也要回到 queued，不然前端一直显示 running
    for r in rows:
        if r["status"] == "queued":
            x("""UPDATE runs SET status = 'queued'
                 WHERE status = 'running' AND id IN (
                     SELECT (payload->>'run_id')::uuid FROM jobs WHERE id = %s)""", (r["id"],))
    return rows


def queue_stats() -> dict:
    health = q1("SELECT * FROM v_queue_health") or {}
    return {
        **{k: (float(v) if isinstance(v, (int, float)) else v) for k, v in health.items()},
        "depths": q("""SELECT status, count(*) AS n FROM jobs GROUP BY status ORDER BY status"""),
    }


# ---------------------------------------------------------------- 读取
def list_runs(limit: int = 50, tenant_id: str | None = None) -> list[dict]:
    if tenant_id:
        return q("""SELECT * FROM v_run_summary WHERE tenant_id = %s
                    ORDER BY created_at DESC LIMIT %s""", (tenant_id, limit))
    return q("SELECT * FROM v_run_summary ORDER BY created_at DESC LIMIT %s", (limit,))


def get_run(run_id: str) -> dict | None:
    run = q1("SELECT * FROM v_run_summary WHERE id = %s", (run_id,))
    if not run:
        return None
    run["steps"] = q("SELECT * FROM run_steps WHERE run_id = %s ORDER BY seq", (run_id,))
    run["actions"] = q("SELECT * FROM actions WHERE run_id = %s ORDER BY code", (run_id,))
    run["findings"] = q("""SELECT id, node, tool, ok, error, created_at
                           FROM findings WHERE run_id = %s ORDER BY id LIMIT 50""", (run_id,))
    # name = 文件名（去掉目录）。前端要拿它拼 /api/files/{name}；
    # 不返回 name 的话前端只能把绝对路径贴给浏览器，等于泄露服务器路径。
    run["artifacts"] = q("""SELECT kind, path AS name, path, bytes, sha256 FROM artifacts
                            WHERE run_id = %s ORDER BY id""", (run_id,))
    run["observations"] = q("""SELECT root_cause, prior_rate::float8 AS prior_rate,
                                      recent_rate::float8 AS recent_rate,
                                      delta_pct::float8 AS delta_pct,
                                      small_sample, created_at
                               FROM observations WHERE run_id = %s ORDER BY id""", (run_id,))
    run["audit"] = q("""SELECT actor, action, at, detail FROM audit_log
                        WHERE entity_id = %s OR entity_id LIKE %s
                        ORDER BY at DESC LIMIT 50""", (run_id, f"{run_id}:%"))
    return run


def metrics() -> dict:
    base = {
        "runs": scalar("SELECT count(*) FROM runs"),
        "executed": scalar("SELECT count(*) FROM runs WHERE status IN ('executed','done')"),
        "awaiting": scalar("SELECT count(*) FROM runs WHERE status = 'awaiting_approval'"),
        "failed": scalar("SELECT count(*) FROM runs WHERE status = 'failed'"),
        "actions": scalar("SELECT count(*) FROM actions"),
        "approved": scalar("SELECT count(*) FROM actions WHERE status IN ('approved','executed')"),
        "tokens": scalar("SELECT COALESCE(sum(tokens_prompt + tokens_completion), 0) FROM runs"),
        "avg_evidence": scalar("SELECT COALESCE(round(avg(evidence_hit_pct), 1), 0) FROM runs", default=0),
        "asins": scalar("SELECT count(*) FROM asins"),
        "top_roots": q("""SELECT root_cause, count(*) n FROM actions
                          GROUP BY root_cause ORDER BY n DESC LIMIT 6"""),
        "recent_observations": q("""SELECT asin, root_cause, recent_rate, prior_rate,
                                           delta_pct, small_sample, created_at
                                    FROM observations ORDER BY created_at DESC LIMIT 8"""),
        # 队列健康度：等待/执行的 P50/P95，失败数——"系统累不累"看这几个数
        "queue": queue_stats(),
        "tenants": q("SELECT * FROM v_tenant_usage ORDER BY runs DESC"),
        "kb": q("""SELECT kind, count(*) n FROM kb_cards GROUP BY kind ORDER BY kind"""),
    }
    return base


# ---------------------------------------------------------------- 账号
def find_users_by_email(email: str) -> list[dict]:
    """登录第一步：按邮箱找候选账号。

    邮箱只在租户内唯一（同一家公司的不同租户可以用同一个邮箱），
    所以这里可能返回多条——交给上层校验密码后决定，别在 SQL 里猜。
    """
    return q("""SELECT id::text, tenant_id, email, role, password_hash, is_active
                FROM users WHERE lower(email) = lower(%s) ORDER BY created_at""", (email,))


def create_user(tenant_id: str, email: str, password_hash: str,
                role: str = "operator") -> str:
    row = q1("""INSERT INTO users (tenant_id, email, password_hash, role)
                VALUES (%s, %s, %s, %s) RETURNING id::text""",
             (tenant_id, email, password_hash, role))
    return row["id"]


def touch_login(user_id: str) -> None:
    x("UPDATE users SET last_login_at = now() WHERE id = %s", (user_id,))


def list_users() -> list[dict]:
    return q("""SELECT id::text, tenant_id, email, role, is_active, created_at, last_login_at
                FROM users ORDER BY tenant_id, created_at""")


def set_user_active(user_id: str, active: bool) -> None:
    x("UPDATE users SET is_active = %s WHERE id = %s", (active, user_id))


# ---------------------------------------------------------------- 会话吊销 / 登录锁定
def user_auth_state(user_id: str) -> dict | None:
    return q1("""SELECT token_version, is_active, failed_attempts, locked_until,
                        extract(epoch FROM (locked_until - now()))::int AS lock_left_s
                 FROM users WHERE id = %s""", (user_id,))


def bump_token_version(user_id: str) -> int:
    """+1 即让该用户**全部**已签发 token 失效（改密/踢下线/停用）。"""
    row = q1("""UPDATE users SET token_version = token_version + 1
                WHERE id = %s RETURNING token_version""", (user_id,))
    return int(row["token_version"]) if row else 0


def register_failed_login(user_id: str, *, max_failed: int, lock_minutes: int) -> dict:
    """连错计数：达到阈值就锁一段时间。返回锁定后的状态。

    一条 UPDATE 完成"计数 + 判阈值 + 置锁定"，避免并发下两次失败都读到 4 然后都放过。
    """
    row = q1("""UPDATE users
                   SET failed_attempts = failed_attempts + 1,
                       locked_until = CASE WHEN failed_attempts + 1 >= %s
                                           THEN now() + make_interval(mins => %s)
                                           ELSE locked_until END
                 WHERE id = %s
                 RETURNING failed_attempts, locked_until,
                           extract(epoch FROM (locked_until - now()))::int AS lock_left_s""",
             (max_failed, lock_minutes, user_id))
    return row or {}


def reset_login_failures(user_id: str) -> None:
    x("""UPDATE users SET failed_attempts = 0, locked_until = NULL
         WHERE id = %s""", (user_id,))


def set_password(user_id: str, password_hash: str) -> None:
    """改密同时吊销旧 token：密码换了，旧会话必须失效。"""
    x("""UPDATE users SET password_hash = %s, token_version = token_version + 1,
                        failed_attempts = 0, locked_until = NULL
         WHERE id = %s""", (password_hash, user_id))


# ---------------------------------------------------------------- 写回账本
def writeback_get(idempotency_key: str) -> dict | None:
    return q1("""SELECT id, idempotency_key, action_code, status, external_id,
                        mode, result, before_snapshot
                 FROM writebacks WHERE idempotency_key = %s""", (idempotency_key,))


def writeback_upsert(*, idempotency_key: str, run_id: str, action_code: str,
                     tenant_id: str, adapter: str, mode: str, status: str,
                     external_id: str | None, request: dict, result: dict,
                     before: dict | None, diff_preview: str) -> None:
    """幂等落库：同一个 key 重复写只更新，不新增（并发安全的唯一入口）。"""
    x("""INSERT INTO writebacks
             (idempotency_key, run_id, action_code, tenant_id, adapter, mode,
              status, external_id, request, result, before_snapshot, diff_preview)
         VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
         ON CONFLICT (idempotency_key) DO UPDATE
            SET status = EXCLUDED.status,
                external_id = EXCLUDED.external_id,
                result = EXCLUDED.result,
                updated_at = now()""",
      (idempotency_key, run_id, action_code, tenant_id, adapter, mode, status,
       external_id, Jsonb(request), Jsonb(result),
       Jsonb(before) if before is not None else None, diff_preview))


def writebacks_for_run(run_id: str) -> list[dict]:
    return q("""SELECT id, idempotency_key, action_code, status, external_id,
                       before_snapshot, result, mode, created_at
                FROM writebacks WHERE run_id = %s ORDER BY id""", (run_id,))


def update_writeback(run_id: str, action_code: str, *, status: str,
                     result: dict | None = None) -> None:
    x("""UPDATE writebacks SET status = %s, result = COALESCE(%s, result),
                              updated_at = now()
         WHERE run_id = %s AND action_code = %s""",
      (status, Jsonb(result) if result is not None else None, run_id, action_code))
