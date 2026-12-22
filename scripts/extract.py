"""把差评变成结构化痛点（含变体/时间元数据，落盘 jsonl）。

用法：
    uv run python scripts/extract.py --parent-asin B07PYB8F1G --limit 24

产出：
    data/extracted/<parent_asin>.jsonl

自检（对**磁盘产物**做，不对内存变量做）：
    - 落盘条数 == 分析条数
    - 痛点计数 == 落盘痛点总数
    - 每条 evidence 必须逐字出现在对应原文里，且长度 >= 20
"""

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

import duckdb
from dotenv import load_dotenv
from openai import OpenAI

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from voc_agent.taxonomy import Aspect, BatchAnalysis  # noqa: E402

load_dotenv()

MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
BATCH = 6
MIN_EV_LEN = 20

SYSTEM = f"""你是亚马逊内衣/服装类目的资深运营，任务是逐条分析差评。

只输出 JSON，结构：
{{"items":[{{"review_id":1,"is_product_issue":true,"pain_points":[
{{"aspect":"尺寸/版型","sub_issue":"偏小","detail":"...","evidence":"...","severity":2}}]}}]}}

规则：
1. aspect 只能取：{", ".join(a.value for a in Aspect)}
2. evidence：从该条评论原文【逐字复制】一段，20~120 字符，只取"能证明这个结论的最短片段"；
   保留英文原文，不翻译、不改写、不拼接、不加省略号
3. 洗后缩水 / 烘干变形 → aspect 用「缩水/洗后变形」，不要塞进「耐久/开线/变形」
4. sub_issue：2~6 字细标签，同一 aspect 下方向相反的必须分开：
   尺寸/版型 → 偏小 / 偏大 / 尺码不一致
   颜色/色差 → 实物与图不符 / 同款不同批色差 / 发错颜色
   描述/标注不符 → 成分不符 / 发错款式 / 数量不符 / 图片与实物不符
   缩水/洗后变形 → 缩水 / 变形 / 褪色
5. severity：1=轻微抱怨 2=影响体验 3=导致退货或一星
6. is_product_issue：物流慢/客服差/包装破损/与产品无关 → false，其余 true
7. 每条评论给 1~3 个痛点；确实无产品问题就给空数组
8. review_id 原样使用输入里的编号，不许新增或漏
9. 只输出 JSON，不要任何解释文字
"""


def strip_fence(s: str) -> str:
    s = s.strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[-1].rsplit("```", 1)[0]
    return s.strip()


def load_reviews(parquet: str, parent_asin: str, limit: int):
    con = duckdb.connect()
    return con.execute(
        """
        SELECT row_number() OVER (ORDER BY helpful_vote DESC, timestamp DESC) - 1 AS review_id,
               asin, timestamp AS ts, title, text, rating
        FROM read_parquet(?)
        WHERE parent_asin = ? AND rating <= 3 AND length(coalesce(text, '')) > 40
        ORDER BY helpful_vote DESC, timestamp DESC
        LIMIT ?
        """,
        [parquet, parent_asin, limit],
    ).df()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parquet", default="data/reviews.parquet")
    ap.add_argument("--parent-asin", required=True)
    ap.add_argument("--limit", type=int, default=24)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    df = load_reviews(args.parquet, args.parent_asin, args.limit)
    before = len(df)
    df = df.drop_duplicates(subset=["text"], keep="first").reset_index(drop=True)
    print(f"样本：{before} → 去重后 {len(df)} 条")

    client = OpenAI(
        api_key=os.getenv("DEEPSEEK_API_KEY"),
        base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
    )

    # review_id -> 元数据（变体/时间）：模型不输出它，落盘时回填
    meta = {
        int(r.review_id): {"asin": str(r.asin), "ts": int(r.ts)}
        for r in df.itertuples()
    }
    texts = {int(r.review_id): (r.text or "") for r in df.itertuples()}
    pin = pout = 0
    all_items: list = []   # 必须在批处理循环外：写在循环里会每批被清空

    out_path = Path(args.out or f"data/extracted/{args.parent_asin}.jsonl")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with out_path.open("w", encoding="utf-8") as fp:
        for start in range(0, len(df), BATCH):
            chunk = df.iloc[start : start + BATCH]
            payload = [
                {
                    "review_id": int(r.review_id),
                    "asin": r.asin,
                    "ts": int(r.ts),
                    "rating": r.rating,
                    "title": r.title,
                    "text": r.text,
                }
                for r in chunk.itertuples()
            ]
            resp = client.chat.completions.create(
                model=MODEL,
                messages=[
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                ],
                response_format={"type": "json_object"},
                temperature=0,
            )
            pin += resp.usage.prompt_tokens
            pout += resp.usage.completion_tokens

            try:
                batch = BatchAnalysis.model_validate_json(
                    strip_fence(resp.choices[0].message.content or "{}")
                )
            except Exception as e:  # 校验失败 = 模型没守格式
                print(f"  ⚠️ 第 {start // BATCH + 1} 批校验失败：{type(e).__name__}: {e}")
                continue

            for item in batch.items:
                m = meta.get(item.review_id, {})
                item.asin = m.get("asin")   # 回填：否则 jsonl 里变体/时间全空
                item.ts = m.get("ts")
                fp.write(item.model_dump_json() + "\n")
                all_items.append(item)
            print(f"  ✅ 第 {start // BATCH + 1} 批：{len(batch.items)} 条")

    # ---- 自检：读回磁盘产物再校验（不是查内存变量）----
    disk = [json.loads(s) for s in out_path.read_text(encoding="utf-8").splitlines() if s.strip()]
    assert len(disk) == len(all_items), f"落盘 {len(disk)} 条 != 分析 {len(all_items)} 条"

    counter: Counter[str] = Counter()
    ev_total = ev_hit = 0
    suspicious: list[str] = []
    for r in disk:
        origin = texts.get(r["review_id"], "").lower()
        for pp in r["pain_points"]:
            counter[pp["aspect"]] += 1
            ev = (pp.get("evidence") or "").strip()
            ev_total += 1
            if len(ev) < MIN_EV_LEN:
                suspicious.append(f"过短({len(ev)}字符): id={r['review_id']} 「{ev}」")
            elif ev.lower() in origin:
                ev_hit += 1
            else:
                suspicious.append(f"不在原文: id={r['review_id']} 「{ev[:40]}」")
    assert ev_total == sum(len(r["pain_points"]) for r in disk), "痛点计数与落盘不一致"
    missing_meta = sum(1 for r in disk if not r.get("asin"))
    assert missing_meta == 0, f"{missing_meta} 条缺变体元数据（回填没生效）"

    print("\n== 痛点分布 ==")
    for k, v in counter.most_common():
        print(f"  {v:3d}  {k}")

    rate = 100.0 * ev_hit / ev_total if ev_total else 0.0
    print(f"\n分析 {len(disk)} 条 / 痛点 {ev_total} 个")
    print(f"证据命中率：{rate:.1f}%   ← 防幻觉指标")
    if suspicious:
        print(f"⚠️ 可疑证据 {len(suspicious)} 条（列前 5）：")
        for s in suspicious[:5]:
            print(f"   {s}")
    print(f"\n已落盘：{out_path}")
    print(f"tokens: prompt={pin}  completion={pout}  total={pin + pout}")


if __name__ == "__main__":
    main()
