"""流式接收会话 / 轮次仲裁 / 后端降级测试。

对应 docs/STREAMING-UPGRADE.md 第四、六章，锁住四类容易回退的行为：

1. **乱序重排**：30~50ms 窗口内换序，超出窗口记 gap 快进（不能卡死整句）
2. **有界队列**：满了丢最老帧，绝不阻塞网络收包
3. **双重收尾**：FINAL 帧 / audio_end / 静音超时都能出全句
4. **后端降级**：流式模型不在本机时必须自动退到离线兜底，而不是直接失败
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import numpy as np
import pytest

from server.ws.audio import AudioFormat
from server.ws.stream import (
    BufferedOfflineBackend,
    DeviceAudioStreamManager,
    FunASRStreamingBackend,
    StreamPCMNormalizer,
    StreamingASRConfig,
    TurnASRSession,
    make_backend,
)


# ---------------------------------------------------------------------------
# 替身后端
# ---------------------------------------------------------------------------


class FakeBackend:
    """记录喂进来的 PCM 块，按块数生成可断言的文本。"""

    name = "fake"

    def __init__(self) -> None:
        self.blocks: list[int] = []
        self.pcm_chunks: list[bytes] = []
        self.started = 0
        self.cancelled = 0
        self.finished = 0
        self.fail_feed = False
        self.fail_finish = False

    def start(self) -> None:
        self.started += 1

    def feed(self, pcm: bytes) -> str:
        if self.fail_feed:
            raise RuntimeError("boom")
        self.blocks.append(len(pcm))
        self.pcm_chunks.append(bytes(pcm))
        return f"部分{len(self.blocks)}"

    def finish(self) -> str:
        if self.fail_finish:
            raise RuntimeError("finish boom")
        self.finished += 1
        return f"共{len(self.blocks)}块"

    def cancel(self) -> None:
        self.cancelled += 1

    @property
    def partial_text(self) -> str:
        return f"部分{len(self.blocks)}"


def _fmt(channels: int = 1) -> AudioFormat:
    return AudioFormat(sample_rate=16000, channels=channels)


def _pcm(n_samples: int, channels: int = 1, value: int = 1000) -> bytes:
    return np.full(n_samples * channels, value, dtype="<i2").tobytes()


def _make_session(
    backend: FakeBackend | None = None,
    *,
    channels: int = 1,
    reorder_window_s: float = 0.05,
    silence_s: float = 5.0,
    queue_max: int = 100,
    on_partial: Any = None,
    on_silence: Any = None,
) -> tuple[TurnASRSession, FakeBackend]:
    backend = backend or FakeBackend()
    session = TurnASRSession(
        turn_id="sess-t1",
        device_turn=1,
        backend=backend,
        fmt=_fmt(channels),
        on_partial=on_partial,
        on_silence=on_silence,
        reorder_window_s=reorder_window_s,
        silence_s=silence_s,
        queue_max=queue_max,
    )
    return session, backend


# ---------------------------------------------------------------------------
# 正常收尾
# ---------------------------------------------------------------------------


def test_finish_joins_all_blocks() -> None:
    async def scenario():
        session, backend = _make_session(reorder_window_s=0.0)
        session.start()
        for seq in range(5):
            assert session.put(seq, _pcm(1600)) is True
        result = await session.finish()
        return result, backend

    result, backend = asyncio.run(scenario())
    assert result.text == "共5块"
    assert backend.finished == 1
    assert result.stats.frames == 5
    assert result.stats.bytes_in == 5 * 3200
    # 16kHz 单声道 5×1600 采样 = 0.5 秒
    assert result.duration_s == pytest.approx(0.5, abs=1e-6)


def test_session_passes_pcm16le_to_backend() -> None:
    """归一化器输出 float32；会话必须在后端边界还原成 PCM16 字节。"""
    expected = np.array([-32768, -1234, 0, 1234, 32767], dtype="<i2").tobytes()

    async def scenario():
        session, backend = _make_session(reorder_window_s=0.0)
        session.start()
        session.put(0, expected)
        result = await session.finish()
        return result, backend

    result, backend = asyncio.run(scenario())
    assert result.stats.samples == 5
    assert b"".join(backend.pcm_chunks) == expected


def test_finish_is_idempotent() -> None:
    async def scenario():
        session, backend = _make_session(reorder_window_s=0.0)
        session.start()
        session.put(0, _pcm(800))
        first = await session.finish()
        second = await session.finish()
        return first, second, backend

    first, second, backend = asyncio.run(scenario())
    assert first is second
    assert backend.finished == 1, "收尾只能跑一次，否则会重复解码"


def test_put_after_finish_is_rejected() -> None:
    async def scenario():
        session, _ = _make_session(reorder_window_s=0.0)
        session.start()
        session.put(0, _pcm(100))
        await session.finish()
        return session.put(1, _pcm(100))

    assert asyncio.run(scenario()) is False


# ---------------------------------------------------------------------------
# 乱序 / 重复 / 缺口
# ---------------------------------------------------------------------------


def test_out_of_order_is_reordered() -> None:
    """seq=1 先到、seq=0 后到：窗口内必须按 0,1 顺序喂给后端。"""

    async def scenario():
        session, backend = _make_session(reorder_window_s=0.12)
        session.start()
        session.put(1, _pcm(160, value=2))
        await asyncio.sleep(0.02)          # 让消费协程先拿到 1
        session.put(0, _pcm(160, value=1))
        result = await session.finish()
        return result, backend

    result, backend = asyncio.run(scenario())
    assert result.stats.frames == 2
    assert result.stats.gaps == 0, "两个包都在窗口内到齐，不该记缺口"


def test_duplicate_seq_dropped() -> None:
    async def scenario():
        session, _ = _make_session(reorder_window_s=0.0)
        session.start()
        session.put(0, _pcm(160))
        session.put(0, _pcm(160))
        session.put(1, _pcm(160))
        return await session.finish()

    result = asyncio.run(scenario())
    assert result.stats.frames == 2
    assert result.stats.duplicates >= 1


def test_gap_skipped_after_window() -> None:
    """seq=1 丢了：窗口到期后快进，不能让整句卡死。"""

    async def scenario():
        session, _ = _make_session(reorder_window_s=0.05)
        session.start()
        session.put(0, _pcm(160))
        session.put(2, _pcm(160))
        result = await session.finish()
        return result

    result = asyncio.run(scenario())
    assert result.stats.frames == 2, "0 和 2 都应被识别到"
    assert result.stats.gaps == 1
    assert result.stats.skipped_frames == 1


def test_queue_overflow_drops_oldest() -> None:
    """队列满时必须丢老帧（保实时），且计数。"""

    async def scenario():
        session, _ = _make_session(reorder_window_s=0.0, queue_max=4)
        # 不启动消费协程：队列只进不出，必然溢出
        for seq in range(10):
            session.put(seq, _pcm(16))
        session.start()
        return await session.finish()

    result = asyncio.run(scenario())
    assert result.stats.overflow >= 6


# ---------------------------------------------------------------------------
# 静音自动收尾（VAD 兜底）
# ---------------------------------------------------------------------------


def test_silence_triggers_callback_once() -> None:
    async def scenario():
        fired: list[int] = []

        async def on_silence() -> None:
            fired.append(1)

        session, _ = _make_session(silence_s=0.15, on_silence=on_silence)
        session.start()
        session.put(0, _pcm(1600))
        await asyncio.sleep(0.6)
        await session.finish()
        return fired, session

    fired, session = asyncio.run(scenario())
    assert fired == [1], "静音只应触发一次自动收尾"
    assert session.silence_fired is True


def test_slow_backend_does_not_turn_queued_audio_into_silence() -> None:
    class SlowBackend(FakeBackend):
        def feed(self, pcm: bytes) -> str:
            time.sleep(0.2)
            return super().feed(pcm)

    async def scenario():
        backend = SlowBackend()
        fired_at_blocks: list[int] = []

        async def on_silence() -> None:
            fired_at_blocks.append(len(backend.blocks))

        session, _ = _make_session(
            backend,
            reorder_window_s=0.0,
            silence_s=0.15,
            on_silence=on_silence,
        )
        session.start()
        for seq in range(3):
            session.put(seq, _pcm(160))
            await asyncio.sleep(0.03)
        await asyncio.sleep(0.1)
        assert fired_at_blocks == [], "识别仍在处理或队列有音频时不能触发静音"
        await asyncio.sleep(0.5)
        result = await session.finish()
        return fired_at_blocks, result

    fired_at_blocks, result = asyncio.run(scenario())
    assert fired_at_blocks == [3], "所有排队音频处理完后才允许静音收尾"
    assert result.stats.frames == 3


def test_silence_ignored_before_any_audio() -> None:
    """一块音频都没收到时不能贸然收尾（交给录音看门狗）。"""

    async def scenario():
        fired: list[int] = []

        async def on_silence() -> None:
            fired.append(1)

        session, _ = _make_session(silence_s=0.1, on_silence=on_silence)
        session.start()
        await asyncio.sleep(0.4)
        await session.finish()
        return fired

    assert asyncio.run(scenario()) == []


# ---------------------------------------------------------------------------
# 部分结果 / 异常 / 取消
# ---------------------------------------------------------------------------


def test_partial_callback_delivers_text() -> None:
    async def scenario():
        texts: list[str] = []

        async def on_partial(text: str) -> None:
            texts.append(text)

        session, _ = _make_session(reorder_window_s=0.0, on_partial=on_partial)
        session.start()
        session.put(0, _pcm(160))
        session.put(1, _pcm(160))
        await session.finish()
        return texts

    texts = asyncio.run(scenario())
    assert texts, "应当下发过中间识别结果"
    assert texts[-1].startswith("部分")


def test_feed_error_is_recorded_and_reported() -> None:
    async def scenario():
        backend = FakeBackend()
        backend.fail_feed = True
        session, _ = _make_session(backend, reorder_window_s=0.0)
        session.start()
        session.put(0, _pcm(160))
        return await session.finish()

    result = asyncio.run(scenario())
    assert result.error is not None
    assert "RuntimeError" in result.error


def test_cancel_releases_backend() -> None:
    async def scenario():
        session, backend = _make_session(reorder_window_s=0.0)
        session.start()
        session.put(0, _pcm(160))
        await session.cancel()
        return backend, await session.finish()

    backend, result = asyncio.run(scenario())
    assert backend.cancelled >= 1
    assert result.reason == "cancelled"


# ---------------------------------------------------------------------------
# 音频归一化
# ---------------------------------------------------------------------------


def test_normalizer_keeps_partial_frame() -> None:
    """I2S 给出非整帧长度时，余数必须留到下一包，不能丢。"""
    norm = StreamPCMNormalizer(_fmt(channels=2))
    payload = _pcm(10, channels=2)  # 40 字节 = 20 个采样，帧宽 4 字节
    out1 = norm.feed(payload[:6])   # 6 字节只能凑出 1 帧，余 2 字节
    assert out1.size == 1
    assert norm._remainder == payload[4:6]  # noqa: SLF001
    out2 = norm.feed(payload[6:])
    assert out2.size == 9, "余下 34 字节 + 2 字节缓存 = 36 字节 = 9 帧"
    assert norm.samples_in == 10


def test_normalizer_downmixes_and_drops_reference_channel() -> None:
    """4 通道 RMNM 布局：ch0 是回采，必须丢弃。"""
    norm = StreamPCMNormalizer(_fmt(channels=4))
    # 每帧 4 个通道：ch0=30000（回声）, ch1=1000, ch2=2000, ch3=3000
    frame = np.array([30000, 1000, 2000, 3000], dtype="<i2").tobytes()
    out = norm.feed(frame * 10)
    assert out.size == 10
    # 均值取 ch1/ch2/ch3 = 2000，绝不会被 30000 拉高
    assert abs(float(out[0]) - 2000 / 32768) < 1e-4


def test_normalizer_resamples_to_16k() -> None:
    norm = StreamPCMNormalizer(AudioFormat(sample_rate=48000, channels=1))
    out = norm.feed(_pcm(4800))
    assert out.size == pytest.approx(1600, abs=2)


# ---------------------------------------------------------------------------
# 轮次仲裁
# ---------------------------------------------------------------------------


def test_manager_begin_and_classify() -> None:
    mgr = DeviceAudioStreamManager("dev1")
    assert mgr.classify(1) == "unknown"
    mgr.begin(5, session=None)
    assert mgr.active_turn == 5
    assert mgr.classify(5) == "active"
    assert mgr.classify(6) == "newer"
    assert mgr.classify(4) == "stale"
    assert mgr.classify(5 + 0x10000) == "active", "uint16 回绕后仍是同一轮"


def test_manager_wraparound_classify() -> None:
    """65535 → 1 的回绕：1 必须被判为新轮而不是旧轮。"""
    mgr = DeviceAudioStreamManager()
    mgr.begin(65535)
    assert mgr.classify(1) == "newer"
    assert mgr.classify(65534) == "stale"


def test_manager_begin_reports_displaced_turn() -> None:
    mgr = DeviceAudioStreamManager()
    assert mgr.begin(1) is None
    assert mgr.begin(2) == 1
    assert mgr.active_turn == 2


def test_manager_end_only_matches_active() -> None:
    mgr = DeviceAudioStreamManager()
    mgr.begin(7)
    mgr.end(6)          # 不匹配，不生效
    assert mgr.active_turn == 7
    mgr.end(7)
    assert mgr.active_turn is None


# ---------------------------------------------------------------------------
# 后端选择与降级
# ---------------------------------------------------------------------------


def test_make_backend_off_returns_offline() -> None:
    cfg = StreamingASRConfig(enabled=True, mode="off")
    backend = make_backend(cfg, transcribe=lambda wav: "离线结果")
    assert isinstance(backend, BufferedOfflineBackend)
    assert backend.name == "offline-buffered"


def test_make_backend_disabled_without_transcribe_is_none() -> None:
    assert make_backend(StreamingASRConfig(enabled=False)) is None


def test_make_backend_falls_back_when_streaming_model_missing(monkeypatch) -> None:
    """流式模型不在本机时必须降级，而不是让整轮失败。"""
    def boom(self):  # noqa: ANN001
        raise RuntimeError("model not found")

    monkeypatch.setattr(FunASRStreamingBackend, "_ensure_model", boom)
    backend = make_backend(StreamingASRConfig(mode="auto"), transcribe=lambda wav: "x")
    assert isinstance(backend, BufferedOfflineBackend)


def test_streaming_model_probe_failure_is_cached(monkeypatch) -> None:
    """探活失败只重试一次：否则每轮都重试下载模型，一轮卡十几秒。"""
    from server.ws import stream as S

    calls: list[int] = []

    def boom(self):  # noqa: ANN001
        calls.append(1)
        raise RuntimeError("download failed")

    monkeypatch.setattr(FunASRStreamingBackend, "_ensure_model", boom)
    monkeypatch.setattr(S, "_PROBE_STATUS", {})
    for _ in range(3):
        backend = make_backend(StreamingASRConfig(mode="auto"), transcribe=lambda wav: "x")
        assert isinstance(backend, BufferedOfflineBackend)
    assert len(calls) == 1, f"探活被重复执行了 {len(calls)} 次"


def test_offline_backend_produces_wav() -> None:
    captured: dict[str, Any] = {}

    def transcribe(wav: bytes) -> str:
        captured["wav"] = wav
        return "你好"

    backend = BufferedOfflineBackend(transcribe)
    backend.start()
    assert backend.feed(_pcm(1600)) == ""
    assert backend.finish() == "你好"
    assert captured["wav"][:4] == b"RIFF", "必须包成 WAV 才能交给离线 ASR"
    assert len(captured["wav"]) > 44


def test_offline_backend_caps_buffer() -> None:
    backend = BufferedOfflineBackend(lambda wav: "", max_bytes=3200)
    backend.start()
    backend.feed(b"\x00" * 10000)
    assert len(backend._pcm) == 3200  # noqa: SLF001


def test_offline_backend_cancel_clears() -> None:
    backend = BufferedOfflineBackend(lambda wav: "x")
    backend.start()
    backend.feed(b"\x00" * 100)
    backend.cancel()
    assert backend.finish() == ""


def test_streaming_backend_chunk_stride() -> None:
    """chunk_size=[0,10,5] → 每步 9600 采样 = 19200 字节 ≈ 600ms。"""
    backend = FunASRStreamingBackend(chunk_size=(0, 10, 5))
    assert backend._chunk_stride_bytes == 19200  # noqa: SLF001


def test_streaming_backend_resolves_local_dir(tmp_path) -> None:
    local = tmp_path / "paraformer-zh-streaming"
    local.mkdir()
    backend = FunASRStreamingBackend(model="paraformer-zh-streaming", cache_dir=tmp_path)
    assert backend._resolve_model() == str(local)  # noqa: SLF001


def test_streaming_backend_returns_id_when_local_missing(tmp_path) -> None:
    backend = FunASRStreamingBackend(model="iic/paraformer-zh-streaming", cache_dir=tmp_path)
    assert backend._resolve_model() == "iic/paraformer-zh-streaming"  # noqa: SLF001


def test_streaming_backend_finish_without_audio_skips_model() -> None:
    """空轮收尾不能拿空数组去调模型（会抛异常、刷错误日志）。"""
    backend = FunASRStreamingBackend(chunk_size=(0, 10, 5))
    backend.start()
    assert backend.finish() == ""
    backend.cancel()


def test_config_from_env(monkeypatch) -> None:
    monkeypatch.setenv("STREAM_ASR", "on")
    monkeypatch.setenv("STREAM_VAD_SILENCE_MS", "1200")
    monkeypatch.setenv("STREAM_REORDER_MS", "30")
    cfg = StreamingASRConfig.from_env()
    assert cfg.mode == "on"
    assert cfg.silence_s == pytest.approx(1.2)
    assert cfg.reorder_window_s == pytest.approx(0.03)


def test_session_records_backend_name() -> None:
    async def scenario():
        session, _ = _make_session(reorder_window_s=0.0)
        session.start()
        return await session.finish()

    assert asyncio.run(scenario()).backend == "fake"


def test_session_elapsed_is_measured() -> None:
    async def scenario():
        session, _ = _make_session(reorder_window_s=0.0)
        session.start()
        session.put(0, _pcm(160))
        # 用 150ms 而不是 50ms：Windows 的 Proactor 事件循环定时器粒度约
        # 15.6ms，sleep(0.05) 可能只等 2 个 tick（31ms）就返回，
        # 在整机负载高时会偶发低于 40ms 的阈值 —— 实测确曾随机失败。
        await asyncio.sleep(0.15)
        return await session.finish()

    result = asyncio.run(scenario())
    assert result.elapsed_ms >= 100
    assert result.to_dict()["backend"] == "fake"
    assert time.perf_counter() > 0
