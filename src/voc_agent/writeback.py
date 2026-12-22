"""写回层（执行）：把「已批准」的动作落到外部系统，并且**可回滚、幂等、可审计**。

企业里这一步最危险：
- 改错了要能撤（rollback）；
- 网络重试/用户连点不能写两遍（idempotency_key）；
- 谁改的、改了什么、改前长什么样必须留档（writebacks 表 + audit_log）。

所以这里用「适配器」把"业务要写什么"和"具体怎么写"分开：
  - `WritebackAdapter` 是协议：read_before / write / rollback；
  - `FakeAmazonAdapter` 是沙箱实现（演示/测试用，不碰真后台）；
  - 未来接 SP-API / 领星 ERP 只需再写一个适配器，上面一层不用改。

安全默认值：`WRITEBACK_MODE` 不设或不是 `apply` 时一律 dry-run——只生成"改版单"不落库。
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from voc_agent import pg

# ---------------------------------------------------------------- 数据契约


@dataclass
class WritebackRequest:
    run_id: str
    tenant_id: str
    action_code: str
    payload: dict[str, Any]
    idempotency_key: str


@dataclass
class WritebackResult:
    status: str                      # applied / skipped / failed / rolled_back
    external_id: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    before: dict[str, Any] | None = None


@runtime_checkable
class WritebackAdapter(Protocol):
    name: str

    def read_before(self, req: WritebackRequest) -> dict[str, Any] | None: ...

    def write(self, req: WritebackRequest) -> WritebackResult: ...

    def rollback(self, external_id: str | None,
                 before: dict[str, Any] | None) -> WritebackResult: ...


# ---------------------------------------------------------------- 沙箱适配器


class FakeAmazonAdapter:
    """沙箱适配器：模拟 Amazon 后台的"改图/改文案"接口。

    它**不联网**，只在进程内记一本账（`_issued`），所以：
    - 能演示"写了什么、改前是什么、怎么撤"；
    - 撤别人（或重启后）的 external_id 会失败——真实系统里同样撤不了不存在的记录。
    """

    name = "fake-amazon"

    def __init__(self) -> None:
        self._issued: dict[str, dict[str, Any]] = {}

    def read_before(self, req: WritebackRequest) -> dict[str, Any]:
        sku = str(req.payload.get("sku", ""))
        return {"sku": sku, "main_image": f"https://example.invalid/{sku}/main.jpg",
                "bullets": ["（改前）示例五点 1", "（改前）示例五点 2"],
                "a_plus": None}

    def write(self, req: WritebackRequest) -> WritebackResult:
        external_id = f"sbx-{uuid.uuid4().hex[:12]}"
        self._issued[external_id] = {"run_id": req.run_id,
                                     "action_code": req.action_code,
                                     "key": req.idempotency_key}
        return WritebackResult(
            status="applied",
            external_id=external_id,
            detail={"action_code": req.action_code,
                    "changed": ["bullets[0]", "main_image"],
                    "note": "沙箱：未写入真实 Amazon 后台"},
            before=self.read_before(req),
        )

    def rollback(self, external_id: str | None,
                 before: dict[str, Any] | None) -> WritebackResult:
        # 回滚靠"写前快照"还原，不依赖进程内记忆（生产里快照在 writebacks 表里）。
        # 没有快照或不是本适配器格式的 id → 拒绝（别去动不是自己写的东西）。
        if not external_id or not str(external_id).startswith("sbx-") or before is None:
            return WritebackResult(status="failed",
                                   detail={"reason": "缺少写前快照或 external_id 不是本适配器格式，拒绝对它做回滚"})
        self._issued.pop(external_id, None)
        return WritebackResult(status="rolled_back", external_id=external_id,
                               detail={"restored": sorted((before or {}).keys())})


_ADAPTERS: dict[str, type] = {"fake-amazon": FakeAmazonAdapter}


def get_adapter(name: str | None = None) -> WritebackAdapter:
    key = (name or os.getenv("WRITEBACK_ADAPTER") or "fake-amazon").strip()
    cls = _ADAPTERS.get(key)
    if cls is None:
        raise ValueError(f"未知写回适配器：{key}（可选：{', '.join(_ADAPTERS)}）")
    return cls()


def is_dry_run(dry_run: bool | None = None) -> bool:
    """显式参数优先；否则看环境变量。默认 True——没配置就不写。"""
    if dry_run is not None:
        return bool(dry_run)
    return os.getenv("WRITEBACK_MODE", "dry_run").strip().lower() != "apply"


# ---------------------------------------------------------------- 执行


def apply_run(run_id: str, *, tenant_id: str | None = None,
              adapter_name: str | None = None, dry_run: bool | None = None,
              actor: str = "system") -> dict[str, Any]:
    """把一次 run 里**已批准**的动作逐条写回。重复调用是安全的（幂等键）。"""
    tenant = tenant_id or pg.current_tenant() or "demo"
    adapter = get_adapter(adapter_name)
    mode = "dry_run" if is_dry_run(dry_run) else "apply"

    with pg.tenant(tenant):
        run = pg.q1("SELECT id::text, asin FROM runs WHERE id = %s", (run_id,))
        if not run:
            raise KeyError(f"run 不存在：{run_id}")
        acts = pg.q(
            """SELECT code, status, root_cause, steps, citations
               FROM actions WHERE run_id = %s AND status = 'approved'
               ORDER BY code""",
            (run_id,),
        )
        if not acts:
            raise RuntimeError("没有已批准的动作可写回（先审批）")

        items: list[dict[str, Any]] = []
        for a in acts:
            key = f"{run_id}:{a['code']}"
            existing = pg.writeback_get(key)
            # 已经被真的写过/回滚过，或者这次是 dry-run 而上次已经 dry-run 过了 → 都跳过
            done_before = existing and (
                existing["status"] in ("applied", "rolled_back")
                or (mode == "dry_run" and existing["status"] == "dry_run")
            )
            if done_before:
                items.append({"code": a["code"], "status": "skipped",
                              "reason": f"已处理过（{existing['status']}），幂等跳过",
                              "idempotency_key": key})
                continue

            req = WritebackRequest(
                run_id=run_id, tenant_id=tenant, action_code=a["code"],
                payload={"sku": run["asin"], "root_cause": a["root_cause"],
                         "plan": a["steps"], "citations": a["citations"]},
                idempotency_key=key,
            )
            before = adapter.read_before(req)
            res = adapter.write(req)
            status = res.status if mode == "apply" else "dry_run"
            pg.writeback_upsert(
                idempotency_key=key, run_id=run_id, action_code=a["code"],
                tenant_id=tenant, adapter=adapter.name, mode=mode, status=status,
                external_id=res.external_id, request=req.payload, result=res.detail,
                before=before,
                diff_preview=_diff_preview({"root_cause": a["root_cause"],
                                            "steps": a["steps"]}),
            )
            items.append({"code": a["code"], "status": status,
                          "adapter": adapter.name, "external_id": res.external_id,
                          "mode": mode, "idempotency_key": key,
                          "detail": res.detail})

        summary = _summary(mode, adapter.name, items)
        pg.update_run(run_id, writeback_status=summary["overall"])
        pg.audit(actor, "writeback.apply", "run", run_id,
                 {"mode": mode, "overall": summary["overall"],
                  "applied": summary["applied"], "failed": summary["failed"]})
    return summary


def rollback_run(run_id: str, *, tenant_id: str | None = None, actor: str = "system",
                 only_code: str | None = None) -> dict[str, Any]:
    """逆序回滚已写入的记录。只回滚 `applied`；已回滚的幂等跳过。"""
    tenant = tenant_id or pg.current_tenant() or "demo"
    adapter = get_adapter()
    items: list[dict[str, Any]] = []
    with pg.tenant(tenant):
        rows = pg.writebacks_for_run(run_id)
        for row in reversed(rows):
            if row["status"] != "applied":
                continue
            if only_code and row["action_code"] != only_code:
                continue
            res = adapter.rollback(row["external_id"], row["before_snapshot"])
            pg.update_writeback(run_id, row["action_code"], status=res.status,
                                result=res.detail)
            items.append({"code": row["action_code"], "status": res.status,
                          "external_id": row["external_id"], "detail": res.detail})
        if items:
            pg.update_run(run_id, writeback_status="rolled_back")
        pg.audit(actor, "writeback.rollback", "run", run_id,
                 {"rolled_back": sum(1 for i in items if i["status"] == "rolled_back")})
    return {"run_id": run_id, "adapter": adapter.name, "items": items}


# ---------------------------------------------------------------- 小工具


def _summary(mode: str, adapter: str, items: list[dict]) -> dict[str, Any]:
    applied = sum(1 for i in items if i["status"] == "applied")
    failed = sum(1 for i in items if i["status"] == "failed")
    skipped = sum(1 for i in items if i["status"] == "skipped")
    dry = sum(1 for i in items if i["status"] == "dry_run")
    if failed:
        overall = "failed"
    elif applied:
        overall = "applied"
    elif dry:
        overall = "dry_run"
    else:
        overall = "skipped"
    return {"run_id": items[0]["idempotency_key"].split(":")[0] if items else "",
            "mode": mode, "adapter": adapter, "overall": overall,
            "applied": applied, "failed": failed, "skipped": skipped,
            "dry_run": dry, "items": items}


def _diff_preview(action: dict) -> str:
    """给审批人看的"改前/改后"要点（真实系统里是对 listing JSON 的 diff）。"""
    steps = action.get("steps") or []
    if isinstance(steps, str):
        steps = [steps]
    body = json.dumps(
        {"where": "listing 文案/图片（演示适配器不改真后台）",
         "root_cause": action.get("root_cause"),
         "steps": list(steps)[:6]},
        ensure_ascii=False,
    )
    digest = hashlib.sha1(body.encode("utf-8")).hexdigest()[:8]
    return f"{body[:1900]}\n#diff:{digest}"
