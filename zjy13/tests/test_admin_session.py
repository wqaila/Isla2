"""管理 API 登录态（计划 P0-3）的回归锁。

重点锁三件事：
1. **默认关闭**：两个环境变量都没设 → ``from_env()`` 返回 None；
2. **配置写错是锁死不是敞开**：只设一半 / 密钥太短 → 拒绝一切登录；
3. **Cookie 不可伪造、过期即失效**（HMAC 签名 + payload 里的 exp）。
"""

from __future__ import annotations

import pytest

from server.security.admin_session import (
    COOKIE_NAME,
    ENV_COOKIE_SECURE,
    ENV_PASSWORD,
    ENV_SECRET,
    ENV_TTL_S,
    MIN_SECRET_LEN,
    AdminSession,
    parse_cookie_header,
)

PASSWORD = "correct-horse-battery-staple"
SECRET = "s" * 32


def _session(**kw) -> AdminSession:
    return AdminSession(PASSWORD, SECRET, **kw)


# ----------------------------------------------------------------------
# 默认关闭 / 配置不完整
# ----------------------------------------------------------------------


def test_from_env_returns_none_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_PASSWORD, raising=False)
    monkeypatch.delenv(ENV_SECRET, raising=False)
    assert AdminSession.from_env() is None


def test_from_env_locks_when_only_half_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """只给口令不给密钥：必须锁死，而不是悄悄退回无鉴权。"""
    monkeypatch.delenv(ENV_SECRET, raising=False)
    monkeypatch.setenv(ENV_PASSWORD, PASSWORD)
    session = AdminSession.from_env()
    assert session is not None and session.broken
    assert session.login(PASSWORD) is None
    assert session.verify("whatever.sig") is None


def test_short_secret_is_rejected() -> None:
    session = AdminSession(PASSWORD, "x" * (MIN_SECRET_LEN - 1))
    assert session.broken
    assert session.login(PASSWORD) is None


def test_from_env_enabled_when_both_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_PASSWORD, PASSWORD)
    monkeypatch.setenv(ENV_SECRET, SECRET)
    session = AdminSession.from_env()
    assert session is not None and not session.broken
    assert session.login(PASSWORD) is not None


# ----------------------------------------------------------------------
# 登录 / 校验
# ----------------------------------------------------------------------


def test_login_then_verify() -> None:
    session = _session()
    cookie = session.login(PASSWORD)
    assert cookie and "." in cookie
    identity = session.verify(cookie)
    assert identity is not None and identity.user == "admin"
    assert identity.expires_at > identity.issued_at


def test_wrong_password_rejected() -> None:
    session = _session()
    assert session.login(PASSWORD + "!") is None
    assert session.login("") is None


def test_tampered_cookie_rejected() -> None:
    session = _session()
    cookie = session.login(PASSWORD) or ""
    body, _, sig = cookie.partition(".")

    # 改签名
    assert session.verify(f"{body}.{'0' * len(sig)}") is None
    # 改 payload（伪造一个永不过期的会话）
    import base64
    import json

    forged = base64.urlsafe_b64encode(
        json.dumps({"u": "admin", "iat": 0, "exp": 9e12}).encode()
    ).decode().rstrip("=")
    assert session.verify(f"{forged}.{sig}") is None
    # 格式不对
    assert session.verify("") is None
    assert session.verify("no-dot") is None
    assert session.verify("....") is None


def test_expired_cookie_rejected() -> None:
    """时间推进到过期之后，同一个 Cookie 必须失效。"""
    now = [1000.0]
    session = _session(clock=lambda: now[0])
    cookie = session.login(PASSWORD) or ""
    assert session.verify(cookie) is not None
    now[0] += session.ttl_s + 1
    assert session.verify(cookie) is None


def test_other_secret_cannot_verify() -> None:
    """换密钥后旧 Cookie 全部作废（密钥轮换即踢人）。"""
    cookie = _session().login(PASSWORD) or ""
    other = AdminSession(PASSWORD, "t" * 32)
    assert other.verify(cookie) is None


# ----------------------------------------------------------------------
# Cookie 头
# ----------------------------------------------------------------------


def test_set_cookie_header_is_httponly() -> None:
    session = _session()
    header = session.set_cookie_header("abc.def")
    assert header.startswith(f"{COOKIE_NAME}=abc.def")
    assert "HttpOnly" in header and "SameSite=Lax" in header
    assert "Secure" not in header


def test_clear_cookie_header_expires_immediately() -> None:
    session = _session()
    header = session.clear_cookie_header()
    assert header.startswith(f"{COOKIE_NAME}=")
    assert "Max-Age=0" in header


def test_secure_flag_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_PASSWORD, PASSWORD)
    monkeypatch.setenv(ENV_SECRET, SECRET)
    monkeypatch.setenv(ENV_COOKIE_SECURE, "1")
    session = AdminSession.from_env()
    assert session is not None
    assert "Secure" in session.set_cookie_header("abc.def")


def test_ttl_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_PASSWORD, PASSWORD)
    monkeypatch.setenv(ENV_SECRET, SECRET)
    monkeypatch.setenv(ENV_TTL_S, "60")
    session = AdminSession.from_env()
    assert session is not None and session.ttl_s == 60.0


def test_identity_from_headers() -> None:
    session = _session()
    cookie = session.login(PASSWORD) or ""

    class _Headers:
        def __init__(self, raw: str) -> None:
            self._raw = raw

        def get(self, name: str) -> str:
            return self._raw if name == "Cookie" else ""

    assert session.identity_from_headers(_Headers(f"{COOKIE_NAME}={cookie}")) is not None
    assert session.identity_from_headers(_Headers("")) is None
    assert session.identity_from_headers(None) is None


def test_parse_cookie_header_tolerates_garbage() -> None:
    assert parse_cookie_header(f"{COOKIE_NAME}=abc") == {COOKIE_NAME: "abc"}
    assert parse_cookie_header("") == {}
    assert parse_cookie_header(";;;=") == {}
