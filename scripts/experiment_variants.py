"""② 变体准实验：同一 ASIN 下，差评归因被"改"过的变体 vs 没改的变体（DiD）。

这是一个**准实验（quasi-experiment）**，不是 A/B 测试：
  - 没有随机分组：哪个变体被改过，是我们按差评挑出来的，天生和"差评多"相关；
  - 没有放量：改没改、什么时候改，数据集里也不知道；
  - 所以它只能回答「差距是不是随时间在缩小」，回答不了「是不是这个改动造成的」。

设计：
  treated = 改版前该主题提及率最高的变体（假设它被优先修）
  control = 同 ASIN 其余变体
  指标   = 周度「差评中提及该主题的比例」
  DiD    = (treated 后段 − treated 前段) − (control 后段 − control 前段)
并额外报告**前段平行趋势**（改版前两组是不是本来就不同）——不平行就不能用 DiD。

用法：uv run python scripts/experiment_variants.py --parent-asin B07PYB8F1G --weeks 26
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from voc_agent.tools import _asin_view, _bounds  # noqa: E402

# 改版时运营真正会盯的两类词：尺码类 + 破损类（英文原文词，与报告验收口径一致）
SIZE_KW = ["small", "tight", "size", "fit", "short", "shrink"]
DUR_KW = ["hole", "rip", "tore", "torn", "tear", "seam", "thread", "fray", "split"]
DEFAULT_KW = SIZE_KW + DUR_KW
MIN_PRE_NEG = 5   # 前段至少这么多条差评才够当"实验组"
MIN_POST_NEG = 4  # 后段也要有样本，否则只能报"样本耗尽"
DAY_MS = 86_400_000


def load(asin: str, weeks: int) -> tuple[pd.DataFrame, str]:
    con = duckdb.connect()
    view = _asin_view(con, asin)
    total, t0, t1 = _bounds(con, view)
    if not total:
        raise SystemExit(f"{asin} 在数据集里没有评论")
    cutoff = t1 - weeks * 7 * DAY_MS
    clause = " OR ".join(["body LIKE ?"] * len(DEFAULT_KW))
    df = con.execute(
        f"""
        SELECT asin AS variant,
               date_trunc('week', to_timestamp(timestamp / 1000))::DATE AS wk,
               (rating <= 3) AS neg,
               ({clause}) AS mention
        FROM (SELECT asin, timestamp, rating, lower(coalesce(text,'')) AS body
              FROM read_parquet(?)
              WHERE timestamp >= ?)
        """,
        [*[f"%{k.lower()}%" for k in DEFAULT_KW], view, cutoff],
    ).df()
    return df, (f"{pd.to_datetime(cutoff, unit='ms')} ~ {pd.to_datetime(t1, unit='ms')}",
                f"{pd.to_datetime(t0, unit='ms')} ~ {pd.to_datetime(t1, unit='ms')}")


def did(df: pd.DataFrame) -> dict:
    neg = df[df.neg]
    per = (neg.groupby(["variant", "wk"])
              .agg(hits=("mention", "sum"), n=("mention", "size"))
              .reset_index())
    per["rate"] = per.hits / per.n
    weeks = sorted(per.wk.unique())
    half = max(1, len(weeks) // 2)
    pre_w, post_w = set(weeks[:half]), set(weeks[half:])

    g_pre_all = per[per.wk.isin(pre_w)].groupby("variant").agg(
        hits=("hits", "sum"), n=("n", "sum"))
    g_post_all = per[per.wk.isin(post_w)].groupby("variant").agg(
        hits=("hits", "sum"), n=("n", "sum"))
    pre = g_pre_all.hits / g_pre_all.n
    # 只在"前段有足够差评样本、后段也还有样本"的变体里挑实验组：
    # 否则 2 条差评的变体也会 100% 命中，DiD 全是噪声
    eligible = g_pre_all[(g_pre_all.n >= MIN_PRE_NEG)].index.intersection(
        g_post_all[g_post_all.n >= MIN_POST_NEG].index)
    pre = pre[pre.index.isin(eligible)]
    if pre.empty or len(pre) < 2:
        raise SystemExit(
            f"前段差评 ≥{MIN_PRE_NEG} 且后段 ≥{MIN_POST_NEG} 条的变体不足 2 个，"
            "把 --weeks 调大（时间窗太短，后段样本耗尽）")
    treated = pre.idxmax()
    base = {"treated": treated, "n_variants": int(len(eligible)),
            "pre_rates": {str(k): round(float(v), 4) for k, v in pre.sort_values(ascending=False).items()}}

    def rate(w_set: set, v: str) -> float | None:
        g = per[(per.variant == v) & (per.wk.isin(w_set))]
        n = g.n.sum()
        return float(g.hits.sum() / n) if n else None

    pts = {}
    for v in (treated, "CONTROL"):
        if v == "CONTROL":
            g_pre = per[(per.variant != treated) & (per.wk.isin(pre_w))]
            g_post = per[(per.variant != treated) & (per.wk.isin(post_w))]
        else:
            g_pre = per[(per.variant == v) & (per.wk.isin(pre_w))]
            g_post = per[(per.variant == v) & (per.wk.isin(post_w))]
        n_pre, n_post = int(g_pre.n.sum()), int(g_post.n.sum())
        r_pre = float(g_pre.hits.sum() / n_pre) if n_pre else None
        r_post = float(g_post.hits.sum() / n_post) if n_post else None
        pts[v] = {"pre": r_pre, "post": r_post, "n_pre": n_pre, "n_post": n_post,
                  "delta": (r_post - r_pre) if (r_pre is not None and r_post is not None) else None}

    t, c = pts[treated], pts["CONTROL"]
    did_val = (t["delta"] - c["delta"]) if (t["delta"] is not None and c["delta"] is not None) else None

    # 前段平行趋势：改版前两组的周度差是否稳定
    pre_df = per[per.wk.isin(pre_w)].pivot_table(index="wk", columns="variant", values="rate")
    if treated in pre_df.columns and len(pre_df) >= 3:
        gap = (pre_df[treated] - pre_df.drop(columns=[treated]).mean(axis=1)).dropna()
        pre_gap_std = float(gap.std())
    else:
        pre_gap_std = None

    return {"treated": treated, "points": pts, "did": did_val,
            "pre_gap_std": pre_gap_std, "weeks": len(weeks),
            "n_neg": int(neg.shape[0]), **base}


def md(asin: str, span: str, r: dict, kw: list[str]) -> str:
    p = r["points"]
    t, c = p[r["treated"]], p["CONTROL"]

    def pct(x: float | None) -> str:
        return "n/a" if x is None else f"{x:.1%}"

    def delta(x: float | None) -> str:
        return "n/a" if x is None else f"{x:+.1%}"

    did_pct = None if r["did"] is None else round(100 * r["did"], 2)
    return "\n".join([
        f"# 变体准实验（DiD）：{asin}", "",
        f"- 数据全量区间：{span[1]}；实验窗口 `{span[0].split(' ~ ')[0]}` 起 {r['weeks']} 周；"
        f"差评样本 {r['n_neg']} 条；前段差评 ≥{MIN_PRE_NEG} 条的候选变体 {r['n_variants']} 个",
        f"- 关键词：`{', '.join(kw)}`",
        f"- 实验组（改版前提及率最高）：`{r['treated']}`；对照组：同 ASIN 其余变体", "",
        "| 组 | 前段提及率 | 后段提及率 | 变化 | 差评量(前/后) |",
        "|---|---|---|---|---|",
        f"| 实验 `{r['treated']}` | {pct(t['pre'])} | {pct(t['post'])} | "
        f"{delta(t['delta'])} | {t['n_pre']}/{t['n_post']} |",
        f"| 对照 其余变体 | {pct(c['pre'])} | {pct(c['post'])} | "
        f"{delta(c['delta'])} | {c['n_pre']}/{c['n_post']} |",
        f"| **DiD（差值中的差值）** | | | **"
        f"{'n/a' if did_pct is None else format(did_pct, '+.2f') + 'pt'}** | |", "",
        "## 能说什么 / 不能说什么", "",
        f"- 能说：实验组相对对照组，该主题提及率的**变化幅度**是 "
        f"{'n/a（分组样本不足）' if did_pct is None else format(did_pct, '+.2f') + 'pt'}；数字本身可复现。",
        "- 不能说：这是**相关性**不是因果。分组不随机（差评多的变体被选中）、无放量信息、"
        "可能同时发生别的变化（价格/流量/季节）。",
        "- **最大的坑：均值回归**。实验组是「前段提及率最高」挑出来的，极端值本来就会往下走，"
        "所以哪怕 -12pt 看着像成功，也可能只是回归。这正是为什么要随机分组而不是挑最差的变体。",
        f"- 平行趋势自查：前段两组周度差距的标准差 = "
        f"{'%.4f' % r['pre_gap_std'] if r['pre_gap_std'] is not None else 'n/a'}"
        "（越大越说明两组本来就不同，DiD 越不可信）。",
        "- 正式做法：随机分组 + 只改一个变体 + 观测 8 周 + 用 DiD 估处理效应；这里是把方法跑通的最小版本。",
    ])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parent-asin", required=True)
    ap.add_argument("--weeks", type=int, default=26)
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    df, span = load(a.parent_asin, a.weeks)
    res = did(df)
    text = md(a.parent_asin, span, res, DEFAULT_KW)
    print(text)
    if a.out:
        p = ROOT / a.out
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text + "\n", encoding="utf-8")
        print(f"\n[写入] {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
