"""产物完整性审计：磁盘文件 vs artifacts 表的 sha256/bytes。

用法：
    uv run python scripts/verify_artifacts.py           # 只报告
    uv run python scripts/verify_artifacts.py --fix     # 去重复行 + 用磁盘内容刷新指纹

为什么要这个脚本：
`artifacts` 行的作用是"证明当时交付的是哪个字节"（审计、防篡改、可复现）。
一旦文件被重新生成而登记表没更新，指纹就过期了——审计时"账实不符"。
这是把"完整性"从口号变成可执行检查的最小代价做法。
"""

import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from voc_agent import pg  # noqa: E402


def main(fix: bool) -> int:
    rows = pg.q("""SELECT id, run_id, kind, path, sha256, bytes
                   FROM artifacts ORDER BY id""")
    print(f"登记 {len(rows)} 条产物")

    seen: set[tuple] = set()
    dup, missing, stale = 0, 0, 0
    for r in rows:
        key = (r["run_id"], r["kind"], str(r["path"]).replace("\\", "/"))
        if key in seen:
            dup += 1
            print(f"  重复行 id={r['id']} {r['kind']} {Path(r['path']).name}")
            if fix:
                pg.x("DELETE FROM artifacts WHERE id = %s", (r["id"],))
            continue
        seen.add(key)

        # path 现在只存相对文件名：相对名 + 报告目录 = 绝对位置，与机器/容器解耦
        p = Path(r["path"])
        if not p.is_absolute():
            p = (pg.ROOT / "reports" / p).resolve()
        if not p.exists():
            missing += 1
            print(f"  文件缺失 id={r['id']} {p}")
            continue
        data = p.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != r["sha256"] or len(data) != r["bytes"]:
            stale += 1
            print(f"  指纹过期 id={r['id']} {p.name}: 盘上 {len(data)}B/{digest[:12]} vs 登记 {r['bytes']}B/{r['sha256'][:12]}")
            if fix:
                pg.x("UPDATE artifacts SET sha256 = %s, bytes = %s WHERE id = %s",
                     (digest, len(data), r["id"]))

    print(f"\n重复 {dup} · 缺失 {missing} · 指纹过期 {stale}")
    if fix:
        print("已修复（--fix）")
    return 0 if (dup == 0 and missing == 0 and stale == 0) else 1


if __name__ == "__main__":
    raise SystemExit(main("--fix" in sys.argv))
