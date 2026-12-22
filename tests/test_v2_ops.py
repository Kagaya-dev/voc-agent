"""第二轮的"运维级"测试：会话吊销、密码策略、登录锁定、写回幂等。

为什么这些要单独一个文件：
- `test_auth.py` 只验证"看不见别人的数据"这类隔离；
- 这里验证的是 **凭证生命周期** 和 **有副作用的动作**——两类最容易在演示里被绕过的点。
- 所有写操作都用临时账号/临时写回记录，跑完清掉，不污染演示数据。
"""

from __future__ import annotations

import os
import uuid

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("AUTH_SECRET", "test-secret-not-for-prod")

from app import auth, main  # noqa: E402
from voc_agent import pg, writeback  # noqa: E402

DEMO = {"email": "demo@voc.local", "password": "demo1234"}


@pytest.fixture(scope="module")
def client() -> TestClient:
    with TestClient(main.app) as c:
        yield c


def _login(c: TestClient, who: dict) -> TestClient:
    r = c.post("/api/auth/login", json=who)
    assert r.status_code == 200, r.text
    return c


# ---------------------------------------------------------------- 密码策略
def test_密码策略拒绝弱口令() -> None:
    for bad in ("short", "password", "12345678", "aaaaaaaa", "abcdefgh"):
        with pytest.raises(ValueError):
            auth.validate_password(bad)
    auth.validate_password("Str0ngEnough9")  # 不抛就算过


# ---------------------------------------------------------------- 会话吊销
def test_改密或踢下线后旧token立刻失效(client: TestClient) -> None:
    c = _login(TestClient(main.app), DEMO)
    assert c.get("/api/auth/me").status_code == 200

    uid = pg.q1("SELECT id::text FROM users WHERE email = %s", (DEMO["email"],))["id"]
    before = pg.user_auth_state(uid)["token_version"]
    pg.bump_token_version(uid)
    try:
        # JWT 还没过期，但 token_version 对不上 → 立刻 401（这是"吊销"而不是"过期"）
        assert c.get("/api/auth/me").status_code == 401
    finally:
        pg.x("UPDATE users SET token_version = %s WHERE id = %s", (before, uid))
    assert _login(TestClient(main.app), DEMO).get("/api/auth/me").status_code == 200


# ---------------------------------------------------------------- 登录锁定
def test_连续失败会锁定账号(client: TestClient) -> None:
    email = f"lock-test-{uuid.uuid4().hex[:8]}@voc.local"
    uid = pg.create_user("demo", email, auth.hash_password("Temp12345"), "viewer")
    try:
        codes = []
        for _ in range(auth.MAX_FAILED):
            r = client.post("/api/auth/login", json={"email": email, "password": "wrong-pass"})
            codes.append(r.status_code)
        # 第 N 次失败当场置锁（响应仍是 401），下一次才是 429
        assert codes == [401] * auth.MAX_FAILED, codes
        assert pg.user_auth_state(uid)["locked_until"] is not None
        # 锁上以后，密码对也不行
        r = client.post("/api/auth/login", json={"email": email, "password": "Temp12345"})
        assert r.status_code == 429, r.text
    finally:
        pg.x("DELETE FROM users WHERE id = %s", (uid,))


# ---------------------------------------------------------------- 写回
def test_沙箱适配器可回滚且不认别人的id() -> None:
    ad = writeback.FakeAmazonAdapter()
    req = writeback.WritebackRequest(run_id="r", tenant_id="demo", action_code="A1",
                                     payload={"sku": "B0TEST0001"}, idempotency_key="k")
    res = ad.write(req)
    assert res.status == "applied" and res.external_id
    assert ad.rollback("sbx-does-not-exist", None).status == "failed"  # 别家的 id 撤不掉
    assert ad.rollback(res.external_id, res.before).status == "rolled_back"


def test_写回默认_dry_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WRITEBACK_MODE", raising=False)
    assert writeback.is_dry_run() is True
    monkeypatch.setenv("WRITEBACK_MODE", "apply")
    assert writeback.is_dry_run() is False
    assert writeback.is_dry_run(dry_run=True) is True  # 显式参数优先


def test_幂等键重复写入只有一条() -> None:
    """同一个 key 写两次：第二次是 UPDATE，不是 INSERT。"""
    if not pg.available():
        pytest.skip("数据库不可用")
    run = pg.q1("SELECT id::text, tenant_id FROM runs ORDER BY created_at LIMIT 1")
    if not run:
        pytest.skip("没有 run，幂等测试需要一条 run 作为外键")
    key = f"test:{uuid.uuid4().hex[:8]}"
    try:
        with pg.tenant(run["tenant_id"]):
            for status in ("applied", "rolled_back"):
                pg.writeback_upsert(
                    idempotency_key=key, run_id=run["id"], action_code="T1",
                    tenant_id=run["tenant_id"], adapter="fake-amazon", mode="dry_run",
                    status=status, external_id="sbx-test", request={"a": 1},
                    result={"b": 2}, before={"old": True}, diff_preview="x",
                )
            rows = pg.q("SELECT status FROM writebacks WHERE idempotency_key = %s", (key,))
        assert len(rows) == 1 and rows[0]["status"] == "rolled_back"
    finally:
        with pg.tenant(run["tenant_id"]):
            pg.x("DELETE FROM writebacks WHERE idempotency_key = %s", (key,))
