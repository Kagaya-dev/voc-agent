"""把差评变成结构化痛点（受控 aspect + 白名单 sub_issue + 证据逐字校验）。

工程能力（企业级）：
  1) 并发：ThreadPoolExecutor（默认 4），批与批之间互不影响
  2) 重试：偶发 JSON 语法错，重试 1 次
  3) 降级：整批还失败 → 拆成单条重跑（1 条坏不影响另外 5 条）
  4) 断点续跑：--resume 读已有 jsonl，跳过已完成的 review_id
  5) 失败清单：data/failed/<asin>.jsonl，最后打印成功率
  6) dry-run：0 成本验证 SQL 与样本量

用法：
    uv run python scripts/extract.py --parent-asin B07PYB8F1G --limit 960 --recent-months 24 --concurrency 4
    uv run python scripts/extract.py --parent-asin B07PYB8F1G --limit 960 --dry-run
    uv run python scripts/extract.py --parent-asin B07PYB8F1G --limit 960 --resume
"""

import argparse
import json
import os
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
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
MAX_ATTEMPTS = 2

SUB_CHOICES = {
    "尺寸/版型": ["偏小", "偏大", "尺码不一致"],
    "缩水/洗后变形": ["缩水", "变形", "褪色"],
    "材质/手感": ["面料过薄", "整体品质下滑", "手感粗糙", "化学处理", "皮肤过敏", "其他"],
    # 舒适度必须拆方向：勒痕是"太紧"，松垮是"太松"，动作完全相反
    "舒适度/勒痕": ["勒痕/过紧", "松垮/无弹力", "缝线硌人", "刺痒", "闷热", "其他"],
    "支撑/效果": ["支撑不足", "效果不符预期", "其他"],
    "耐久/开线/变形": ["开线脱线", "撕裂破损", "洗后变形"],
    "颜色/色差": ["实物与图不符", "同款不同批色差", "发错颜色", "其他"],
    "做工/细节": ["弹力带失效", "侧缝位置/走线歪", "左右不对称", "线头", "其他"],
    "描述/标注不符": ["成分不符", "图片与实物不符", "发错款式", "数量不符", "其他"],
    "透气/闷热": ["闷热不透气", "其他"],
    "价格/性价比": ["性价比低", "其他"],
    "物流/包装": ["包装破损", "包装简陋", "其他"],
    "其他": ["其他"],
}

RULES: dict[str, list[tuple[tuple[str, ...], str]]] = {
    "尺寸/版型": [
        (("不一致", "不统一", "标准乱", "错标"), "尺码不一致"),
        (("小", "紧", "skimp", "short", "tight"), "偏小"),
        (("大", "松", "large", "loose"), "偏大"),
    ],
    "缩水/洗后变形": [
        (("褪色", "掉色"), "褪色"),
        (("缩", "shrink"), "缩水"),
        (("变形", "走样"), "变形"),
    ],
    "材质/手感": [
        (("化学", "处理"), "化学处理"),
        (("过敏", "乳胶", "latex", "allergy", "疹", "红肿"), "皮肤过敏"),
        (("薄", "thin"), "面料过薄"),
        (("粗糙", "扎", "硬", "刮", "scratch"), "手感粗糙"),
        (("廉价", "质量", "质差", "质感", "下滑", "变差", "poor", "cheap"), "整体品质下滑"),
    ],
    "描述/标注不符": [
        (("成分", "棉", "cotton", "polyester", "含量", "标注"), "成分不符"),
        (("发错", "错发", "款式", "bikini", "brief"), "发错款式"),
        (("数量", "件数", "条数", "pack"), "数量不符"),
        (("图", "photo", "picture", "pic", "展示"), "图片与实物不符"),
    ],
    "颜色/色差": [
        (("不同批", "批次", "同款"), "同款不同批色差"),
        (("图", "photo", "pic", "不符"), "实物与图不符"),
        (("发错", "发来", "收到", "mixed", "assort"), "发错颜色"),
    ],
    "耐久/开线/变形": [
        (("开线", "脱线", "线"), "开线脱线"),
        (("撕", "破", "裂", "rip", "torn"), "撕裂破损"),
        (("变形", "走样"), "洗后变形"),
    ],
    "做工/细节": [
        (("侧缝", "歪", "位置"), "侧缝位置/走线歪"),
        (("弹力", "松紧", "橡皮", "elastic", "band"), "弹力带失效"),
        (("对称", "左右"), "左右不对称"),
        (("线头", "走线", "针脚", "thread"), "线头"),
    ],
    "舒适度/勒痕": [
        (("松", "垮", "掉", "滑", "无弹", "没弹", "不弹", "loose", "no elastic",
          "ride up", "don't hold", "weak"), "松垮/无弹力"),
        (("缝", "接缝", "线", "seam"), "缝线硌人"),
        (("勒", "紧", "binding", "tight"), "勒痕/过紧"),
        (("痒", "刺", "itch"), "刺痒"),
        (("闷", "热"), "闷热"),
    ],
    "物流/包装": [
        (("破损", "压坏", "damage"), "包装破损"),
    ],
    "支撑/效果": [
        (("支撑", "托", "support"), "支撑不足"),
    ],
}


def normalize_sub(aspect: str, raw: str) -> str:
    choices = SUB_CHOICES.get(aspect, ["其他"])
    raw = (raw or "").strip()
    if raw in choices:
        return raw
    low = raw.lower()
    for keywords, bucket in RULES.get(aspect, []):
        if any(k in low for k in keywords):
            if bucket in choices:
                return bucket
    return choices[-1]


def strip_fence(s: str) -> str:
    s = s.strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[-1].rsplit("```", 1)[0]
    return s.strip()


SYSTEM = f"""你是亚马逊内衣/服装类目的资深运营，任务是逐条分析差评。

只输出 JSON，结构：
{{"items":[{{"review_id":1,"is_product_issue":true,"pain_points":[
{{"aspect":"尺寸/版型","sub_issue":"偏小","detail":"...","evidence":"...","severity":2}}]}}]}}

规则：
1. aspect 只能取：{", ".join(a.value for a in Aspect)}
2. sub_issue 必须从下面的候选里选（对不上才写新词）：
{chr(10).join(f"   {a}：{'/'.join(v)}" for a, v in SUB_CHOICES.items())}
3. evidence：从该条评论原文【逐字复制】一段，20~120 字符，只取"能证明这个结论的最短片段"；
   保留英文原文，不翻译、不改写、不拼接、不加省略号
4. 洗后缩水 / 烘干变形 → aspect 用「缩水/洗后变形」，不要塞进「耐久/开线/变形」
5. severity：1=轻微抱怨 2=影响体验 3=导致退货或一星
6. is_product_issue：物流慢/客服差/包装破损/与产品无关 → false，其余 true
7. 每条评论给 1~3 个痛点；确实无产品问题就给空数组
8. review_id 原样使用输入里的编号，不许新增或漏
9. 只输出 JSON，不要任何解释文字
"""


def load_reviews(parquet: str, parent_asin: str, limit: int, recent_months: int = 0):
    con = duckdb.connect()
    params: list = [parquet, parent_asin]
    recent_sql = ""
    if recent_months > 0:
        mx = con.execute(
            "SELECT max(timestamp) FROM read_parquet(?) WHERE parent_asin = ?",
            [parquet, parent_asin],
        ).fetchone()[0]
        if mx:
            cutoff = int(mx) - int(recent_months) * 30 * 24 * 3600 * 1000
            recent_sql = f" AND timestamp >= {cutoff}"
    return con.execute(
        f"""
        SELECT row_number() OVER (ORDER BY helpful_vote DESC, timestamp DESC) - 1 AS review_id,
               asin, timestamp AS ts, title, text, rating
        FROM read_parquet(?)
        WHERE parent_asin = ? AND rating <= 3 AND length(coalesce(text, '')) > 40{recent_sql}
        ORDER BY helpful_vote DESC, timestamp DESC
        LIMIT ?
        """,
        params + [limit],
    ).df()


def make_payload(rows) -> list[dict]:
    return [
        {"review_id": int(r.review_id), "asin": r.asin, "ts": int(r.ts),
         "rating": r.rating, "title": r.title, "text": r.text}
        for r in rows
    ]


def call_once(client: OpenAI, payload: list[dict]):
    resp = client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        response_format={"type": "json_object"},
        temperature=0,
    )
    text = strip_fence(resp.choices[0].message.content or "{}")
    batch = BatchAnalysis.model_validate_json(text)   # 校验或用例失败都算失败
    return batch, resp.usage.prompt_tokens, resp.usage.completion_tokens


def one_chunk(client: OpenAI, rows, meta: dict) -> tuple[list, int, int, list[tuple[int, str]]]:
    """处理一个批次：重试 → 降级到单条。返回 (成功条目, pin, pout, 失败清单)"""
    payload = make_payload(rows)
    pin = pout = 0
    last_err = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            batch, pin, pout = call_once(client, payload)
            return _backfill(batch.items, meta), pin, pout, []
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"[:300]
            if attempt < MAX_ATTEMPTS:
                time.sleep(2 * attempt)     # 退避，别把限流当逻辑错误

    # 降级：整批还不行，逐条重跑
    ok: list = []
    fails: list[tuple[int, str]] = []
    for row in rows:
        try:
            batch, p1, p2 = call_once(client, make_payload([row]))
            pin += p1
            pout += p2
            ok.extend(_backfill(batch.items, meta))
        except Exception as e:
            fails.append((int(row.review_id), f"{type(e).__name__}: {e}"[:300]))
    return ok, pin, pout, fails


def _backfill(items, meta: dict) -> list:
    for it in items:
        m = meta.get(it.review_id, {})
        it.asin = m.get("asin")
        it.ts = m.get("ts")
        for pp in it.pain_points:
            bucket = normalize_sub(pp.aspect, pp.sub_issue)
            if bucket != pp.sub_issue:
                pp.sub_issue = bucket
    return items


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parquet", default="data/reviews.parquet")
    ap.add_argument("--parent-asin", required=True)
    ap.add_argument("--limit", type=int, default=120)
    ap.add_argument("--recent-months", type=int, default=24, help="0 = 不限时间")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    out_path = Path(args.out or f"data/extracted/{args.parent_asin}.jsonl")
    fail_path = Path(f"data/failed/{args.parent_asin}.jsonl")

    done_ids: set[int] = set()
    kept: list[dict] = []
    if args.resume and out_path.exists():
        for line in out_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                done_ids.add(int(row["review_id"]))
                kept.append(row)
        print(f"续跑：已有 {len(done_ids)} 条")

    df = load_reviews(args.parquet, args.parent_asin, args.limit, args.recent_months)
    before = len(df)
    df = df.drop_duplicates(subset=["text"], keep="first").reset_index(drop=True)
    print(f"样本：{before} → 去重后 {len(df)} 条（近 {args.recent_months} 个月）")
    if done_ids:
        df = df[~df.review_id.isin(done_ids)].reset_index(drop=True)
        print(f"待处理：{len(df)} 条")
    if args.dry_run or df.empty:
        print("dry-run / 无待处理样本，不调用模型。")
        return

    client = OpenAI(
        api_key=os.getenv("DEEPSEEK_API_KEY"),
        base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
    )
    meta = {int(r.review_id): {"asin": str(r.asin), "ts": int(r.ts)} for r in df.itertuples()}
    texts = {int(r.review_id): (r.text or "") for r in df.itertuples()}
    if kept:
        texts.update({int(r["review_id"]): "" for r in kept})   # 续跑旧记录不参与证据校验

    rows_all = list(df.itertuples())
    chunks = [rows_all[i : i + BATCH] for i in range(0, len(rows_all), BATCH)]
    print(f"共 {len(chunks)} 批 · 并发 {args.concurrency}")

    lock = threading.Lock()
    counters = Counter()
    failures: list[tuple[int, str]] = []
    out_path.parent.mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    with out_path.open("a" if kept else "w", encoding="utf-8") as fp, \
            ThreadPoolExecutor(max_workers=args.concurrency) as ex:
        futures = {ex.submit(one_chunk, client, c, meta): c for c in chunks}
        for fut in as_completed(futures):
            items, pin, pout, fails = fut.result()
            with lock:
                for it in items:
                    fp.write(it.model_dump_json() + "\n")
                counters["ok"] += len(items)
                counters["pin"] += pin
                counters["pout"] += pout
                counters["fail"] += len(fails)
                failures.extend(fails)
                done = counters["ok"] + counters["fail"]
                print(f"  [{done}/{len(rows_all)}] 成功 {counters['ok']} 失败 {counters['fail']} "
                      f"({time.time() - t0:.0f}s)", flush=True)

    if failures:
        fail_path.parent.mkdir(parents=True, exist_ok=True)
        with fail_path.open("a", encoding="utf-8") as ff:
            for rid, err in failures:
                ff.write(json.dumps({"review_id": rid, "error": err}, ensure_ascii=False) + "\n")

    # ---- 自检：读回磁盘产物 ----
    disk = [json.loads(s) for s in out_path.read_text(encoding="utf-8").splitlines() if s.strip()]
    assert len({r["review_id"] for r in disk}) == len(disk), "review_id 有重复（续跑或并发写坏了）"

    counter: Counter[str] = Counter()
    ev_total = checked = ev_hit = 0
    suspicious: list[str] = []
    for r in disk:
        origin = texts.get(r["review_id"], "").lower()
        for pp in r["pain_points"]:
            counter[pp["aspect"]] += 1
            ev = (pp.get("evidence") or "").strip()
            ev_total += 1
            if not origin:
                continue          # 续跑进来的旧记录没有原文，不进分母
            checked += 1
            if len(ev) < MIN_EV_LEN:
                suspicious.append(f"过短({len(ev)}字符): id={r['review_id']} 「{ev}」")
            elif ev.lower() in origin:
                ev_hit += 1
            else:
                suspicious.append(f"不在原文: id={r['review_id']} 「{ev[:40]}」")

    total = counters["ok"] + counters["fail"]
    print("\n== 痛点分布 ==")
    for k, v in counter.most_common():
        print(f"  {v:4d}  {k}")
    print(f"\n本次成功 {counters['ok']} / 失败 {counters['fail']} / 成功率 "
          f"{100.0 * counters['ok'] / total if total else 0:.1f}%")
    print(f"落盘累计 {len(disk)} 条 / 痛点 {ev_total} 个")
    if checked:
        print(f"证据命中率：{100.0 * ev_hit / checked:.1f}%  (分母={checked}，含过短/不在原文两类失败)")
    if suspicious:
        print(f"⚠️ 可疑证据 {len(suspicious)} 条（列前 5）：")
        for s in suspicious[:5]:
            print(f"   {s}")
    print(f"\ntokens: prompt={counters['pin']}  completion={counters['pout']}  "
          f"total={counters['pin'] + counters['pout']}")
    print(f"已落盘：{out_path}")
    if failures:
        print(f"失败清单：{fail_path}（可 --resume 重跑）")


if __name__ == "__main__":
    main()
