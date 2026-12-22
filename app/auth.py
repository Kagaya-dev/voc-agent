"""认证：密码散列 + JWT（HttpOnly Cookie）+ 租户上下文。

为什么是这三件事而不是"加个登录页"：

1. **密码用 scrypt**（stdlib）：内存硬 + 加盐，不引第三方也能过"别存明文"这一关；
   格式自带参数 `scrypt$n$r$p$salt$hash`，将来升级参数时老密码仍可校验。
2. **JWT 放 HttpOnly Cookie**：前端 JS 拿不到 token，XSS 偷不走；
   `SameSite=Lax` 挡住跨站 POST。localStorage 方案在面试里是减分项。
3. **租户写进 token（tid）并在服务端复核**：前端传什么都不算数，
   数据可见范围由 `app.tenant_id` 这个 PG 会话变量 + RLS 决定（见 0003 迁移）。

角色：owner（管人/全权）> operator（跑分析、审批）> viewer（只读）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import warnings
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Cookie, Depends, Header, HTTPException, status

COOKIE = "voc_token"
ALG = "HS256"
TTL_HOURS = int(os.getenv("AUTH_TTL_HOURS", "12"))
SECRET = os.getenv("AUTH_SECRET", "dev-only-change-me")
MAX_FAILED = int(os.getenv("AUTH_MAX_FAILED", "5"))
LOCK_MINUTES = int(os.getenv("AUTH_LOCK_MINUTES", "15"))
MIN_PASSWORD = int(os.getenv("AUTH_MIN_PASSWORD", "8"))

_WEAK = {"password", "12345678", "123456789", "qwerty123", "admin123",
         "11111111", "aaaaaaaa", "abcdefgh", "p@ssw0rd", "iloveyou"}


def validate_password(password: str) -> None:
    """最朴素的密码策略：长度 + 字母数字 + 常见弱口令。

    没有做"90 天强制改密"：NIST 800-63B 明确不建议周期性改密，
    真正该做的是撞库检测 + 长度。面试被问"为什么不做复杂度要求"，答这条。
    """
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"密码至少 {MIN_PASSWORD} 位")
    if password.lower() in _WEAK:
        raise ValueError("这个密码在常见弱口令表里")
    if not (any(c.isalpha() for c in password) and any(c.isdigit() for c in password)):
        raise ValueError("密码要同时含字母和数字")


def check_secret() -> None:
    """HS256 的密钥短于 32 字节会降强度（RFC 7518 §3.2）。服务启动时报一声，别等审计才发现。

    不放在 import 时：种子脚本、CLI 只借散列函数，不该被 JWT 的密钥规则连坐。
    """
    if len(SECRET.encode()) < 32:
        warnings.warn(
            f"AUTH_SECRET 只有 {len(SECRET.encode())} 字节，HS256 建议 ≥32；生产必须换长随机串",
            RuntimeWarning, stacklevel=2,
        )
ISSUER = "voc-agent"

_ROLES = {"owner": 3, "operator": 2, "viewer": 1}
ROLE_LABEL = {"owner": "所有者", "operator": "运营", "viewer": "只读"}


# ---------------------------------------------------------------- 密码
def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1, dklen=32)
    b = base64.b64encode
    return f"scrypt$16384$8$1${b(salt).decode()}${b(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64),
                            n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(dk, base64.b64decode(hash_b64))
    except Exception:  # noqa: BLE001  坏的散列不能变成 500
        return False


# ---------------------------------------------------------------- JWT
@dataclass(frozen=True)
class User:
    id: str
    tenant_id: str
    email: str
    role: str
    token_version: int = 0

    @property
    def is_admin(self) -> bool:
        return self.role == "owner"


def make_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user.id, "tid": user.tenant_id, "email": user.email,
        "role": user.role, "iss": ISSUER,
        # 会话吊销的关键：JWT 无状态，吊销只能靠"版本号对不上就作废"
        "tv": user.token_version,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=TTL_HOURS)).timestamp()),
    }
    return jwt.encode(payload, SECRET, algorithm=ALG)


def decode_token(token: str) -> dict:
    return jwt.decode(token, SECRET, algorithms=[ALG], issuer=ISSUER)


# ---------------------------------------------------------------- 依赖
def _token_from(cookie: str | None, authorization: str | None) -> str | None:
    if cookie:
        return cookie
    if authorization and authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1].strip()
    return None


def current_user(
    voc_token: str | None = Cookie(default=None),
    authorization: str | None = Header(default=None),
) -> User:
    """每个受保护路由都挂它：解 token → 查库确认账号仍有效 → 返回租户。"""
    token = _token_from(voc_token, authorization)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "未登录")
    try:
        claims = decode_token(token)
    except jwt.ExpiredSignatureError as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "登录已过期，请重新登录") from e
    except jwt.PyJWTError as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "无效的凭证") from e

    from voc_agent import pg  # 延迟导入：auth 被测试单独 import 时不拉库

    row = pg.q1("""SELECT id::text, tenant_id, email, role, is_active
                          , token_version
                   FROM users WHERE id = %s""", (claims.get("sub"),))
    if not row or not row["is_active"]:
        # 用户被停用后，已签发的 token 也立刻失效（这是 JWT 的常见坑）
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "账号不存在或已停用")
    if int(claims.get("tv", 0)) != int(row["token_version"]):
        # 改密/踢下线/停用会 +1：旧 token 立刻作废，不用等它过期
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "会话已失效，请重新登录")
    return User(id=row["id"], tenant_id=row["tenant_id"],
                email=row["email"], role=row["role"],
                token_version=int(row["token_version"]))


def require(*roles: str):
    """角色门：审批/建 run 需要 operator 以上，管人需要 owner。"""
    need = min(_ROLES[r] for r in roles)

    def _dep(user: User = Depends(current_user)) -> User:
        if _ROLES.get(user.role, 0) < need:
            raise HTTPException(status.HTTP_403_FORBIDDEN,
                                f"需要 {ROLE_LABEL[min(roles, key=_ROLES.get)]} 及以上权限")
        return user

    return _dep
