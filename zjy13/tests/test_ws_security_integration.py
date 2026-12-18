"""WS 握手鉴权（2.4）与成本熔断（P1-2）在服务端侧的接入回归锁。

不监听端口、不加载模型：直接调 ``DialogueServer._on_hello`` 与
``_run_pipeline``，LLM/TTS/ASR 全部用替身。

重点锁：
1. 启用令牌库后 device_id **由令牌决定**，客户端自称的一律不采信；
2. 未启用（``ZJY13_DEVICE_TOKEN_DB`` 未设）时握手逻辑与现在完全一致；
3. 熔断命中时不请求模型，但仍把那句「今天聊够啦」走完 TTS 下发。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from server.dialogue.character import CharacterCard
from server.dialogue.cost_guard import (
    DEFAULT_BLOCK_MESSAGE,
    ENV_BLOCK_MESSAGE,
    ENV_DAILY_DEVICE,
    ENV_DAILY_TOTAL,
    CostGuard,
    CostLimits,
)
from server.security.device_tokens import ENV_DB, DeviceTokenStore
from server.tts import TTSConfig
from server.ws.audio import AudioFormat, TurnAudio
from server.ws.server import ClientSession, DialogueServer, ServerConfig
from server.ws.states import State

CHAR_DIR = Path(__file__).resolve().parent.parent / "server" / "characters"


# ----------------------------------------------------------------------
# 替身
# ----------------------------------------------------------------------


class FakeWS:
    def __init__(self) -> None:
        self.sent: list[Any] = []
        self.closed = False

    async def send(self, data: Any) -> None:
        self.sent.append(data)

    async def close(self) -> None:
        self.closed = True

    def json_messages(self) -> list[dict]:
        return [json.loads(x) for x in self.sent if isinstance(x, str)]


class FakeLLM:
    """记录调用次数；熔断命中时它**不应该**被调用。"""

    def __init__(self) -> None:
        self.calls = 0

    async def chat(self, messages, *, turn_id=None, on_delta=None, **kw):
        self.calls += 1

        class _Result:
            text = "好的呀"
            first_token_ms = 1.0
            total_ms = 2.0
            finish_reason = "stop"
            usage = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}
            model = "fake"

        if on_delta:
            on_delta(_Result.text)
        return _Result()


class FakeTTS:
    """流式替身：直接产出几块 PCM，不落盘、不打真实引擎。"""

    def __init__(self) -> None:
        self.config = TTSConfig()
        self.last_stream_sample_rate = 24000

    async def synthesize_stream(self, text, *, voice_id=None, speed=1.0, **kw):
        for _ in range(2):
            yield b"\x00" * 2400


def _make_server(
    *,
    config: ServerConfig | None = None,
    device_tokens: DeviceTokenStore | None = None,
    cost_guard: CostGuard | None = None,
) -> tuple[DialogueServer, FakeLLM]:
    llm = FakeLLM()
    server = DialogueServer(
        config or ServerConfig(),
        llm_client=llm,
        tts_client=FakeTTS(),
        card=CharacterCard.from_file(CHAR_DIR / "elysia.yaml"),
        device_tokens=device_tokens,
        cost_guard=cost_guard,
    )
    server.fillers = None          # 不加载填充音资源
    server.asr = object()          # 不加载 ASR 模型
    server._transcribe_bytes = lambda wav: "我叫阿哲"
    return server, llm


def _fake_audio() -> TurnAudio:
    audio = TurnAudio(format=AudioFormat(sample_rate=16000, channels=2))
    audio.append(0, np.zeros(16000 * 2, dtype="<i2").tobytes())
    return audio


async def _run_one_turn(server: DialogueServer, client: ClientSession) -> None:
    client.state.reset()
    client.state.to(State.RECORDING)
    client.new_turn()
    client.audio = _fake_audio()
    await server._run_pipeline(client, client.turn_id, 0.0)


def _finish(server: DialogueServer, client: ClientSession) -> None:
    """收掉看门狗定时器，避免 pytest 结束时残留 pending task。"""
    if client.playback_timer is not None and not client.playback_timer.done():
        client.playback_timer.cancel()


@pytest.fixture(autouse=True)
def _no_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """每个用例都从「全部未启用」起步，避免本机 .env 干扰。"""
    for name in (ENV_DB, ENV_DAILY_DEVICE, ENV_DAILY_TOTAL, ENV_BLOCK_MESSAGE):
        monkeypatch.delenv(name, raising=False)


# ----------------------------------------------------------------------
# 握手：一机一令牌
# ----------------------------------------------------------------------


def test_hello_binds_device_id_from_token(tmp_path: Path) -> None:
    store = DeviceTokenStore(tmp_path / "tokens.db")
    token = store.issue("badge-001")
    server, _ = _make_server(device_tokens=store)
    ws = FakeWS()
    client = ClientSession(ws=ws, session_id="s1")

    asyncio.run(server._on_hello(client, {"token": token, "device_id": "spoofed"}))

    assert client.device_id == "badge-001", "客户端自称的 device_id 必须被令牌覆盖"
    assert client.hello_done is True
    assert ws.closed is False
    assert any(m.get("type") == "server_hello" for m in ws.json_messages())


@pytest.mark.parametrize(
    "msg,reason",
    [
        ({}, "缺少令牌"),
        ({"token": "x" * 40}, "令牌不存在"),
    ],
)
def test_hello_rejects_bad_token(tmp_path: Path, msg: dict, reason: str) -> None:
    store = DeviceTokenStore(tmp_path / "tokens.db")
    store.issue("badge-001")
    server, _ = _make_server(device_tokens=store)
    ws = FakeWS()
    client = ClientSession(ws=ws, session_id="s2")

    asyncio.run(server._on_hello(client, msg))

    assert client.hello_done is False
    assert ws.closed is True
    errors = [m for m in ws.json_messages() if m.get("type") == "error"]
    assert errors and errors[0]["code"] == "unauthorized"
    assert reason in errors[0]["message"], "拒绝原因要能直接给运维看"


def test_hello_rejects_revoked_token(tmp_path: Path) -> None:
    """远程吊销后，下一次握手立即被拒。"""
    store = DeviceTokenStore(tmp_path / "tokens.db")
    token = store.issue("badge-001")
    assert store.revoke_device("badge-001") == 1

    server, _ = _make_server(device_tokens=store)
    ws = FakeWS()
    client = ClientSession(ws=ws, session_id="s3")
    asyncio.run(server._on_hello(client, {"token": token}))

    assert ws.closed is True and client.hello_done is False
    assert "已吊销" in ws.json_messages()[-1]["message"]


def test_hello_ignores_static_token_when_store_enabled(tmp_path: Path) -> None:
    """启用令牌库后，共用静态串不再作数（否则等于没做一机一令牌）。"""
    store = DeviceTokenStore(tmp_path / "tokens.db")
    token = store.issue("badge-001")
    server, _ = _make_server(
        config=ServerConfig(access_token="shared"), device_tokens=store
    )
    ws = FakeWS()
    client = ClientSession(ws=ws, session_id="s4")

    asyncio.run(server._on_hello(client, {"token": token}))
    assert client.device_id == "badge-001" and ws.closed is False


# ----------------------------------------------------------------------
# 握手：未启用时行为不变
# ----------------------------------------------------------------------


def test_default_hello_keeps_client_device_id() -> None:
    server, _ = _make_server()
    assert server.device_tokens is None
    ws = FakeWS()
    client = ClientSession(ws=ws, session_id="s5")

    asyncio.run(server._on_hello(client, {"device_id": "badge-007"}))
    assert client.device_id == "badge-007"
    assert ws.closed is False


def test_default_hello_still_checks_static_token() -> None:
    """共用静态串这条老逻辑必须原样保留。"""
    server, _ = _make_server(config=ServerConfig(access_token="shared"))
    ws = FakeWS()
    client = ClientSession(ws=ws, session_id="s6")

    asyncio.run(server._on_hello(client, {"token": "wrong", "device_id": "d"}))
    assert ws.closed is True and client.hello_done is False

    ws2 = FakeWS()
    client2 = ClientSession(ws=ws2, session_id="s7")
    asyncio.run(server._on_hello(client2, {"token": "shared", "device_id": "d"}))
    assert client2.device_id == "d" and ws2.closed is False


# ----------------------------------------------------------------------
# 成本熔断
# ----------------------------------------------------------------------


def test_default_no_cost_guard() -> None:
    server, _ = _make_server()
    assert server.cost_guard is None


def test_cost_guard_blocks_llm_call() -> None:
    guard = CostGuard(
        CostLimits(daily_total_tokens=100),
        usage_fn=lambda since, key: 100,   # 今天已经用满
    )
    server, llm = _make_server(cost_guard=guard)
    ws = FakeWS()
    client = ClientSession(ws=ws, session_id="s8")

    try:
        asyncio.run(_run_one_turn(server, client))
    finally:
        _finish(server, client)

    assert llm.calls == 0, "超限时不得再请求模型"
    finals = [
        m for m in ws.json_messages() if m.get("type") == "llm_final"
    ]
    # Envelope.to_dict 会把 payload 平铺到顶层，所以正文在 msg["text"]
    assert finals and finals[-1]["text"] == DEFAULT_BLOCK_MESSAGE
    assert client.last_reply_text == DEFAULT_BLOCK_MESSAGE
    # 固定回复不进对话历史，下一轮不会把它当模型回复喂回去
    assert client.dialogue is not None and client.dialogue.turns == []


def test_cost_guard_allows_under_limit() -> None:
    guard = CostGuard(
        CostLimits(daily_total_tokens=100), usage_fn=lambda since, key: 1
    )
    server, llm = _make_server(cost_guard=guard)
    client = ClientSession(ws=FakeWS(), session_id="s9")
    try:
        asyncio.run(_run_one_turn(server, client))
    finally:
        _finish(server, client)

    assert llm.calls == 1
    assert client.last_reply_text == "好的呀"


def test_cost_guard_message_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_DAILY_TOTAL, "10")
    monkeypatch.setenv(ENV_BLOCK_MESSAGE, "今天到此为止啦")
    guard = CostGuard.from_env(usage_fn=lambda since, key: 999)
    assert guard is not None

    server, llm = _make_server(cost_guard=guard)
    client = ClientSession(ws=FakeWS(), session_id="s10")
    try:
        asyncio.run(_run_one_turn(server, client))
    finally:
        _finish(server, client)

    assert llm.calls == 0
    assert client.last_reply_text == "今天到此为止啦"


def test_cost_guard_per_device() -> None:
    """超限的是这台设备，别的设备不该被连坐。"""
    guard = CostGuard(
        CostLimits(daily_device_tokens=100),
        usage_fn=lambda since, key: 100 if key == "badge-001" else 0,
    )
    server, llm = _make_server(cost_guard=guard)

    blocked = ClientSession(ws=FakeWS(), session_id="s11")
    blocked.device_id = "badge-001"
    other = ClientSession(ws=FakeWS(), session_id="s12")
    other.device_id = "badge-002"

    try:
        asyncio.run(_run_one_turn(server, blocked))
        asyncio.run(_run_one_turn(server, other))
    finally:
        _finish(server, blocked)
        _finish(server, other)

    assert blocked.last_reply_text == DEFAULT_BLOCK_MESSAGE
    assert other.last_reply_text == "好的呀"
    assert llm.calls == 1
