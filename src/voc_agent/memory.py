"""按 ASIN 的长期记忆：上一轮结论、已批准动作、回看结果。

为什么单独一层（而不是塞进 checkpoint）：
  - checkpoint 是"这次运行"的状态，短生命周期；
  - memory 是"这个 ASIN 的历史"，长生命周期，跨运行、跨模型；
  - 面试可讲："我把 agent 的短期状态和业务记忆分开存，换模型/重跑不会丢历史。"
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

MEM_DIR = Path("data/memory")


def _path(asin: str) -> Path:
    return MEM_DIR / f"{asin}.json"


def load(asin: str) -> dict:
    p = _path(asin)
    if not p.exists():
        return {"asin": asin, "rounds": 0, "history": [], "last": None}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        # 记忆坏了不能拖垮 agent：退回空记忆，但显式告诉上层
        return {"asin": asin, "rounds": 0, "history": [], "last": None, "corrupt": True}


def save_round(asin: str, entry: dict) -> str:
    m = load(asin)
    m["rounds"] = int(m.get("rounds", 0)) + 1
    record = {
        "round": m["rounds"],
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        **entry,
    }
    m.setdefault("history", []).append(record)
    m["last"] = record
    p = _path(asin)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(p).replace("\\", "/")


def brief(asin: str) -> str:
    """给 planner 的一段历史摘要（别把整段 JSON 塞进 prompt）。"""
    m = load(asin)
    last = m.get("last")
    if not last:
        return "无历史（这是第一次分析这个 ASIN）"
    roots = "、".join(r["root"] for r in (last.get("roots") or [])[:2]) or "无"
    return (
        f"已是第 {m['rounds']} 轮；上一轮（{last.get('ts', '')[:10]}）主根因：{roots}；"
        f"批准动作：{last.get('approved') or '无'}；回看："
        f"{'已记基线' if last.get('observation') else '未做'}"
    )


def save_observation(asin: str, obs: dict) -> str:
    """回看不增加"轮次"（不是重新分析），只往 observations 里追加一条。"""
    m = load(asin)
    m.setdefault("observations", []).append({
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        **obs,
    })
    p = _path(asin)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(p).replace("\\", "/")
