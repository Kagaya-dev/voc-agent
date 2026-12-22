"""评测门禁：绝对值可以吵，**相对上一次的跌幅**不能吵。

设计意图（这是"评测是流程，不是一次性动作"的落地）：
1. 跑 golden set（或 `--no-run` 只比较已有记录）；
2. 拿同 dataset 最近两条记录比：top-1 掉 > 5pt、evidence_hit < 95%、macro-F1 掉 > 0.05 → 红；
3. 门禁只在**真的有上一次读数**时生效：第一次跑没有基线，不该假装通过也不该假装失败。

用法：
    uv run python scripts/eval_gate.py --run          # CI 每夜跑
    uv run python scripts/eval_gate.py --no-run       # 本地校验阈值逻辑，不花钱
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from voc_agent import pg  # noqa: E402


def latest(dataset: str, n: int = 2) -> list[dict]:
    return pg.q(
        # macro-F1 没有独立列，存在 metrics jsonb 里（当初只把主指标提升成列）
        """SELECT id, top1_acc, micro_f1, evidence_hit, n, created_at,
                  (metrics ->> 'macro_f1')::float AS macro_f1
           FROM eval_runs WHERE dataset = %s ORDER BY id DESC LIMIT %s""",
        (dataset, n),
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="golden-30-v1")
    ap.add_argument("--run", dest="run_eval", action="store_true")
    ap.add_argument("--no-run", dest="run_eval", action="store_false")
    ap.set_defaults(run_eval=True)
    ap.add_argument("--max-top1-drop", type=float, default=5.0)
    ap.add_argument("--max-macro-f1-drop", type=float, default=0.05)
    ap.add_argument("--min-evidence", type=float, default=95.0)
    ap.add_argument("--min-top1", type=float, default=55.0)
    a = ap.parse_args()

    if a.run_eval:
        cmd = [sys.executable, "scripts/evaluate.py", "--dataset", a.dataset]
        # 换个明确的前缀，免得和抽取日志混在一起
        print("[gate] 跑评测：", " ".join(cmd[1:]))
        p = subprocess.run(cmd, cwd=ROOT, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        if p.returncode != 0:
            print("[gate] ❌ 评测进程失败（不是阈值问题，是跑不起来/超时/鉴权）")
            return 2

    rows = latest(a.dataset, 2)
    if not rows:
        print(f"[gate] ❌ 没有 {a.dataset} 的评测记录")
        return 2

    cur = rows[0]
    print(f"[gate] 当前：id={cur['id']} top1={cur['top1_acc']}% macroF1={cur['macro_f1']} "
          f"evidence={cur['evidence_hit']}% n={cur['n']}")

    violations: list[str] = []
    if float(cur["top1_acc"]) < a.min_top1:
        violations.append(f"top-1 {cur['top1_acc']}% 低于下限 {a.min_top1}%")
    if cur["evidence_hit"] is not None and float(cur["evidence_hit"]) < a.min_evidence:
        violations.append(f"证据命中率 {cur['evidence_hit']}% 低于 {a.min_evidence}%")

    if len(rows) >= 2:
        prev = rows[1]
        d_top1 = float(cur["top1_acc"]) - float(prev["top1_acc"])
        d_f1 = float(cur["macro_f1"] or 0) - float(prev["macro_f1"] or 0)
        print(f"[gate] 对比上一次 id={prev['id']}：Δtop1={d_top1:+.2f}pt ΔmacroF1={d_f1:+.3f}")
        if -d_top1 > a.max_top1_drop:
            violations.append(f"top-1 相比上次跌 {-d_top1:.2f}pt（阈值 {a.max_top1_drop}）")
        if -d_f1 > a.max_macro_f1_drop:
            violations.append(f"macro-F1 相比上次跌 {-d_f1:.3f}（阈值 {a.max_macro_f1_drop}）")
    else:
        print("[gate] ⚠️ 没有历史基线：本次只记录，不做涨跌判定")

    if violations:
        print("[gate] ❌ 门禁未通过：")
        for v in violations:
            print("   -", v)
        return 1

    print("[gate] ✅ 通过")
    print(json.dumps({"id": cur["id"], "top1_acc": float(cur["top1_acc"]),
                      "macro_f1": float(cur["macro_f1"] or 0),
                      "evidence_hit": float(cur["evidence_hit"] or 0)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
