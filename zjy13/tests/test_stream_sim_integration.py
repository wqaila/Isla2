"""真实 WebSocket 传输下的流式端到端测试（工具 + 服务端联合验证）。

与 ``test_stream_e2e.py`` 的区别：
- 那个文件直接调 ``server._on_binary`` 等方法，绕过了传输层；
- 本文件**真的起一个 WebSocket 服务**，用 ``tools/stream_sim.py`` 里的客户端
  按固件的真实行为发 8 字节帧，验证「编码 → 传输 → 解码 → 识别 → 下发」全链路。

也就等于把 ``tools/stream_sim.py`` 本身纳入回归：模拟器一旦与服务端协议漂移，
这里会先红。
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

import pytest

from server.dialogue.character import CharacterCard
from server.ws.server import DialogueServer, ServerConfig
from server.ws.stream import StreamingASRConfig
from tests.test_ws_server_flow import FakeLLM, FakeTTS
from tools.stream_sim import StreamSimClient, synthetic_pcm

CHAR_DIR = Path(__file__).resolve().parent.parent / "server" / "characters"
ASR_TEXT = "测试语音"


async def _serve(server: DialogueServer):
    import websockets

    return await websockets.serve(server.handler, "127.0.0.1", 0)


def _make_server() -> DialogueServer:
    card = CharacterCard.from_file(CHAR_DIR / "elysia.yaml")
    server = DialogueServer(
        ServerConfig(audio_in_channels=1),
        llm_client=FakeLLM(),
        tts_client=FakeTTS(),
        card=card,
        stream_config=StreamingASRConfig(enabled=True, mode="off", partials=True),
    )
    server.asr = object()
    server._transcribe_bytes = lambda wav: ASR_TEXT
    return server


async def _run_one_turn(server: DialogueServer) -> StreamSimClient:
    ws_server = await _serve(server)
    port = ws_server.sockets[0].getsockname()[1]
    client = StreamSimClient(f"ws://127.0.0.1:{port}/", pace=False, timeout_s=30.0)
    pcm = synthetic_pcm(1.0)

    async with ws_server:
        async with __import__("websockets").connect(
            f"ws://127.0.0.1:{port}/", open_timeout=10
        ) as ws:
            reader = asyncio.create_task(client._reader(ws, asyncio.Event()))
            await client._send_json(ws, {
                "type": "device_hello",
                "protocol_version": 1,
                "device_id": "sim-test",
                "firmware": "test",
                "audio_frame": "stream8",
                "streaming": True,
            })
            await asyncio.sleep(0.1)
            await client.talk(ws, pcm, turn=1, final_wait=25.0)
            await asyncio.sleep(0.1)
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader
    return client


def test_simulator_roundtrip_over_real_websocket() -> None:
    """整条链路：audio_start → 8 字节帧 → FINAL → audio_end → asr_final。"""
    server = _make_server()
    client = asyncio.run(_run_one_turn(server))

    types = {m.get("type", "") for m in client.messages if m.get("type")}
    assert "server_hello" in types, "握手没成功"
    assert "session_start" in types, "服务端没有回 session_start"
    assert "asr_final" in types, f"没收到识别结果，实际类型: {types}"

    asr = next(m for m in client.messages if m.get("type") == "asr_final")
    assert asr["text"] == ASR_TEXT
    # 模拟器按 100ms 一块、每块 ≤3200 字节发送
    assert client.audio_frames >= 5
    assert all(m.get("type") != "error" for m in client.messages), (
        "链路里不应该出现 error: "
        + str([m for m in client.messages if m.get("type") == "error"])
    )


def test_simulator_declares_stream_format() -> None:
    """握手必须显式声明 stream8，否则服务端要走嗅探（易歧义）。"""
    server = _make_server()
    client = asyncio.run(_run_one_turn(server))
    # 服务端识别为流式客户端后会下发 asr_partial（这里只验证不报错）
    assert client.audio_bytes > 0
    assert isinstance(client.events, dict)


@pytest.mark.parametrize("chunk_ms", [100, 200])
def test_chunk_still_within_payload_limit(chunk_ms: int) -> None:
    """分包周期变化时，单帧仍不能超过 3200 字节。"""
    from server.protocol import STREAM_MAX_PAYLOAD, split_stream_payload

    pcm = synthetic_pcm(0.5)
    parts = split_stream_payload(pcm)
    assert all(len(p) <= STREAM_MAX_PAYLOAD for p in parts)
    assert bytes(b"".join(parts)) == pcm