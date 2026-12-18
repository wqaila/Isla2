"""管理 API 的登录态：单管理员口令 + 签名会话 Cookie（计划 P0-3）。

## 解决什么问题

``server/memory_api.py`` 此前只有可选的 ``X-Memory-Token`` 静态串：
它没有「谁」的概念，删除记忆时无法回答「谁在什么时候删了哪条」。
本模块补上最小可用的登录态——**单管理员口令 + HMAC 签名 Cookie**，
只用标准库（``hmac`` / ``hashlib`` / ``base64`` / ``secrets``），
Windows venv 不需要装任何东西。

## 为什么默认关闭

zjy14 的控制台页面还没接登录（见交付说明的已知缺口），真机/性能测试
正在跑。**只有 ``MEMORY_API_ADMIN_PASSWORD`` 与 ``MEMORY_API_SESSION_SECRET``
同时设置时才启用**；未设置时 :meth:`AdminSession.from_env` 返回 ``None``，
``memory_api`` 的鉴权逻辑保持原样（默认仍只绑回环）。

## 失败时是「锁死」不是「敞开」

口令或密钥只给了一半、或者密钥太短时，本模块返回一个
**永远登录不成功**的实例（``broken=True``）而不是 ``None``：
配置写错的后果应该是「管理接口谁都进不去」，而不是「悄悄回到无鉴权」。

## 令牌格式

``base64url(json{u,iat,exp}) + "." + hex(hmac_sha256(secret, 前半段))``

服务端无状态：重启后已签发的 Cookie 仍然有效（只要密钥不变），
过期时间写在 payload 里，由 :meth:`AdminSession.verify` 强制检查。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Any, Callable

logger = logging.getLogger("security.admin_session")

#: 管理员口令；**未设置即不启用**。
ENV_PASSWORD = "MEMORY_API_ADMIN_PASSWORD"
#: Cookie 签名密钥（建议 ≥ 32 字节随机）；**未设置即不启用**。
ENV_SECRET = "MEMORY_API_SESSION_SECRET"
#: 会话有效期（秒），默认 8 小时。
ENV_TTL_S = "MEMORY_API_SESSION_TTL_S"
#: 置 1 时给 Cookie 加 ``Secure``（把管理 API 放到 HTTPS 后面才需要）。
ENV_COOKIE_SECURE = "MEMORY_API_COOKIE_SECURE"

COOKIE_NAME = "zjy13_admin"
DEFAULT_TTL_S = 8 * 3600
#: 密钥最短长度。短密钥的 HMAC 可以被离线穷举，等于没有登录态。
MIN_SECRET_LEN = 16
DEFAULT_USER = "admin"


@dataclass(slots=True)
class AdminIdentity:
    """一个已通过校验的会话。"""

    user: str
    issued_at: float
    expires_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "user": self.user,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
        }


class AdminSession:
    """单管理员口令 + 签名 Cookie。"""

    def __init__(
        self,
        password: str,
        secret: str,
        *,
        ttl_s: float = DEFAULT_TTL_S,
        user: str = DEFAULT_USER,
        cookie_secure: bool = False,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.user = user
        self.ttl_s = max(60.0, float(ttl_s))
        self.cookie_secure = cookie_secure
        self._clock = clock
        self._secret = secret.encode("utf-8")
        # 口令同样只留摘要：内存 dump 也不该直接看到明文。
        self._password_digest = hashlib.sha256(password.encode("utf-8")).digest()
        #: 配置不完整（口令/密钥缺失或太短）时为真：启用鉴权但拒绝一切登录。
        self.broken = not password or len(secret) < MIN_SECRET_LEN

    # ------------------------------------------------------------------
    # 构造
    # ------------------------------------------------------------------

    @classmethod
    def from_env(cls) -> "AdminSession | None":
        """按环境变量构造；两个变量都未设置时返回 ``None``（默认关闭）。"""
        password = os.environ.get(ENV_PASSWORD, "")
        secret = os.environ.get(ENV_SECRET, "")
        if not password and not secret:
            return None

        session = cls(
            password,
            secret,
            ttl_s=_env_float(ENV_TTL_S, DEFAULT_TTL_S),
            cookie_secure=os.environ.get(ENV_COOKIE_SECURE, "").strip()
            in {"1", "true", "yes"},
        )
        if session.broken:
            logger.error(
                "管理 API 登录态配置不完整（需要 %s 与 ≥%d 字节的 %s）："
                "已启用鉴权但拒绝一切登录",
                ENV_PASSWORD, MIN_SECRET_LEN, ENV_SECRET,
            )
        else:
            logger.info("管理 API 登录态已启用（用户=%s）", session.user)
        return session

    # ------------------------------------------------------------------

    def _sign(self, payload: str) -> str:
        return hmac.new(self._secret, payload.encode("ascii"), hashlib.sha256).hexdigest()

    def login(self, password: str) -> str | None:
        """口令正确返回 Cookie 值，否则 ``None``。"""
        if self.broken:
            return None
        given = hashlib.sha256((password or "").encode("utf-8")).digest()
        # compare_digest：避免按字节比较带来的时序侧信道。
        if not hmac.compare_digest(given, self._password_digest):
            return None
        now = self._clock()
        payload = json.dumps(
            {"u": self.user, "iat": now, "exp": now + self.ttl_s, "n": secrets.token_hex(8)},
            separators=(",", ":"),
        ).encode("utf-8")
        body = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
        return f"{body}.{self._sign(body)}"

    def verify(self, cookie_value: str) -> AdminIdentity | None:
        """校验 Cookie 值；签名不符 / 过期 / 格式错一律返回 ``None``。"""
        if self.broken or not cookie_value:
            return None
        body, _, signature = cookie_value.partition(".")
        if not body or not signature:
            return None
        if not hmac.compare_digest(self._sign(body), signature):
            return None
        try:
            raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
            data = json.loads(raw)
        except (ValueError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        try:
            expires_at = float(data["exp"])
            issued_at = float(data.get("iat", 0.0))
        except (KeyError, TypeError, ValueError):
            return None
        if expires_at <= self._clock():
            return None
        return AdminIdentity(
            user=str(data.get("u") or self.user),
            issued_at=issued_at,
            expires_at=expires_at,
        )

    # ------------------------------------------------------------------
    # Cookie 读写
    # ------------------------------------------------------------------

    def identity_from_headers(self, headers: Any) -> AdminIdentity | None:
        """从请求头 ``Cookie`` 里取出并校验会话。"""
        raw = headers.get("Cookie") if headers is not None else None
        if not raw:
            return None
        return self.verify(parse_cookie_header(raw).get(COOKIE_NAME, ""))

    def set_cookie_header(self, cookie_value: str) -> str:
        """登录成功时回给浏览器的 ``Set-Cookie`` 值。"""
        parts = [
            f"{COOKIE_NAME}={cookie_value}",
            "Path=/",
            "HttpOnly",       # 脚本读不到，XSS 也偷不走
            "SameSite=Lax",   # 管理接口不做跨站写操作，Lax 足够且不挡同源跳转
            f"Max-Age={int(self.ttl_s)}",
        ]
        if self.cookie_secure:
            parts.append("Secure")
        return "; ".join(parts)

    def clear_cookie_header(self) -> str:
        """登出：同名 Cookie 立刻过期。"""
        parts = [f"{COOKIE_NAME}=", "Path=/", "HttpOnly", "SameSite=Lax", "Max-Age=0"]
        if self.cookie_secure:
            parts.append("Secure")
        return "; ".join(parts)


def parse_cookie_header(raw: str) -> dict[str, str]:
    """解析 ``Cookie`` 请求头；畸形输入返回空字典而不是抛异常。"""
    jar = SimpleCookie()
    try:
        jar.load(raw or "")
    except Exception:  # noqa: BLE001 - 客户端发什么都有可能，不能因此 500
        return {}
    return {key: morsel.value for key, morsel in jar.items()}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


__all__ = [
    "AdminSession",
    "AdminIdentity",
    "parse_cookie_header",
    "COOKIE_NAME",
    "DEFAULT_TTL_S",
    "ENV_PASSWORD",
    "ENV_SECRET",
    "ENV_TTL_S",
    "ENV_COOKIE_SECURE",
]
