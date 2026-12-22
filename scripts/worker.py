"""作业 worker：进程内并发消费 + 租约心跳 + 僵尸回收。

    uv run python scripts/worker.py                    # 默认 3 并发
    $env:WORKER_CONCURRENCY=4; uv run python scripts/worker.py
    uv run python scripts/worker.py --once             # 跑完队列就退出（CI/压测用）

为什么不是"一个 while True 顺序取任务"（v1 的做法）：
  · 一次归因 1~3 分钟，串行意味着第 2 个用户要等第 1 个跑完；
  · 但无脑开线程也不行——模型配额是账号级的，必须配合 llm.py 的令牌桶；
  · 进程被 kill -9 时不会有机会写 failed，所以 job 必须带**租约**，
    由 reaper 收回重排（见 pg.reap_expired）。这两件事一起才叫"分布式队列"，
    只做 SKIP LOCKED 只是"多进程抢单"。

日志是 JSON lines（一行一个事件），进程 ID 就是 worker_id 的一部分：
两个 worker 同时跑时，日志能直接看出任务落在谁身上。
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from voc_agent import pg, ratelimit, service  # noqa: E402

WORKER_ID = f"{socket.gethostname()[:10]}-{os.getpid()}"
CONCURRENCY = max(1, int(os.getenv("WORKER_CONCURRENCY", "3")))
LEASE = max(15, int(os.getenv("WORKER_LEASE_SECONDS", "150")))
IDLE = float(os.getenv("WORKER_IDLE_SECONDS", "1.5"))
REAP_EVERY = float(os.getenv("WORKER_REAP_SECONDS", "15"))

STOP = asyncio.Event()
STARTED = time.time()
DONE = 0


def log(event: str, **kw) -> None:
    print(json.dumps({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      "worker": WORKER_ID, "event": event, **kw},
                     ensure_ascii=False), flush=True)


async def _heartbeat_loop(job_id: str) -> None:
    """租约续期：只要任务还在跑，就不断证明"我活着"。"""
    try:
        while True:
            await asyncio.sleep(max(5.0, LEASE / 3))
            await asyncio.to_thread(pg.heartbeat, job_id, lease_seconds=LEASE)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001  心跳失败不该打断任务
        log("heartbeat.error", job=job_id, err=str(e)[:200])


async def _run_one(job: dict) -> None:
    global DONE
    hb = asyncio.create_task(_heartbeat_loop(job["id"]))
    t0 = time.perf_counter()
    log("job.start", job=job["id"], kind=job["kind"], attempts=job.get("attempts"))
    try:
        await asyncio.to_thread(service.execute_job, job)
        DONE += 1
        log("job.end", job=job["id"], kind=job["kind"],
            ms=round((time.perf_counter() - t0) * 1000))
    except Exception as e:  # noqa: BLE001  execute_job 内部已经落库，这里只保命
        log("job.crash", job=job["id"], err=str(e)[:300])
    finally:
        hb.cancel()
        try:
            await hb
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass


async def _consumer(idx: int) -> None:
    while not STOP.is_set():
        try:
            job = await asyncio.to_thread(service.claim_job, WORKER_ID, lease_seconds=LEASE)
        except Exception as e:  # noqa: BLE001
            log("claim.error", err=str(e)[:200])
            await asyncio.sleep(2)
            continue
        if not job:
            await asyncio.sleep(IDLE)
            continue
        await _run_one(job)


async def _reaper() -> None:
    """僵尸回收：没人续租的 running 任务重新排队（或被判死）。"""
    while not STOP.is_set():
        await asyncio.sleep(REAP_EVERY)
        try:
            rows = await asyncio.to_thread(pg.reap_expired)
            for r in rows:
                log("job.reaped", job=r["id"], attempts=r["attempts"], status=r["status"])
        except Exception as e:  # noqa: BLE001
            log("reaper.error", err=str(e)[:200])


async def amain(once: bool = False) -> int:
    if not pg.available():
        log("boot.error", err="数据库不可用，先 `docker compose up -d db`")
        return 1
    log("boot", concurrency=CONCURRENCY, lease_s=LEASE, rpm=os.getenv("LLM_RPM", "120"))
    tasks = [asyncio.create_task(_consumer(i)) for i in range(CONCURRENCY)]
    tasks.append(asyncio.create_task(_reaper()))
    if once:
        while any(s for s in (pg.queue_stats().get("depths") or []) if s["status"] == "queued"):
            await asyncio.sleep(1)
        STOP.set()
    await STOP.wait()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    log("bye", done=DONE, uptime_s=round(time.time() - STARTED), llm=ratelimit.stats())
    return 0


def main() -> int:
    once = "--once" in sys.argv
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, lambda *_: STOP.set())
        except (ValueError, OSError):  # 非主线程/平台不支持
            pass
    return asyncio.run(amain(once))


if __name__ == "__main__":
    raise SystemExit(main())
