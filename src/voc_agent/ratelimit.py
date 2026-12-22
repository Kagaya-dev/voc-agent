"""模型调用的全局限流器：令牌桶（RPM / TPM），线程安全。

为什么需要它（真实事故形状）：
    worker 一开并发，N 个 run 同时打模型 —— 供应商的 RPM 配额是**账号级**的，
    不是进程级、更不是线程级。没有全局限流，并发越高失败率越高，
    最后所有 run 一起 429、一起重试、一起再打爆。

设计取舍（面试要能讲）：
  · **进程内令牌桶**，不是 Redis 分布式限流。理由：配额是按进程均分的
    （总 RPM / worker 数），进程内桶没有跨进程 RTT，也不会因为限流器本身挂掉
    把整条链路拖死；跨进程的强一致限流是另一层（网关层）的问题。
  · **TPM 用预估值**（字符数/4）而不是真实 token：等真实 token 回来再扣就晚了。
    预估偏大会浪费配额，偏小会超；这里取保守系数，并在调用后用真实值校正。
  · 拿不到令牌就**阻塞等待**，不抛异常：让请求排队，而不是让调用方写重试。
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field


@dataclass
class TokenBucket:
    """双桶：请求数（RPM）+ token 数（TPM）。任一桶空都要等。"""

    rpm: int
    tpm: int
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _req_tokens: float = field(init=False)
    _tok_tokens: float = field(init=False)
    _req_ts: float = field(init=False)
    _tok_ts: float = field(init=False)

    def __post_init__(self) -> None:
        now = time.monotonic()
        self._req_tokens = float(self.rpm)
        self._tok_tokens = float(self.tpm)
        self._req_ts = now
        self._tok_ts = now

    def _refill(self, now: float) -> None:
        self._req_tokens = min(self.rpm, self._req_tokens + (now - self._req_ts) * self.rpm / 60.0)
        self._req_ts = now
        self._tok_tokens = min(self.tpm, self._tok_tokens + (now - self._tok_ts) * self.tpm / 60.0)
        self._tok_ts = now

    def acquire(self, tokens: int = 1, *, timeout: float = 600.0) -> float:
        """阻塞拿到 1 次请求 + tokens 个 token 配额，返回等待秒数。"""
        tokens = max(1, int(tokens))
        deadline = time.monotonic() + timeout
        waited = 0.0
        while True:
            with self._lock:
                now = time.monotonic()
                self._refill(now)
                if self._req_tokens >= 1 and self._tok_tokens >= tokens:
                    self._req_tokens -= 1
                    self._tok_tokens -= tokens
                    return waited
                need_req = (1 - self._req_tokens) / (self.rpm / 60.0) if self._req_tokens < 1 else 0.0
                need_tok = ((tokens - self._tok_tokens) / (self.tpm / 60.0)
                            if self._tok_tokens < tokens else 0.0)
                sleep_s = max(0.05, min(5.0, max(need_req, need_tok)))
            if time.monotonic() + sleep_s > deadline:
                raise TimeoutError(f"限流等待超过 {timeout}s（tokens={tokens}）")
            time.sleep(sleep_s)
            waited += sleep_s

    def adjust(self, tokens: int, actual: int) -> None:
        """用真实 token 回收/补扣预估值，长期不漂移。"""
        with self._lock:
            self._refill(time.monotonic())
            delta = actual - tokens
            self._tok_tokens = min(self.tpm, self._tok_tokens - delta)


@dataclass
class Stats:
    """限流器的可观测面：面试问"你怎么知道限流生效了"，看这里。"""

    calls: int = 0
    throttle_waits: int = 0
    throttle_seconds: float = 0.0
    retries: int = 0
    rate_limit_hits: int = 0

    def as_dict(self) -> dict:
        return {
            "calls": self.calls,
            "throttle_waits": self.throttle_waits,
            "throttle_seconds": round(self.throttle_seconds, 2),
            "retries": self.retries,
            "rate_limit_hits": self.rate_limit_hits,
        }


_BUCKET: TokenBucket | None = None
_STATS = Stats()
_LOCK = threading.Lock()


def bucket() -> TokenBucket:
    global _BUCKET
    if _BUCKET is None:
        with _LOCK:
            if _BUCKET is None:
                _BUCKET = TokenBucket(
                    rpm=int(os.getenv("LLM_RPM", "120")),
                    tpm=int(os.getenv("LLM_TPM", "180000")),
                )
    return _BUCKET


def stats() -> dict:
    return _STATS.as_dict()


def note_call() -> None:
    _STATS.calls += 1


def note_throttle(waited: float) -> None:
    if waited > 0.05:
        _STATS.throttle_waits += 1
        _STATS.throttle_seconds += waited


def note_retry(rate_limited: bool = False) -> None:
    _STATS.retries += 1
    if rate_limited:
        _STATS.rate_limit_hits += 1


def lease_tokens(text_chars: int) -> int:
    """保守预估：英文约 4 字符 1 token，中文约 1.5 字符 1 token，取 3 字符 1 token 折中。"""
    return max(1, text_chars // 3)
