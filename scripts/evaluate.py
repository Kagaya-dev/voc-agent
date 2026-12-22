"""golden set 评测：top-1 准确率 / macro·micro-F1 / 证据命中率 / 产品问题 F1。

    uv run python scripts/evaluate.py --dataset golden-30-v1

流程：读 blind.jsonl（盲标语料）→ 用与线上**同一套提示词**跑抽取 → 与 labels.jsonl 对比
→ 写 docs/EVAL.md + eval_runs/eval_labels 表（每次评测留痕，涨跌可追）。

三个诚实说明（写进 EVAL.md，面试也会问）：
1. 单标签多分类下 micro-F1 恒等于准确率，所以同时给 macro-F1（长尾类别才看得出来）。
2. top1 只评"第一条痛点"，多痛点评论里第二、第三条不参与打分。
3. 30 条、单人标注、单 ASIN —— 这是 v1 的规模，够用来防回归，不够用来宣称泛化。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import extract as ex  # noqa: E402  （复用线上提示词与调用逻辑，避免"评测的提示词"和"线上的"分叉）
from openai import OpenAI  # noqa: E402

from voc_agent import pg  # noqa: E402
from voc_agent.taxonomy import BatchAnalysis  # noqa: E402

ASPECTS = [a.value for a in ex.Aspect]


def load_jsonl(p: Path) -> list[dict]:
    return [json.loads(s) for s in p.read_text(encoding="utf-8").splitlines() if s.strip()]


def make_client() -> OpenAI:
    return OpenAI(api_key=os.environ["DEEPSEEK_API_KEY"],
                  base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"))


def predict(items: list[dict], client: OpenAI) -> tuple[dict[int, object], int, int]:
    preds: dict[int, object] = {}
    pin = pout = 0
    for start in range(0, len(items), ex.BATCH):
        chunk = items[start:start + ex.BATCH]
        payload = [{"review_id": start + j, "asin": it["asin"], "ts": 0,
                    "rating": it["rating"], "title": it["title"], "text": it["text"]}
                   for j, it in enumerate(chunk)]
        for attempt in (1, 2, 3):
            try:
                batch, a, b = ex.call_once(client, payload)
                assert isinstance(batch, BatchAnalysis)
                pin += a
                pout += b
                for it in batch.items:
                    preds[it.review_id] = it
                break
            except Exception as e:  # noqa: BLE001
                print(f"  批次 {start} 第 {attempt} 次失败：{type(e).__name__}: {e}"[:160])
                time.sleep(2 * attempt)
        else:
            for j in range(len(chunk)):
                preds[start + j] = None
    return preds, pin, pout


def prf(pairs: list[tuple[str, str]]) -> tuple[float, float, float, dict]:
    """单标签多分类的 P/R/F1（macro 与 micro）。pairs = [(gold, pred)]"""
    labels = sorted({g for g, _ in pairs} | {p for _, p in pairs})
    tp = Counter()
    fp = Counter()
    fn = Counter()
    for g, p in pairs:
        if g == p:
            tp[g] += 1
        else:
            fp[p] += 1
            fn[g] += 1
    per = {}
    for lab in labels:
        t, f, n = tp[lab], fp[lab], fn[lab]
        prec = t / (t + f) if t + f else 0.0
        rec = t / (t + n) if t + n else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        per[lab] = {"n": t + n, "p": round(prec, 3), "r": round(rec, 3), "f1": round(f1, 3)}
    micro_p = sum(tp.values()) / max(1, sum(tp.values()) + sum(fp.values()))
    micro_r = sum(tp.values()) / max(1, sum(tp.values()) + sum(fn.values()))
    micro_f1 = 2 * micro_p * micro_r / max(1e-9, micro_p + micro_r)
    macro_f1 = sum(v["f1"] for v in per.values()) / max(1, len(per))
    return round(micro_f1, 4), round(macro_f1, 4), round(micro_r, 4), per


def evidence_hit(text: str, pp) -> bool:
    e = " ".join(pp.evidence.split()).lower()
    t = " ".join(text.split()).lower()
    return len(e) >= 12 and e in t


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="golden-30-v1")
    ap.add_argument("--prompt-version", default=os.getenv("PROMPT_VERSION", "extract-v3"))
    ap.add_argument("--golden-dir", default=str(ROOT / "data" / "golden"))
    args = ap.parse_args()

    gdir = Path(args.golden_dir)
    blind = load_jsonl(gdir / "blind.jsonl")
    labels = {x["key"]: x for x in load_jsonl(gdir / "labels.jsonl")}
    missing = [b["key"] for b in blind if b["key"] not in labels]
    if missing:
        raise SystemExit(f"还有 {len(missing)} 条没标：{missing}")

    print(f"[eval] {len(blind)} 条，调用抽取中…")
    client = make_client()
    t0 = time.time()
    preds, pin, pout = predict(blind, client)
    dt = time.time() - t0

    rows = []
    for i, b in enumerate(blind):
        pr = preds.get(i)
        gold = labels[b["key"]]["aspect"]
        pred_list = [p.aspect.value for p in (pr.pain_points if pr else [])]
        rows.append({
            "key": b["key"], "gold": gold, "gold_product": bool(labels[b["key"]]["is_product_issue"]),
            "pred_list": pred_list, "pred": pred_list[0] if pred_list else "其他",
            "pred_product": bool(pr.is_product_issue) if pr else True,
            "ok": pr is not None, "text": " ".join(b["text"].split())[:200],
        })

    scored = [r for r in rows if r["ok"]]
    acc = sum(r["gold"] == r["pred"] for r in scored) / max(1, len(scored))
    any_acc = sum(r["gold"] in r["pred_list"] for r in scored) / max(1, len(scored))
    micro, macro, recall, per = prf([(r["gold"], r["pred"]) for r in scored])

    # 产品问题（二分类，正类=y）
    tp = sum(r["gold_product"] and r["pred_product"] for r in scored)
    fp = sum((not r["gold_product"]) and r["pred_product"] for r in scored)
    fn = sum(r["gold_product"] and (not r["pred_product"]) for r in scored)
    prod_p = tp / max(1, tp + fp)
    prod_r = tp / max(1, tp + fn)
    prod_f1 = 2 * prod_p * prod_r / max(1e-9, prod_p + prod_r) if tp else 0.0

    ev_total = ev_hit_n = 0
    for i, b in enumerate(blind):
        pr = preds.get(i)
        if not pr:
            continue
        for pp in pr.pain_points:
            ev_total += 1
            ev_hit_n += bool(evidence_hit(b["text"], pp))
    ev_rate = ev_hit_n / max(1, ev_total)

    errors = [(r["gold"], r["pred"]) for r in scored if r["gold"] != r["pred"]]
    conf = Counter(errors).most_common(6)

    metrics = {
        "n": len(scored), "n_total": len(blind), "top1_acc": round(acc, 4),
        "any_hit_acc": round(any_acc, 4), "micro_f1": micro, "macro_f1": macro,
        "evidence_hit": round(ev_rate, 4), "evidence_points": ev_total,
        "product_issue": {"p": round(prod_p, 3), "r": round(prod_r, 3), "f1": round(prod_f1, 3)},
        "per_aspect": per, "confusion": [{"gold": g, "pred": p, "n": n} for (g, p), n in conf],
        "tokens": {"prompt": pin, "completion": pout, "total": pin + pout},
        "elapsed_s": round(dt, 1),
        "model": ex.MODEL, "prompt_version": args.prompt_version,
        "errors": [{"key": r["key"], "gold": r["gold"], "pred": r["pred"], "text": r["text"]}
                   for r in scored if r["gold"] != r["pred"]][:8],
    }
    print(json.dumps({k: metrics[k] for k in ("n", "top1_acc", "macro_f1", "evidence_hit")},
                     ensure_ascii=False))

    # ---------- 落库：评测留痕 + 人工标注入库（同一份真相，供后续回归）
    if pg.available():
        for r in rows:
            pg.x("""INSERT INTO eval_labels (dataset, review_key, aspect, is_product_issue, annotator)
                    VALUES (%s, %s, %s, %s, 'human')
                    ON CONFLICT (dataset, review_key)
                    DO UPDATE SET aspect = EXCLUDED.aspect,
                                  is_product_issue = EXCLUDED.is_product_issue""",
                 [args.dataset, r["key"], r["gold"], r["gold_product"]])
        pg.x("""INSERT INTO eval_runs (dataset, model, prompt_version, n, top1_acc, micro_f1,
                                      evidence_hit, metrics)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)""",
             [args.dataset, ex.MODEL, args.prompt_version, len(scored),
              round(acc * 100, 2), round(micro * 100, 2), round(ev_rate * 100, 2),
              json.dumps(metrics, ensure_ascii=False)])

    # ---------- docs/EVAL.md
    lines = [f"# 评测报告 · {args.dataset}", "",
             f"> 生成 {datetime.now():%Y-%m-%d %H:%M}　模型 `{ex.MODEL}`　提示词 `{args.prompt_version}`"
             f"　用时 {dt:.0f}s　tokens {pin + pout}", "",
             "## 一、数据集怎么来的", "",
             "- 从真实数据集 `McAuley-Lab/Amazon-Reviews-2023` 的同一父体下，按 1/2/3 星各三分之一分层抽 30 条差评；",
             "- **盲标**：工作单只给原文，不给模型结论（避免被模型锚定，标出来的是「模型对不对」而不是「人同不同意模型」）；",
             "- 标注口径：只标 1 个主痛点 + 是否是产品问题；单标注人（运营经验），无仲裁；",
             "- 同一批盲标语料 = 回归集，改提示词/换模型后重跑本脚本即可对比涨跌。", "",
             "## 二、结果", "",
             "| 指标 | 值 | 说明 |", "|---|---|---|",
             f"| top-1 准确率 | **{acc * 100:.1f}%** | 第一条痛点是否等于人工标的主痛点 |",
             f"| 任一命中率 | {any_acc * 100:.1f}% | 人工标的主痛点在模型给出的多条里出现即可 |",
             f"| micro-F1 | {micro:.3f} | 单标签多分类下恒等于准确率（如实列出） |",
             f"| macro-F1 | **{macro:.3f}** | 长尾类别才看得出来，比准确率严格 |",
             f"| 证据命中率 | **{ev_rate * 100:.1f}%** | {ev_hit_n}/{ev_total} 条 evidence 逐字出现在原文中 |",
             f"| 产品问题 F1 | {prod_f1:.3f} | P={prod_p:.3f} R={prod_r:.3f}（正类=产品问题） |", "",
             "## 三、分类别表现", "",
             "| 主题 | 样本 | P | R | F1 |", "|---|---|---|---|---|"]
    for lab, v in sorted(per.items(), key=lambda kv: -kv[1]["n"]):
        lines.append(f"| {lab} | {v['n']} | {v['p']:.2f} | {v['r']:.2f} | {v['f1']:.2f} |")

    lines += ["", "## 四、主要混淆（真实错误，不藏）", "",
              "| 人工标 | 模型判 | 次数 |", "|---|---|---|"]
    for (g, p), n in conf:
        lines.append(f"| {g} | {p} | {n} |")

    lines += ["", "## 五、失败样例", ""]
    for e in metrics["errors"][:5]:
        lines += [f"- `{e['key']}` 人工={e['gold']} / 模型={e['pred']}", f"  > {e['text'][:160]}…"]

    lines += ["", "## 六、局限（写清楚，比藏起来可信）", "",
              "1. 30 条、单 ASIN、单人标注：够做回归门禁，不够支撑「泛化到全类目」的说法；",
              "2. top-1 只看第一条痛点，多痛点评论的其余条目不参与打分；",
              "3. 证据命中率只证明「逐字引用」，不证明「语义正确」——引用对了但推理错，仍算命中；",
              "4. 评测用的是线上同一套提示词，提示词一改必须重跑，否则数字失效。", ""]
    ev = ROOT / "docs" / "EVAL.md"
    ev.parent.mkdir(parents=True, exist_ok=True)
    ev.write_text("\n".join(lines), encoding="utf-8")
    print(f"[eval] 已写 {ev}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
