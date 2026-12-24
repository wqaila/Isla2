"""服务端流式接收与流式 ASR（方案 v2 的核心）。

对应《次元星徽 · 流式音频上传与实时识别技术方案》第四、六章：

    固件端  ── audio_start ──▶  DeviceAudioStreamManager（唯一活跃 turn_id）
            ── 8 字节帧 ─────▶      └─ TurnASRSession（有界队列 + 乱序重排 + 静音收尾）
            ── audio_end ────▶            └─ StreamingASRBackend（增量解码）
                                              └─ 收尾文本 → LLM/TTS 编排

## 为什么分成三层

1. **DeviceAudioStreamManager** 只做「轮次仲裁」：谁是当前轮、哪些包属于
   已作废的旧轮。它必须是同步的、零 await 的，才能在 ``_on_binary`` 里
   逐包决策（PDF 第六章第 2 节「拦截过期包」）。
2. **TurnASRSession** 是生产者-消费者解耦点：网络 I/O 侧 ``put()`` 永不阻塞
   （队列满就丢最老的一帧），GPU 推理侧由独立协程按序消费。这样
   **网络抖动不会阻塞事件循环，也不会顶住录音采集**（PDF 第一章的核心诉求）。
3. **StreamingASRBackend** 隔离推理后端：真正的
   ``paraformer-zh-streaming`` 与「没有流式模型时的离线兜底」实现同一个
   接口，服务端换后端不用改一行编排代码。

## 关键设计取舍

- **乱序重排窗口只有 30~50ms**：Wi-Fi 下 seq=5 可能比 seq=4 早到几毫秒。
  严格等缺口会让整句卡死，完全不校验又会音节错位（PDF 第八章细节 1）。
  做法：缺口出现时最多等 ``reorder_window_s``，超时就记一次 gap 并快进。
- **队列上限 100 帧**：一帧 100ms，100 帧≈10 秒积压，足够吸收一次卡顿；
  再往上就该丢包保实时了。
- **同一设备同一时刻只允许 1 个活跃识别会话**：CosyVoice3 与 FunASR 共享
  同一张 12GB 显卡，多会话并发会打爆显存（PDF 第八章细节 3）。
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol

import numpy as np

from ..protocol.stream import (
    FRAME_FORMAT_LEGACY,
    FRAME_FORMAT_STREAM,
    STREAM_FINISH_TIMEOUT_S,
    STREAM_QUEUE_MAX,
    STREAM_REORDER_WINDOW_S,
    STREAM_SAMPLE_RATE,
    STREAM_SILENCE_S,
)
from .audio import AudioFormat, encode_pcm16_wav, resample_linear, voice_channel_indices

logger = logging.getLogger("ws.stream")

#: 部分结果（asr_partial）的最小下发间隔（秒）。
#: paraformer-streaming 每 600ms 出一块，这里再压一档，避免高频 JSON 抢占上行带宽。
PARTIAL_INTERVAL_S = 0.5

#: 静音看门狗的轮询粒度（秒）
_WATCHDOG_TICK_S = 0.1

#: 收尾后保留的 PCM 上限（离线兜底后端用，约 60 秒 16k 单声道）
_DEFAULT_MAX_PCM_BYTES = 60 * STREAM_SAMPLE_RATE * 2

#: 模型的模块级缓存：模型加载要数秒，绝不能每轮重来；同时用一把锁串行化
#: 推理（FunASR 的 ``generate`` 共享模型内部状态，非线程安全）。
_MODEL_CACHE: dict[tuple[str, str], Any] = {}
_MODEL_LOCK = threading.Lock()

#: 流式模型的"探活结果"缓存。
#:
#: 为什么要缓存**失败**：``auto`` 模式下每轮建会话都要探一次模型；
#: 若 funasr 装了但权重下载失败，每轮都会重试一遍下载 —— 一轮就卡十几秒。
#: 这里记下失败原因，之后直接走离线兜底（只警告一次）。
_PROBE_STATUS: dict[tuple[str, str], str | None] = {}


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() not in ("0", "false", "off", "no")


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


@dataclass(slots=True)
class StreamingASRConfig:
    """流式 ASR 的运行配置（全部可用环境变量覆盖）。"""

    #: 关闭后完全退回「整段上传 + 离线识别」的老链路
    enabled: bool = True
    #: ``auto``（有流式模型就用，没有就离线兜底）/ ``on``（必须流式）/
    #: ``off``（强制离线兜底，用于 A/B 对比）
    mode: str = "auto"
    #: FunASR 流式模型 id（也可写本地目录名）
    model: str = "paraformer-zh-streaming"
    #: 推理设备
    device: str = "cuda:0"
    #: 流式分块参数，[0, 10, 5] ≈ 每 600ms 步进一次
    chunk_size: tuple[int, int, int] = (0, 10, 5)
    #: 乱序重排窗口（秒）
    reorder_window_s: float = STREAM_REORDER_WINDOW_S
    #: 静音自动收尾阈值（秒）
    silence_s: float = STREAM_SILENCE_S
    #: 单轮接收队列上限（帧）
    queue_max: int = STREAM_QUEUE_MAX
    #: 是否下行 asr_partial（中间识别结果）
    partials: bool = True

    @classmethod
    def from_env(cls) -> "StreamingASRConfig":
        mode = (os.environ.get("STREAM_ASR") or "auto").strip().lower()
        chunk = os.environ.get("STREAM_ASR_CHUNK") or "0,10,5"
        try:
            parts = tuple(int(x) for x in chunk.replace(";", ",").split(","))
            chunk_size = (parts[0], parts[1], parts[2]) if len(parts) == 3 else (0, 10, 5)
        except (TypeError, ValueError):
            chunk_size = (0, 10, 5)
        return cls(
            enabled=mode != "off" and _env_bool("STREAM_ENABLED", True),
            mode=mode if mode in ("auto", "on", "off") else "auto",
            model=os.environ.get("STREAM_ASR_MODEL") or "paraformer-zh-streaming",
            device=os.environ.get("STREAM_ASR_DEVICE")
            or os.environ.get("ASR_DEVICE")
            or "cuda:0",
            chunk_size=chunk_size,  # type: ignore[arg-type]
            reorder_window_s=_env_float("STREAM_REORDER_MS", STREAM_REORDER_WINDOW_S * 1000) / 1000.0,
            silence_s=_env_float("STREAM_VAD_SILENCE_MS", STREAM_SILENCE_S * 1000) / 1000.0,
            queue_max=_env_int("STREAM_QUEUE_MAX", STREAM_QUEUE_MAX),
            partials=_env_bool("STREAM_PARTIALS", True),
        )


# ---------------------------------------------------------------------------
# 音频归一化（多通道 / 任意采样率 → 16k 单声道）
# ---------------------------------------------------------------------------


class StreamPCMNormalizer:
    """把逐包到达的交错 PCM 归一化成 ASR 要的 16k 单声道 float32。

    必须逐包处理（不能等整段），所以内部保留一个**不足一帧的余数**：
    I2S 偶尔返回非整帧长度，直接丢弃会让左右声道永久错位，
    表现是识别出大量无意义音节。
    """

    def __init__(self, fmt: AudioFormat, *, target_sr: int = STREAM_SAMPLE_RATE) -> None:
        self._fmt = fmt
        self._target_sr = target_sr if target_sr > 0 else STREAM_SAMPLE_RATE
        self._channels = max(1, fmt.channels)
        self._bits = 16 if fmt.bits <= 0 else fmt.bits
        self._frame_bytes = max(1, self._channels * (self._bits // 8))
        voice = voice_channel_indices(self._channels)
        self._voice = voice or list(range(self._channels))
        self._remainder = b""
        #: 已吃进的采样数（目标采样率口径），用于算本轮音频真实时长
        self.samples_in = 0
        self.frames_in = 0

    @property
    def format(self) -> AudioFormat:
        return self._fmt

    def feed(self, raw: bytes) -> np.ndarray:
        data = self._remainder + raw if self._remainder else raw
        usable = len(data) - (len(data) % self._frame_bytes)
        if usable <= 0:
            self._remainder = data
            return np.zeros(0, dtype=np.float32)
        self._remainder = data[usable:]

        arr = np.frombuffer(data[:usable], dtype="<i2").astype(np.float32) / 32768.0
        frames = arr.reshape(-1, self._channels)
        mono = frames[:, self._voice].mean(axis=1)
        self.frames_in += mono.size

        if self._fmt.sample_rate != self._target_sr and mono.size:
            mono = resample_linear(mono, self._fmt.sample_rate, self._target_sr)
        # 累计的是**目标采样率口径**的样本数，直接除以目标采样率就是真实时长
        self.samples_in += int(mono.size)
        return mono


# ---------------------------------------------------------------------------
# 推理后端
# ---------------------------------------------------------------------------


class StreamingASRBackend(Protocol):
    """流式识别后端接口（同步实现，由会话层放进线程池调用）。"""

    name: str

    def start(self) -> None: ...

    def feed(self, pcm_s16le: bytes) -> str:
        """喂一段 16k 单声道 PCM，返回**当前累计**的中间文本。"""

    def finish(self) -> str:
        """收尾并返回最终文本。"""

    def cancel(self) -> None:
        """丢弃本轮上下文（被打断/超时），必须释放缓存。"""

    @property
    def partial_text(self) -> str: ...


class BufferedOfflineBackend:
    """离线兜底后端：攒够整段后调用现有离线 ASR。

    为什么需要它（不是偷懒）：``paraformer-zh-streaming`` 模型不一定在本机
    （``_models`` 里默认只有离线 ``paraformer-large``）。若流式模型缺失就直接
    报错，等于「升级后反而不能用」。有了这个兜底：

    - **上行仍然是流式的**（100ms 小包、边录边传），省掉松手后的整段上传时间；
    - 识别退化为松手后一次离线调用（与改造前完全一致，不会更慢）。
    """

    name = "offline-buffered"

    def __init__(
        self,
        transcribe: Callable[[bytes], str],
        *,
        sample_rate: int = STREAM_SAMPLE_RATE,
        max_bytes: int = _DEFAULT_MAX_PCM_BYTES,
    ) -> None:
        self._transcribe = transcribe
        self._sample_rate = sample_rate
        self._max_bytes = max_bytes
        self._pcm = bytearray()
        self._text = ""

    def start(self) -> None:
        self._pcm.clear()
        self._text = ""

    def feed(self, pcm_s16le: bytes) -> str:
        room = self._max_bytes - len(self._pcm)
        if room > 0:
            self._pcm.extend(pcm_s16le[:room])
        return ""

    def finish(self) -> str:
        if not self._pcm:
            self._text = ""
            return ""
        wav = encode_pcm16_wav(
            np.frombuffer(bytes(self._pcm), dtype="<i2").astype(np.float32) / 32768.0,
            self._sample_rate,
        )
        self._text = (self._transcribe(wav) or "").strip()
        return self._text

    def cancel(self) -> None:
        self._pcm.clear()
        self._text = ""

    @property
    def partial_text(self) -> str:
        return self._text


class FunASRStreamingBackend:
    """真正的流式后端：FunASR ``paraformer-zh-streaming``。

    与离线模型的区别（PDF 第四节）：

    - 输入是**增量块**，每块 ``chunk_size[1] * 960`` 个采样点（默认 9600 ≈ 600ms）；
    - 内部维护 ``cache`` 字典（编码器/解码器状态），必须**按轮次隔离**，
      轮次结束或被打断时销毁，否则跨轮次语义污染；
    - ``is_final=True`` 的最后一块会补出尾部字。

    模型本体走模块级缓存（``_MODEL_CACHE``），每轮只新建一个轻量的
    cache 字典，不会重新加载权重。
    """

    name = "funasr-streaming"

    def __init__(
        self,
        *,
        model: str = "paraformer-zh-streaming",
        device: str = "cuda:0",
        chunk_size: tuple[int, int, int] = (0, 10, 5),
        cache_dir: str | Path | None = None,
    ) -> None:
        self.model = model
        self.device = device
        self.chunk_size = tuple(chunk_size) if chunk_size else (0, 10, 5)
        self.cache_dir = Path(cache_dir) if cache_dir else (
            Path(__file__).resolve().parent.parent.parent / "_models"
        )
        self._cache: dict[str, Any] | None = None
        self._buf = bytearray()
        self._text = ""
        self._started = False

    # ---- 模型解析 / 加载 ----

    def _resolve_model(self) -> str:
        """优先用本地目录（离线可用），否则交给 FunASR 按 id 去下载。"""
        leaf = str(self.model).rstrip("/").split("/")[-1]
        local = self.cache_dir / leaf
        if local.is_dir():
            return str(local)
        return str(self.model)

    def _ensure_model(self) -> Any:
        key = (self._resolve_model(), self.device)
        model = _MODEL_CACHE.get(key)
        if model is not None:
            return model
        with _MODEL_LOCK:
            model = _MODEL_CACHE.get(key)
            if model is not None:
                return model
            from funasr import AutoModel  # 延迟导入：离线环境无 funasr 时不影响其它路径

            logger.info(
                "加载 FunASR 流式模型 %s（device=%s）", key[0], self.device
            )
            t0 = time.perf_counter()
            model = AutoModel(
                model=key[0],
                device=self.device,
                disable_update=True,
                disable_pbar=True,
                disable_log=True,
            )
            _MODEL_CACHE[key] = model
            logger.info("流式模型加载完成 %.0f ms", (time.perf_counter() - t0) * 1000)
            return model

    # ---- 后端接口 ----

    def start(self) -> None:
        self._cache = {}
        self._buf.clear()
        self._text = ""
        self._started = True

    def feed(self, pcm_s16le: bytes) -> str:
        if not self._started:
            self.start()
        self._buf.extend(pcm_s16le)
        stride = self._chunk_stride_bytes
        while len(self._buf) >= stride:
            block = bytes(self._buf[:stride])
            del self._buf[:stride]
            self._text += self._decode(block, is_final=False)
        return self._text

    def finish(self) -> str:
        if not self._buf and not self._text:
            # 一块音频都没喂过（空轮/极短触碰）：不要拿空数组去调模型，
            # 否则某些 FunASR 版本会直接抛异常，白白记一条错误日志。
            return ""
        if self._buf:
            # 尾包不足一个 stride：用 is_final 让模型把最后半句吐出来
            tail = bytes(self._buf)
            self._buf.clear()
            self._text += self._decode(tail, is_final=True)
        else:
            self._text += self._decode(b"", is_final=True)
        return self._text.strip()

    def cancel(self) -> None:
        self._buf.clear()
        self._text = ""
        self._cache = None
        self._started = False

    @property
    def partial_text(self) -> str:
        return self._text

    # ---- 内部 ----

    @property
    def _chunk_stride_bytes(self) -> int:
        """一步解码吃多少字节（chunk_size[1] × 960 采样 × 2 字节）。"""
        step = int(self.chunk_size[1]) * 960
        return max(960 * 2, step * 2)

    def _decode(self, block: bytes, *, is_final: bool) -> str:
        model = self._ensure_model()
        if not block and not is_final:
            return ""
        audio = np.frombuffer(block, dtype="<i2").astype(np.float32) / 32768.0
        if audio.size == 0:
            # 空输入 + is_final 才是合法收尾；模型对全空输入会直接返回空列表
            audio = np.zeros(0, dtype=np.float32)
        with _MODEL_LOCK:
            try:
                results = model.generate(
                    input=audio,
                    cache=self._cache,
                    is_final=is_final,
                    chunk_size=list(self.chunk_size),
                    encoder_chunk_look_back=4,
                    decoder_chunk_look_back=1,
                )
            except TypeError:
                # 老版本 FunASR 的 generate 不认 encoder/decoder_chunk_look_back
                results = model.generate(
                    input=audio,
                    cache=self._cache,
                    is_final=is_final,
                    chunk_size=list(self.chunk_size),
                )
        if not results:
            return ""
        first = results[0]
        if isinstance(first, dict):
            return str(first.get("text") or "")
        return str(first)


def make_backend(
    config: StreamingASRConfig,
    *,
    transcribe: Callable[[bytes], str] | None = None,
    cache_dir: str | Path | None = None,
) -> StreamingASRBackend | None:
    """按配置造一个后端。返回 None 表示「本轮不启用流式识别」。

    ``auto`` 模式下先试着用流式模型；模型缺失（本地没有、也没网下载）时
    自动退到 ``BufferedOfflineBackend``，保证功能可用。
    """
    if not config.enabled or config.mode == "off":
        if transcribe is None:
            return None
        return BufferedOfflineBackend(transcribe)

    if config.mode == "on":
        return FunASRStreamingBackend(
            model=config.model,
            device=config.device,
            chunk_size=config.chunk_size,
            cache_dir=cache_dir,
        )

    # auto：流式模型可用就用，否则离线兜底
    backend = FunASRStreamingBackend(
        model=config.model,
        device=config.device,
        chunk_size=config.chunk_size,
        cache_dir=cache_dir,
    )
    probe_key = (backend._resolve_model(), config.device)  # noqa: SLF001
    if probe_key in _PROBE_STATUS:
        if _PROBE_STATUS[probe_key] is None:
            return backend
        if transcribe is None:
            return None
        return BufferedOfflineBackend(transcribe)

    try:
        backend._ensure_model()  # noqa: SLF001 — 主动探活，失败即降级
    except Exception as exc:  # noqa: BLE001
        reason = f"{type(exc).__name__}: {exc}"
        _PROBE_STATUS[probe_key] = reason
        logger.warning(
            "流式 ASR 模型不可用（%s），此后降级为离线兜底；"
            "如需真正流式请把模型放到 _models/%s 或设置 STREAM_ASR_MODEL",
            reason,
            str(config.model).split("/")[-1],
        )
        if transcribe is None:
            return None
        return BufferedOfflineBackend(transcribe)
    _PROBE_STATUS[probe_key] = None
    return backend


# ---------------------------------------------------------------------------
# 接收统计与结果
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class StreamStats:
    """单轮接收统计（日志与监控用）。"""

    frames: int = 0
    bytes_in: int = 0
    samples: int = 0
    duplicates: int = 0
    reordered: int = 0
    gaps: int = 0
    skipped_frames: int = 0
    overflow: int = 0
    stale_dropped: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "frames": self.frames,
            "bytes": self.bytes_in,
            "duplicates": self.duplicates,
            "reordered": self.reordered,
            "gaps": self.gaps,
            "skipped": self.skipped_frames,
            "overflow": self.overflow,
            "stale": self.stale_dropped,
        }


@dataclass(slots=True)
class TurnASRResult:
    """一轮流式识别的最终结果。"""

    turn_id: str = ""
    device_turn: int = 0
    text: str = ""
    duration_s: float = 0.0
    reason: str = ""
    backend: str = ""
    elapsed_ms: float = 0.0
    error: str | None = None
    stats: StreamStats = field(default_factory=StreamStats)

    def to_dict(self) -> dict[str, Any]:
        return {
            "turn_id": self.turn_id,
            "device_turn": self.device_turn,
            "text": self.text,
            "duration_s": round(self.duration_s, 3),
            "reason": self.reason,
            "backend": self.backend,
            "elapsed_ms": round(self.elapsed_ms, 1),
            "error": self.error,
            **self.stats.to_dict(),
        }


_SENTINEL = object()


def _seq_before(a: int, b: int) -> bool:
    """uint16 序列号的「a 早于 b」判断（考虑 65535 → 0 回绕）。

    用的是串行号比较：``(b - a) mod 65536`` 落在 (0, 32768) 里就说明 a 在 b 之前。
    直接写 ``a < b`` 在回绕点上会判反（65535 明明早于 1，却比 1 大）。
    """
    delta = (b - a) & 0xFFFF
    return 0 < delta < 0x8000


# ---------------------------------------------------------------------------
# 单轮识别会话
# ---------------------------------------------------------------------------


class TurnASRSession:
    """一轮的流式识别会话（生产者-消费者）。

    生命周期：

        start() ──▶ put(seq, payload) * N ──▶ finish() ──▶ TurnASRResult

    也支持在**没有任何 audio_end** 的情况下由静音看门狗自动收尾
    （PDF 第四节「双重收尾兜底」）：看门狗触发时调用 ``on_silence`` 回调，
    由服务端决定走完 ASR → LLM。
    """

    def __init__(
        self,
        *,
        turn_id: str,
        device_turn: int,
        backend: StreamingASRBackend,
        fmt: AudioFormat,
        on_partial: Callable[[str], Awaitable[None]] | None = None,
        on_silence: Callable[[], Awaitable[None]] | None = None,
        reorder_window_s: float = STREAM_REORDER_WINDOW_S,
        silence_s: float = STREAM_SILENCE_S,
        queue_max: int = STREAM_QUEUE_MAX,
        target_sr: int = STREAM_SAMPLE_RATE,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.turn_id = turn_id
        self.device_turn = device_turn
        self.backend = backend
        self.format = fmt
        self._normalizer = StreamPCMNormalizer(fmt, target_sr=target_sr)
        self._target_sr = target_sr

        self._queue: asyncio.Queue = asyncio.Queue(maxsize=max(1, queue_max))
        self._reorder_window_s = max(0.0, reorder_window_s)
        self._silence_s = max(0.05, silence_s)
        self._clock = clock

        self._on_partial = on_partial
        self._on_silence = on_silence

        self.stats = StreamStats()
        self._pending: dict[int, bytes] = {}
        self._next_seq: int | None = None
        self._gap_started_at: float | None = None

        self._partial_text = ""
        self._final_text = ""
        self._last_partial_at = 0.0
        self._error: str | None = None

        self._consumer: asyncio.Task | None = None
        self._watcher: asyncio.Task | None = None
        self._consumer_done = asyncio.Event()
        self._finish_lock = asyncio.Lock()
        self._result: TurnASRResult | None = None
        self._sentinel_sent = False
        self._sentinel_seen = False
        self._silence_fired = False
        self._processing = False
        self._started_at = clock()
        self._last_packet_at = self._started_at

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    def start(self) -> None:
        """启动消费协程与静音看门狗（幂等）。"""
        if self._consumer is not None:
            return
        self._started_at = self._clock()
        self._last_packet_at = self._started_at
        try:
            self.backend.start()
        except Exception:  # noqa: BLE001
            logger.warning("流式后端启动失败 turn=%s", self.turn_id, exc_info=True)
        self._consumer = asyncio.create_task(
            self._consume(), name=f"stream-consume-{self.turn_id}"
        )
        self._watcher = asyncio.create_task(
            self._watch_silence(), name=f"stream-watch-{self.turn_id}"
        )

    @property
    def started(self) -> bool:
        return self._consumer is not None

    @property
    def finished(self) -> bool:
        return self._result is not None

    @property
    def partial_text(self) -> str:
        return self._partial_text

    @property
    def silence_fired(self) -> bool:
        return self._silence_fired

    # ------------------------------------------------------------------
    # 入队（同步、永不阻塞）
    # ------------------------------------------------------------------

    def put(self, seq: int, payload: bytes) -> bool:
        """把一个音频块放进接收队列。

        队列满时**丢最老的一帧**而不是丢新帧：实时对话里新音频永远比旧音频
        更有价值，丢新帧等于把用户刚说的话掐掉。

        :return: 是否入队成功（False 表示被判定为重复或已收尾）
        """
        if self._result is not None or self._sentinel_sent:
            return False
        if self._next_seq is not None and _seq_before(seq, self._next_seq):
            self.stats.duplicates += 1
            return False
        while True:
            try:
                self._queue.put_nowait((seq, bytes(payload)))
                # 静音阈值描述的是输入包到达时间；后端推理可能慢于收包，
                # 不能等消费者处理完再更新时间，否则会把推理时间误判成静音。
                self._last_packet_at = self._clock()
                return True
            except asyncio.QueueFull:
                try:
                    self._queue.get_nowait()
                    self._queue.task_done()
                except asyncio.QueueEmpty:  # pragma: no cover - 竞态兜底
                    pass
                self.stats.overflow += 1
                logger.warning(
                    "流式接收队列已满 turn=%s，丢弃最老的一帧（累计 %d）",
                    self.turn_id, self.stats.overflow,
                )

    # ------------------------------------------------------------------
    # 消费
    # ------------------------------------------------------------------

    async def _consume(self) -> None:
        try:
            while not self._sentinel_seen:
                item = await self._queue.get()
                self._queue.task_done()
                if item is _SENTINEL:
                    self._sentinel_seen = True
                    break
                seq, payload = item
                if self._next_seq is not None and _seq_before(seq, self._next_seq):
                    self.stats.duplicates += 1
                    continue
                if seq in self._pending:
                    self.stats.duplicates += 1
                    continue
                self._pending[seq] = payload
                await self._drain_ready()
            await self._drain_all()
            await self._decode_final()
        except asyncio.CancelledError:
            self._safe_cancel_backend()
            raise
        except Exception as exc:  # noqa: BLE001
            self._error = f"{type(exc).__name__}: {exc}"
            logger.exception("流式识别异常 turn=%s", self.turn_id)
            self._safe_cancel_backend()
        finally:
            self._consumer_done.set()

    def _prefetch(self) -> None:
        """非阻塞地把队列里已到的包挪进重排缓冲。

        只用于「起点未定」阶段：起点要靠最小的 seq 决定，若还让包躺在
        队列里，「1 先到、0 后到」就会把 0 判成迟到包。遇到收尾哨兵时
        只做标记、不吞后续（``put`` 在哨兵发出后一律拒绝，不会再有新包）。
        """
        while True:
            try:
                item = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            self._queue.task_done()
            if item is _SENTINEL:
                self._sentinel_seen = True
                return
            seq, payload = item
            if self._next_seq is not None and _seq_before(seq, self._next_seq):
                self.stats.duplicates += 1
                continue
            if seq in self._pending:
                self.stats.duplicates += 1
                continue
            self._pending[seq] = payload

    async def _drain_ready(self) -> None:
        """按序喂掉连续的部分；遇到缺口时最多等一个重排窗口。"""
        while True:
            if self._next_seq is not None and self._pending:
                # 清掉比"下一个该收的"还旧的残留（迟到包/重复包）
                stale = [s for s in self._pending if _seq_before(s, self._next_seq)]
                for s in stale:
                    del self._pending[s]
                    self.stats.duplicates += 1
            if self._next_seq is None:
                # 起点还没定：先把队列里已经到的包全部挪进重排缓冲，
                # 否则「seq=1 先到、seq=0 后到」时会把 0 当成迟到包丢掉。
                self._prefetch()
                if not self._pending:
                    return
                # 首包决定起点，但**先等一个重排窗口**再定：Wi-Fi 下 seq=1
                # 完全可能比 seq=0 早到几毫秒。代价是开头多缓冲 ≤40ms
                # （用户还在说话，无感），换来的是不乱序。
                if self._gap_started_at is None:
                    self._gap_started_at = self._clock()
                remaining = self._reorder_window_s - (
                    self._clock() - self._gap_started_at
                )
                if remaining > 0 and not self._sentinel_seen:
                    await asyncio.sleep(min(remaining, 0.02))
                    continue
                self._next_seq = min(self._pending)
                self._gap_started_at = None
            payload = self._pending.pop(self._next_seq, None)
            if payload is not None:
                self._gap_started_at = None
                await self._feed(payload)
                self._next_seq = (self._next_seq + 1) & 0xFFFF
                continue
            if not self._pending:
                self._gap_started_at = None
                return

            if self._gap_started_at is None:
                self._gap_started_at = self._clock()
            waited = self._clock() - self._gap_started_at
            remaining = self._reorder_window_s - waited
            if remaining > 0:
                await asyncio.sleep(min(remaining, 0.02))
                continue

            # 窗口到期：快进到最小在途 seq，记一次缺口
            jump_to = min(self._pending)
            skipped = (jump_to - self._next_seq) & 0xFFFF
            self.stats.gaps += 1
            self.stats.skipped_frames += skipped
            logger.warning(
                "流式音频缺包 turn=%s seq=%d 未到，快进到 %d（跳过 %d 帧）",
                self.turn_id, self._next_seq, jump_to, skipped,
            )
            self._next_seq = jump_to
            self._gap_started_at = None

    async def _drain_all(self) -> None:
        """收尾：把残留块全部按序喂完（不再等缺口）。"""
        while self._pending:
            seq = min(self._pending)
            payload = self._pending.pop(seq)
            if self._next_seq is not None and _seq_before(seq, self._next_seq):
                self.stats.duplicates += 1
                continue
            await self._feed(payload)
            self._next_seq = (seq + 1) & 0xFFFF
        self._gap_started_at = None

    async def _feed(self, payload: bytes) -> None:
        if not payload:
            return
        self.stats.frames += 1
        self.stats.bytes_in += len(payload)
        try:
            pcm = self._normalizer.feed(payload)
        except Exception:  # noqa: BLE001
            logger.warning("流式音频转换失败 turn=%s", self.turn_id, exc_info=True)
            return
        if pcm.size == 0:
            return
        self.stats.samples = self._normalizer.samples_in
        # StreamPCMNormalizer 返回归一化 float32；后端接口接收 PCM16 字节。
        # 不能直接传 float32.tobytes()，后端会把每两个 float 字节误读成一个 int16 样本。
        pcm_s16le = np.clip(
            np.rint(pcm * 32768.0), -32768, 32767
        ).astype("<i2", copy=False)
        self._processing = True
        try:
            text = await asyncio.to_thread(self.backend.feed, pcm_s16le.tobytes())
        finally:
            self._processing = False
        text = (text or "").strip()
        if not text or text == self._partial_text:
            return
        self._partial_text = text
        now = self._clock()
        if self._on_partial is None or (now - self._last_partial_at) < PARTIAL_INTERVAL_S:
            return
        self._last_partial_at = now
        try:
            await self._on_partial(text)
        except Exception:  # noqa: BLE001
            logger.debug("下发 asr_partial 失败 turn=%s", self.turn_id, exc_info=True)

    async def _decode_final(self) -> None:
        try:
            self._final_text = (await asyncio.to_thread(self.backend.finish) or "").strip()
        except Exception as exc:  # noqa: BLE001
            self._error = f"{type(exc).__name__}: {exc}"
            logger.exception("流式识别收尾失败 turn=%s", self.turn_id)
        finally:
            self._safe_cancel_backend()

    # ------------------------------------------------------------------
    # 静音看门狗（VAD 兜底）
    # ------------------------------------------------------------------

    async def _watch_silence(self) -> None:
        try:
            while not self._consumer_done.is_set():
                await asyncio.sleep(_WATCHDOG_TICK_S)
                if self._consumer_done.is_set() or self._sentinel_sent:
                    return
                if self._processing or not self._queue.empty():
                    # 模型加载 / 推理和待处理音频都不是静音。等消费完队列后
                    # 再按真正的最后一个输入包时间判断。
                    continue
                idle = self._clock() - self._last_packet_at
                if idle < self._silence_s:
                    continue
                if self.stats.frames == 0:
                    # 一块完整音频都没收到过：多半是 audio_start 后哑火，
                    # 交给上层的录音看门狗处理，不在这里贸然收尾。
                    continue
                self._silence_fired = True
                logger.info(
                    "流式会话静音 %.0fms 触发自动收尾 turn=%s（已收 %d 块）",
                    idle * 1000, self.turn_id, self.stats.frames,
                )
                if self._on_silence is not None:
                    try:
                        await self._on_silence()
                    except Exception:  # noqa: BLE001
                        logger.warning(
                            "静音收尾回调失败 turn=%s", self.turn_id, exc_info=True
                        )
                return
        except asyncio.CancelledError:
            raise

    # ------------------------------------------------------------------
    # 收尾 / 取消
    # ------------------------------------------------------------------

    async def finish(
        self,
        *,
        reason: str = "final",
        timeout: float = STREAM_FINISH_TIMEOUT_S,
    ) -> TurnASRResult:
        """收尾并返回结果（幂等，可被 audio_end / FINAL 帧 / 静音同时调用）。"""
        async with self._finish_lock:
            if self._result is not None:
                return self._result
            if self._consumer is None:
                # 从未启动：直接给一个空结果，避免调用方挂住
                self._result = self._build_result(reason)
                return self._result

            if not self._sentinel_sent:
                self._sentinel_sent = True
                self._push_sentinel()
            try:
                await asyncio.wait_for(self._consumer_done.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                logger.warning(
                    "流式收尾超时 %.1fs turn=%s，强制结束", timeout, self.turn_id
                )
                self._error = self._error or "收尾超时"
                self._safe_cancel_backend()
                await self._shutdown_tasks()
                self._consumer_done.set()
            if self._result is None:
                self._result = self._build_result(reason)
            return self._result

    async def cancel(self, *, reason: str = "cancelled") -> None:
        """丢弃本轮（被打断 / 连接断开），必须释放推理缓存。"""
        if self._result is not None:
            return
        self._result = self._build_result(reason)
        self._safe_cancel_backend()
        await self._shutdown_tasks()

    def _push_sentinel(self) -> None:
        while True:
            try:
                self._queue.put_nowait(_SENTINEL)
                return
            except asyncio.QueueFull:
                try:
                    self._queue.get_nowait()
                    self._queue.task_done()
                except asyncio.QueueEmpty:  # pragma: no cover
                    pass
                self.stats.overflow += 1

    async def _shutdown_tasks(self) -> None:
        current = asyncio.current_task()
        for task in (self._consumer, self._watcher):
            if task is None or task is current or task.done():
                continue
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._consumer_done.set()

    def _safe_cancel_backend(self) -> None:
        try:
            self.backend.cancel()
        except Exception:  # noqa: BLE001
            logger.debug("后端 cancel 失败 turn=%s", self.turn_id, exc_info=True)

    def _build_result(self, reason: str) -> TurnASRResult:
        text = (self._final_text or self._partial_text or "").strip()
        duration = 0.0
        if self.stats.samples:
            duration = self.stats.samples / float(self._target_sr)
        return TurnASRResult(
            turn_id=self.turn_id,
            device_turn=self.device_turn,
            text=text,
            duration_s=duration,
            reason=reason,
            backend=getattr(self.backend, "name", "unknown"),
            elapsed_ms=(self._clock() - self._started_at) * 1000.0,
            error=self._error,
            stats=self.stats,
        )


# ---------------------------------------------------------------------------
# 设备级轮次仲裁
# ---------------------------------------------------------------------------


class DeviceAudioStreamManager:
    """按设备管理「当前唯一活跃轮次」（PDF 第六章第 2 节）。

    职责刻意收得很窄，全是同步方法，便于在逐包收包路径上零开销调用：

    - ``begin()``：登记新轮，返回被顶掉的旧轮号（调用方据此决定是否打断）；
    - ``classify()``：判断一个 ``turn_id`` 属于当前轮 / 已作废 / 未知；
    - ``end()``：本轮结束，释放心跳。

    同一设备同一时刻只允许 1 个活跃会话，这是显存安全的硬约束
    （PDF 第八章细节 3）。
    """

    def __init__(self, device_id: str = "") -> None:
        self.device_id = device_id
        self._active: int | None = None
        self._session: TurnASRSession | None = None
        #: 历史上出现过的轮次号（用于识别「绕回来的旧包」）
        self._seen: set[int] = set()

    # ------------------------------------------------------------------

    @property
    def active_turn(self) -> int | None:
        return self._active

    @property
    def active_session(self) -> TurnASRSession | None:
        return self._session

    # ------------------------------------------------------------------

    def begin(self, turn_id: int, session: TurnASRSession | None = None) -> int | None:
        """登记新轮。返回被顶掉的旧轮号（None 表示没有旧轮）。"""
        turn_id &= 0xFFFF
        displaced = self._active
        self._seen.add(turn_id)
        self._active = turn_id
        self._session = session
        if displaced is not None and displaced != turn_id:
            logger.info(
                "设备 %s 新轮 %d 顶掉旧轮 %d", self.device_id or "-", turn_id, displaced
            )
        return displaced if displaced != turn_id else None

    def end(self, turn_id: int | None = None) -> None:
        """本轮结束。``turn_id`` 给定时只在匹配时生效（防止误伤新一轮）。"""
        if turn_id is not None and self._active is not None:
            if (turn_id & 0xFFFF) != self._active:
                return
        self._active = None
        self._session = None

    def classify(self, turn_id: int) -> str:
        """判断归属：``active`` / ``newer`` / ``stale`` / ``unknown``。"""
        turn = turn_id & 0xFFFF
        if self._active is None:
            return "unknown"
        delta = (turn - self._active) & 0xFFFF
        if delta == 0:
            return "active"
        if delta < 0x8000:
            return "newer"
        return "stale"

    def reset(self) -> None:
        self._active = None
        self._session = None
        self._seen.clear()


__all__ = [
    "StreamingASRConfig",
    "StreamingASRBackend",
    "BufferedOfflineBackend",
    "FunASRStreamingBackend",
    "StreamPCMNormalizer",
    "StreamStats",
    "TurnASRResult",
    "TurnASRSession",
    "DeviceAudioStreamManager",
    "make_backend",
    "PARTIAL_INTERVAL_S",
    "FRAME_FORMAT_LEGACY",
    "FRAME_FORMAT_STREAM",
]
