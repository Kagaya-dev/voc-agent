"""图级测试：用**假 planner** 跑整张图，不烧 token、不碰真实产物。

覆盖最容易坏的东西：
  - 条件边能不能按 next 走
  - interrupt 能不能挂起、`Command(resume)` 能不能续跑
  - 守卫（已有 analysis 还让 analyze → 强制 propose）
  - 执行 / 回看 / 记忆 写盘

**曾经踩过的坑**：这里一开始直接用 `B07PYB8F1G` + 真实 `analyze` 节点，
于是 `pytest` 跑完会把 `reports/B07PYB8F1G-agent.md` 覆盖成"limit=60、tokens=6"的
测试产物——真实报告被测试污染，而且没人会想到去看测试。现在全部落在 `tmp_path`。
"""

import sys
from pathlib import Path

import pytest
from langgraph.types import Command

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import voc_agent.actions as actlib  # noqa: E402
import voc_agent.graph as graph  # noqa: E402
import voc_agent.memory as memory  # noqa: E402
from voc_agent.graph import build_graph  # noqa: E402

TEST_ASIN = "TESTASIN01"


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """把三个会写盘的模块的 ROOT 都指到 tmp_path。"""
    for mod in (graph, actlib, memory):
        if hasattr(mod, "ROOT"):
            monkeypatch.setattr(mod, "ROOT", tmp_path, raising=False)
    (tmp_path / "reports").mkdir()
    (tmp_path / "data" / "memory").mkdir(parents=True)
    # memory 的目录是模块级常量，ROOT 改了它不会跟着变
    monkeypatch.setattr(memory, "MEM_DIR", tmp_path / "data" / "memory", raising=False)
    return tmp_path


def _cost() -> dict:
    return {"prompt": 1, "completion": 1, "total": 2}


def make_script(script: list[dict]):
    """按顺序返回预设决策；用完后一直 report。"""
    state = {"i": 0}

    def plan(payload: dict):
        i = state["i"]
        state["i"] += 1
        return (script[i] if i < len(script) else {"next": "report", "reason": "脚本走完"}), _cost()

    return plan


def test_early_report_works_without_data(sandbox) -> None:
    app = build_graph(plan_fn=make_script([{"next": "report", "reason": "直接收尾"}]))
    st = app.invoke({"asin": TEST_ASIN, "months": 24, "limit": 10, "hops": 0},
                    {"configurable": {"thread_id": TEST_ASIN}})
    assert "__interrupt__" not in st
    assert st["hops"] == 1
    assert any(s.startswith("report:") for s in st["steps"])
    assert (sandbox / "reports" / f"{TEST_ASIN}-agent.md").exists()
    assert TEST_ASIN in (sandbox / "reports" / f"{TEST_ASIN}-agent.md").read_text(encoding="utf-8")


def test_guard_forces_propose_when_analysis_present(sandbox) -> None:
    app = build_graph(plan_fn=make_script([{"next": "analyze"}]))
    st = app.invoke({"asin": TEST_ASIN, "analysis": {"roots": [], "sample": {}, "blocks": []},
                     "hops": 0}, {"configurable": {"thread_id": TEST_ASIN}})
    # 已有 analysis 还让 analyze → 被守卫改成 propose → 直接进审批（中断）
    assert "__interrupt__" in st


def test_full_loop_with_approval(sandbox, monkeypatch) -> None:
    """整条链路：act → analyze(stub) → propose → approve(中断) → execute → observe → report。"""
    canned = {
        "sample": {"reviews": 120, "points": 300, "asins": [TEST_ASIN]},
        "blocks": [],
        "roots": [{"root": "尺码标准与变体标注", "n": 120, "pct": 40.0,
                   "action": "用实测数据重做尺码表"}],
    }
    monkeypatch.setattr(graph, "analyze",
                        lambda s: {"analysis": canned, "steps": ["analyze:stub"]})

    plan = make_script([
        {"next": "act", "tool": "query_reviews", "args": {"months": 24}, "reason": "查样本"},
        {"next": "analyze", "reason": "样本够"},
        {"next": "propose", "reason": "出动作"},
    ])
    app = build_graph(plan_fn=plan)
    cfg = {"configurable": {"thread_id": TEST_ASIN}}
    st = app.invoke({"asin": TEST_ASIN, "months": 24, "limit": 60, "hops": 0}, cfg)

    assert "__interrupt__" in st, "应该停在人工审批"
    payload = st["__interrupt__"][0].value
    assert payload["actions"], "审批载荷里应该有动作"

    st = app.invoke(Command(resume={"approved": ["A1"], "note": "先做第一条"}), cfg)
    assert st["executed"] is True
    assert Path(st["plan_path"]).exists()
    assert st["observation"]["status"] in {"baseline", "skipped"}
    assert (sandbox / "data" / "memory" / f"{TEST_ASIN}.json").exists()
    assert st["hops"] >= 3
