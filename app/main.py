"""FastAPI 服务：认证 + 读路径 + 入队 + 产物下载 + 前端静态文件。

安全模型（面试先讲这层，再讲业务）：

    浏览器 ──Cookie(JWT, HttpOnly)──> API ──Depends(current_user)──> tenant_id
                                        │
                                        └─ pg.tenant(tid) ──> voc_app 连接池（RLS 生效）
    worker  ── 领取任务（属主连接）──> pg.tenant(tid) ──> 同一个图，但只看得见这个租户的行

三个"不靠自觉"的保护：
1. **启动自检**：任何 /api 路由没挂 current_user 依赖，应用直接起不来（防止后来加接口忘了鉴权）；
2. **RLS 兜底**：即使某条 SQL 忘了 WHERE tenant_id，返回的也是空集（fail-closed）；
3. **产物按归属校验**：`/api/files/{name}` 先查 artifacts（RLS 过滤），查不到就 404。
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

load_dotenv()

from app import auth  # noqa: E402
from voc_agent import evidence, pg, service  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web" / "dist"
REPORTS = (ROOT / "reports").resolve()

# 不需要登录的 /api 路由
PUBLIC = {"/api/health", "/api/auth/login", "/api/auth/logout", "/api/docs",
          "/api/openapi.json", "/api/redoc"}

app = FastAPI(title="VOC Agent API", version="2.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,          # Cookie 认证必须带它，否则浏览器不发送
    allow_methods=["*"], allow_headers=["*"],
)


@app.on_event("startup")
def _assert_every_route_is_protected() -> None:
    auth.check_secret()
    """路由自检：新增接口忘了鉴权，服务端直接拒绝启动。

    这比"写进 code review 清单"可靠——清单会被跳过，启动不会。
    """
    missing = []
    for route in app.routes:
        path = getattr(route, "path", "")
        if not path.startswith("/api") or path in PUBLIC:
            continue
        deps = getattr(getattr(route, "dependant", None), "dependencies", []) or []
        names = {getattr(d.call, "__name__", "") for d in deps}
        if not {"current_user", "_dep"} & names:
            missing.append(path)
    if missing:
        raise RuntimeError(f"这些接口没有鉴权依赖：{sorted(set(missing))}（在 PUBLIC 里声明或挂 Depends）")


# ---------------------------------------------------------------- 模型
class LoginIn(BaseModel):
    email: str = Field(..., min_length=3, max_length=200)
    # 登录不校验"密码够不够长"：长度是注册时的规则。
    # 登录口用 min_length 会把"密码错"变成 422，等于告诉攻击者格式信息，
    # 也让前端的错误提示变成"参数非法"而不是"邮箱或密码错误"。
    password: str = Field(..., min_length=1, max_length=200)
    tenant: str | None = None


class UserIn(BaseModel):
    email: str = Field(..., min_length=3, max_length=200)
    password: str = Field(..., min_length=8, max_length=200)
    role: str = Field("operator", pattern="^(owner|operator|viewer)$")
    tenant: str = "demo"


class ActiveIn(BaseModel):
    is_active: bool


class RunIn(BaseModel):
    asin: str = Field(..., min_length=10, max_length=10, pattern=r"^[A-Z0-9]{10}$")
    limit: int = Field(120, ge=10, le=3000)
    months: int = Field(24, ge=1, le=120)


class ApproveIn(BaseModel):
    approved: list[str] = Field(default_factory=list)
    rejected: list[str] = Field(default_factory=list)
    note: str = ""


class PasswordIn(BaseModel):
    old: str = Field(..., min_length=1, max_length=200)
    new: str = Field(..., min_length=1, max_length=200)


class WritebackIn(BaseModel):
    # 默认 dry-run：演示环境绝不悄悄写线上后台
    dry_run: bool = True
    adapter: str | None = None


# ---------------------------------------------------------------- 认证
@app.post("/api/auth/login")
def login(body: LoginIn, response: Response) -> dict:
    candidates = pg.find_users_by_email(body.email)
    # 锁定检查放在验密之前：锁了就不该继续花 scrypt 的 CPU，也不该因密码对错露出差异
    for c in candidates:
        st = pg.user_auth_state(c["id"]) or {}
        if (st.get("lock_left_s") or 0) > 0:
            mins = max(1, (st["lock_left_s"] + 59) // 60)
            raise HTTPException(429, f"连续输错次数过多，请 {mins} 分钟后重试")
    ok = [u for u in candidates if u["is_active"] and auth.verify_password(body.password, u["password_hash"])]
    if body.tenant:
        ok = [u for u in ok if u["tenant_id"] == body.tenant]
    if not ok:
        # 只对"真实存在且启用"的账号计数：不然随便编邮箱就能把别人锁死
        for c in candidates:
            if c["is_active"]:
                pg.register_failed_login(c["id"], max_failed=auth.MAX_FAILED,
                                         lock_minutes=auth.LOCK_MINUTES)
        # 不区分"用户不存在/密码错"，避免账号枚举
        raise HTTPException(401, "邮箱或密码不正确")
    if len(ok) > 1:
        raise HTTPException(409, "该邮箱在多个租户下，请指定 tenant")
    u = ok[0]
    st = pg.user_auth_state(u["id"]) or {}
    user = auth.User(id=u["id"], tenant_id=u["tenant_id"], email=u["email"],
                     role=u["role"], token_version=int(st.get("token_version") or 0))
    pg.reset_login_failures(user.id)
    pg.touch_login(user.id)
    token = auth.make_token(user)
    response.set_cookie(
        auth.COOKIE, token, max_age=auth.TTL_HOURS * 3600,
        httponly=True, samesite="lax", secure=False,  # 生产上 HTTPS 时设 True
        path="/",
    )
    return {"user": {"email": user.email, "role": user.role,
                     "tenant_id": user.tenant_id, "role_label": auth.ROLE_LABEL.get(user.role, "")}}


@app.post("/api/auth/logout")
def logout(response: Response) -> dict:
    response.delete_cookie(auth.COOKIE, path="/")
    return {"ok": True}


@app.post("/api/auth/logout-all")
def logout_all(response: Response, user: auth.User = Depends(auth.current_user)) -> dict:
    """踢掉"所有设备"：token_version +1，已签发 token 全部立刻作废。"""
    v = pg.bump_token_version(user.id)
    pg.audit(user.email, "auth.logout_all", "user", user.id, {"token_version": v})
    response.delete_cookie(auth.COOKIE, path="/")
    return {"ok": True, "token_version": v}


@app.post("/api/auth/password")
def change_password(body: PasswordIn,
                    user: auth.User = Depends(auth.current_user)) -> dict:
    row = pg.q1("SELECT password_hash FROM users WHERE id = %s", (user.id,))
    if not row or not auth.verify_password(body.old, row["password_hash"]):
        raise HTTPException(400, "原密码不正确")
    try:
        auth.validate_password(body.new)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    pg.set_password(user.id, auth.hash_password(body.new))
    pg.audit(user.email, "auth.password", "user", user.id, {})
    # 改密即吊销：别的设备上的会话立刻失效（token_version 已 +1）
    return {"ok": True, "note": "密码已更新，其他设备需重新登录"}


@app.get("/api/auth/me")
def me(user: auth.User = Depends(auth.current_user)) -> dict:
    return {"email": user.email, "role": user.role, "tenant_id": user.tenant_id,
            "role_label": auth.ROLE_LABEL.get(user.role, ""),
            "ttl_hours": auth.TTL_HOURS}


@app.get("/api/auth/users")
def list_users(user: auth.User = Depends(auth.require("owner"))) -> list[dict]:
    return [u for u in pg.list_users() if u["tenant_id"] == user.tenant_id]


@app.post("/api/auth/users")
def create_user(body: UserIn, user: auth.User = Depends(auth.require("owner"))) -> dict:
    if body.tenant != user.tenant_id:
        raise HTTPException(403, "只能给本租户建账号")
    try:
        uid = pg.create_user(body.tenant, body.email, auth.hash_password(body.password), body.role)
    except Exception as e:  # noqa: BLE001  唯一索引冲突 → 409 而不是 500
        raise HTTPException(409, f"创建失败（邮箱已存在？）：{type(e).__name__}") from e
    pg.audit(user.email, "user.create", "user", uid, {"role": body.role})
    return {"id": uid}


@app.post("/api/auth/users/{user_id}/active")
def set_active(user_id: str, body: ActiveIn,
               user: auth.User = Depends(auth.require("owner"))) -> dict:
    rows = [u for u in pg.list_users() if u["id"] == user_id and u["tenant_id"] == user.tenant_id]
    if not rows:
        raise HTTPException(404, "用户不存在")
    if user_id == user.id and not body.is_active:
        raise HTTPException(400, "不能停用自己")
    pg.set_user_active(user_id, body.is_active)
    pg.audit(user.email, "user.active", "user", user_id, {"is_active": body.is_active})
    return {"ok": True}


# ---------------------------------------------------------------- 健康 / 指标
@app.get("/api/health")
def health() -> dict:
    return {
        "ok": True,
        "db": pg.available(),
        "model": os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
        "web_built": WEB.exists(),
        "auth": "cookie-jwt",
    }


@app.get("/api/metrics")
def metrics(user: auth.User = Depends(auth.current_user)) -> dict:
    if not pg.available():
        raise HTTPException(503, "数据库不可用")
    with pg.tenant(user.tenant_id):
        return pg.metrics()


# ---------------------------------------------------------------- 运行
@app.get("/api/runs")
def list_runs(limit: int = 50, user: auth.User = Depends(auth.current_user)) -> list[dict]:
    with pg.tenant(user.tenant_id):
        return pg.list_runs(limit)


@app.post("/api/runs")
def create_run(body: RunIn, user: auth.User = Depends(auth.require("operator"))) -> dict:
    with pg.tenant(user.tenant_id):
        try:
            return service.start_run(body.asin, body.limit, body.months,
                                     created_by=user.email, tenant_id=user.tenant_id)
        except service.AlreadyRunning as e:
            raise HTTPException(409, str(e)) from e
        except RuntimeError as e:
            raise HTTPException(503, str(e)) from e


@app.get("/api/runs/{run_id}")
def get_run(run_id: str, user: auth.User = Depends(auth.current_user)) -> dict:
    with pg.tenant(user.tenant_id):
        run = pg.get_run(run_id)
    if not run:
        # 别人的 run 也是 404：不暴露"存在但你没权限"
        raise HTTPException(404, "run 不存在")
    for action in run.get("actions") or []:
        action["evidence"] = evidence.sample(run["asin"], action.get("root_cause") or "")
    return run


@app.post("/api/runs/{run_id}/approve")
def approve(run_id: str, body: ApproveIn,
            user: auth.User = Depends(auth.require("operator"))) -> dict:
    with pg.tenant(user.tenant_id):
        try:
            return service.approve(run_id, body.approved, body.rejected,
                                   note=body.note, by=user.email)
        except KeyError as e:
            raise HTTPException(404, str(e)) from e
        except RuntimeError as e:
            raise HTTPException(409, str(e)) from e


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str, user: auth.User = Depends(auth.current_user)) -> dict:
    with pg.tenant(user.tenant_id):
        job = pg.get_job(job_id)
    if not job:
        raise HTTPException(404, "job 不存在")
    return job


# ---------------------------------------------------------------- 写回（执行层）
@app.post("/api/runs/{run_id}/writeback")
def writeback_run(run_id: str, body: WritebackIn,
                  user: auth.User = Depends(auth.require("operator"))) -> dict:
    """把已批准的动作写回（默认 dry-run）。幂等：重复调用不会写两遍。"""
    from voc_agent import writeback

    with pg.tenant(user.tenant_id):
        run = pg.get_run(run_id)
    if not run:
        raise HTTPException(404, "run 不存在")
    if run["status"] not in ("executed", "done", "awaiting_approval"):
        raise HTTPException(409, f"当前状态 {run['status']} 不能写回")
    try:
        return writeback.apply_run(run_id, tenant_id=user.tenant_id,
                                   adapter_name=body.adapter,
                                   dry_run=body.dry_run, actor=user.email)
    except KeyError as e:
        raise HTTPException(404, str(e)) from e
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e


@app.get("/api/runs/{run_id}/writeback")
def list_writeback(run_id: str,
                   user: auth.User = Depends(auth.current_user)) -> list[dict]:
    with pg.tenant(user.tenant_id):
        if not pg.get_run(run_id):
            raise HTTPException(404, "run 不存在")
        return pg.writebacks_for_run(run_id)


@app.post("/api/runs/{run_id}/rollback")
def rollback_run(run_id: str,
                 user: auth.User = Depends(auth.require("owner"))) -> dict:
    """回滚只给 owner：撤销线上改动比发起改动危险得多。"""
    from voc_agent import writeback

    with pg.tenant(user.tenant_id):
        if not pg.get_run(run_id):
            raise HTTPException(404, "run 不存在")
    return writeback.rollback_run(run_id, tenant_id=user.tenant_id, actor=user.email)


# ---------------------------------------------------------------- 动作 / 审计
@app.get("/api/actions")
def list_actions(status: str = "", limit: int = 100,
                 user: auth.User = Depends(auth.current_user)) -> list[dict]:
    with pg.tenant(user.tenant_id):
        if status:
            return pg.q("""SELECT ac.*, r.asin FROM actions ac JOIN runs r ON r.id = ac.run_id
                           WHERE ac.status = %s ORDER BY ac.id DESC LIMIT %s""",
                        (status, limit))
        return pg.q("""SELECT ac.*, r.asin FROM actions ac JOIN runs r ON r.id = ac.run_id
                       ORDER BY ac.id DESC LIMIT %s""", (limit,))


@app.get("/api/asins")
def list_asins(limit: int = 50, user: auth.User = Depends(auth.current_user)) -> list[dict]:
    # asins 是全站共享的商品目录（不含任何租户的业务结论），不按租户隔离
    return pg.q("""SELECT a.*, (SELECT count(*) FROM runs r WHERE r.asin = a.parent_asin) AS runs
                   FROM asins a ORDER BY a.last_run_at DESC NULLS LAST, a.review_count DESC
                   LIMIT %s""", (limit,))


@app.get("/api/audit")
def list_audit(limit: int = 50, user: auth.User = Depends(auth.current_user)) -> list[dict]:
    with pg.tenant(user.tenant_id):
        return pg.q("SELECT actor, action, entity, entity_id, at, detail FROM audit_log "
                    "ORDER BY at DESC LIMIT %s", (limit,))


# ---------------------------------------------------------------- 产物（按归属校验）
@app.get("/api/files/{name}")
def get_file(name: str, user: auth.User = Depends(auth.current_user)):
    p = (REPORTS / name).resolve()
    if p.parent != REPORTS or not p.exists():
        raise HTTPException(404, "文件不存在")
    with pg.tenant(user.tenant_id):
        owned = pg.q1("SELECT 1 FROM artifacts WHERE path = %s LIMIT 1", (name,))
    if not owned:
        raise HTTPException(404, "文件不存在")
    return FileResponse(p, media_type="text/markdown; charset=utf-8", filename=p.name)


# ---------------------------------------------------------------- 前端
if WEB.exists():
    app.mount("/assets", StaticFiles(directory=WEB / "assets"), name="assets")

    @app.get("/{full_path:path}")
    def spa(full_path: str):
        if full_path.startswith("api/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        idx = WEB / "index.html"
        return FileResponse(idx)
