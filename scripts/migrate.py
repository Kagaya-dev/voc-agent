"""版本化迁移入口：

    uv run python scripts/migrate.py

基线（db/schema.sql）+ 增量（db/migrations/*.sql，按文件名排序）。
每个文件的 sha256 记在 schema_migrations：内容变了会被识别为版本漂移，
而不是"以为跑过了"。生产里这一步由部署流水线调用，应用启动时只读不迁移。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from voc_agent import pg  # noqa: E402


def main() -> int:
    if not pg.available():
        print("[migrate] 数据库不可用：先 `docker compose up -d db`", flush=True)
        return 1
    for line in pg.migrate():
        print(f"[migrate] {line}", flush=True)
    print("[migrate] 完成", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
