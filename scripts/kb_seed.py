"""把 data/kb/cards.jsonl 灌进 kb_cards 表（幂等 upsert）。

    uv run python scripts/kb_seed.py

卡片文件是"人可读、可 review、可版本化"的源；数据库是"可被 SQL 关联到 run/评测"的副本。
两边都保留：改卡片走 PR 改 jsonl，再 seed 一次。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voc_agent import pg  # noqa: E402

CARDS = ROOT / "data" / "kb" / "cards.jsonl"


def main() -> int:
    rows = [json.loads(s) for s in CARDS.read_text(encoding="utf-8").splitlines() if s.strip()]
    for c in rows:
        pg.x("""INSERT INTO kb_cards (id, kind, title, body, aspect, tags, source)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE
                SET kind = EXCLUDED.kind, title = EXCLUDED.title, body = EXCLUDED.body,
                    aspect = EXCLUDED.aspect, tags = EXCLUDED.tags, source = EXCLUDED.source""",
             [c["id"], c["kind"], c["title"], c["body"], c.get("aspect") or "",
              c.get("tags") or [], c.get("source") or ""])
    n = pg.scalar("SELECT count(*) FROM kb_cards", default=0)
    print(f"[kb] 已同步 {len(rows)} 张卡，库内共 {n} 张")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
