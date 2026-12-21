"""流式把 Amazon Reviews 的 jsonl.gz 转成 parquet。

用法：
    uv run python scripts/ingest.py --src data/mini.jsonl.gz --out data/mini.parquet
    uv run python scripts/ingest.py --src data/Clothing_Shoes_and_Jewelry.jsonl.gz --out data/reviews.parquet

关键设计：
- 流式逐行读，永远不把整个文件读进内存
- 每 20 万条写一次 parquet（批量写，比逐条 append 快几十倍）
- 只取 8 个字段：够用，且体积可控
"""

import argparse
import gzip
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

BATCH = 200_000

SCHEMA = pa.schema([
    ("parent_asin", pa.string()),      # 变体父体 —— 归并的关键
    ("asin", pa.string()),             # 具体变体
    ("rating", pa.float64()),          # 这个数据集里是浮点
    ("title", pa.string()),
    ("text", pa.string()),
    ("timestamp", pa.int64()),         # 毫秒时间戳
    ("verified_purchase", pa.bool_()),
    ("helpful_vote", pa.int64()),
])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=int, default=0, help="只读前 N 条，0=全量")
    args = ap.parse_args()

    src, out = Path(args.src), Path(args.out)
    if not src.exists():
        raise SystemExit(f"找不到 {src}")
    out.parent.mkdir(parents=True, exist_ok=True)

    rows: list[dict] = []
    total = 0
    writer = pq.ParquetWriter(out, SCHEMA, compression="zstd")

    with gzip.open(src, "rt", encoding="utf-8") as f:
        for line in f:
            if args.limit and total >= args.limit:
                break
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            rows.append({
                "parent_asin": d.get("parent_asin"),
                "asin": d.get("asin"),
                "rating": d.get("rating"),
                "title": d.get("title"),
                "text": d.get("text"),
                "timestamp": d.get("timestamp"),
                "verified_purchase": d.get("verified_purchase"),
                "helpful_vote": d.get("helpful_vote"),
            })
            total += 1
            if len(rows) >= BATCH:
                writer.write_table(pa.Table.from_pylist(rows, schema=SCHEMA))
                print(f"  已写入 {total:,} 条", flush=True)
                rows = []

    if rows:
        writer.write_table(pa.Table.from_pylist(rows, schema=SCHEMA))
    writer.close()
    print(f"完成：{total:,} 条 → {out}  ({out.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()