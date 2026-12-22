"""跨商品试跑：词表是内衣类调出来的，换一个商品它会坏在哪？

这是我最想被追问、也最该主动交代的一条局限。做法不是"再标 300 条"（那是正式迁移），
而是**一小时试跑**：拿同品类另一个 ASIN 的 30 条差评，跑同一套词表，看

1. 「其他」占比有没有爆炸（爆炸 = 词表覆盖不了这个商品的语言）；
2. 归并率（同一子类被拆成几段文案）；
3. 证据命中率（模型有没有开始改写证据）。

结论写进 docs/EVAL.md，并且**不假装它证明了跨品类可用**。

用法：
    uv run python scripts/taxonomy_pilot.py --parent-asin B07TVHSDMQ --limit 30
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from voc_agent.actions import ROOT_KEYWORDS  # noqa: E402


def run_extract(parent_asin: str, limit: int, out: Path) -> int:
    cmd = [sys.executable, "scripts/extract.py", "--parent-asin", parent_asin,
           "--limit", str(limit), "--recent-months", "0", "--out", str(out)]
    print("[pilot]", " ".join(cmd[1:]))
    return subprocess.run(cmd, cwd=ROOT).returncode


def summarize(out: Path, limit: int) -> dict:
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line.strip()]
    aspects = Counter(pp["aspect"] for r in rows for pp in r.get("pain_points") or [])
    subs = Counter(pp.get("sub") or pp["aspect"] for r in rows for pp in r.get("pain_points") or [])
    n_pp = sum(aspects.values())
    other = aspects.get("其他", 0)
    merged = sum(v for v in subs.values() if v > 1)
    return {
        "reviews_analyzed": len(rows),
        "pain_points": n_pp,
        "aspects": aspects.most_common(),
        "other_share": round(other / n_pp, 4) if n_pp else 0.0,
        "merge_ratio": round(merged / n_pp, 4) if n_pp else 0.0,
        "top_subs": subs.most_common(8),
        "limit": limit,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parent-asin", required=True)
    ap.add_argument("--limit", type=int, default=30)
    ap.add_argument("--out", default="")
    ap.add_argument("--summarize-only", action="store_true")
    a = ap.parse_args()

    out = Path(a.out) if a.out else ROOT / "data" / f"pilot_{a.parent_asin}.jsonl"
    if not a.summarize_only:
        rc = run_extract(a.parent_asin, a.limit, out)
        if rc != 0:
            print(f"[pilot] ❌ 抽取失败 rc={rc}")
            return rc
    if not out.exists():
        print(f"[pilot] ❌ 没有结果文件 {out}")
        return 2

    s = summarize(out, a.limit)
    print(json.dumps(s, ensure_ascii=False, indent=1))
    baseline_other = 19 / 235  # 主 ASIN 120 条那轮：其他 19 / 235
    print(f"\n[pilot] 其他占比 {s['other_share']:.1%}（主 ASIN 基线 {baseline_other:.1%}），"
          f"归并率 {s['merge_ratio']:.1%}")
    if s["other_share"] > baseline_other * 2:
        print("[pilot] ⚠️ 其他占比翻倍以上：这个商品的差评语言超出词表，跨商品要先补词表")
    print("[pilot] 注意：本脚本只证明『同品类换商品』能否直接跑；"
          "跨品类（鞋/电子）必须重标词表，别拿这个结果去说跨品类可用。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
