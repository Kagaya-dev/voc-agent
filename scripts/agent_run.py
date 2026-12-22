"""命令行跑一轮完整 Agent：规划 → 调工具 → 归因 → 提动作 →（人批）→ 改版单 → 回看 → 记忆。

示例：
    # 跑一轮，批准 A1 A2
    uv run python scripts/agent_run.py --asin B07PYB8F1G --approve A1,A2 --note "先改尺码和文案"

    # 只跑规划和归因，全部拒绝（看报告长什么样）
    uv run python scripts/agent_run.py --asin B07PYB8F1G --approve ""
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from voc_agent.graph import run  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asin", required=True)
    ap.add_argument("--months", type=int, default=24)
    ap.add_argument("--limit", type=int, default=120, help="抽取上限；已有抽取结果会复用")
    ap.add_argument("--approve", default="", help="逗号分隔的动作 id，如 A1,A2；空=全部拒绝")
    ap.add_argument("--note", default="", help="审批备注，会写进改版单")
    args = ap.parse_args()

    approved = [x.strip() for x in args.approve.split(",") if x.strip()]
    st = run(args.asin, months=args.months, limit=args.limit,
             approved=approved, note=args.note)

    keep = {k: st.get(k) for k in ("hops", "executed", "plan_path", "approval", "cost")}
    print(json.dumps(keep, ensure_ascii=False, indent=2))
    print(f"\nAgent 报告：reports/{args.asin}-agent.md")
    if st.get("plan_path"):
        print(f"改版单：{st['plan_path']}")
    memo = Path(f"data/memory/{args.asin}.json")
    print(f"记忆：{memo} {'✓' if memo.exists() else '✗'}")


if __name__ == "__main__":
    main()
