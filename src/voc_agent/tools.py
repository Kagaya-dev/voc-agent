"""Agent 可调用的工具集：都是**便宜的只读查询**。

两个关键工程决定：
  1. **按 ASIN 物化**：全量 parquet 5.8GB，直接扫一次几十秒；首次访问把该 ASIN 的行
     COPY 成 `data/cache/<asin>.parquet`（几 MB），之后所有工具都是毫秒级。
     （实测：回看脚本从 ~4 分钟降到 <10 秒）
  2. **工具只做确定性的统计/检索**：贵的事（LLM 抽取）留给图上的 analyze 节点，
     不让 agent 在工具里无限花 token。

失败语义：任何异常 → `{"ok": false, "error": ...}`，**绝不把异常抛进图里**。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import duckdb

PARQUET = "data/reviews.parquet"
CACHE = Path("data/cache")
_SAFE_ASIN = re.compile(r"^[A-Z0-9]{10}$")


def _con() -> duckdb.DuckDBPyConnection:
    if not Path(PARQUET).exists():
        raise FileNotFoundError(f"缺少 {PARQUET}，先跑 scripts/ingest.py")
    return duckdb.connect()


def _asin_view(con: duckdb.DuckDBPyConnection, asin: str) -> str:
    """该 ASIN 的物化小表（首次访问时生成）。"""
    if not _SAFE_ASIN.match(asin or ""):
        raise ValueError(f"ASIN 格式不合法：{asin!r}（应为 10 位大写字母数字）")
    p = CACHE / f"{asin}.parquet"
    if not p.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        con.execute(
            f"COPY (SELECT * FROM read_parquet('{PARQUET}') WHERE parent_asin = ?) "
            f"TO '{p.as_posix()}' (FORMAT PARQUET)",
            [asin],
        )
    return p.as_posix()


def _bounds(con: duckdb.DuckDBPyConnection, view: str) -> tuple[int, int, int]:
    row = con.execute(
        "SELECT count(*), min(timestamp), max(timestamp) FROM read_parquet(?)", [view]
    ).fetchone()
    return int(row[0] or 0), int(row[1] or 0), int(row[2] or 0)


def query_reviews(asin: str, months: int = 24) -> dict[str, Any]:
    """这个 ASIN 的差评够不够分析：条数、星级分布、时间跨度、变体数。"""
    con = _con()
    view = _asin_view(con, asin)
    total, _, t1 = _bounds(con, view)
    if not total:
        return {"available": False, "reason": f"{asin} 在数据集里没有评论"}
    start = t1 - int(months) * 30 * 24 * 3600 * 1000
    n, variants, neg, avg_rating, t0 = con.execute(
        """SELECT count(*), count(DISTINCT asin),
                  sum(CASE WHEN rating <= 3 THEN 1 ELSE 0 END), avg(rating), min(timestamp)
           FROM read_parquet(?) WHERE timestamp >= ?""",
        [view, start],
    ).fetchone()
    if not n:
        return {"available": False,
                "reason": f"{asin} 在近 {months} 个月没有评论，换 ASIN 或放宽时间窗"}
    neg = int(neg or 0)
    return {
        "available": True, "asin": asin, "months": int(months),
        "reviews": int(n), "variants": int(variants), "negative": neg,
        "neg_ratio": round(neg / n, 4), "avg_rating": round(float(avg_rating or 0), 2),
        "span": [int(t0), int(t1)],
        "enough": neg >= 40,
        "hint": "差评充足，可直接分析" if neg >= 40
                else "差评偏少，结论会随抽样抖动，建议把 months 调大",
    }


def variant_breakdown(asin: str, top: int = 6, months: int = 24) -> dict[str, Any]:
    """差评集中在哪几个变体：先看是不是某一个 SKU 烂穿。"""
    con = _con()
    view = _asin_view(con, asin)
    _, _, t1 = _bounds(con, view)
    start = t1 - int(months) * 30 * 24 * 3600 * 1000
    df = con.execute(
        """SELECT asin, count(*) n, round(avg(rating), 2) avg_rating
           FROM read_parquet(?) WHERE rating <= 3 AND timestamp >= ?
           GROUP BY asin ORDER BY n DESC LIMIT ?""",
        [view, start, int(top)],
    ).df()
    return {"available": True, "asin": asin, "worst_variants": df.to_dict(orient="records")}


def _like(keywords: list[str]) -> tuple[str, list[str]]:
    clause = " OR ".join(["lower(text) LIKE ?"] * len(keywords))
    return clause, [f"%{k.lower()}%" for k in keywords]


def find_theme(asin: str, keywords: list[str], limit: int = 5, months: int = 24) -> dict[str, Any]:
    """关键词命中：验证某个抱怨在真实文本里有多少条，并给原文摘录。"""
    if not keywords:
        return {"available": False, "reason": "keywords 不能为空"}
    con = _con()
    view = _asin_view(con, asin)
    _, _, t1 = _bounds(con, view)
    start = t1 - int(months) * 30 * 24 * 3600 * 1000
    clause, params = _like(keywords)
    n = con.execute(
        f"""SELECT count(*) FROM read_parquet(?)
            WHERE rating <= 3 AND timestamp >= ? AND ({clause})""",
        [view, start, *params],
    ).fetchone()[0]
    rows = con.execute(
        f"""SELECT left(text, 180), rating, asin FROM read_parquet(?)
            WHERE rating <= 3 AND timestamp >= ? AND ({clause})
            ORDER BY helpful_vote DESC LIMIT ?""",
        [view, start, *params, int(limit)],
    ).fetchall()
    return {"available": True, "keywords": keywords, "hits": int(n),
            "snippets": [{"text": r[0], "rating": r[1], "asin": r[2]} for r in rows]}


def theme_trend(asin: str, keywords: list[str], days: int = 90) -> dict[str, Any]:
    """最近 days 天 vs 前 days 天：一组词的差评提及率变化（回看用的代理指标）。

    诚实边界：这是「窗口对比」，不是「改版前后 A/B」——没有真实放量就没有因果推断，
    所以输出带 `small_sample`，让下游别把抖动当效果。
    """
    if not keywords:
        return {"available": False, "reason": "keywords 不能为空"}
    con = _con()
    view = _asin_view(con, asin)
    total, t0, t1 = _bounds(con, view)
    if not total:
        return {"available": False, "reason": "无评论"}
    d = int(days) * 24 * 3600 * 1000
    recent_start, prior_start = t1 - d, t1 - 2 * d
    clause, params = _like(keywords)

    rt, pt = con.execute(
        """SELECT sum(CASE WHEN timestamp >= ? THEN 1 ELSE 0 END),
                  sum(CASE WHEN timestamp >= ? AND timestamp < ? THEN 1 ELSE 0 END)
           FROM read_parquet(?) WHERE rating <= 3 AND timestamp >= ?""",
        [recent_start, prior_start, recent_start, view, prior_start],
    ).fetchone()
    rh, ph = con.execute(
        f"""SELECT sum(CASE WHEN timestamp >= ? THEN 1 ELSE 0 END),
                   sum(CASE WHEN timestamp >= ? AND timestamp < ? THEN 1 ELSE 0 END)
            FROM read_parquet(?) WHERE rating <= 3 AND timestamp >= ? AND ({clause})""",
        [recent_start, prior_start, recent_start, view, prior_start, *params],
    ).fetchone()

    rt, pt, rh, ph = int(rt or 0), int(pt or 0), int(rh or 0), int(ph or 0)
    rr = rh / rt if rt else 0.0
    pr = ph / pt if pt else 0.0
    return {
        "available": True, "asin": asin, "window_days": int(days),
        "recent": {"hits": rh, "total": rt, "rate": round(rr, 4)},
        "prior": {"hits": ph, "total": pt, "rate": round(pr, 4)},
        "rate_delta_pct": round(100.0 * (rr - pr) / pr, 1) if pr else None,
        "small_sample": rt < 50 or pt < 50,
        "data_span": [t0, t1],
    }


TOOL_SPECS = [
    {"name": "query_reviews", "cost": "便宜",
     "desc": "统计该 ASIN 在时间窗内的评论量/差评量/变体数，判断样本是否够分析",
     "args": {"months": "int，默认 24"}},
    {"name": "theme_trend", "cost": "便宜",
     "desc": "统计一组关键词在最近 90 天 vs 前 90 天的差评提及率变化（回看用）",
     "args": {"keywords": "list[str]，英文原词", "days": "int，默认 90"}},
    {"name": "variant_breakdown", "cost": "便宜",
     "desc": "按变体看差评集中度，判断是否单个 SKU 出问题",
     "args": {"top": "int，默认 6"}},
    {"name": "find_theme", "cost": "便宜",
     "desc": "用关键词在差评原文里查命中条数并取摘录（验证某个具体抱怨是否存在）",
     "args": {"keywords": "list[str]，英文原词，如 ['elastic','waistband']"}},
]

_REGISTRY = {
    "query_reviews": query_reviews,
    "theme_trend": theme_trend,
    "variant_breakdown": variant_breakdown,
    "find_theme": find_theme,
}


def dispatch(name: str, args: dict | None = None, ctx: dict | None = None) -> dict:
    """统一入口：任何异常都变成 ok=False，绝不把异常抛进图里。

    `ctx` 注入 agent 已知的上下文（如 asin）：模型不必每次重复传，
    少一个必填参数 = 少一类"模型忘了传 asin"的失败。
    """
    merged = dict(args or {})
    for k, v in (ctx or {}).items():
        merged.setdefault(k, v)
    fn = _REGISTRY.get(name)
    if fn is None:
        return {"ok": False, "tool": name, "error": f"没有这个工具。可用：{list(_REGISTRY)}"}
    try:
        return {"ok": True, "tool": name, "data": fn(**merged)}
    except TypeError as e:
        return {"ok": False, "tool": name, "error": f"参数不对：{e}"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "tool": name, "error": f"{type(e).__name__}: {e}"}


def specs_text() -> str:
    return json.dumps(TOOL_SPECS, ensure_ascii=False, indent=2)
