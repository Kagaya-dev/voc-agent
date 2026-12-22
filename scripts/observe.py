"""回看：改版单执行后（真实场景是 30/60 天），重算被批准根因的提及率，与基线比较。

它和 graph 里的 `observe` 节点的分工：
  - graph 的 observe：跑完就在同一轮里出一份"基线"，防止"提完建议就没人管"
  - 本脚本：**隔一段时间再跑一次**，这才是闭环的最后一环（真实数据到了才叫回看）

用法：
    uv run python scripts/observe.py --asin B07PYB8F1G
    uv run python scripts/observe.py --asin B07PYB8F1G --days 30
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from voc_agent import actions as actlib  # noqa: E402
from voc_agent import memory  # noqa: E402
from voc_agent.tools import dispatch  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asin", required=True)
    ap.add_argument("--days", type=int, default=90, help="对比窗口天数（近 N 天 vs 前 N 天）")
    ap.add_argument("--no-write", action="store_true", help="只看，不写 memory")
    args = ap.parse_args()

    plan_file = ROOT / "data" / "actions" / f"{args.asin}.json"
    if not plan_file.exists():
        raise SystemExit(f"没有改版单记录 {plan_file}：先跑 scripts/agent_run.py")
    plan = json.loads(plan_file.read_text(encoding="utf-8"))
    approved = plan.get("approved") or []
    roots = [a["root"] for a in plan.get("actions") or [] if a["id"] in approved]
    if not roots:
        raise SystemExit("改版单里没有已批准的动作，没什么可回看的")

    rows = []
    for root in roots:
        kw = actlib.ROOT_KEYWORDS.get(root) or []
        if not kw:
            rows.append({"root": root, "trend": {"available": False, "reason": "无关键词表"}})
            continue
        res = dispatch("theme_trend", {"keywords": kw, "days": args.days}, {"asin": args.asin})
        rows.append({"root": root, "trend": res.get("data") if res["ok"] else {"error": res.get("error")}})

    L = [f"# {args.asin} · 改版效果回看", "",
         f"- 口径：近 {args.days} 天 vs 前 {args.days} 天（差评文本里关键词提及率）",
         f"- 批准动作：{', '.join(approved)}",
         "- **边界**：这是「窗口对比」，不是 A/B；若期间有促销/换季/竞品动作，变化不能全算改版的功劳。",
         "",
         "| 根因 | 近窗口提及率 | 前窗口 | Δ | 结论 |",
         "|---|---|---|---|---|"]
    for r in rows:
        t = r["trend"]
        if "recent" not in t:
            L.append(f"| {r['root']} | — | — | — | {t.get('error') or t.get('reason')} |")
            continue
        d = t.get("rate_delta_pct")
        if t.get("small_sample"):
            verdict = "样本小，不下结论"
        elif d is None:
            verdict = "无基线可比"
        elif d <= -10:
            verdict = "**改善**（提及率明显下降）"
        elif d >= 10:
            verdict = "**恶化**（优先复查这次改版）"
        else:
            verdict = "无显著变化"
        L.append(f"| {r['root']} | {100 * t['recent']['rate']:.1f}% | "
                 f"{100 * t['prior']['rate']:.1f}% | {d if d is not None else '—'}% | {verdict} |")

    out = ROOT / "reports" / f"{args.asin}-observe.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L[-len(rows) - 1:]))

    if not args.no_write:
        p = memory.save_observation(args.asin, {
            "days": args.days, "approved": approved,
            "items": [{"root": r["root"], "trend": r["trend"]} for r in rows],
            "report": str(out).replace("\\", "/"),
        })
        print(f"\n已写入记忆：{p}")
    print(f"报告：{out}")


if __name__ == "__main__":
    main()
