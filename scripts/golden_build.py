"""构造 golden set v1 的**盲标工作单**：只给原文，不给模型结论。

    uv run python scripts/golden_build.py --parent-asin B07PYB8F1G --n 30

产出：
  data/golden/blind.jsonl     给 evaluate.py 用（文本 + key）
  data/golden/workorder.csv   给人标（Excel 打开，填 label / is_product_issue 两列）

为什么要"盲"：如果工作单上已经有模型的判断，标注者会被锚定，
标出来的"准确率"测的是"人是否同意模型"，不是"模型是否正确"。这是评测里最常见的自欺。
分层抽样（1/2/3 星各三分之一）是为了避免把 30 条全抽成 1 星——真实输入是混合的。
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
ASPECTS = ["尺寸/版型", "缩水/洗后变形", "材质/手感", "舒适度/勒痕", "支撑/效果",
           "耐久/开线/变形", "颜色/色差", "做工/细节", "描述/标注不符", "透气/闷热",
           "价格/性价比", "物流/包装", "其他"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parquet", default=str(ROOT / "data" / "reviews.parquet"))
    ap.add_argument("--parent-asin", default="B07PYB8F1G")
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    con = duckdb.connect()
    df = con.execute(
        """SELECT asin, title, text, rating FROM read_parquet(?)
           WHERE parent_asin = ? AND rating <= 3 AND length(coalesce(text, '')) > 60""",
        [args.parquet, args.parent_asin]).df()
    if len(df) < args.n:
        raise SystemExit(f"可用评论 {len(df)} 条，不足 {args.n}")

    per = max(1, args.n // 3)
    picks = []
    for rating in (1.0, 2.0, 3.0):
        sub = df[df["rating"] == rating]
        take = sub.sample(min(per, len(sub)), random_state=args.seed).to_dict("records")
        picks.extend(take)
    # 不够 n 就用剩余随机补（同一 seed，可复现）
    if len(picks) < args.n:
        rest = df.drop(df.index[:0])
        picks.extend(rest.sample(args.n - len(picks), random_state=args.seed + 1)
                     .to_dict("records"))
    picks = picks[: args.n]

    gold_dir = ROOT / "data" / "golden"
    gold_dir.mkdir(parents=True, exist_ok=True)
    blind = gold_dir / "blind.jsonl"
    with blind.open("w", encoding="utf-8") as f:
        for i, r in enumerate(picks):
            f.write(json.dumps({
                "key": f"{args.parent_asin}:{i:02d}",
                "asin": r["asin"],
                "rating": int(r["rating"]),
                "title": r["title"],
                "text": r["text"],
            }, ensure_ascii=False) + "\n")

    wo = gold_dir / "workorder.csv"
    with wo.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["key", "rating", "text", "aspect（填 1 个）", "is_product_issue(y/n)", "备注"])
        for i, r in enumerate(picks):
            w.writerow([f"{args.parent_asin}:{i:02d}", int(r["rating"]), r["text"], "", "", ""])

    print(f"[golden] {len(picks)} 条 → {blind}")
    print(f"[golden] 工作单 → {wo}")
    print(f"[golden] 可选 aspect：{' / '.join(ASPECTS)}")


if __name__ == "__main__":
    main()
