"""从抽取结果里取"某个根因对应的原文证据"。

为什么要单独一层：
    动作卡片上写"168 次抱怨"，读者无法验证真伪；把**原文**摆在旁边，
    一眼能看出这个结论是从哪句话来的。这是"可信"和"看起来可信"的区别。
    证据不重新生成、不改写：直接读 `data/extracted/<asin>.jsonl` 里
    校验过的那几句（命中率 97.6%），所以展示面不会引入新的幻觉。
"""

from __future__ import annotations

import json
from pathlib import Path

from .rootcause import _ROOT_OF

EXTRACT_DIR = Path("data/extracted")


def sample(asin: str, root: str, k: int = 3) -> list[dict]:
    """取该根因下最"重"的 k 条原文证据（按严重度、再按长度）。"""
    themes = {sub for (_aspect, sub), r in _ROOT_OF.items() if r == root}
    if not themes:
        return []
    path = EXTRACT_DIR / f"{asin}.jsonl"
    if not path.exists():
        return []

    rows: list[dict] = []
    for line in path.open(encoding="utf-8"):
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        for pp in item.get("pain_points") or []:
            quote = (pp.get("evidence") or "").strip()
            if pp.get("sub_issue") in themes and len(quote) >= 30:
                rows.append({
                    "sub": pp.get("sub_issue"),
                    "quote": quote,
                    "severity": int(pp.get("severity") or 0),
                    "rating": item.get("rating"),
                    "title": (item.get("title") or "")[:60],
                })

    rows.sort(key=lambda r: (-r["severity"], len(r["quote"])))
    seen: set[str] = set()
    out: list[dict] = []
    for r in rows:
        if r["quote"] in seen:
            continue
        seen.add(r["quote"])
        out.append(r)
        if len(out) >= k:
            break
    return out
