"""离线证据审计：不重新调用模型，只重算 review_id 空间，逐条核对 evidence 是否真的在原文里。

为什么单独一个脚本：
  1) 抽取脚本跑完就打不出明细了（进程退出），审计要能随时重跑
  2) 审计属于"质检"，不该和"生成"耦合 —— 换模型、换提示词后都能跑同一套
  3) 面试时"我有一个独立的证据审计步骤，命中率 X%"比"我让它别编"可信得多

用法：
    uv run python scripts/verify_evidence.py --parent-asin B07PYB8F1G --limit 960
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from extract import load_reviews  # noqa: E402

MIN_EV_LEN = 20


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parent-asin", required=True)
    ap.add_argument("--limit", type=int, default=960, help="必须与抽取时一致，否则 review_id 会错位")
    ap.add_argument("--recent-months", type=int, default=24)
    ap.add_argument("--in", dest="inp", default=None)
    ap.add_argument("--show", type=int, default=8)
    args = ap.parse_args()

    inp = Path(args.inp or f"data/extracted/{args.parent_asin}.jsonl")
    rows = [json.loads(s) for s in inp.read_text(encoding="utf-8").splitlines() if s.strip()]
    df = load_reviews("data/reviews.parquet", args.parent_asin, args.limit, args.recent_months)
    df = df.drop_duplicates(subset=["text"], keep="first").reset_index(drop=True)
    texts = {int(r.review_id): (r.text or "") for r in df.itertuples()}

    hit = miss = short = orphan = 0
    bad: list[str] = []
    for r in rows:
        origin = texts.get(int(r["review_id"]), "").lower()
        if not origin:
            orphan += 1                      # 这条不在当前 id 空间里（参数变了/续跑残留）
            continue
        for pp in r["pain_points"]:
            ev = (pp.get("evidence") or "").strip()
            if len(ev) < MIN_EV_LEN:
                short += 1
                bad.append(f"[过短 {len(ev)}] id={r['review_id']} 「{ev}」")
            elif ev.lower() in origin:
                hit += 1
            else:
                miss += 1
                bad.append(f"[不在原文] id={r['review_id']} 「{ev[:60]}」")

    total = hit + miss + short
    print(f"记录 {len(rows)} 条 / 痛点 {total} 个（另有 {orphan} 条找不到原文，已跳过）")
    if total:
        print(f"证据命中率：{100.0 * hit / total:.1f}%   改写/拼接：{miss}   过短：{short}")
    for b in bad[: args.show]:
        print("  ", b)
    if len(bad) > args.show:
        print(f"   ...还有 {len(bad) - args.show} 条")


if __name__ == "__main__":
    main()
