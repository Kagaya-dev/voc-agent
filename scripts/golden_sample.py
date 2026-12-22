"""从模型输出里抽 30 条，生成一份"盲标"工作单（CSV，Excel 直接开）。

目的：没有人工标注，就没有"准确率"这个数字；没有数字，简历只能写"实现了"。
做法：抽 30 条评论 + 一条不给模型结论的空白行；你只填"你认为是哪个 aspect"，
      再去 evaluate.py 和模型答案对比 —— 这 30 条就是你的 golden set v1。

用法：
    uv run python scripts/golden_sample.py --parent-asin B07PYB8F1G --n 30
    # 标完另存 data/golden/<asin>.csv（gold_label / gold_sub 两列）
    uv run python scripts/evaluate.py --parent-asin B07PYB8F1G
"""

import argparse
import csv
import json
import random
from pathlib import Path

ASPECTS = ["尺寸/版型", "缩水/洗后变形", "材质/手感", "舒适度/勒痕", "支撑/效果",
           "耐久/开线/变形", "颜色/色差", "做工/细节", "描述/标注不符", "透气/闷热",
           "价格/性价比", "物流/包装", "其他"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parent-asin", required=True)
    ap.add_argument("--in", dest="inp", default=None)
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--seed", type=int, default=7, help="固定种子，保证可复现")
    args = ap.parse_args()

    inp = Path(args.inp or f"data/extracted/{args.parent_asin}.jsonl")
    rows = [json.loads(s) for s in inp.read_text(encoding="utf-8").splitlines() if s.strip()]
    if not rows:
        raise SystemExit(f"{inp} 为空")

    random.seed(args.seed)
    pick = random.sample(rows, min(args.n, len(rows)))
    out = Path(f"data/golden/{args.parent_asin}-workorder.csv")
    out.parent.mkdir(parents=True, exist_ok=True)

    with out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["review_id", "评论的差评要点（模型给的，供参考）",
                    "gold_label（你填：只填 1 个主痛点）", "gold_sub（你填：更细一句话）",
                    "是不是产品问题（y/n）", "备注"])
        for r in pick:
            pk = "；".join(f"{p['aspect']}:{p.get('detail', '')}" for p in r["pain_points"][:3])
            w.writerow([r["review_id"], pk, "", "", "", ""])

    print(f"工作单已生成：{out}")
    print(f"可选 aspect：{' / '.join(ASPECTS)}")
    print("填完把文件另存为 data/golden/%s.csv（保留 review_id/gold_label 两列即可）" % args.parent_asin)


if __name__ == "__main__":
    main()
