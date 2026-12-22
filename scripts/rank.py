"""把零散痛点聚合成"先改哪几块 + 每块具体怎么动"，并生成 Markdown 报告。

三级设计：
  1) aspect 级 —— 回答"该动哪一块"（宏观排序，避免碎片化）
  2) aspect × sub_issue —— 回答"具体怎么动"（"偏小"和"偏大"的动作完全不同）
  3) 优先级分 = 次数 × 平均严重度 × 可执行性(按"动作"给，不按"分类"给)

为什么可执行性挂在动作上：
  同一个「耐久/开线/变形」里，「开线脱线」= 要求工厂加回针，下批货就能改（0.9）；
  「撕裂破损」= 面料强力不足，要换料（0.6）。按分类给同一个权重，等于把两种完全不同
  的改造成本混成一个数。

用法：
    uv run python scripts/rank.py --parent-asin B07PYB8F1G
"""

import argparse
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from voc_agent.rootcause import action_for_root, root_for  # noqa: E402

# aspect 级默认可执行性（没单独配置的细分子类用它兜底）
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

# 可执行性挂在"动作"上：同样的成本口径 = 成本 × 周期 × 可逆 × 权限
EXEC_BY_SUB = {
    # 尺寸：改文案/尺码表 = 今天能改
    ("尺寸/版型", "偏小"): 1.0,
    ("尺寸/版型", "偏大"): 1.0,
    ("尺寸/版型", "尺码不一致"): 0.9,      # 要重测尺码，稍慢
    # 材质：改描述是今天能改；改料是换供应商
    ("材质/手感", "面料过薄"): 0.9,        # 先管理预期（改五点）即可缓解一部分
    ("材质/手感", "整体品质下滑"): 0.5,     # 换料/换厂/恢复原配方
    ("材质/手感", "手感粗糙"): 0.6,        # 后整理工艺调整
    ("材质/手感", "化学处理"): 0.5,        # 工艺变更
    ("材质/手感", "皮肤过敏"): 0.4,        # 换低敏材料，慢但必须做
    # 耐久：开线是同供应商下批可改；撕裂要换料
    ("耐久/开线/变形", "开线脱线"): 0.9,
    ("耐久/开线/变形", "撕裂破损"): 0.6,
    ("耐久/开线/变形", "洗后变形"): 0.7,
    # 描述：改文案最快，且是合规风险
    ("描述/标注不符", "成分不符"): 1.0,
    ("描述/标注不符", "图片与实物不符"): 1.0,
    ("描述/标注不符", "发错款式"): 0.8,     # 要动仓储分拣
    ("描述/标注不符", "数量不符"): 0.8,
    # 缩水：要求预缩是工厂工艺，慢
    ("缩水/洗后变形", "缩水"): 0.5,
    ("缩水/洗后变形", "变形"): 0.5,
    ("缩水/洗后变形", "褪色"): 0.4,
    # 颜色：换图最快；换染缸慢
    ("颜色/色差", "实物与图不符"): 0.9,
    ("颜色/色差", "同款不同批色差"): 0.5,
    ("颜色/色差", "发错颜色"): 0.7,
    # 做工
    ("做工/细节", "线头"): 0.9,
    ("做工/细节", "侧缝位置/走线歪"): 0.8,
    ("做工/细节", "弹力带失效"): 0.6,
    ("做工/细节", "左右不对称"): 0.6,
    # 舒适度：方向相反，成本也完全不同
    ("舒适度/勒痕", "勒痕/过紧"): 0.6,
    ("舒适度/勒痕", "缝线硌人"): 0.7,
    ("舒适度/勒痕", "松垮/无弹力"): 0.5,
    ("舒适度/勒痕", "刺痒"): 0.5,
    ("舒适度/勒痕", "闷热"): 0.3,
}

ACTION = {
    "描述/标注不符": "逐条核对 listing 与实物规格（成分比例/尺码/件数/款式），矛盾处立刻改正；成分标注错误有合规+退货双风险，最高优先",
    "尺寸/版型": "按细分分别处理，不要笼统写『偏小』；先核对尺码表与实测数据是否一致",
    "缩水/洗后变形": "要求面料预缩/定型；洗标写清『冷水手洗、不可烘干』；五点写明洗涤预期",
    "耐久/开线/变形": "对差评集中批次抽检；要求工厂加车缝密度/回针；必要时换供应商",
    "材质/手感": "确认真实克重/成分与描述一致；先管预期（改五点），再谈换料",
    "颜色/色差": "补实物平铺图（非渲染图）；深色款加色差提示；核对混色装实际配色",
    "做工/细节": "把差评里的具体缺陷转成 QC 检查项",
    "舒适度/勒痕": "检查腰头/侧缝工艺；描述里给尺码选择建议",
    "支撑/效果": "补充效果说明与适用场景，用图讲清结构",
    "透气/闷热": "确认面料透气性，描述明确适用季节",
    "价格/性价比": "非产品缺陷，属定价/预期管理，低优先",
    "物流/包装": "非产品问题，转交仓配，不进改版清单",
    "其他": "样本不足，需人工看原文",
}

ACTION_BY_SUB = {
    ("尺寸/版型", "偏小"): "标题/五点写『偏小，建议大一选』；主图加尺码对照；核对各变体尺码是否错标",
    ("尺寸/版型", "偏大"): "核对尺码表与实际量法；五点写『偏大一码』；检查是否发错尺码",
    ("尺寸/版型", "尺码不一致"): "用实测数据重做尺码表，统一各变体基准；标注产地/批次差异",
    ("缩水/洗后变形", "缩水"): "要求面料预缩；洗标写『冷水手洗、不可烘干』；五点写明已做预缩",
    ("缩水/洗后变形", "变形"): "查定型工艺；洗标加『不可烘干』；出厂前做预缩+定型",
    ("缩水/洗后变形", "褪色"): "查染色牢度（水洗/摩擦）；加洗标提示；深色款先做留样测试",
    ("材质/手感", "整体品质下滑"): "查是否换料/换厂/降配：比对历史工单的克重与成分，要求供应商书面说明；必要时恢复原配方",
    ("材质/手感", "面料过薄"): "实测克重对照宣称值；把真实克重写进五点；低于同价位竞品时先管预期，再谈换料",
    ("材质/手感", "手感粗糙"): "改后整理工艺（柔软/丝光）；描述加『首次洗涤后更柔软』降低预期落差",
    ("材质/手感", "化学处理"): "确认后整理工艺与残留合规；描述明示处理方式，避免『化学味/不吸汗』联想",
    ("材质/手感", "皮肤过敏"): "乳胶/染料过敏是安全问题：核对弹力带与染料成分，换低敏材料；listing 标清材质",
    ("耐久/开线/变形", "开线脱线"): "查车缝密度/回针/线材；锁定差评集中批次抽检；要求工厂加严缝制 QC",
    ("耐久/开线/变形", "撕裂破损"): "抓接缝用力拉，看是线断还是布破——线断=车缝问题，布破=面料问题",
    ("耐久/开线/变形", "洗后变形"): "查定型与缩率；洗标加不可烘干；出厂前预缩",
    ("描述/标注不符", "成分不符"): "核对成分标注与实物（100% 棉 vs 混纺），立刻改正 listing；合规风险，最高优先",
    ("描述/标注不符", "图片与实物不符"): "换实物平铺图，去掉渲染图；标题/五点写清实际配色与件数",
    ("描述/标注不符", "发错款式"): "核对变体与仓内 SKU 映射，修正错发；检查混色/混款装分拣",
    ("描述/标注不符", "数量不符"): "核对包装数量与 listing；检查装箱单与拣货",
    ("颜色/色差", "实物与图不符"): "换实物平铺图，去掉渲染图；深色款加色差提示",
    ("颜色/色差", "同款不同批色差"): "把新旧两批放一起拍照比对，色差明显就分开卖",
    ("颜色/色差", "发错颜色"): "查混色装分拣逻辑与变体映射；包装上加颜色标识",
    ("做工/细节", "线头"): "查剪线工序与针距；把线头列入出货全检",
    ("做工/细节", "弹力带失效"): "抽 5 件，腰头拉开再松手，看回不回弹；不回弹就换弹力带供应商",
    ("做工/细节", "侧缝位置/走线歪"): "平铺看侧缝在不在正侧面、起针点对不对；歪了查裁片对位",
    ("做工/细节", "左右不对称"): "两件对叠看左右差多少；差了查裁片和工装",
    ("舒适度/勒痕", "勒痕/过紧"): "放松腰头/腿口弹力，或改宽边设计；尺码建议里提示",
    ("舒适度/勒痕", "松垮/无弹力"): "不是放松是加强：换宽弹力带/加密橡筋；核对有没有被降配",
    ("舒适度/勒痕", "缝线硌人"): "翻到里面看缝份多厚、朝哪边；改包缝或压平缝",
    ("舒适度/勒痕", "刺痒"): "查标签位置和缝份朝向；改印标；不行换更软的面料",
    ("舒适度/勒痕", "闷热"): "确认透气率；描述写清适用季节与场景",
}


def exec_for(aspect: str, sub: str) -> float:
    return EXEC_BY_SUB.get((aspect, sub), EXEC_W.get(aspect, 0.3))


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

    A: dict = defaultdict(lambda: {"n": 0, "sev": 0.0, "reviews": set(), "asins": set(), "ts": [], "ev": []})
    S: dict = defaultdict(lambda: {"n": 0, "sev": 0.0, "reviews": set(), "ev": []})
    todo: list[dict] = []      # 白名单覆盖不了 / 非产品问题 → 人工复核
    skipped = 0
    for r in rows:
        if not r["is_product_issue"]:
            skipped += 1
            continue
        for pp in r["pain_points"]:
            aspect, sev = pp["aspect"], pp["severity"]
            sub = (pp.get("sub_issue") or "其他").strip()
            a = A[aspect]
            a["n"] += 1
            a["sev"] += sev
            a["reviews"].add(r["review_id"])
            if r.get("asin"):
                a["asins"].add(r["asin"])
            if r.get("ts"):
                a["ts"].append(int(r["ts"]))
            if len(a["ev"]) < 3:
                a["ev"].append(pp["evidence"])
            s = S[(aspect, sub)]
            s["n"] += 1
            s["sev"] += sev
            s["reviews"].add(r["review_id"])
            if len(s["ev"]) < 3:
                s["ev"].append(pp["evidence"])
            if sub == "其他" or aspect == "其他":
                todo.append({"review_id": r["review_id"], "aspect": aspect,
                             "detail": pp.get("detail", ""), "evidence": pp["evidence"]})

    # 细分层：优先级分 = 次数 × 平均严重度 × 可执行性(按动作)
    subs: dict = {}
    for (aspect, sub), d in S.items():
        avg = d["sev"] / d["n"]
        subs[(aspect, sub)] = {
            "aspect": aspect, "sub": sub, "n": d["n"], "reviews": len(d["reviews"]),
            "avg_sev": avg, "exec": exec_for(aspect, sub),
            "score": d["n"] * avg * exec_for(aspect, sub),
            "ev": d["ev"],
        }

    # 块层：分数 = 各细分分数之和（不是"块次数×块均分×块权重"，否则又把动作混一起了）
    blocks = []
    for aspect, d in A.items():
        my = [s for k, s in subs.items() if k[0] == aspect]
        blocks.append({
            "aspect": aspect,
            "n": d["n"],
            "reviews": len(d["reviews"]),
            "asins": len(d["asins"]),
            "span": f"{ym(min(d['ts']))}~{ym(max(d['ts']))}" if d["ts"] else "—",
            "avg_sev": d["sev"] / d["n"],
            "score": sum(s["score"] for s in my),
            "score_plain": d["n"] * (d["sev"] / d["n"]),   # 只看频次×严重度（去掉可执行性）
            "subs": sorted(my, key=lambda s: -s["score"]),
            "ev": d["ev"],
        })
    blocks.sort(key=lambda x: (-x["score"], -x["n"]))
    plain_rank = {b["aspect"]: i for i, b in enumerate(sorted(blocks, key=lambda x: -x["score_plain"]), 1)}

    # 根因层：把「现象分类」重新聚合成「卖家要改的那件事」
    R: dict = defaultdict(lambda: {"n": 0, "sev": 0.0, "score": 0.0, "subs": {}, "ev": []})
    for (aspect, sub), s in subs.items():
        r = R[root_for(aspect, sub)]
        r["n"] += s["n"]
        r["sev"] += s["avg_sev"] * s["n"]
        r["score"] += s["score"]
        r["subs"][f"{aspect}·{sub}"] = s["n"]
        r["ev"].extend(s["ev"][:1])
    roots = sorted(
        ({"root": k, "avg_sev": v["sev"] / v["n"], **v} for k, v in R.items()),
        key=lambda x: -x["score"],
    )
    total_points = sum(r["n"] for r in roots) or 1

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
            L.append(
                f"- `{s['sub']}`（{s['n']} 次，均 {s['avg_sev']:.1f}，可执行 {s['exec']:.1f}）"
                f"→ {action_for(b['aspect'], s['sub'])}"
            )
        L += ["", "**原文证据**：", ""]
        for ev in b["ev"]:
            L.append(f"> {ev}")
            L.append("")
        L.append("")

    L += ["## 二、根因视图（改一件事，能消掉多少抱怨）", "",
          "分类是按「现象」切的，但你的动作是按「根因」走的；同一个根因会被切进好几个分类，各自都不起眼。", "",
          "| # | 根因 | 次数 | 均严重度 | 占比 | 拆自 |",
          "|---|---|---|---|---|---|"]
    for i, r in enumerate(roots[:6], 1):
        src = "、".join(f"{k}×{v}" for k, v in sorted(r["subs"].items(), key=lambda kv: -kv[1])[:3])
        L.append(f"| {i}. {r['root']} | **{r['n']}** | {r['avg_sev']:.1f} | "
                 f"{100.0 * r['n'] / total_points:.1f}% | {src} |")
    L += ["", "**对应动作**：", ""]
    for r in roots[:4]:
        L.append(f"- **{r['root']}**（{r['n']} 次）：{action_for_root(r['root'])}")
    L.append("")

    L += ["## 三、明细全表（按优先级）", "",
          "| # | 痛点 | 细分 | 次数 | 均严重度 | 可执行性 | 优先级分 |",
          "|---|---|---|---|---|---|---|"]
    flat = sorted(subs.values(), key=lambda s: -s["score"])
    for i, s in enumerate(flat, 1):
        L.append(f"| {i} | {s['aspect']} | {s['sub']} | {s['n']} | {s['avg_sev']:.1f} | {s['exec']:.1f} | {s['score']:.1f} |")

    L += ["", "## 四、排序稳健性（去掉可执行性会怎样）", "",
          "| 块 | 纯频次×严重度 | 名次(纯) | 加可执行性 | 名次(加权) | 谁在主导 |",
          "|---|---|---|---|---|---|"]
    for i, b in enumerate(blocks, 1):
        moved = plain_rank[b["aspect"]] - i
        driver = "数据" if abs(moved) <= 1 else ("权重↑" if moved > 0 else "权重↓")
        L.append(f"| {b['aspect']} | {b['score_plain']:.1f} | {plain_rank[b['aspect']]} | "
                 f"{b['score']:.1f} | {i} | {driver} |")
    L += ["",
          "> 说明：两列名次差得多，说明**结论由我设的权重决定，不是数据决定**——这类结论要标出来，不能当客观发现卖。",
          ""]

    todo_path = out.with_name(out.stem + "-待人工复核.md")
    if todo:
        T = [f"# {args.parent_asin} 待人工复核", "",
             f"共 {len(todo)} 条，来源：白名单覆盖不了（`其他`）或归类不明。", "",
             "| review_id | 分类 | 模型概括 | 原文证据 |", "|---|---|---|---|"]
        for t in todo:
            T.append(f"| {t['review_id']} | {t['aspect']} | {t['detail']} | {t['evidence']} |")
        todo_path.parent.mkdir(parents=True, exist_ok=True)
        todo_path.write_text("\n".join(T), encoding="utf-8")

    L += ["## 五、方法与局限", "",
          "- **抽样**：按 helpful_vote 排序 + 近 N 个月时间窗；**不是全量**",
          "- **归因**：LLM 受控 aspect + 白名单 sub_issue + evidence 逐字连续校验",
          "- **可执行性**：按“动作”给系数（`EXEC_BY_SUB`），是人工判断、可调，非客观事实",
          "- **未覆盖**：图片/视频评论、竞品对比、改版后的效果回看",
          f"- **待人工复核**：{len(todo)} 条（见 `{todo_path.name}`）",
          ""]

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L), encoding="utf-8")

    # 给 Agent 消费的结构化摘要（报告给人看，JSON 给程序看）
    summary = {
        "asin": args.parent_asin,
        "sample": {
            "reviews": len(rows),
            "points": sum(b["n"] for b in blocks),
            "variants": len(all_asins),
            "skipped_non_product": skipped,
            "span": [min(all_ts), max(all_ts)] if all_ts else [],
            "todo_manual_review": len(todo),
        },
        "blocks": [
            {"aspect": b["aspect"], "n": b["n"], "score": round(b["score"], 1),
             "avg_sev": round(b["avg_sev"], 2),
             "subs": [{"sub": s["sub"], "n": s["n"], "score": round(s["score"], 1)}
                      for s in b["subs"][:5]]}
            for b in blocks[:8]
        ],
        "roots": [
            {"root": r["root"], "n": r["n"],
             "pct": round(100.0 * r["n"] / total_points, 1),
             "action": action_for_root(r["root"])}
            for r in roots[:6]
        ],
        "report": str(out).replace("\\", "/"),
    }
    out.with_suffix(".json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"报告：{out}")
    if todo:
        print(f"待复核：{todo_path}（{len(todo)} 条）")
    for i, b in enumerate(blocks[: args.top], 1):
        top = " / ".join(f"{s['sub']}{s['n']}" for s in b["subs"][:3])
        print(f"  {i}. {b['aspect']:<12} 分={b['score']:5.1f} n={b['n']:<3} [{top}]")


if __name__ == "__main__":
    main()
