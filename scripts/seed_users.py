"""种子：两个演示租户 + 演示账号（幂等）。

用途：
1. 本地第一次跑起来就能登录（demo@voc.local / acme@voc.local，密码 demo1234）
2. CI 空库里也能验证"两租户互相看不见"，否则登录都过不去，隔离测试直接跳过

生产不该跑这个脚本（密码是公开的演示值）。所以它只创建"演示"账号，且已存在就跳过。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from voc_agent import pg  # noqa: E402

DEMO_PASSWORD = "demo1234"
ACCOUNTS = [
    ("demo", "demo@voc.local", "owner", "演示卖家（美国站，Hanes 男士内裤）"),
    ("acme", "acme@voc.local", "owner", "对照租户（用于验证隔离）"),
]


def main() -> int:
    import hashlib  # noqa: F401  (散列在 app.auth 里)

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.auth import hash_password

    for tenant, email, role, name in ACCOUNTS:
        pg.x("""INSERT INTO tenants (id, name, plan) VALUES (%s, %s, 'standard')
                ON CONFLICT (id) DO NOTHING""", (tenant, name))
        if pg.find_users_by_email(email):
            print(f"  跳过（已存在）：{email}")
            continue
        uid = pg.create_user(tenant, email, hash_password(DEMO_PASSWORD), role)
        print(f"  创建 {email}  tenant={tenant} role={role} id={uid}")
    print("种子完成")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
