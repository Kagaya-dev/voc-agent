"""模型调用的唯一入口：JSON 输出 + 重试 + 记账。

为什么不直接在节点里 `client.chat.completions.create`：
  1) 每个节点都要"剥 ```json 围栏 + 校验 + 重试"，重复三遍就一定会漏
  2) 成本要集中记账（state.cost），散着写最后没人知道一次分析多少钱
"""

from __future__ import annotations

import json
import os
import random
import time

from dotenv import load_dotenv
from openai import OpenAI

from voc_agent import ratelimit

load_dotenv()

MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")

_client: OpenAI | None = None


def client() -> OpenAI:
    global _client
    if _client is None:
        _client = OpenAI(api_key=os.getenv("DEEPSEEK_API_KEY"), base_url=BASE_URL)
    return _client


def strip_fence(text: str) -> str:
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0]
    return text.strip()


def chat_json(
    system: str,
    user: str,
    *,
    attempts: int = 3,
    temperature: float = 0.0,
) -> tuple[dict, dict]:
    """返回 (解析后的 dict, 用量)。失败抛最后一条异常，调用方决定降级。

    三层保护，缺一层都会在并发下出事：
      1) **全局限流**（ratelimit）：先拿配额再发请求，避免一起打爆 RPM/TPM；
      2) **指数退避 + 抖动**：429/网络错误时错开重试，避免"同步重试风暴"；
      3) **真实用量校正**：预估值与实际 token 的差额回灌桶里，长期不漂移。
    """
    last: Exception | None = None
    prompt_tok = completion_tok = 0
    for i in range(attempts):
        est = ratelimit.lease_tokens(len(system) + len(user) + 512)
        try:
            waited = ratelimit.bucket().acquire(est)
            ratelimit.note_throttle(waited)
            ratelimit.note_call()
            resp = client().chat.completions.create(
                model=MODEL,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}],
                response_format={"type": "json_object"},
                temperature=temperature,
            )
            prompt_tok += resp.usage.prompt_tokens
            completion_tok += resp.usage.completion_tokens
            ratelimit.bucket().adjust(est, resp.usage.prompt_tokens + resp.usage.completion_tokens)
            return json.loads(strip_fence(resp.choices[0].message.content or "{}")), {
                "prompt": prompt_tok, "completion": completion_tok,
                "total": prompt_tok + completion_tok,
            }
        except Exception as e:  # noqa: BLE001  网络/JSON 都可能，一起重试
            last = e
            msg = str(e).lower()
            ratelimit.note_retry(rate_limited=("429" in msg or "rate limit" in msg
                                               or "too many requests" in msg))
            if i + 1 < attempts:
                time.sleep(min(20.0, 1.5 * (2 ** i)) + random.uniform(0, 0.6))
    raise last  # type: ignore[misc]
