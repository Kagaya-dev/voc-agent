"""并发压测：真实投递 N 个作业，量出吞吐 / 排队 P50·P95 / 执行 P50·P95 / 限流命中。

    uv run python scripts/loadtest.py --n 12 --limit 20 --asins 6 --dupes 2

前提：db 起好、**至少一个 worker 在跑**（建议两个进程，才能看到"抢单"）。
数据用独立租户 `bench`，跑完不污染 demo 的数据；
`--keep` 保留结果，默认清掉上一次 bench 数据再开始。

为什么不用 Locust/JMeter：
  这里的瓶颈不是 HTTP，是**模型配额与图执行**。压测要量的是"排队多久、跑多久、
  限流挡了几次、僵尸有没有被回收"，这些只有贴着队列才能测准。
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from voc_agent import pg, service  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "data" / "bench_asins.json"


def pct(vals: list[float], p: float) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    if len(s) == 1:
        return round(s[0], 2)
    k = (len(s) - 1) * p
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return round(s[f] + (s[c] - s[f]) * (k - f), 2)


def pick_asins(k: int, min_reviews: int = 220) -> list[str]:
    """从真实数据集里挑有足够差评的 ASIN（只查一次，结果缓存）。"""
    if CACHE.exists():
        pool = json.loads(CACHE.read_text(encoding="utf-8"))
        if len(pool) >= k:
            return pool[:k]
    import duckdb

    con = duckdb.connect()
    rows = con.execute(
        """SELECT parent_asin FROM read_parquet(?)
           WHERE rating <= 3 AND length(coalesce(text, '')) > 40
           GROUP BY 1 HAVING count(*) >= ? ORDER BY count(*) DESC LIMIT 40""",
        [str(ROOT / "data" / "reviews.parquet"), min_reviews]).fetchall()
    pool = [r[0] for r in rows]
    CACHE.write_text(json.dumps(pool), encoding="utf-8")
    if len(pool) < k:
        raise SystemExit(f"可选 ASIN 不足：{len(pool)} < {k}")
    return pool[:k]


def clean_bench() -> None:
    pg.x("DELETE FROM jobs WHERE tenant_id = 'bench'")
    pg.x("DELETE FROM runs WHERE tenant_id = 'bench'")
    pg.x("UPDATE jobs SET status = 'failed', error = '[loadtest] 清理' "
         "WHERE status = 'running' AND tenant_id <> 'bench' AND created_at > now() - interval '1 hour'"
         " AND false")  # 占位：不碰非 bench 的 running，避免误伤


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=12, help="投递的作业数")
    ap.add_argument("--limit", type=int, default=20, help="每个 run 分析多少条差评")
    ap.add_argument("--asins", type=int, default=6, help="不同 ASIN 数")
    ap.add_argument("--dupes", type=int, default=2, help="额外重复投递次数（验证同 ASIN 互斥）")
    ap.add_argument("--timeout", type=int, default=1200)
    ap.add_argument("--keep", action="store_true", help="保留 bench 历史数据")
    args = ap.parse_args()

    if not pg.available():
        print("[loadtest] 数据库不可用", flush=True)
        return 1
    if not args.keep:
        clean_bench()

    asins = pick_asins(args.asins)
    print(f"[loadtest] ASIN 池：{asins}", flush=True)
    t0 = datetime.now()

    submitted, blocked = [], 0
    for i in range(args.n):
        asin = asins[i % len(asins)]
        try:
            r = service.start_run(asin, limit=args.limit, months=24,
                                  created_by="loadtest", tenant_id="bench")
            submitted.append(r["run_id"])
        except service.AlreadyRunning:
            blocked += 1
        except Exception as e:  # noqa: BLE001
            print(f"[loadtest] 投递失败：{type(e).__name__}: {e}", flush=True)

    # 互斥验证：同一批 ASIN 再重复投一次，必须全部被挡
    for _ in range(args.dupes):
        for asin in asins[: args.dupes]:
            try:
                service.start_run(asin, limit=args.limit, months=24,
                                  created_by="loadtest", tenant_id="bench")
            except service.AlreadyRunning:
                blocked += 1

    print(f"[loadtest] 已投递 {len(submitted)} 个，被互斥挡下 {blocked} 个", flush=True)

    deadline = time.time() + args.timeout
    last = ""
    while time.time() < deadline:
        h = pg.q1("SELECT * FROM v_queue_health") or {}
        left = (h.get("queued") or 0) + (h.get("running") or 0)
        line = f"排队 {h.get('queued')} / 在跑 {h.get('running')} / 完成 {h.get('done')}"
        if line != last:
            print(f"[loadtest] {line}", flush=True)
            last = line
        if left == 0:
            break
        time.sleep(3)

    jobs = pg.q("""SELECT * FROM jobs WHERE tenant_id = 'bench' ORDER BY created_at""")
    waits, durs, tokens, llm = [], [], 0, {"throttle_waits": 0, "throttle_seconds": 0.0,
                                           "rate_limit_hits": 0, "retries": 0, "calls": 0}
    done = failed = 0
    for j in jobs:
        if j["started_at"] and j["created_at"]:
            waits.append((j["started_at"] - j["created_at"]).total_seconds())
        if j["status"] == "done":
            done += 1
            if j["finished_at"] and j["started_at"]:
                durs.append((j["finished_at"] - j["started_at"]).total_seconds())
        elif j["status"] == "failed":
            failed += 1
        res = j.get("result") or {}
        for k in llm:
            llm[k] += (res.get("llm") or {}).get(k, 0)

    tokens = pg.scalar("SELECT COALESCE(sum(tokens_prompt + tokens_completion), 0) FROM runs "
                       "WHERE tenant_id = 'bench'", default=0)
    wall = (datetime.now() - t0).total_seconds()
    summary = {
        "n_submitted": len(submitted),
        "blocked_by_mutex": blocked,
        "done": done,
        "failed": failed,
        "wall_s": round(wall, 1),
        "throughput_per_min": round(done / wall * 60, 2) if wall else None,
        "wait_p50_s": pct(waits, 0.5),
        "wait_p95_s": pct(waits, 0.95),
        "run_p50_s": pct(durs, 0.5),
        "run_p95_s": pct(durs, 0.95),
        "tokens_total": tokens,
        "llm": {k: (round(v, 2) if isinstance(v, float) else v) for k, v in llm.items()},
        "queue": pg.q1("SELECT * FROM v_queue_health"),
        "workers": pg.q("""SELECT worker_id, count(*) jobs, round(avg(EXTRACT(EPOCH FROM
                             (finished_at - started_at)))::numeric, 1) avg_s
                           FROM jobs WHERE tenant_id = 'bench' AND worker_id IS NOT NULL
                           GROUP BY worker_id ORDER BY jobs DESC"""),
    }
    out = ROOT / "data" / f"loadtest-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("\n== 压测结果 ==")
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    print(f"\n已写入 {out}")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
