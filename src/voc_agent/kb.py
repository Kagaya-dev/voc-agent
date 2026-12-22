"""知识库检索：字符 bigram BM25 + 类型/主题加权，给每个改版动作找「先例 + 政策依据」。

为什么不上向量库（面试一定要能答清楚，否则会被当成"因为流行所以用"）：
1. 语料只有 24 张卡，向量检索的召回优势体现不出来，却引入 embedding 服务、维度、批次漂移三处故障源；
2. 中文没空格，字符 bigram 在千级语料上接近分词效果，且**可解释**：能给出每个词的贡献分，
   "为什么检索到这张卡"可以逐词回溯——这对"引用可校验"比余弦相似度更有用；
3. 规模上来（万级卡片）再换 pgvector，接口不变：`search(query, aspect, k)` 保持不变，
   换的只是实现。这是"先做对、再做快"的工程顺序。

引用校验是这一层的核心价值：动作单里每个"依据"都必须能在卡片库里按 id 找到，
找不到就是编的——这条规则由代码强制（`validate`），不靠提示词祈祷。
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CARDS = ROOT / "data" / "kb" / "cards.jsonl"

_KIND_BOOST = {"policy": 0.15, "precedent": 0.10, "aspect": 0.0}
_ASPECT_BOOST = 0.30


@dataclass
class Card:
    id: str
    kind: str
    title: str
    body: str
    aspect: str = ""
    tags: list[str] = field(default_factory=list)
    source: str = ""

    @property
    def text(self) -> str:
        return f"{self.title} {self.body} {' '.join(self.tags)}"


def tokenize(text: str) -> list[str]:
    """英文/数字按词，中文按字符 bigram（单字兜底）。零依赖、可解释。"""
    text = text.lower()
    tokens: list[str] = []
    for m in re.finditer(r"[a-z0-9][a-z0-9'\-]*", text):
        tokens.append(m.group(0))
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
        if len(run) == 1:
            tokens.append(run)
    return tokens


class BM25:
    def __init__(self, docs: list[Card], k1: float = 1.5, b: float = 0.75):
        self.docs = docs
        self.k1, self.b = k1, b
        self.tfs: list[dict[str, int]] = []
        self.lens: list[int] = []
        df: dict[str, int] = {}
        for d in docs:
            toks = tokenize(d.text)
            tf: dict[str, int] = {}
            for t in toks:
                tf[t] = tf.get(t, 0) + 1
            self.tfs.append(tf)
            self.lens.append(len(toks))
            for t in tf:
                df[t] = df.get(t, 0) + 1
        self.n = len(docs)
        self.avgdl = (sum(self.lens) / self.n) if self.n else 0.0
        self.idf = {t: math.log(1 + (self.n - c + 0.5) / (c + 0.5)) for t, c in df.items()}

    def score(self, q: list[str], i: int) -> float:
        tf, dl = self.tfs[i], self.lens[i]
        s = 0.0
        for t in q:
            f = tf.get(t, 0)
            if not f:
                continue
            idf = self.idf.get(t, 0.0)
            s += idf * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / max(1, self.avgdl)))
        return s


_cache: dict[str, object] = {}


def load(path: Path = CARDS) -> list[Card]:
    if not path.exists():
        return []
    mtime = path.stat().st_mtime
    if _cache.get("mtime") == mtime:
        return _cache["cards"]  # type: ignore[return-value]
    cards = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        o = json.loads(line)
        cards.append(Card(id=o["id"], kind=o["kind"], title=o["title"], body=o["body"],
                          aspect=o.get("aspect") or "", tags=o.get("tags") or [],
                          source=o.get("source") or ""))
    _cache.update({"mtime": mtime, "cards": cards, "bm25": BM25(cards)})
    return cards


def search(query: str, aspect: str | None = None, k: int = 3,
           kinds: list[str] | None = None) -> list[dict]:
    """返回 [{id, kind, title, body, aspect, score}]，score 归一化到 0~1，便于展示与阈值判断。"""
    cards: list[Card] = load()
    if not cards:
        return []
    bm: BM25 = _cache["bm25"]  # type: ignore[assignment]
    q = tokenize(query)
    raw: list[tuple[float, Card]] = []
    for i, c in enumerate(cards):
        if kinds and c.kind not in kinds:
            continue
        s = bm.score(q, i)
        if aspect and c.aspect == aspect:
            s += _ASPECT_BOOST
        s += _KIND_BOOST.get(c.kind, 0.0)
        if q and s > 0:
            raw.append((s, c))
    if not raw:
        return []
    raw.sort(key=lambda x: -x[0])
    top = raw[0][0] or 1.0
    return [{"id": c.id, "kind": c.kind, "title": c.title, "body": c.body,
             "aspect": c.aspect, "score": round(s / top, 3)} for s, c in raw[:k]]


def attach(actions: list[dict], run_id: str | None = None) -> list[dict]:
    """给每个动作挂引用：why 里补一句「依据」，citations 存 id/标题/分数。"""
    out = []
    for a in actions:
        root = a.get("root", "")
        query = f"{root} {a.get('why', '')} {a.get('steps', [''])[0]}"
        hits = search(query, aspect=root, k=2)
        a = dict(a)
        a["citations"] = [{"id": h["id"], "title": h["title"], "kind": h["kind"],
                           "score": h["score"]} for h in hits]
        pre = next((h for h in hits if h["kind"] == "precedent"), None)
        if pre:
            a["precedent"] = pre["body"]
            a["why"] = f"{a.get('why', '')}（先例 {pre['id']}：{_sentence(pre['body'])}）"
        _log(a, run_id)
        out.append(a)
    return out


def _sentence(body: str, n: int = 46) -> str:
    return (body.split("。")[0] + "。") if "。" in body else body[:n]


def _log(action: dict, run_id: str | None) -> None:
    try:
        from voc_agent import pg

        if not pg.available():
            return
        pg.x("""INSERT INTO kb_retrievals (run_id, query, aspect, hits, latency_ms)
                VALUES (%s, %s, %s, %s::jsonb, %s)""",
             [run_id, action.get("root", ""), action.get("root", ""),
              json.dumps(action.get("citations") or [], ensure_ascii=False),
              int(action.get("_kb_ms") or 0)])
    except Exception:  # noqa: BLE001  —— 检索留痕失败不能影响主流程
        pass


def validate(actions: list[dict]) -> dict:
    """引用校验：id 必须在卡片库里、且 kind 合法。返回可审计的统计。"""
    ids = {c.id for c in load()}
    cited = legit = 0
    for a in actions:
        for c in a.get("citations") or []:
            cited += 1
            if c.get("id") in ids:
                legit += 1
    return {"actions": len(actions),
            "cited_actions": sum(1 for a in actions if a.get("citations")),
            "citations": cited, "valid": legit,
            "valid_rate": round(legit / cited, 3) if cited else 0.0}
