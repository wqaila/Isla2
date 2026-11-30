"""TTS 引擎网关（zjy13 自带引擎 + zjy14 引擎）的回归锁。

用标准库起一个**假引擎**（/health + /synthesize），让网关与 HTTP 路由
在真实 socket 上跑一遍：健康归一化、WAV 透传、错误码、不可达提示。
"""

from __future__ import annotations

import http.client
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from server.memory_api import start_memory_api
from server.tts_api import EngineSpec, EngineUnavailable, TTSEngineGateway

FAKE_WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 40


class _FakeEngine:
    """最小 TTS 引擎：健康 + 合成。"""

    def __init__(self, *, require_voice: str = "elysia") -> None:
        self.requests: list[dict[str, Any]] = []
        self.require_voice = require_voice
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, daemon=True
        )
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _handler(self):
        engine = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:  # noqa: A003
                pass

            def _json(self, status: int, payload: dict) -> None:
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/health":
                    self._json(200, {
                        "ok": True,
                        "engine": "fake-cosyvoice",
                        "device": "cpu",
                        "gpu": "none",
                        "voices": [{"voice_id": engine.require_voice}],
                    })
                else:
                    self._json(404, {"detail": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                engine.requests.append(payload)
                if payload.get("voice_id") != engine.require_voice:
                    self._json(400, {"detail": "unknown voice_id"})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(FAKE_WAV)))
                self.send_header("x-duration", "1.5")
                self.send_header("x-total-ms", "321.5")
                self.send_header("x-engine", "fake-cosyvoice")
                self.end_headers()
                self.wfile.write(FAKE_WAV)

        return Handler


@pytest.fixture()
def engine() -> _FakeEngine:
    fake = _FakeEngine()
    try:
        yield fake
    finally:
        fake.close()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _gateway(engine: _FakeEngine) -> TTSEngineGateway:
    specs = {
        "zjy13": EngineSpec("zjy13", "fake-zjy13", engine.url),
        "zjy14": EngineSpec("zjy14", "fake-zjy14", engine.url),
    }
    return TTSEngineGateway(specs, default="zjy13")


# ----------------------------------------------------------------------
# 网关
# ----------------------------------------------------------------------


def test_health_normalizes_voices(engine: _FakeEngine) -> None:
    health = _gateway(engine).health("zjy13")
    assert health["ok"] is True
    assert health["engine"] == "fake-cosyvoice"
    assert health["voices"] == ["elysia"]
    assert health["latency_ms"] is not None


def test_health_unreachable_is_reported() -> None:
    dead = _free_port()
    gateway = TTSEngineGateway(
        {"zjy13": EngineSpec("zjy13", "dead", f"http://127.0.0.1:{dead}")},
        default="zjy13",
    )
    health = gateway.health("zjy13")
    assert health["ok"] is False
    assert "不可达" not in str(health["error"])  # 这里是 health 错误，非合成错误
    assert health["error"]


def test_synthesize_passes_voice_and_returns_meta(engine: _FakeEngine) -> None:
    wav, meta = _gateway(engine).synthesize("zjy13", "你好", voice_id="elysia", speed=1.2)
    assert wav == FAKE_WAV
    assert meta["engine_id"] == "zjy13"
    assert meta["engine"] == "fake-cosyvoice"
    assert meta["duration_s"] == 1.5
    assert engine.requests[-1]["speed"] == 1.2


def test_synthesize_unavailable_mentions_start_hint() -> None:
    dead = _free_port()
    spec = EngineSpec("zjy13", "dead", f"http://127.0.0.1:{dead}", start_hint="启动它")
    gateway = TTSEngineGateway({"zjy13": spec}, default="zjy13")
    with pytest.raises(EngineUnavailable) as exc:
        gateway.synthesize("zjy13", "你好")
    assert "启动它" in str(exc.value)


def test_synthesize_rejects_empty_text(engine: _FakeEngine) -> None:
    with pytest.raises(ValueError):
        _gateway(engine).synthesize("zjy13", "   ")


def test_unknown_engine(engine: _FakeEngine) -> None:
    with pytest.raises(KeyError):
        _gateway(engine).health("nope")


# ----------------------------------------------------------------------
# HTTP 路由（与记忆 API 同一个服务）
# ----------------------------------------------------------------------


@pytest.fixture()
def api(engine: _FakeEngine):
    httpd = start_memory_api(None, "127.0.0.1", 0, tts=_gateway(engine))
    port = httpd.server_address[1]
    try:
        yield port
    finally:
        httpd.shutdown()
        httpd.server_close()


def _request(port: int, method: str, path: str, body: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        payload = None
        headers = {}
        if body is not None:
            payload = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(payload))
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        ctype = resp.getheader("Content-Type") or ""
        parsed = json.loads(raw) if raw and "json" in ctype else None
        return resp.status, dict(resp.getheaders()), raw, parsed
    finally:
        conn.close()


def test_engines_route(api: int) -> None:
    status, _, _, body = _request(api, "GET", "/api/tts/engines")
    assert status == 200
    assert body["default"] == "zjy13"
    assert len(body["engines"]) == 2
    assert body["engines"][0]["ok"] is True


def test_health_route(api: int) -> None:
    status, _, _, body = _request(api, "GET", "/api/tts/health?engine=zjy14")
    assert status == 200 and body["id"] == "zjy14"


def test_health_unknown_engine(api: int) -> None:
    status, _, _, body = _request(api, "GET", "/api/tts/health?engine=nope")
    assert status == 400 and "unknown" in body["error"]


def test_synthesize_route_returns_wav(api: int) -> None:
    status, headers, raw, _ = _request(
        api, "POST", "/api/tts/synthesize",
        {"text": "你好", "engine": "zjy13", "voice_id": "elysia"},
    )
    assert status == 200
    assert headers.get("Content-Type") == "audio/wav"
    assert headers.get("X-Engine") == "zjy13"
    assert raw == FAKE_WAV


def test_synthesize_route_empty_text(api: int) -> None:
    status, _, _, body = _request(
        api, "POST", "/api/tts/synthesize", {"text": "  ", "engine": "zjy13"}
    )
    assert status == 400 and "text" in body["error"]


def test_synthesize_route_unknown_engine(api: int) -> None:
    status, _, _, body = _request(
        api, "POST", "/api/tts/synthesize", {"text": "你好", "engine": "nope"}
    )
    assert status == 400 and "unknown engine" in body["error"]


def test_memory_routes_503_without_store(api: int) -> None:
    status, _, _, body = _request(api, "GET", "/api/memories")
    assert status == 503 and "记忆" in body["error"]
