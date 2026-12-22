"""鉴权与多租户隔离的测试。

只用「读」接口，不写库：测试可以反复跑，不会污染演示数据。
三个断点对应三种真实故障：
1) 没登录能读到数据（漏挂依赖）
2) 能读到别人的 run（RLS/过滤失效，最危险——不报错的那种）
3) 能下载别人的产物（文件接口绕过数据归属校验）
"""

import os

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("AUTH_SECRET", "test-secret-not-for-prod")

from app import main  # noqa: E402
from voc_agent import pg  # noqa: E402

DEMO = {"email": "demo@voc.local", "password": "demo1234"}
ACME = {"email": "acme@voc.local", "password": "demo1234"}


@pytest.fixture(scope="module")
def client() -> TestClient:
    with TestClient(main.app) as c:  # 触发 startup 路由自检
        yield c


def _login(c: TestClient, who: dict) -> TestClient:
    r = c.post("/api/auth/login", json=who)
    assert r.status_code == 200, r.text
    assert "voc_token" in r.cookies
    return c


def test_路由自检通过(client: TestClient) -> None:
    # startup 里没挂鉴权的 /api 路由会让 app 起不来；能到这里就说明全员挂了依赖
    assert client.get("/api/health").status_code == 200


def test_未登录一律401(client: TestClient) -> None:
    for path in ("/api/runs", "/api/metrics", "/api/actions", "/api/audit"):
        assert client.get(path).status_code == 401, path


def test_错误密码401(client: TestClient) -> None:
    assert client.post("/api/auth/login", json={"email": DEMO["email"], "password": "x"}).status_code == 401


def test_两个租户互相看不见(client: TestClient) -> None:
    demo = _login(TestClient(main.app), DEMO)
    acme = _login(TestClient(main.app), ACME)

    demo_runs = demo.get("/api/runs").json()
    acme_runs = acme.get("/api/runs").json()
    if not demo_runs:
        # CI 用空库验证"结构"（鉴权/RLS 开关）；本地有演示数据时再验证"内容"
        pytest.skip("空库：无演示 run，跳过两租户内容对比")
    assert acme_runs == [], "acme 不该看到别人的 run"

    target = demo_runs[0]["id"]
    # 跨租户读：必须是 404（不是 403 —— 403 会泄露"这个 id 存在"）
    assert acme.get(f"/api/runs/{target}").status_code == 404
    assert demo.get(f"/api/runs/{target}").status_code == 200


def test_产物下载按归属校验(client: TestClient) -> None:
    demo = _login(TestClient(main.app), DEMO)
    acme = _login(TestClient(main.app), ACME)

    runs = demo.get("/api/runs").json()
    if not runs:
        pytest.skip("空库：无演示 run，跳过产物归属校验")
    art = [a for a in demo.get(f"/api/runs/{runs[0]['id']}").json()["artifacts"] if a["name"]]
    if not art:
        pytest.skip("空库：演示 run 没有产物")
    name = art[0]["name"]

    assert demo.get(f"/api/files/{name}").status_code == 200
    assert acme.get(f"/api/files/{name}").status_code == 404


def test_角色门禁(client: TestClient) -> None:
    demo = _login(TestClient(main.app), DEMO)
    me = demo.get("/api/auth/me").json()
    assert me["role"] in {"owner", "operator", "viewer"}
    # viewer 不该能建 run（owner 可以，但这里只验证门禁存在，不去真的建）
    users = demo.get("/api/auth/users")
    assert users.status_code == 200
    roles = {u["role"] for u in users.json()}
    assert roles <= {"owner", "operator", "viewer"}
    # 不存在的用户 → 404
    assert demo.post("/api/auth/users/00000000-0000-0000-0000-000000000000/active", json={"is_active": False}).status_code == 404


def test_库里确实开着_RLS() -> None:
    # 光看代码不算数，问数据库：表上必须是 FORCE（属主也受策略约束）
    rows = pg.q("""SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
                   FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                   WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relname = ANY(%s)""",
                (["runs", "jobs", "findings", "artifacts", "observations", "kb_retrievals", "audit_log"],))
    assert {r["relname"] for r in rows} == {
        "runs", "jobs", "findings", "artifacts", "observations", "kb_retrievals", "audit_log"
    }
    for r in rows:
        assert r["relrowsecurity"] and r["relforcerowsecurity"], r["relname"]
