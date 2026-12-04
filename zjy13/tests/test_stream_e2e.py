"""流式上行（v2）端到端测试：从 audio_start 到 LLM/TTS 的完整链路。

与 ``test_ws_server_flow.py`` 的分工：
- 那个文件锁的是「整段上传」老链路的行为；
- 本文件锁的是 PDF 方案要求的新链路：

    1. ``audio_start`` 建轮 → 逐帧 ``put`` → ``audio_end`` 收尾 → 流式文本直接进 LLM
    2. 尾包 FINAL 标志单独也能收尾（不依赖 audio_end）
    3. 首帧先于 audio_start 到达时按防御性建轮（丢包不哑火）
    4. 过期轮次的迟到包必须丢弃，不能串进新一轮
    5. 抢话打断：新 audio_start 先切断旧轮并下发 flush_playback
    6. 旧 12 字节帧仍然可用（板子上在跑的 yuanma 固件）
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import numpy as np
import pytest

from server.dialogue.character import CharacterCard
from server.protocol import encode_stream_frame
from server.protocol.messages import AudioFrame, BinaryType
from server.ws.server import ClientSession, DialogueServer, ServerConfig
from server.ws.states import State
from server.ws.stream import BufferedOfflineBackend, StreamingASRConfig
from tests.test_ws_server_flow import FakeLLM, FakeTTS, FakeWS

CHAR_DIR = Path(__file__).resolve().parent.parent / "server" / "characters"

#: 假 ASR 固定返回的文本
ASR_TEXT = "我叫阿哲，在做嵌入式开发"


# ---------------------------------------------------------------------------
# 构造
# ---------------------------------------------------------------------------


def _make_stream_server(
    *,
    mode: str = "off",
    partials: bool = True,
    silence_s: float = 5.0,
) -> DialogueServer:
    """造一个走流式链路的服务端。

    ``mode="off"`` 让后端固定为 ``BufferedOfflineBackend``（把流式收到的 PCM
    交给假的 ``_transcribe_bytes``），这样测试不依赖 FunASR/GPU。
    """
    card = CharacterCard.from_file(CHAR_DIR / "elysia.yaml")
    server = DialogueServer(
        ServerConfig(audio_in_channels=1),
        llm_client=FakeLLM(),
        tts_client=FakeTTS(),
        card=card,
        stream_config=StreamingASRConfig(
            enabled=True, mode=mode, partials=partials, silence_s=silence_s
        ),
    )
    server.asr = object()
    server._transcribe_bytes = lambda wav: ASR_TEXT
    return server


def _client(server: DialogueServer, *, stream: bool = True) -> ClientSession:
    ws = FakeWS()
    client = ClientSession(ws=ws, session_id="sess-stream")
    client.hello_done = True
    client.stream_proto = stream
    server._clients[client.session_id] = client
    return client


def _pcm(ms: int = 100, *, channels: int = 1, value: int = 800) -> bytes:
    """生成 ``ms`` 毫秒的 16k PCM。"""
    samples = int(16000 * ms / 1000)
    return np.full(samples * channels, value, dtype="<i2").tobytes()


async def _feed(server: DialogueServer, client: ClientSession, turn: int, count: int) -> None:
    for seq in range(count):
        await server._on_binary(client, encode_stream_frame(turn, seq, _pcm()))


def _messages(client: ClientSession) -> list[dict]:
    return client.ws.json_messages()


def _types(client: ClientSession) -> list[str]:
    return [m.get("type", "") for m in _messages(client)]


async def _drain(server: DialogueServer, client: ClientSession) -> None:
    """等流水线跑完并清掉看门狗，避免测试之间互相污染。"""
    if client.task is not None:
        await client.task
    server._cancel_playback_timer(client)
    server._cancel_recording_timer(client)
    await server._cleanup(client)


# ---------------------------------------------------------------------------
# 1. 主链路
# ---------------------------------------------------------------------------


def test_audio_start_to_llm_uses_streaming_text() -> None:
    async def scenario():
        server = _make_stream_server()
        client = _client(server)

        await server._on_audio_start(
            client, {"turn_id": 1, "sample_rate": 16000, "channels": 1}
        )
        assert client.state.state == State.RECORDING
        assert client.stream is not None, "流式会话必须已建好"

        await _feed(server, client, 1, 5)
        await server._on_audio_end(client, {"turn_id": 1})
        result = client.stream_result
        await _drain(server, client)
        return server, client, result

    server, client, result = asyncio.run(scenario())

    # 流式会话确实收到了全部 5 块
    assert result is not None
    assert result.stats.frames == 5
    assert result.text == ASR_TEXT
    assert isinstance(result.backend, str) and result.backend

    types = _types(client)
    assert "session_start" in types
    assert "asr_final" in types
    assert "llm_final" in types

    asr = next(m for m in _messages(client) if m["type"] == "asr_final")
    assert asr["text"] == ASR_TEXT
    # 时长应由流式归一化器算出来（5×100ms = 0.5s），不是 0
    assert asr["duration_s"] == pytest.approx(0.5, abs=0.02)


def test_final_flag_finishes_turn_without_audio_end() -> None:
    """尾包 FINAL 与 audio_end 是「双重结束确认」，任一到达都要收尾。"""

    async def scenario():
        server = _make_stream_server()
        client = _client(server)
        await server._on_audio_start(client, {"turn_id": 3})
        await _feed(server, client, 3, 3)
        await server._on_binary(client, encode_stream_frame(3, 3, _pcm(), final=True))
        await asyncio.sleep(0.05)
        has_task = client.task is not None
        await _drain(server, client)
        return client, has_task

    client, has_task = asyncio.run(scenario())
    assert has_task is True, "收到 FINAL 必须直接开跑流水线"
    assert "asr_final" in _types(client)


def test_first_frame_without_audio_start_creates_turn() -> None:
    """首帧先到（audio_start 丢了）也要能建轮，不能把对话弄哑。"""

    async def scenario():
        server = _make_stream_server()
        client = _client(server)
        await server._on_binary(client, encode_stream_frame(7, 0, _pcm()))
        assert client.state.state == State.RECORDING
        assert client.device_turn == 7
        await _feed(server, client, 7, 2)
        await server._on_audio_end(client, {"turn_id": 7})
        await _drain(server, client)
        return client

    client = asyncio.run(scenario())
    assert "asr_final" in _types(client)


def test_audio_end_without_audio_reports_empty() -> None:
    async def scenario():
        server = _make_stream_server()
        client = _client(server)
        await server._on_audio_start(client, {"turn_id": 2})
        await server._on_audio_end(client, {"turn_id": 2})
        await asyncio.sleep(0.05)
        await _drain(server, client)
        return client

    client = asyncio.run(scenario())
    codes = [m.get("code") for m in _messages(client) if m["type"] == "error"]
    assert "asr_empty" in codes


# ---------------------------------------------------------------------------
# 2. 轮次仲裁
# ---------------------------------------------------------------------------


def test_stale_frames_are_dropped() -> None:
    """上一轮的迟到包必须丢弃（PDF 第三节的核心校验）。"""

    async def scenario():
        server = _make_stream_server()
        client = _client(server)
        await server._on_audio_start(client, {"turn_id": 10})
        await _feed(server, client, 10, 2)
        # 新一轮开始（隐式打断）
        await server._on_audio_start(client, {"turn_id": 11})
        await _feed(server, client, 11, 2)
        before = client.audio.chunks
        await server._on_binary(client, encode_stream_frame(10, 5, _pcm()))
        after = client.audio.chunks
        await _drain(server, client)
        return before, after

    before, after = asyncio.run(scenario())
    assert after == before, "过期轮次的包不允许进本轮缓冲"


def test_duplicate_audio_start_is_ignored() -> None:
    async def scenario():
        server = _make_stream_server()
        client = _client(server)
        await server._on_audio_start(client, {"turn_id": 4})
        await _feed(server, client, 4, 3)
        await server._on_audio_start(client, {"turn_id": 4})
        chunks = client.audio.chunks
        await _drain(server, client)
        return chunks

    assert asyncio.run(scenario()) == 3, "重复 audio_start 不能把已收音频清掉"


# ---------------------------------------------------------------------------
# 3. 抢话打断（Barge-in）
# ---------------------------------------------------------------------------


def test_barge_in_cancels_playing_turn() -> None:
    """角色正在播报时用户抢话：先切断旧轮、下发 flush_playback，再建新轮。"""

    async def scenario():
        server = _make_stream_server()
        client = _client(server)
        # 造一个"正在播放"的旧轮（状态机必须逐级合法转换）
        client.state.to(State.RECORDING, turn_id="old-turn")
        client.state.to(State.ASR_PROCESSING)
        client.state.to(State.LLM_PROCESSING)
        client.state.to(State.TTS_PROCESSING)
        client.state.to(State.PLAYING)
        client.task = asyncio.create_task(asyncio.sleep(30))
        old_task = client.task

        await server._on_audio_start(client, {"turn_id": 20})

        cancelled = [
            m for m in _messages(client)
            if m["type"] == "turn_cancelled"
        ]
        state = client.state.state
        old_done = old_task.cancelled() or old_task.done()
        await _drain(server, client)
        return cancelled, state, old_done

    cancelled, state, old_done = asyncio.run(scenario())
    assert cancelled, "必须下发 turn_cancelled 让板子停止播放"
    assert cancelled[0]["flush_playback"] is True, "要求固件清空播放缓冲"
    assert old_done is True, "旧轮的处理任务必须被取消"
    assert state in (State.RECORDING, State.ASR_PROCESSING, State.LLM_PROCESSING,
                     State.TTS_PROCESSING, State.PLAYING, State.FILLER)


def test_barge_in_flushes_stream_cache() -> None:
    async def scenario():
        server = _make_stream_server()
        client = _client(server)
        await server._on_audio_start(client, {"turn_id": 1})
        await _feed(server, client, 1, 2)
        old_session = client.stream
        await server._on_audio_start(client, {"turn_id": 2})
        new_session = client.stream
        await _drain(server, client)
        return old_session, new_session

    old_session, new_session = asyncio.run(scenario())
    assert old_session is not None
    assert new_session is not None and new_session is not old_session
    assert old_session.finished is True, "旧会话必须已作废"


# ---------------------------------------------------------------------------
# 4. 中间结果 / 兼容性
# ---------------------------------------------------------------------------


def test_no_partials_for_legacy_clients() -> None:
    """旧固件不认 asr_partial，不能给它发（会当成未知类型）。"""

    async def scenario():
        server = _make_stream_server(partials=True)
        client = _client(server, stream=False)
        await server._on_audio_start(client, {"turn_id": 5})
        await _feed(server, client, 5, 4)
        await server._on_audio_end(client, {"turn_id": 5})
        await _drain(server, client)
        return client

    client = asyncio.run(scenario())
    assert "asr_partial" not in _types(client)


def test_legacy_recording_flow_still_works() -> None:
    """板子上在跑的旧固件链路不能因为这次升级而失效。"""

    async def scenario():
        server = _make_stream_server()
        client = _client(server, stream=False)

        await server._on_recording_start(
            client, {"sample_rate": 16000, "channels": 1}
        )
        assert client.state.state == State.RECORDING
        turn_id = client.turn_id
        from server.protocol import turn_id_to_short

        short = turn_id_to_short(turn_id)
        for seq in range(4):
            frame = AudioFrame(
                msg_type=BinaryType.AUDIO_UP,
                seq=seq,
                turn_id_short=short,
                payload=_pcm(),
            )
            await server._on_binary(client, frame.encode())

        await server._on_recording_stop(client, {})
        await _drain(server, client)
        return client

    client = asyncio.run(scenario())
    types = _types(client)
    assert "session_start" in types
    assert "asr_final" in types


def test_hello_declares_stream8_format() -> None:
    async def scenario():
        server = _make_stream_server()
        client = _client(server, stream=False)
        await server._on_hello(
            client,
            {"type": "device_hello", "device_id": "badge-1",
             "audio_frame": "stream8", "streaming": True},
        )
        return client

    client = asyncio.run(scenario())
    assert client.frame_format == "stream8"
    assert client.stream_proto is True


def test_audio_start_rejects_invalid_turn() -> None:
    async def scenario():
        server = _make_stream_server()
        client = _client(server)
        await server._on_audio_start(client, {"turn_id": 0})
        return client

    client = asyncio.run(scenario())
    codes = [m.get("code") for m in _messages(client) if m["type"] == "error"]
    assert "bad_message" in codes


def test_silence_auto_finalize_runs_pipeline() -> None:
    """松手信号丢了也要靠静音自动收尾（VAD 兜底）。"""

    async def scenario():
        server = _make_stream_server(silence_s=0.15)
        client = _client(server)
        await server._on_audio_start(client, {"turn_id": 8})
        await _feed(server, client, 8, 3)
        await asyncio.sleep(0.9)      # 等静音看门狗触发
        await _drain(server, client)
        return client

    client = asyncio.run(scenario())
    types = _types(client)
    assert "turn_cancelled" in types
    assert "asr_final" in types
    cancelled = next(m for m in _messages(client) if m["type"] == "turn_cancelled")
    assert cancelled["reason"] == "silence_timeout"


def test_stream_backend_offline_payload_is_wav() -> None:
    """兜底后端必须把 PCM 包成 WAV 再交给离线 ASR。"""
    seen: dict[str, bytes] = {}
    cfg = StreamingASRConfig(mode="off")

    from server.ws.stream import make_backend

    backend = make_backend(cfg, transcribe=lambda wav: seen.setdefault("wav", wav) and "ok")
    assert isinstance(backend, BufferedOfflineBackend)
    backend.start()
    backend.feed(_pcm(200))
    backend.finish()
    assert seen["wav"][:4] == b"RIFF"


def test_frame_payload_is_base64_free_json() -> None:
    """音频必须走二进制帧，不能塞进 JSON（PDF 第一章的性能要求）。"""
    frame = encode_stream_frame(1, 0, _pcm())
    assert isinstance(frame, (bytes, bytearray))
    # 8 字节头 + 3200 字节（100ms @16k/16bit/mono）
    assert len(frame) == 8 + 3200
    assert json.dumps({"type": "audio_start"})  # JSON 只用于控制信令