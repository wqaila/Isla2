"""zjy13 的管理 API（记忆 + TTS 引擎），独立端口，stdlib 实现。

## 为什么单独起一个 HTTP 服务

zjy13 的 WebSocket 端口上挂的 ``/api/devices`` 是**只读**的：``websockets`` 的
``process_request`` 钩子拿不到 HTTP 方法（见 server.py 里的注释），因此做不了
``DELETE /api/memories/1``。管理操作需要写方法与 POST，所以单独开一个
标准库 ``ThreadingHTTPServer``：

- 只依赖标准库，Windows venv 不需要额外安装；
- 默认只绑 ``127.0.0.1``，不对外暴露；
- 端口 ``MEMORY_API_PORT``（默认 8766），``MEMORY_API=0`` 可关闭；
- 可选 ``MEMORY_API_TOKEN``：设置后所有请求必须带 ``X-Memory-Token``。

## 路由

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | ``/health`` | 探活 |
| GET | ``/api/admin/session`` | 登录态自检（不需要登录） |
| POST | ``/api/admin/login`` | 口令登录，成功下发签名 Cookie |
| POST | ``/api/admin/logout`` | 登出（清 Cookie） |
| GET | ``/api/memories`` | 列表/检索：``device_id``、``layer``、``query``、``all``、``limit`` |
| GET | ``/api/memories/stats`` | 按层统计 |
| GET | ``/api/memories/usage`` | token 用量：``days``（默认 7） |
| GET | ``/api/memories/export`` | 导出 JSON（含已删除；``versions=1`` 附带版本历史） |
| GET | ``/api/memories/audit`` | 审计台账：``device_id``、``limit`` |
| DELETE | ``/api/memories/{id}`` | 软删除；``hard=1`` 彻底删除 |
| POST | ``/api/memories/purge`` | 彻底删除某设备全部记忆（body: device_id/confirm） |
| GET | ``/api/tts/engines`` | 两个 TTS 引擎的健康状态 |
| GET | ``/api/tts/health?engine=`` | 单个引擎健康 |
| POST | ``/api/tts/synthesize`` | 合成并返回 WAV（body: text/engine/voice_id/speed） |

设备号缺省用 ``MEMORY_DEFAULT_DEVICE``（默认 ``ai-pet-badge``）。
所有响应带 CORS 头，方便 zjy14 的 Vite 页面（:5173）跨端口调用。

## 登录态与审计（P0-3 / P1-6）

``MEMORY_API_ADMIN_PASSWORD`` + ``MEMORY_API_SESSION_SECRET`` 同时设置后，
除 ``/health``、``/api/admin/*`` 外的所有接口都要求登录（签名 Cookie）；
**未设置时行为与现在完全一致**（默认仍只绑回环，可继续用
``MEMORY_API_TOKEN``）。删除 / 彻底删除 / 导出都会往 ``memory_audit``
追加一行（谁、何时、哪条、什么动作）。
"""

from __future__ import annotations

import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from .dialogue.memory_store import LAYERS, MemoryStore
from .security.admin_session import AdminIdentity, AdminSession
from .tts_api import (
    EngineError,
    EngineUnavailable,
    TTSEngineGateway,
    gateway_from_env,
)

logger = logging.getLogger("memory.api")

DEFAULT_PORT = 8766
DEFAULT_DEVICE = "ai-pet-badge"


class MemoryAPI:
    """把 ``MemoryStore`` 暴露成只读为主 + 软删除的 HTTP 接口。"""

    def __init__(
        self,
        store: MemoryStore | None,
        *,
        tts: TTSEngineGateway | None = None,
        default_device: str = DEFAULT_DEVICE,
        token: str = "",
        admin: AdminSession | None = None,
    ) -> None:
        self.store = store
        self.tts = tts if tts is not None else gateway_from_env()
        self.default_device = default_device
        self.token = token
        #: 登录态；``None`` = 未启用（默认），此时鉴权逻辑与从前完全一致。
        self.admin = admin if admin is not None else AdminSession.from_env()

    # ------------------------------------------------------------------

    def make_handler(self) -> type[BaseHTTPRequestHandler]:
        api = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "zjy13-memory/1.0"

            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
                logger.debug("%s - %s", self.address_string(), fmt % args)

            # ---- 基础响应 ----

            def _send(self, status: int, payload: Any) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self._send_bytes(
                    status, body, "application/json; charset=utf-8"
                )

            def _send_bytes(
                self,
                status: int,
                body: bytes,
                content_type: str,
                extra_headers: dict[str, str] | None = None,
            ) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                for key, value in (extra_headers or {}).items():
                    self.send_header(key, value)
                self._cors()
                self.end_headers()
                self.wfile.write(body)

            def _cors(self) -> None:
                origin = self.headers.get("Origin")
                if api.admin is not None and origin:
                    # 启用登录态后要带 Cookie，而 `*` 与 credentials 不兼容
                    # （浏览器会直接拒绝），所以必须回显具体来源。
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Access-Control-Allow-Credentials", "true")
                    self.send_header("Vary", "Origin")
                else:
                    self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header(
                    "Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS"
                )
                self.send_header(
                    "Access-Control-Allow-Headers",
                    "Content-Type, X-Memory-Token",
                )
                self.send_header(
                    "Access-Control-Expose-Headers", "X-Engine, X-Elapsed-Ms"
                )

            def _authorized(self) -> bool:
                if not api.token:
                    return True
                if self.headers.get("X-Memory-Token") == api.token:
                    return True
                query = parse_qs(urlparse(self.path).query)
                return query.get("token", [""])[0] == api.token

            # ---- 登录态（P0-3）----

            def _identity(self) -> AdminIdentity | None:
                """当前请求的登录身份；未启用登录态时恒为 ``None``。"""
                if api.admin is None:
                    return None
                return api.admin.identity_from_headers(self.headers)

            def _require_session(self) -> bool:
                """启用登录态时要求已登录；未启用则恒为 True（行为不变）。"""
                if api.admin is None:
                    return True
                if self._identity() is not None:
                    return True
                self._send(401, {"error": "unauthorized", "login_required": True})
                return False

            def _actor(self) -> str:
                """审计里的「谁」。登录用户 > 令牌调用 > 本机回环。"""
                identity = self._identity()
                if identity is not None:
                    return identity.user
                if api.token:
                    return "token"
                return "local"

            def _read_json(self) -> dict[str, Any] | None:
                """读并解析 JSON body；失败返回 ``None``（调用方回 400）。"""
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = 0
                if length <= 0 or length > 64 * 1024:
                    return None
                try:
                    payload = json.loads(self.rfile.read(length) or b"{}")
                except (json.JSONDecodeError, UnicodeDecodeError):
                    return None
                return payload if isinstance(payload, dict) else None

            # ---- 路由 ----

            def do_OPTIONS(self) -> None:  # noqa: N802
                self.send_response(204)
                self._cors()
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                if not self._authorized():
                    self._send(401, {"error": "unauthorized"})
                    return
                parsed = urlparse(self.path)
                query = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
                path = parsed.path.rstrip("/")

                if path == "/health":
                    self._send(200, {"ok": True})
                    return

                # 登录态自检：必须放在 _require_session 之前，
                # 否则页面连「要不要显示登录框」都问不出来。
                if path == "/api/admin/session":
                    identity = self._identity()
                    self._send(200, {
                        "enabled": api.admin is not None,
                        "authenticated": identity is not None,
                        "user": identity.user if identity is not None else "",
                    })
                    return

                if not self._require_session():
                    return

                # ---- TTS 引擎 ----
                if path == "/api/tts/engines":
                    self._send(200, {
                        "engines": api.tts.list_engines(),
                        "default": api.tts.default,
                    })
                    return
                if path == "/api/tts/health":
                    engine = query.get("engine") or api.tts.default
                    try:
                        self._send(200, api.tts.health(engine))
                    except KeyError:
                        self._send(400, {"error": f"unknown engine: {engine}"})
                    return

                if api.store is None:
                    self._send(503, {"error": "记忆库未启用（MEMORY=0）"})
                    return

                device = query.get("device_id") or api.default_device
                try:
                    if path == "/api/memories/stats":
                        self._send(200, api.store.stats(device).to_dict())
                        return
                    if path == "/api/memories/usage":
                        days = _as_int(query.get("days"), 7)
                        self._send(
                            200,
                            api.store.usage_summary(device_key=device, days=days),
                        )
                        return
                    if path == "/api/memories/export":
                        # 默认保持旧响应结构；?versions=1 才附带版本历史，
                        # 免得既有页面/脚本被多出来的字段撑到。
                        with_versions = query.get("versions") in {"1", "true", "yes"}
                        if with_versions:
                            payload = api.store.export_device(
                                device, include_deleted=True, include_versions=True
                            )
                        else:
                            records = api.store.list(
                                device, include_deleted=True, limit=10000
                            )
                            payload = {
                                "device": device,
                                "count": len(records),
                                "memories": [r.to_dict() for r in records],
                            }
                        # 导出也是「谁在什么时候导出了哪台设备」——必须留痕。
                        api.store.append_audit(
                            actor=self._actor(),
                            action="export",
                            device_key=device,
                            detail=f"count={payload['count']} versions={with_versions}",
                        )
                        self._send(200, payload)
                        return
                    if path == "/api/memories/audit":
                        limit = _as_int(query.get("limit"), 200)
                        self._send(200, {
                            "device": query.get("device_id") or "",
                            "entries": api.store.audit_entries(
                                query.get("device_id") or None, limit=limit
                            ),
                        })
                        return
                    if path == "/api/memories":
                        layer = query.get("layer") or None
                        if layer and layer not in LAYERS:
                            self._send(400, {"error": f"unknown layer: {layer}"})
                            return
                        query_text = query.get("query", "").strip()
                        include_deleted = query.get("all") in {"1", "true", "yes"}
                        limit = _as_int(query.get("limit"), 200)
                        if query_text:
                            records = api.store.search(
                                device, query_text, limit=min(limit, 50)
                            )
                        else:
                            records = api.store.list(
                                device, layer=layer,
                                include_deleted=include_deleted,
                                limit=min(limit, 500),
                            )
                        self._send(200, {
                            "device": device,
                            "count": len(records),
                            "memories": [r.to_dict() for r in records],
                        })
                        return
                except Exception as exc:  # noqa: BLE001 - 管理接口不因单条失败挂掉
                    logger.warning("记忆 API 处理失败 path=%s: %s", path, exc)
                    self._send(500, {"error": str(exc)})
                    return

                self._send(404, {"error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                if not self._authorized():
                    self._send(401, {"error": "unauthorized"})
                    return
                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/")

                # ---- 登录 / 登出：必须先于 _require_session ----
                if path == "/api/admin/login":
                    if api.admin is None:
                        # 未启用登录态时不提供登录接口，避免页面误以为有会话。
                        self._send(404, {"error": "登录态未启用"})
                        return
                    payload = self._read_json()
                    if payload is None:
                        self._send(400, {"error": "invalid body"})
                        return
                    cookie = api.admin.login(str(payload.get("password") or ""))
                    if cookie is None:
                        logger.warning(
                            "管理 API 登录失败 peer=%s", self.address_string()
                        )
                        self._send(401, {"error": "口令错误"})
                        return
                    body = json.dumps(
                        {"ok": True, "user": api.admin.user}, ensure_ascii=False
                    ).encode("utf-8")
                    self._send_bytes(
                        200, body, "application/json; charset=utf-8",
                        {"Set-Cookie": api.admin.set_cookie_header(cookie)},
                    )
                    return
                if path == "/api/admin/logout":
                    if api.admin is None:
                        self._send(404, {"error": "登录态未启用"})
                        return
                    body = json.dumps({"ok": True}, ensure_ascii=False).encode("utf-8")
                    self._send_bytes(
                        200, body, "application/json; charset=utf-8",
                        {"Set-Cookie": api.admin.clear_cookie_header()},
                    )
                    return

                if not self._require_session():
                    return

                # ---- 彻底删除某设备全部记忆（P1-6）----
                if path == "/api/memories/purge":
                    if api.store is None:
                        self._send(503, {"error": "记忆库未启用（MEMORY=0）"})
                        return
                    payload = self._read_json()
                    if payload is None:
                        self._send(400, {"error": "invalid body"})
                        return
                    device = str(payload.get("device_id") or "").strip()
                    # 必须显式 confirm：这是不可恢复的删除，
                    # 少一个字段就清库的事故不能发生在管理接口上。
                    if not device or payload.get("confirm") is not True:
                        self._send(400, {"error": "需要 device_id 与 confirm=true"})
                        return
                    try:
                        removed = api.store.purge(device, actor=self._actor())
                    except ValueError as exc:
                        self._send(400, {"error": str(exc)})
                        return
                    self._send(200, {"device": device, "purged": True, "removed": removed})
                    return

                if path != "/api/tts/synthesize":
                    self._send(404, {"error": "not found"})
                    return

                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = 0
                if length <= 0 or length > 64 * 1024:
                    self._send(400, {"error": "invalid body"})
                    return
                try:
                    payload = json.loads(self.rfile.read(length) or b"{}")
                except (json.JSONDecodeError, UnicodeDecodeError):
                    self._send(400, {"error": "invalid json"})
                    return
                if not isinstance(payload, dict):
                    self._send(400, {"error": "body must be a JSON object"})
                    return

                text = str(payload.get("text") or "").strip()
                engine = str(payload.get("engine") or api.tts.default)
                voice = payload.get("voice_id")
                try:
                    speed = max(0.5, min(2.0, float(payload.get("speed") or 1.0)))
                except (TypeError, ValueError):
                    speed = 1.0
                if not text:
                    self._send(400, {"error": "text 不能为空"})
                    return

                try:
                    wav, meta = api.tts.synthesize(
                        engine, text, voice_id=str(voice) if voice else None, speed=speed
                    )
                except KeyError:
                    self._send(400, {"error": f"unknown engine: {engine}"})
                    return
                except EngineUnavailable as exc:
                    self._send(503, {"error": str(exc), "start_hint": _hint(api, engine)})
                    return
                except EngineError as exc:
                    self._send(502, {"error": str(exc)})
                    return
                except Exception as exc:  # noqa: BLE001
                    logger.warning("TTS 合成失败 engine=%s: %s", engine, exc)
                    self._send(500, {"error": str(exc)})
                    return

                self._send_bytes(
                    200,
                    wav,
                    meta.get("content_type") or "audio/wav",
                    {
                        "X-Engine": str(meta.get("engine_id") or engine),
                        "X-Elapsed-Ms": str(meta.get("elapsed_ms") or ""),
                    },
                )

            def do_DELETE(self) -> None:  # noqa: N802
                if not self._authorized():
                    self._send(401, {"error": "unauthorized"})
                    return
                if not self._require_session():
                    return
                parsed = urlparse(self.path)
                query = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
                parts = parsed.path.strip("/").split("/")
                if len(parts) != 3 or parts[:2] != ["api", "memories"]:
                    self._send(404, {"error": "not found"})
                    return
                try:
                    memory_id = int(parts[2])
                except ValueError:
                    self._send(400, {"error": "bad id"})
                    return
                device = query.get("device_id") or api.default_device
                if api.store is None:
                    self._send(503, {"error": "记忆库未启用（MEMORY=0）"})
                    return
                actor = self._actor()
                if query.get("hard") in {"1", "true", "yes"}:
                    # 彻底删除：软删记录与版本一起 DELETE，不可恢复。
                    try:
                        removed = api.store.purge(device, memory_id, actor=actor)
                    except ValueError as exc:
                        self._send(400, {"error": str(exc)})
                        return
                    self._send(
                        200 if removed else 404,
                        {"purged": bool(removed), "id": memory_id, "removed": removed},
                    )
                    return
                ok = api.store.delete(device, memory_id, actor=actor)
                self._send(200 if ok else 404, {"deleted": ok, "id": memory_id})

        return Handler


def _as_int(value: Any, default: int) -> int:
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return default


def _hint(api: MemoryAPI, engine: str) -> str:
    spec = api.tts.engines.get(engine)
    return spec.start_hint if spec else ""


def start_memory_api(
    store: MemoryStore | None,
    host: str = "127.0.0.1",
    port: int = DEFAULT_PORT,
    *,
    token: str = "",
    default_device: str = DEFAULT_DEVICE,
    tts: TTSEngineGateway | None = None,
    admin: AdminSession | None = None,
) -> ThreadingHTTPServer:
    """在后台线程启动管理 API，返回 server（调用方负责持有引用）。"""
    api = MemoryAPI(
        store, tts=tts, default_device=default_device, token=token, admin=admin
    )
    httpd = ThreadingHTTPServer((host, port), api.make_handler())
    thread = threading.Thread(
        target=httpd.serve_forever, name="memory-api", daemon=True
    )
    thread.start()
    bound = httpd.server_address[1]
    logger.info(
        "管理 API 已启动 http://%s:%d（记忆 device=%s，TTS 引擎=%s）",
        host, bound, default_device, ",".join(api.tts.engines),
    )
    return httpd


def start_from_env(store: MemoryStore | None) -> ThreadingHTTPServer | None:
    """按环境变量决定是否启动；默认开启、仅绑回环。"""
    if os.environ.get("MEMORY_API", "1").strip().lower() in {"0", "false", "off", "no"}:
        return None
    host = os.environ.get("MEMORY_API_HOST", "127.0.0.1").strip() or "127.0.0.1"
    try:
        port = int(os.environ.get("MEMORY_API_PORT", str(DEFAULT_PORT)))
    except ValueError:
        port = DEFAULT_PORT
    token = os.environ.get("MEMORY_API_TOKEN", "").strip()
    device = os.environ.get("MEMORY_DEFAULT_DEVICE", DEFAULT_DEVICE).strip()
    try:
        return start_memory_api(
            store, host, port,
            token=token, default_device=device, tts=gateway_from_env(),
            # admin=None → MemoryAPI 内部按环境变量决定是否启用登录态
        )
    except OSError as exc:
        logger.warning("管理 API 启动失败（端口 %d 可能被占用）: %s", port, exc)
        return None


__all__ = ["MemoryAPI", "start_memory_api", "start_from_env", "DEFAULT_PORT"]
