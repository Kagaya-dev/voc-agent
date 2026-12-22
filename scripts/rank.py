"""把零散痛点聚合成"先改哪几块 + 每块具体怎么动"，并生成 Markdown 报告。

两级聚合（缺一不可）：
  1) aspect 级 —— 回答"该动哪一块"（宏观排序，避免碎片化）
  2) aspect × sub_issue —— 回答"具体怎么动"（"偏小"和"偏大"的动作完全不同）

只做一级：材质 9 次会被拆成 8 个 1 次的碎片，掉出 Top3，结论失真。
只做二级：拿不到"先动哪块"的判断。

用法：
    uv run python scripts/rank.py --parent-asin B07PYB8F1G
"""

import argparse
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

# 可执行性系数：越接近"运营今天就能动手改"的，优先级越高
EXEC_W = {
    "描述/标注不符": 1.0,
    "尺寸/版型": 1.0,
    "缩水/洗后变形": 0.9,
    "做工/细节": 0.9,
    "耐久/开线/变形": 0.8,
    "材质/手感": 0.8,
    "颜色/色差": 0.7,
    "舒适度/勒痕": 0.6,
    "支撑/效果": 0.6,
    "透气/闷热": 0.6,
    "价格/性价比": 0.2,
    "物流/包装": 0.05,
    "其他": 0.1,
}

# 动作库（aspect 级兜底）：这是"懂运营"的部分，不让模型自由生成
ACTION = {
    "描述/标注不符": "逐条核对 listing 与实物规格（成分比例/尺码/件数/款式），矛盾处立刻改正；成分标注错误有合规+退货双风险，最高优先",
    "尺寸/版型": "按下面细分分别处理，不要笼统写『偏小』；先核对尺码表与实测数据是否一致",
    "缩水/洗后变形": "要求面料预缩/定型处理；核对洗标（30℃ 以下、不可烘干）；五点写明洗涤与缩水预期",
    "耐久/开线/变形": "对差评集中批次抽检；要求工厂加车缝密度/回针；必要时换供应商",
    "材质/手感": "确认实际克重/成分与描述一致；五点写清面料手感预期，避免『比想象薄』的落差",
    "颜色/色差": "补实物平铺图（非渲染图）；深色款加显示器色差提示；核对混色装实际配色",
    "做工/细节": "把差评里的具体缺陷转成 QC 检查项（对称度/线头/开口/腰头）",
    "舒适度/勒痕": "检查腰头/侧缝工艺；描述里给尺码选择建议",
    "支撑/效果": "补充效果说明与适用场景，用图讲清结构",
    "透气/闷热": "确认面料透气性，描述明确适用季节",
    "价格/性价比": "非产品缺陷，属定价/预期管理，低优先",
    "物流/包装": "非产品问题，转交仓配，不进改版清单",
    "其他": "样本不足，需人工看原文",
}

# 细分级动作（比 aspect 级更准；方向相反的问题动作完全不同）
ACTION_BY_SUB = {
    ("尺寸/版型", "偏小"): "标题/五点明示『偏小，建议大一选』；主图加尺码对照；核对各变体尺码是否错标",
    ("尺寸/版型", "偏大"): "核对尺码表与实际量法；五点写明『偏大一码』；检查是否发错尺码",
    ("尺寸/版型", "尺码不一致"): "统一各变体尺码基准，用实测数据重做尺码表；标注产地/批次差异",
    ("缩水/洗后变形", "缩水"): "要求面料预缩处理；洗标明示『冷水手洗、不可烘干』；五点写明预缩工艺",
    ("描述/标注不符", "成分不符"): "核对成分标注与实物（100% 棉 vs 混纺），立刻改正 listing；合规风险，最高优先",
    ("描述/标注不符", "发错款式"): "核对变体与仓内 SKU 映射，修正错发；检查混色/混款装分拣",
    ("颜色/色差", "实物与图不符"): "换实物平铺图，去掉渲染图；深色款加色差提示",
}


def action_for(aspect: str, sub: str) -> str:
    return ACTION_BY_SUB.get((aspect, sub)) or ACTION.get(aspect, "需人工判断")


def ym(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000).strftime("%Y-%m")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parent-asin", required=True)
    ap.add_argument("--in", dest="inp", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--top", type=int, default=3)
    args = ap.parse_args()

    inp = Path(args.inp or f"data/extracted/{args.parent_asin}.jsonl")
    out = Path(args.out or f"reports/{args.parent_asin}.md")
    rows = [json.loads(s) for s in inp.read_text(encoding="utf-8").splitlines() if s.strip()]
    if not rows:
        raise SystemExit(f"{inp} 为空，先跑 extract.py")

    A: dict = defaultdict(lambda: {"n": 0, "sev": 0.0, "reviews": set(), "asins": set(),
                                   "ts": [], "ev": []})
    S: dict = defaultdict(lambda: {"n": 0, "sev": 0.0, "reviews": set(), "ev": []})
    skipped = 0
    for r in rows:
        if not r["is_product_issue"]:      # 不可执行的问题直接排除，不进清单
            skipped += 1
            continue
        for pp in r["pain_points"]:
            aspect, sev = pp["aspect"], pp["severity"]
            sub = (pp.get("sub_issue") or "未细分").strip()
            ev = pp["evidence"]
            a = A[aspect]
            a["n"] += 1
            a["sev"] += sev
            a["reviews"].add(r["review_id"])
            if r.get("asin"):
                a["asins"].add(r["asin"])
            if r.get("ts"):
                a["ts"].append(int(r["ts"]))
            if len(a["ev"]) < 3:
                a["ev"].append(ev)
            s = S[(aspect, sub)]
            s["n"] += 1
            s["sev"] += sev
            s["reviews"].add(r["review_id"])
            if len(s["ev"]) < 3:
                s["ev"].append(ev)

    blocks = []
    for aspect, d in A.items():
        avg = d["sev"] / d["n"]
        blocks.append({
            "aspect": aspect,
            "n": d["n"],
            "reviews": len(d["reviews"]),
            "asins": len(d["asins"]),
            "span": f"{ym(min(d['ts']))}~{ym(max(d['ts']))}" if d["ts"] else "—",
            "avg_sev": avg,
            "score": d["n"] * avg * EXEC_W.get(aspect, 0.3),
            "ev": d["ev"],
            "subs": [],
        })
    blocks.sort(key=lambda x: (-x["score"], -x["n"]))
    by_aspect = {b["aspect"]: b for b in blocks}

    for (aspect, sub), d in sorted(S.items(), key=lambda kv: (-kv[1]["n"], -kv[1]["sev"])):
        if aspect in by_aspect:
            by_aspect[aspect]["subs"].append({
                "sub": sub, "n": d["n"], "reviews": len(d["reviews"]),
                "avg_sev": d["sev"] / d["n"],
            })

    all_asins = {r["asin"] for r in rows if r.get("asin")}
    all_ts = [int(r["ts"]) for r in rows if r.get("ts")]
    now = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")

    L = [
        f"# {args.parent_asin} 差评归因与改版建议",
        "",
        f"- 生成时间：{now}",
        f"- 样本：{len(rows)} 条 1~3 星差评，共 {sum(b['n'] for b in blocks)} 个痛点",
        f"- 已排除非产品问题：{skipped} 条",
        f"- 覆盖变体：{len(all_asins)} 个"
        + (f"（{ym(min(all_ts))} ~ {ym(max(all_ts))}）" if all_ts else ""),
        "",
        f"## 一、先改这 {args.top} 块",
        "",
    ]

    for rank, b in enumerate(blocks[: args.top], 1):
        L += [
            f"### {rank}. {b['aspect']}",
            "",
            f"- 出现 **{b['n']}** 次，覆盖 **{b['reviews']}** 条评论 / **{b['asins']}** 个变体，"
            f"时间跨度 {b['span']}，平均严重度 **{b['avg_sev']:.1f}**/3",
            f"- **总体方向**：{ACTION.get(b['aspect'], '需人工判断')}",
            "",
            "**细分怎么做**：",
            "",
        ]
        for s in b["subs"][:5]:
            L.append(f"- `{s['sub']}`（{s['n']} 次，均 {s['avg_sev']:.1f}）→ {action_for(b['aspect'], s['sub'])}")
        L += ["", "**原文证据**：", ""]
        for ev in b["ev"]:
            L.append(f"> {ev}")
            L.append("")
        L.append("")

    L += ["## 二、明细全表（按优先级）", "",
          "| # | 痛点 | 细分 | 次数 | 评论 | 均严重度 |", "|---|---|---|---|---|---|"]
    i = 0
    for b in blocks:
        for s in b["subs"]:
            i += 1
            L.append(f"| {i} | {b['aspect']} | {s['sub']} | {s['n']} | {s['reviews']} | {s['avg_sev']:.1f} |")

    L += [
        "",
        "## 三、方法与局限",
        "",
        "- **抽样**：按 helpful_vote 排序取前 N 条差评，**不是全量** → 高频新问题可能被低估",
        "- **归因**：LLM 受控词表抽取（aspect + sub_issue）+ evidence 逐字校验",
        "- **优先级公式**：`次数 × 平均严重度 × 可执行性系数`，权重人工设定、可调",
        "- **未覆盖**：图片/视频评论、竞品对比、改版后的效果回看（下一阶段）",
        "",
    ]

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L), encoding="utf-8")
    print(f"报告：{out}")
    for i, b in enumerate(blocks[: args.top], 1):
        subs = "/".join(f"{s['sub']}{s['n']}" for s in b["subs"][:3])
        print(f"  {i}. {b['aspect']:<12} n={b['n']:<3} 分={b['score']:.1f}  [{subs}]")


if __name__ == "__main__":
    main()
