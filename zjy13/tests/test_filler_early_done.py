"""「填充音先播完、正文才到」的回归锁。

## 真实缺陷（2026-11-30 真机 100 轮第 37 轮复现）

慢回合里（LLM 首字 4.5s、TTS 首块 1.5s），填充音只有 0.7s ——
板子播完填充音就上报 ``playback_done`` 并**关掉了播放会话**，
而服务端此时正在 ``TTS_PROCESSING``，把这条消息当"迟到"忽略。
等正文 PCM 到达，仍按"填充音会话还开着"直接推流 → 板子 ``s_playing=false``
把整段 PCM 丢弃 → 真正的 ``playback_done`` 永不到达 → 20s 看门狗。

修法：迟到的 ``playback_done`` 若命中"填充音会话仍开着且状态在处理中"，
打上 ``filler_finished_early``；正文首块到达时清掉旧会话并**重发**
``playback_start``。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import numpy as np

from server.dialogue.character import CharacterCard
from server.tts import TTSConfig
from server.ws.audio import AudioFormat, TurnAudio
from server.ws.server import ClientSession, DialogueServer, ServerConfig
from server.ws.states import State

CHAR_DIR = Path(__file__).resolve().parent.parent / "server" / "characters"


class FakeWS:
    def __init__(self) -> None:
        self.sent: list[object] = []
        self.remote_address = ("127.0.0.1", 1)

    async def send(self, data: object) -> None:
        self.sent.append(data)

    async def close(self) -> None:
        pass

    def json_messages(self) -> list[dict]:
        return [json.loads(x) for x in self.sent if isinstance(x, str)]


class FakeLLM:
    async def chat(self, messages, *, turn_id=None, on_delta=None, **kw):
        class _Result:
            text = "这是一句足够长的回复，用来保证填充音先播完"
            first_token_ms = 10.0
            total_ms = 20.0
            finish_reason = "stop"

        if on_delta:
            on_delta(_Result.text)
        return _Result()


class SlowTTS:
    """首块延迟 0.3s：让测试有时间在 TTS_PROCESSING 阶段插入 playback_done。"""

    def __init__(self) -> None:
        self.config = TTSConfig()
        self.last_stream_sample_rate = 24000

    async def synthesize_stream(self, text, *, voice_id=None, speed=1.0, **kw):
        await asyncio.sleep(0.3)
        for _ in range(3):
            yield b"\x00" * 16384


def _server() -> DialogueServer:
    card = CharacterCard.from_file(CHAR_DIR / "elysia.yaml")
    server = DialogueServer(
        ServerConfig(),
        llm_client=FakeLLM(),
        tts_client=SlowTTS(),
        card=card,
    )
    server.asr = object()
    server._transcribe_bytes = lambda wav: "你好呀"  # noqa: SLF001
    return server


def _audio() -> TurnAudio:
    fmt = AudioFormat(sample_rate=16000, channels=2)
    turn = TurnAudio(format=fmt)
    turn.append(0, np.zeros(16000 * 2, dtype="<i2").tobytes())
    return turn


def test_filler_done_during_tts_reopens_playback() -> None:
    server = _server()
    ws = FakeWS()
    client = ClientSession(ws=ws, session_id="sess-filler")

    async def scenario() -> None:
        client.state.reset()
        client.state.to(State.RECORDING)
        client.new_turn()
        client.audio = _audio()
        task = asyncio.create_task(
            server._run_pipeline(client, client.turn_id, 0.0)  # noqa: SLF001
        )
        # 等流水线进入 TTS（LLM 是瞬时的，TTS 首块 0.3s 后才有）
        for _ in range(50):
            if client.state.state == State.TTS_PROCESSING:
                break
            await asyncio.sleep(0.02)
        assert client.state.state == State.TTS_PROCESSING

        # 板子把填充音播完了（received_bytes = 一个填充音的大小）
        await server._on_playback_done(client, {"received_bytes": 37130})  # noqa: SLF001
        assert client.filler_session_open is False
        assert client.filler_finished_early is True

        await task
        starts = [m for m in ws.json_messages() if m.get("type") == "playback_start"]
        assert len(starts) == 2, (
            f"正文必须重开 playback_start，实际收到 {len(starts)} 个"
        )
        # 正文重开后，旧的"提前收尾"标记必须清掉
        assert client.filler_finished_early is False
        assert client.state.state == State.PLAYING

        # 板子正常播完正文
        await server._on_playback_done(  # noqa: SLF001
            client, {"received_bytes": client.expect_audio_bytes}
        )
        assert client.state.state == State.IDLE
        reasons = [
            m.get("reason") for m in ws.json_messages() if m.get("type") == "turn_done"
        ]
        assert reasons == ["playback_done"]

    asyncio.run(scenario())


def test_filler_done_while_idle_does_not_set_flag() -> None:
    """非处理中的迟到消息（例如上一轮的 done）不应污染本轮。"""
    server = _server()
    client = ClientSession(ws=FakeWS(), session_id="sess-idle")
    client.state.to(State.RECORDING)
    client.new_turn()
    client.filler_session_open = False

    asyncio.run(
        server._on_playback_done(client, {"received_bytes": 100})  # noqa: SLF001
    )
    assert client.filler_finished_early is False
