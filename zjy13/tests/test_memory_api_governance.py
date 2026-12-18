"""记忆管理 API 的登录态 / 审计 / 导出 / 彻底删除（计划 P0-3、P1-6）。

**不起端口**：直接调用 ``make_handler()`` 产出的处理函数（用一个最小的假
请求对象喂给它），因此不会与正在跑的真机/性能测试抢端口，也不会真的
listen。请求头/响应头都在内存里捕获。

重点锁：
1. 未设置 ``MEMORY_API_ADMIN_PASSWORD`` / ``MEMORY_API_SESSION_SECRET`` 时
   行为与现在完全一致（不需要登录、没有 Set-Cookie、CORS 仍是 ``*``）；
2. 启用后除 ``/health`` 与 ``/api/admin/*`` 外一律要登录；
3. 删除 / 彻底删除 / 导出都会写审计行，且 actor 是登录用户。
"""

from __future__ import annotations

import email.message
import io
import json
from pathlib import Path
from typing import Any

import pytest

from server.dialogue.memory_store import MemoryCandidate, MemoryStore
from server.memory_api import MemoryAPI
from server.security.admin_session import (
    COOKIE_NAME,
    ENV_PASSWORD,
    ENV_SECRET,
    AdminSession,
)

PASSWORD = "correct-horse-battery-staple"
SECRET = "k" * 32


class StubTTS:
    """最小 TTS 网关替身：这些用例不碰 TTS，也绝不能去打真实引擎。"""

    engines: dict[str, Any] = {}
    default = "zjy14"

    def list_engines(self) -> list[dict[str, Any]]:
        return []

    def health(self, engine_id: str) -> dict[str, Any]:
        raise KeyError(engine_id)


@pytest.fixture()
def store(tmp_path: Path) -> MemoryStore:
    s = MemoryStore(tmp_path / "memory.db")
    s.add("dev", MemoryCandidate("preference", "用户喜欢猫", "preference:猫"))
    s.add("dev", MemoryCandidate("relationship", "用户是程序员", "relationship:identity"))
    s.add("dev", MemoryCandidate("preference", "用户喜欢狗", "preference:猫"))  # 产生版本
    return s


def _api(store: MemoryStore, *, admin: AdminSession | None = None) -> MemoryAPI:
    return MemoryAPI(store, tts=StubTTS(), default_device="dev", admin=admin)


def _call(
    api: MemoryAPI,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, str], Any]:
    """直接驱动处理函数，返回 (状态码, 响应头, JSON 体)。"""
    handler_cls = api.make_handler()
    handler = handler_cls.__new__(handler_cls)  # 跳过 socket 相关的 __init__

    raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
    msg = email.message.Message()
    for key, value in (headers or {}).items():
        msg[key] = value
    if body is not None:
        msg["Content-Length"] = str(len(raw_body))

    captured: list[tuple[str, str]] = []
    status: dict[str, int] = {}

    handler.headers = msg
    handler.path = path
    handler.rfile = io.BytesIO(raw_body)
    handler.wfile = io.BytesIO()
    handler.client_address = ("127.0.0.1", 0)
    handler.address_string = lambda: "127.0.0.1"  # type: ignore[method-assign]
    handler.send_response = lambda code, message=None: status.__setitem__(  # type: ignore[method-assign]
        "code", int(code)
    )
    handler.send_header = lambda k, v: captured.append((k, v))  # type: ignore[method-assign]
    handler.end_headers = lambda: None  # type: ignore[method-assign]

    getattr(handler, f"do_{method}")()

    payload = handler.wfile.getvalue()  # type: ignore[attr-defined]
    parsed = json.loads(payload) if payload else {}
    return status.get("code", 0), dict(captured), parsed


def _login(api: MemoryAPI) -> str:
    status, headers, _ = _call(
        api, "POST", "/api/admin/login", body={"password": PASSWORD}
    )
    assert status == 200
    cookie = headers["Set-Cookie"]
    return cookie.split(";")[0]  # "zjy13_admin=<值>"


# ----------------------------------------------------------------------
# 默认关闭：行为与现在一致
# ----------------------------------------------------------------------


def test_default_off_needs_no_login(
    store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_PASSWORD, raising=False)
    monkeypatch.delenv(ENV_SECRET, raising=False)

    api = MemoryAPI(store, tts=StubTTS(), default_device="dev")
    assert api.admin is None

    status, headers, body = _call(api, "GET", "/api/memories")
    assert status == 200 and body["count"] == 2
    # 未启用登录态时不发 credentials，CORS 保持 `*`（zjy14 页面照旧能跨端口调）
    assert headers["Access-Control-Allow-Origin"] == "*"
    assert "Access-Control-Allow-Credentials" not in headers
    assert "Set-Cookie" not in headers


def test_default_off_has_no_login_endpoint(
    store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_PASSWORD, raising=False)
    monkeypatch.delenv(ENV_SECRET, raising=False)
    api = MemoryAPI(store, tts=StubTTS(), default_device="dev")

    status, _, body = _call(api, "GET", "/api/admin/session")
    assert status == 200 and body == {
        "enabled": False, "authenticated": False, "user": ""
    }
    status, _, _ = _call(api, "POST", "/api/admin/login", body={"password": PASSWORD})
    assert status == 404


def test_default_off_still_supports_token_guard(store: MemoryStore) -> None:
    """``X-Memory-Token`` 这层不能被登录态挤掉。"""
    api = MemoryAPI(store, tts=StubTTS(), default_device="dev", token="tk")
    assert _call(api, "GET", "/api/memories")[0] == 401
    status, _, body = _call(
        api, "GET", "/api/memories", headers={"X-Memory-Token": "tk"}
    )
    assert status == 200 and body["count"] == 2


# ----------------------------------------------------------------------
# 启用登录态
# ----------------------------------------------------------------------


def test_enabled_requires_session(store: MemoryStore) -> None:
    api = _api(store, admin=AdminSession(PASSWORD, SECRET))
    for method, path in (
        ("GET", "/api/memories"),
        ("GET", "/api/memories/export"),
        ("GET", "/api/memories/audit"),
        ("DELETE", "/api/memories/1"),
    ):
        status, _, body = _call(api, method, path)
        assert status == 401, f"{method} {path} 应要求登录"
        assert body["login_required"] is True


def test_health_and_session_probe_stay_open(store: MemoryStore) -> None:
    """探活与登录态自检不能要登录，否则页面连登录框都显示不出来。"""
    api = _api(store, admin=AdminSession(PASSWORD, SECRET))
    assert _call(api, "GET", "/health")[0] == 200
    status, _, body = _call(api, "GET", "/api/admin/session")
    assert status == 200 and body["enabled"] is True and body["authenticated"] is False


def test_login_flow(store: MemoryStore) -> None:
    api = _api(store, admin=AdminSession(PASSWORD, SECRET))

    status, _, _ = _call(api, "POST", "/api/admin/login", body={"password": "wrong"})
    assert status == 401

    status, headers, body = _call(
        api, "POST", "/api/admin/login", body={"password": PASSWORD}
    )
    assert status == 200 and body["user"] == "admin"
    cookie_header = headers["Set-Cookie"]
    assert cookie_header.startswith(f"{COOKIE_NAME}=")
    assert "HttpOnly" in cookie_header

    cookie = cookie_header.split(";")[0]
    status, _, body = _call(api, "GET", "/api/memories", headers={"Cookie": cookie})
    assert status == 200 and body["count"] == 2

    status, _, body = _call(
        api, "GET", "/api/admin/session", headers={"Cookie": cookie}
    )
    assert body["authenticated"] is True and body["user"] == "admin"


def test_forged_cookie_rejected(store: MemoryStore) -> None:
    api = _api(store, admin=AdminSession(PASSWORD, SECRET))
    cookie = _login(api)
    tampered = cookie[:-2] + "xy"
    status, _, _ = _call(api, "GET", "/api/memories", headers={"Cookie": tampered})
    assert status == 401


def test_logout_clears_cookie(store: MemoryStore) -> None:
    api = _api(store, admin=AdminSession(PASSWORD, SECRET))
    cookie = _login(api)
    status, headers, _ = _call(
        api, "POST", "/api/admin/logout", headers={"Cookie": cookie}
    )
    assert status == 200
    assert headers["Set-Cookie"].startswith(f"{COOKIE_NAME}=")
    assert "Max-Age=0" in headers["Set-Cookie"]


def test_cors_echoes_origin_when_session_enabled(store: MemoryStore) -> None:
    """带 Cookie 的跨域请求不能用 `*`，必须回显具体来源。"""
    api = _api(store, admin=AdminSession(PASSWORD, SECRET))
    cookie = _login(api)
    status, headers, _ = _call(
        api,
        "GET",
        "/api/memories",
        headers={"Cookie": cookie, "Origin": "http://localhost:5173"},
    )
    assert status == 200
    assert headers["Access-Control-Allow-Origin"] == "http://localhost:5173"
    assert headers["Access-Control-Allow-Credentials"] == "true"
    assert headers["Vary"] == "Origin"


# ----------------------------------------------------------------------
# 审计（P0-3：谁在什么时候删了哪条记忆）
# ----------------------------------------------------------------------


def test_soft_delete_audits_actor(store: MemoryStore) -> None:
    api = _api(store, admin=AdminSession(PASSWORD, SECRET))
    cookie = _login(api)
    target = store.list("dev")[0].id

    status, _, body = _call(
        api, "DELETE", f"/api/memories/{target}", headers={"Cookie": cookie}
    )
    assert status == 200 and body["deleted"] is True

    entries = store.audit_entries("dev")
    assert entries[0]["action"] == "delete"
    assert entries[0]["actor"] == "admin"
    assert entries[0]["memory_id"] == target


def test_hard_delete_removes_row_and_versions(store: MemoryStore) -> None:
    api = _api(store, admin=AdminSession(PASSWORD, SECRET))
    cookie = _login(api)
    target = store.list("dev")[0].id
    assert store.versions(target)  # 覆盖过 → 有版本

    status, _, body = _call(
        api,
        "DELETE",
        f"/api/memories/{target}?hard=1",
        headers={"Cookie": cookie},
    )
    assert status == 200 and body["purged"] is True and body["removed"] == 1
    assert all(r.id != target for r in store.list("dev", include_deleted=True))
    assert store.versions(target) == []
    assert store.audit_entries("dev")[0]["action"] == "purge"


def test_purge_endpoint_requires_confirm(store: MemoryStore) -> None:
    api = _api(store, admin=AdminSession(PASSWORD, SECRET))
    cookie = _login(api)

    status, _, _ = _call(
        api, "POST", "/api/memories/purge",
        headers={"Cookie": cookie}, body={"device_id": "dev"},
    )
    assert status == 400
    assert len(store.list("dev", include_deleted=True)) == 2

    status, _, body = _call(
        api, "POST", "/api/memories/purge",
        headers={"Cookie": cookie}, body={"device_id": "dev", "confirm": True},
    )
    assert status == 200 and body["removed"] == 2
    assert store.list("dev", include_deleted=True) == []
    assert store.audit_entries("dev")[0]["action"] == "purge"


def test_export_writes_audit_and_supports_versions(store: MemoryStore) -> None:
    api = _api(store, admin=AdminSession(PASSWORD, SECRET))
    cookie = _login(api)

    status, _, body = _call(
        api, "GET", "/api/memories/export", headers={"Cookie": cookie}
    )
    assert status == 200
    assert body["count"] == 2
    assert "versions" not in body["memories"][0]  # 默认不带版本，兼容旧页面

    status, _, body = _call(
        api, "GET", "/api/memories/export?versions=1", headers={"Cookie": cookie}
    )
    assert status == 200 and body["include_versions"] is True
    assert any(m["versions"] for m in body["memories"])

    actions = [e["action"] for e in store.audit_entries("dev")]
    assert actions.count("export") == 2
    assert all(e["actor"] == "admin" for e in store.audit_entries("dev"))


def test_audit_endpoint(store: MemoryStore) -> None:
    api = _api(store, admin=AdminSession(PASSWORD, SECRET))
    cookie = _login(api)
    target = store.list("dev")[0].id
    _call(api, "DELETE", f"/api/memories/{target}", headers={"Cookie": cookie})

    status, _, body = _call(
        api, "GET", "/api/memories/audit?device_id=dev", headers={"Cookie": cookie}
    )
    assert status == 200
    assert body["entries"][0]["action"] == "delete"
    assert body["entries"][0]["actor"] == "admin"


def test_actor_without_session_is_local(store: MemoryStore) -> None:
    """未启用登录态时审计里的「谁」记为本机回环，而不是假装是管理员。"""
    api = _api(store)  # admin=None
    target = store.list("dev")[0].id
    _call(api, "DELETE", f"/api/memories/{target}")
    assert store.audit_entries("dev")[0]["actor"] == "local"
