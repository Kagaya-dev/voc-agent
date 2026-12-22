"""图状态：本来就是"内存里的 dict"，只是用 TypedDict 写出来，可以被 checkpoint 序列化。

注意 reduce 的用法：
  - `steps` / `findings` 用 `operator.add`：多个节点各自追加，不互相覆盖（**不是**"全局日志"）
  - `cost` 用自定义 `merge_cost`：token 计数要累加，不能后写的覆盖先写的
  - 其余字段是"单写"：后写的覆盖先写的，所以谁写谁负责（planner 写 next，act 写 sample…）
"""

from __future__ import annotations

import operator
from typing import Annotated, TypedDict


def merge_cost(left: dict | None, right: dict | None) -> dict:
    """累加 token；空值安全，避免某个节点没返回 cost 时把总数清零。"""
    out = {"prompt": 0, "completion": 0, "total": 0}
    for part in (left, right):
        for k in out:
            out[k] += int((part or {}).get(k, 0) or 0)
    return out


class AgentState(TypedDict, total=False):
    # 输入
    asin: str
    months: int
    limit: int

    # 调度
    hops: int
    thought: str
    next: str
    tool: str
    tool_args: dict

    # 过程记录（追加语义）
    steps: Annotated[list[str], operator.add]
    findings: Annotated[list[dict], operator.add]

    # 产物
    sample: dict
    analysis: dict
    actions: list[dict]
    approval: dict
    executed: bool
    plan_path: str
    observation: dict

    # 成本
    cost: Annotated[dict, merge_cost]
