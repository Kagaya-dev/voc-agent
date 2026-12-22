"""VOC 归因与改版闭环 Agent。

它和"脚本流水线"的区别（也是面试必答）：

| | 脚本 | 这个 Agent |
|---|---|---|
| 谁决定下一步 | 我写死的 for 循环 | planner 看进度 + 调工具决定 |
| 工具有没有 schema | 没有，直接调函数 | `tools.dispatch` + JSON schema，失败不抛异常 |
| 状态 | 内存变量 | checkpoint（thread_id = ASIN，可中断可续跑） |
| 人的位置 | 跑完再看报告 | `interrupt()` 逐条批改版动作 |
| 记忆 | 无 | `memory` 记录每轮根因/批准/回看 |
| 闭环 | 出建议就结束 | 执行 → 90 天窗口回看 → 写回记忆 |

图：
    planner ──act──> act ──┐
       │  ──analyze──> analyze ──┤
       │  ──propose──> propose ──> approve(interrupt) ──> execute ──> observe ──┐
       └──report───────────────────────────────────────────────────────────────> report ──> END
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, StateGraph
from langgraph.types import Command, interrupt

from voc_agent import actions as actlib
from voc_agent import memory
from voc_agent.llm import chat_json
from voc_agent.state import AgentState
from voc_agent.tools import dispatch, specs_text

ROOT = Path(__file__).resolve().parents[2]
MAX_HOPS = 8
NEXT_CHOICES = ("act", "analyze", "propose", "report")

PLANNER_SYSTEM = f"""你是「亚马逊差评归因 Agent」的调度器。目标：用最少步骤，把该 ASIN 的差评变成一份可信的改版动作清单。

next 只能取：
- act      调一个只读工具（便宜），必须给 tool 与 args
- analyze  跑归因管道（抽取+排序，贵，几分钟），整个运行只做一次
- propose  把根因变成最多 3 条改版动作（需要 analysis）
- report   收尾并写记忆

铁律：
1. 先看 progress：没有 sample 就先 act/query_reviews；差评 >=40 才 analyze，不够就 report 并说明样本不足。
2. analysis 已存在 → 只能 propose（或 report）；actions 已存在 → 只能 report。
3. 同一个工具 + 同一组参数，不许调第二次。
4. 最多 {MAX_HOPS} 步。
5. 只输出 JSON，无解释：
{{"next":"act","tool":"query_reviews","args":{{"months":24}},"reason":"先确认样本量"}}

注：asin 由系统自动注入工具参数，**不要**在 args 里传 asin。

可用工具：
{specs_text()}
"""


def plan_with_llm(payload: dict) -> tuple[dict, dict]:
    return chat_json(PLANNER_SYSTEM, json.dumps(payload, ensure_ascii=False))


# ---------------------------------------------------------------- 调度
def make_planner(plan_fn: Callable[[dict], tuple[dict, dict]]):
    def planner(state: AgentState) -> dict:
        hops = int(state.get("hops") or 0)
        zero = {"prompt": 0, "completion": 0, "total": 0}
        if hops >= MAX_HOPS:
            return {"next": "report", "thought": "步数到上限，强制收尾", "hops": hops + 1, "cost": zero}

        payload = {
            "asin": state.get("asin"),
            "progress": {
                "sample": state.get("sample"),
                "has_analysis": bool(state.get("analysis")),
                "n_actions": len(state.get("actions") or []),
            },
            "memory": memory.brief(state.get("asin", "")),
            "recent_steps": (state.get("steps") or [])[-6:],
            "recent_findings": (state.get("findings") or [])[-3:],
        }
        try:
            out, cost = plan_fn(payload)
            out = out if isinstance(out, dict) else {}
        except Exception as e:  # noqa: BLE001  —— 规划失败也要能收尾，不能把图炸掉
            return {"next": "report", "thought": f"规划失败：{type(e).__name__}",
                    "hops": hops + 1, "cost": zero,
                    "findings": [{"node": "planner", "ok": False, "error": str(e)[:300]}]}

        nxt = out.get("next")
        nxt = nxt if nxt in NEXT_CHOICES else "report"
        # 守卫：模型乱指挥也不能违反图的不变量
        if nxt == "analyze" and state.get("analysis"):
            nxt = "propose"
        if nxt == "propose" and not state.get("analysis"):
            nxt = "report"
        if nxt == "act" and not out.get("tool"):
            nxt = "report"

        patch = {"next": nxt, "thought": str(out.get("reason", ""))[:200],
                 "hops": hops + 1, "cost": cost}
        if nxt == "act":
            patch["tool"] = str(out.get("tool"))
            patch["tool_args"] = out.get("args") or {}
        return patch

    return planner


# ---------------------------------------------------------------- 工具执行
def act(state: AgentState) -> dict:
    name = state.get("tool") or ""
    res = dispatch(name, state.get("tool_args") or {}, {"asin": state.get("asin")})
    finding = {"node": "act", "tool": name, "ok": res["ok"],
               "error": res.get("error")}
    patch: dict = {
        "steps": [f"act:{name} → {'ok' if res['ok'] else 'fail'}"],
        "findings": [finding],
    }
    if res["ok"]:
        data = res.get("data") or {}
        finding["data"] = data
        if name == "query_reviews":
            patch["sample"] = data
    return patch


# ---------------------------------------------------------------- 归因
def _run(args: list[str], timeout: int = 3600) -> subprocess.CompletedProcess:
    # Windows 子进程默认 GBK 输出：不强制 utf-8 会让读线程 decode 崩掉，
    # 结果 p.stderr 变 None，真正的错因被吞掉。这里显式统一编码并容错。
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env, timeout=timeout)


def analyze(state: AgentState) -> dict:
    asin = state["asin"]
    limit = int(state.get("limit") or 120)
    ext = ROOT / "data" / "extracted" / f"{asin}.jsonl"
    steps: list[str] = []

    have = ext.exists() and sum(1 for _ in ext.open(encoding="utf-8")) >= min(40, limit)
    if have:
        steps.append("analyze:复用已有抽取结果（省成本，不重复烧 token）")
    else:
        p = _run([sys.executable, "scripts/extract.py", "--parent-asin", asin,
                  "--limit", str(limit), "--concurrency", "4", "--resume"])
        if p.returncode != 0:
            return {"steps": ["analyze:extract 失败"],
                    "findings": [{"node": "analyze", "ok": False,
                                  "error": (p.stderr or "")[-600:]}]}
        steps.append("analyze:extract ok")

    p2 = _run([sys.executable, "scripts/rank.py", "--parent-asin", asin], timeout=900)
    if p2.returncode != 0:
        return {"steps": steps + ["analyze:rank 失败"],
                "findings": [{"node": "analyze", "ok": False,
                              "error": (p2.stderr or "")[-600:]}]}

    data = json.loads((ROOT / "reports" / f"{asin}.json").read_text(encoding="utf-8"))
    return {"analysis": data, "steps": steps + ["analyze:rank ok"]}


# ---------------------------------------------------------------- 建议
def propose(state: AgentState) -> dict:
    acts = actlib.build_actions(state.get("analysis") or {}, max_n=3)
    if not acts:
        return {"steps": ["propose:无可用动作（分析为空）"],
                "findings": [{"node": "propose", "ok": False, "error": "分析为空"}]}
    # 每个动作先去知识库找「先例 + 政策依据」，再挂引用；引用可被 validate 校验（防编造）
    from voc_agent import kb

    enriched = kb.attach(acts)
    val = kb.validate(enriched)
    return {
        "actions": enriched,
        "steps": [f"propose:{len(enriched)} 条改版动作",
                  f"propose:知识检索 {val['cited_actions']}/{len(enriched)} 条有依据，"
                  f"引用有效 {val['valid']}/{val['citations']}"],
    }


# ---------------------------------------------------------------- 人批
def approve(state: AgentState) -> dict:
    acts = state.get("actions") or []
    ans = interrupt({
        "ask": f"{state['asin']}：{len(acts)} 条改版动作，逐条批准后才会生成改版单",
        "actions": [{k: a[k] for k in ("id", "root", "why", "effort", "risk", "needs_human")}
                    for a in acts],
        "resume_with": {"approved": ["A1", "A2"], "note": "可选：审批备注"},
    }) or {}
    ids = {a["id"] for a in acts}
    approved = [x for x in (ans.get("approved") or []) if x in ids]
    return {"approval": {"approved": approved, "note": ans.get("note", "")},
            "steps": [f"approve:{approved or '全部拒绝'}"]}


# ---------------------------------------------------------------- 执行（生成 diff 包）
def execute(state: AgentState) -> dict:
    appr = state.get("approval") or {}
    if not appr.get("approved"):
        return {"executed": False, "steps": ["execute:未批准，不生成改版单"]}
    text = actlib.render_plan(state["asin"], state.get("actions") or [],
                              appr["approved"], appr.get("note", ""),
                              f"reports/{state['asin']}.md")
    path = actlib.save_plan(state["asin"], text)
    actlib.save_actions_json(state["asin"], {
        "asin": state["asin"], "actions": state.get("actions") or [],
        "approved": appr["approved"], "note": appr.get("note", ""), "plan": path,
    })
    return {"executed": True, "plan_path": path, "steps": [f"execute:{path}"]}


# ---------------------------------------------------------------- 回看
def observe(state: AgentState) -> dict:
    if not state.get("executed"):
        return {"observation": {"status": "skipped", "reason": "未执行，无需回看"},
                "steps": ["observe:skip"]}
    appr = state.get("approval") or {}
    roots = [a["root"] for a in (state.get("actions") or [])
             if a["id"] in appr.get("approved", [])]
    items = []
    for root in roots:
        kw = actlib.ROOT_KEYWORDS.get(root) or []
        if not kw:
            items.append({"root": root, "trend": {"available": False, "reason": "没有关键词表"}})
            continue
        res = dispatch("theme_trend", {"keywords": kw}, {"asin": state["asin"]})
        items.append({"root": root, "trend": res.get("data") if res["ok"] else {"error": res.get("error")}})
    return {
        "observation": {
            "status": "baseline",
            "mode": "recent_90d_vs_prior_90d",
            "items": items,
            "note": "窗口对比的代理指标，不是真实放量后的 A/B；改版 30 天后重跑 observe 才算闭环",
        },
        "steps": [f"observe:{len(items)} 个根因"],
    }


# ---------------------------------------------------------------- 收尾
def report(state: AgentState) -> dict:
    asin = state["asin"]
    a = state.get("analysis") or {}
    cost = state.get("cost") or {}
    appr = state.get("approval") or {}
    obs = state.get("observation") or {}

    from datetime import datetime

    s = state.get("sample") or {}
    an = a.get("sample") or {}
    covered = int(an.get("reviews", 0) or 0)
    neg = int(s.get("negative", 0) or 0)
    cov_line = f"- 分析样本：**{covered}** 条差评 / **{an.get('points', 0)}** 个痛点"
    if neg:
        cov_line += (f"（窗口内差评 {neg} 条，抽取覆盖 {100 * covered / neg:.0f}%"
                     + ("；覆盖率低，结论按抽样看待" if covered / neg < 0.5 else "") + "）")

    L = [f"# {asin} · Agent 运行报告", "",
         f"> 生成时间 {datetime.now():%Y-%m-%d %H:%M}　本轮 limit={state.get('limit')}；"
         f"报告数字来自本次 run 的状态，不是历史文件", "",
         f"- 调度步数：**{state.get('hops')}**　tokens：**{cost.get('total', 0)}**"
         f"（prompt {cost.get('prompt', 0)} / completion {cost.get('completion', 0)}）",
         cov_line,
         f"- 审批：{appr.get('approved') or '未进入审批'}　执行：{'是' if state.get('executed') else '否'}",
         "", "## 一、调度轨迹", ""]
    for i, s in enumerate(state.get("steps") or [], 1):
        L.append(f"{i}. {s}")
    if state.get("thought"):
        L += ["", f"> 最后一步判断：{state['thought']}"]

    L += ["", "## 二、归因结论（Top 根因）", ""]
    for r in (a.get("roots") or [])[:5]:
        L.append(f"- **{r['root']}**：{r['n']} 次（{r['pct']}%）→ {r['action']}")

    L += ["", "## 三、改版动作与审批", ""]
    for ac in state.get("actions") or []:
        mark = "✅" if ac["id"] in (appr.get("approved") or []) else "⏸"
        L.append(f"- {mark} {ac['id']} {ac['root']}：{ac['steps'][0]}…（{ac['effort']}）")
        for c in ac.get("citations") or []:
            L.append(f"    - 依据 `{c['id']}`（{c['kind']}，相关度 {c['score']}）：{c['title']}")
    if state.get("plan_path"):
        L += ["", f"改版单：`{state['plan_path']}`"]
    if appr.get("note"):
        L.append(f"审批备注：{appr['note']}")

    L += ["", "## 四、回看（代理指标）", ""]
    if obs.get("status") == "skipped":
        L.append("- 本轮未执行，无回看")
    else:
        L.append(f"- 口径：{obs.get('mode')}")
        for it in obs.get("items") or []:
            t = it.get("trend") or {}
            if "recent" in t:
                L.append(f"- {it['root']}：近 90 天 {100 * t['recent']['rate']:.1f}%"
                         f" vs 前 90 天 {100 * t['prior']['rate']:.1f}%"
                         f"（Δ {t.get('rate_delta_pct')}%）"
                         + ("（样本小，勿当结论）" if t.get("small_sample") else ""))
            else:
                L.append(f"- {it['root']}：{t}")
        L.append(f"- ⚠️ {obs.get('note')}")

    path = ROOT / "reports" / f"{asin}-agent.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(L) + "\n", encoding="utf-8")

    mem_path = memory.save_round(asin, {
        "roots": [{"root": r["root"], "n": r["n"]} for r in (a.get("roots") or [])[:3]],
        "approved": appr.get("approved"),
        "executed": bool(state.get("executed")),
        "plan": state.get("plan_path") or "",
        "observation": obs.get("items") or None,
        "tokens": cost.get("total", 0),
    })
    return {"steps": [f"report:{path.name}", f"memory:{mem_path}"]}


# ---------------------------------------------------------------- 组装
def build_graph(plan_fn: Callable[[dict], tuple[dict, dict]] | None = None,
                checkpointer=None):
    g = StateGraph(AgentState)
    g.add_node("planner", make_planner(plan_fn or plan_with_llm))
    g.add_node("act", act)
    g.add_node("analyze", analyze)
    g.add_node("propose", propose)
    g.add_node("approve", approve)
    g.add_node("execute", execute)
    g.add_node("observe", observe)
    g.add_node("report", report)

    g.set_entry_point("planner")
    g.add_conditional_edges("planner", lambda s: s.get("next") or "report", {
        "act": "act", "analyze": "analyze", "propose": "propose", "report": "report",
    })
    g.add_edge("act", "planner")
    g.add_edge("analyze", "planner")
    g.add_edge("propose", "approve")
    g.add_edge("approve", "execute")
    g.add_edge("execute", "observe")
    g.add_edge("observe", "report")
    g.add_edge("report", END)
    return g.compile(checkpointer=checkpointer or InMemorySaver())


def run(asin: str, months: int = 24, limit: int = 120,
        approved: list[str] | None = None, note: str = "",
        plan_fn: Callable[[dict], tuple[dict, dict]] | None = None,
        checkpointer=None, thread_id: str | None = None) -> dict:
    """跑完整一轮；遇到 interrupt 就用 approved 自动续跑（也可以接 CLI 人工输入）。"""
    app = build_graph(plan_fn, checkpointer=checkpointer)
    cfg = {"configurable": {"thread_id": thread_id or asin}}
    st = app.invoke({"asin": asin, "months": months, "limit": limit, "hops": 0}, cfg)
    if st.get("__interrupt__"):
        st = app.invoke(Command(resume={"approved": approved or [], "note": note}), cfg)
    return st
