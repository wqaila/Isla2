"""流式音频上行帧协议（8 字节包头，方案 v2）。

对应《次元星徽 · 流式音频上传与实时识别技术方案》第三节「传输协议设计」。

## 为什么另起一套 8 字节包头

旧协议（``messages.AudioFrame``，12 字节带 magic）是为「录完整段再上传」设计的：
它的大 ``payload_len``（uint32）与 ``turn_id_short``（uint32 CRC32）都为了**一次
性大块传输**服务。而流式上行每 100ms 一小包，包头在网络上的占比会被放大，
且 ``turn_id`` 需要**端侧自己生成**（设备不等 ``session_start`` 就开传，省掉
一次往返），所以改用约定好的 8 字节：

    偏移  长度  字段          说明
    0     2     turn_id       uint16，会话内单调递增（1~65535，0 保留为无效）
    2     2     seq           uint16，轮内包序号（从 0 起步递增）
    4     2     flags         uint16，0x0000 普通块 / 0x0001 尾包（FINAL）
    6     2     payload_len   uint16，纯 PCM 字节长度（≤ 3200）
    8     N     payload       PCM s16le

全部小端。ESP32 端用同一个 packed struct 解析，见
``firmware/main/app_protocol.h`` 的 ``app_stream_header_t``。

## 与旧协议共存

板子上实际跑的固件（``yuanma/AI-Pet-Badge-main``）仍然是 12 字节旧帧，
**不能因为升级服务端就把在跑的板子弄哑**。因此：

- ``detect_frame_format()`` 嗅探两种包头（旧帧有 magic + 精确长度，可判别）；
- ``decode_upstream_frame()`` 统一解出 :class:`UpstreamFrame`，上层不必关心版本；
- 设备也可以在 ``device_hello`` 里显式声明 ``"audio_frame": "stream8"``，
  显式声明优先于嗅探（避免 turn_id 恰好落在 magic 区间时误判）。

## 服务端阈值

这些数值同时被 ``server/ws/stream.py`` 的接收队列与 ``tools/stream_sim.py``
的模拟器使用，集中定义避免两边漂移。
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

from .messages import BINARY_HEADER_SIZE, MAX_AUDIO_CHUNK_BYTES

# ---------------------------------------------------------------------------
# 版本与包头
# ---------------------------------------------------------------------------

#: 流式上行协议版本（与 ``messages.PROTOCOL_VERSION`` 是**两套**编号）
STREAM_PROTOCOL_VERSION = 2

#: 流式帧头长度（字节）
STREAM_HEADER_SIZE = 8

#: 单包 PCM 负载上限（字节）。100ms @ 16kHz/16bit/单声道 = 3200。
#:
#: 上限而非定值：4 通道板子按 100ms 采到的 12800 字节会被拆成 4 帧发，
#: 保证「小包直发」的初衷不被单帧体积破坏。
STREAM_MAX_PAYLOAD = 3200

#: 端侧推荐的分包周期（毫秒）
STREAM_CHUNK_MS = 100

#: 端侧推荐采样率（ASR 标准输入，避免服务端重采样）
STREAM_SAMPLE_RATE = 16000

#: flags 取值
STREAM_FLAG_NONE = 0x0000
STREAM_FLAG_FINAL = 0x0001
#: 当前已知的全部标志位，其余位必须为 0（留作后续扩展）
STREAM_KNOWN_FLAGS = STREAM_FLAG_FINAL

#: turn_id 有效区间（0 保留为「无效」）
STREAM_TURN_ID_MIN = 1
STREAM_TURN_ID_MAX = 0xFFFF

# ---------------------------------------------------------------------------
# 服务端行为参数
# ---------------------------------------------------------------------------

#: 乱序重排窗口（秒）。PDF 第八章细节 1：30~50ms，取中值。
STREAM_REORDER_WINDOW_S = 0.04

#: VAD 静音自动收尾阈值（秒）。PDF 第四节原建议 800ms~1200ms；
#: 2026-12-18 真机实测板端 Wi-Fi 偶发丢包时，lwIP TCP RTO=1500ms 的
#: 一次重传会让上行写阻塞 ~1.5s，固件侧以 2500ms 发送超时等待重传。
#: 若服务端 0.9s 就判定静音会提前收尾并只拿到 0.1~0.2s 短音频；
#: 放宽到 3.0s 覆盖一次重传，同时仍由 audio_end/FINAL 正常即时收尾。
STREAM_SILENCE_S = 3.0

#: 单轮接收队列上限（帧）。PDF 第六章：约 100 帧防堆积。
STREAM_QUEUE_MAX = 100

#: 收尾时等待流式解码完成的上限（秒）
STREAM_FINISH_TIMEOUT_S = 15.0

#: 最小/最大可配置分包周期，用于校验客户端上报值
STREAM_MIN_CHUNK_MS = 20
STREAM_MAX_CHUNK_MS = 200

# ---------------------------------------------------------------------------
# 帧格式标识
# ---------------------------------------------------------------------------

#: 旧的 12 字节帧（``messages.AudioFrame``）
FRAME_FORMAT_LEGACY = "legacy12"
#: 新的 8 字节流式帧（本模块）
FRAME_FORMAT_STREAM = "stream8"
#: 由服务端嗅探决定
FRAME_FORMAT_AUTO = "auto"

FRAME_FORMATS = frozenset({FRAME_FORMAT_LEGACY, FRAME_FORMAT_STREAM, FRAME_FORMAT_AUTO})


class StreamFrameError(ValueError):
    """流式帧格式错误。"""


# ---------------------------------------------------------------------------
# 帧对象
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class StreamFrame:
    """一个 8 字节包头的流式音频帧。"""

    turn_id: int
    seq: int
    flags: int = STREAM_FLAG_NONE
    payload: bytes = b""

    @property
    def is_final(self) -> bool:
        return bool(self.flags & STREAM_FLAG_FINAL)

    @property
    def payload_len(self) -> int:
        return len(self.payload)

    def encode(self) -> bytes:
        """序列化成线格式（8 字节小端头 + 负载）。"""
        if not (STREAM_TURN_ID_MIN <= self.turn_id <= STREAM_TURN_ID_MAX):
            raise StreamFrameError(
                f"turn_id 超出范围: {self.turn_id} 不在 "
                f"{STREAM_TURN_ID_MIN}~{STREAM_TURN_ID_MAX}"
            )
        if len(self.payload) > STREAM_MAX_PAYLOAD:
            raise StreamFrameError(
                f"音频块过大: {len(self.payload)} > {STREAM_MAX_PAYLOAD}"
            )
        header = struct.pack(
            "<HHHH",
            self.turn_id,
            self.seq & 0xFFFF,
            self.flags & 0xFFFF,
            len(self.payload),
        )
        return header + self.payload

    @classmethod
    def decode(cls, data: bytes) -> "StreamFrame":
        """解析线格式。格式非法时抛 :class:`StreamFrameError`。"""
        if len(data) < STREAM_HEADER_SIZE:
            raise StreamFrameError(
                f"帧长度不足: {len(data)} < {STREAM_HEADER_SIZE}"
            )
        turn_id, seq, flags, plen = struct.unpack("<HHHH", data[:STREAM_HEADER_SIZE])
        if turn_id < STREAM_TURN_ID_MIN:
            raise StreamFrameError("turn_id 为 0（保留为无效值）")
        unknown = flags & ~STREAM_KNOWN_FLAGS & 0xFFFF
        if unknown:
            raise StreamFrameError(f"未知 flags 位: 0x{unknown:04X}")
        if plen > STREAM_MAX_PAYLOAD:
            raise StreamFrameError(
                f"负载声明过大: {plen} > {STREAM_MAX_PAYLOAD}"
            )
        body = data[STREAM_HEADER_SIZE:]
        if len(body) < plen:
            raise StreamFrameError(
                f"负载不完整: 实际 {len(body)} < 声明 {plen}"
            )
        return cls(turn_id=turn_id, seq=seq, flags=flags, payload=body[:plen])


@dataclass(slots=True)
class UpstreamFrame:
    """统一后的上行音频帧（兼容旧 12 字节与新 8 字节两种线格式）。"""

    format: str
    seq: int
    payload: bytes
    final: bool = False
    #: 新协议的 uint16 轮次号；旧协议为 None
    turn_id: int | None = None
    #: 旧协议的 uint32 turn_id 短哈希；新协议为 None
    turn_id_short: int | None = None
    #: 旧协议的二进制类型（0x01 上行 / 0x02 下行）；新协议恒为 0x01
    msg_type: int = 0x01

    @property
    def legacy(self) -> bool:
        return self.format == FRAME_FORMAT_LEGACY


# ---------------------------------------------------------------------------
# 编解码 + 格式嗅探
# ---------------------------------------------------------------------------


def _looks_like_legacy(data: bytes) -> bool:
    """旧 12 字节帧的判别条件（全部满足才算）。

    旧帧自带 magic 与 uint32 长度，且发送端**总是**一次性写完整个帧，
    所以 ``12 + payload_len == len(data)`` 是强判据。
    """
    if len(data) < BINARY_HEADER_SIZE:
        return False
    magic, msg_type, _seq, _tshort, plen = struct.unpack(
        "<BBHII", data[:BINARY_HEADER_SIZE]
    )
    if magic != 0xA5:
        return False
    if msg_type not in (0x01, 0x02):
        return False
    if plen > MAX_AUDIO_CHUNK_BYTES:
        return False
    return BINARY_HEADER_SIZE + plen == len(data)


def detect_frame_format(data: bytes) -> str:
    """判断一个上行二进制帧是旧格式还是流式格式。

    优先认旧格式：板上在跑的 ``yuanma`` 固件就是旧格式，兼容性优先。
    流式客户端应在 ``device_hello`` 里显式声明 ``audio_frame=stream8``，
    那样根本不会走到嗅探（见 :func:`decode_upstream_frame`）。

    :raises StreamFrameError: 既不像旧帧也不像流式帧
    """
    if _looks_like_legacy(data):
        return FRAME_FORMAT_LEGACY
    try:
        StreamFrame.decode(data)
    except StreamFrameError as exc:
        raise StreamFrameError(f"无法识别的二进制帧: {exc}") from exc
    return FRAME_FORMAT_STREAM


def decode_upstream_frame(data: bytes, *, format: str = FRAME_FORMAT_AUTO) -> UpstreamFrame:
    """把上行二进制帧解成统一的 :class:`UpstreamFrame`。

    :param format: ``auto`` 时靠嗅探；显式给 ``legacy12`` / ``stream8`` 时直接用
        对应解析器（设备在 ``device_hello`` 里声明过的格式）。
    :raises StreamFrameError: 帧非法
    """
    fmt = format
    if fmt == FRAME_FORMAT_AUTO:
        fmt = detect_frame_format(data)
    elif fmt not in (FRAME_FORMAT_LEGACY, FRAME_FORMAT_STREAM):
        raise StreamFrameError(f"未知帧格式: {format!r}")

    if fmt == FRAME_FORMAT_STREAM:
        frame = StreamFrame.decode(data)
        return UpstreamFrame(
            format=FRAME_FORMAT_STREAM,
            seq=frame.seq,
            payload=frame.payload,
            final=frame.is_final,
            turn_id=frame.turn_id,
            turn_id_short=None,
            msg_type=0x01,
        )

    # 旧格式：延迟导入，避免 messages ↔ stream 的循环依赖
    from .messages import AudioFrame

    old = AudioFrame.decode(data)
    return UpstreamFrame(
        format=FRAME_FORMAT_LEGACY,
        seq=old.seq,
        payload=old.payload,
        final=False,
        turn_id=None,
        turn_id_short=old.turn_id_short,
        msg_type=old.msg_type,
    )


def encode_stream_frame(turn_id: int, seq: int, payload: bytes, *, final: bool = False) -> bytes:
    """便捷编码（测试与模拟器用）。"""
    return StreamFrame(
        turn_id=turn_id,
        seq=seq,
        flags=STREAM_FLAG_FINAL if final else STREAM_FLAG_NONE,
        payload=payload,
    ).encode()


def split_stream_payload(payload: bytes, *, limit: int = STREAM_MAX_PAYLOAD) -> list[bytes]:
    """把一段 PCM 切成若干个 ≤ limit 的块（端侧 4 通道 100ms 会自动用上）。"""
    if limit <= 0:
        raise ValueError("limit 必须为正")
    return [payload[i:i + limit] for i in range(0, len(payload), limit)] or [b""]


__all__ = [
    "STREAM_PROTOCOL_VERSION",
    "STREAM_HEADER_SIZE",
    "STREAM_MAX_PAYLOAD",
    "STREAM_CHUNK_MS",
    "STREAM_SAMPLE_RATE",
    "STREAM_FLAG_NONE",
    "STREAM_FLAG_FINAL",
    "STREAM_KNOWN_FLAGS",
    "STREAM_TURN_ID_MIN",
    "STREAM_TURN_ID_MAX",
    "STREAM_REORDER_WINDOW_S",
    "STREAM_SILENCE_S",
    "STREAM_QUEUE_MAX",
    "STREAM_FINISH_TIMEOUT_S",
    "STREAM_MIN_CHUNK_MS",
    "STREAM_MAX_CHUNK_MS",
    "FRAME_FORMAT_LEGACY",
    "FRAME_FORMAT_STREAM",
    "FRAME_FORMAT_AUTO",
    "FRAME_FORMATS",
    "StreamFrameError",
    "StreamFrame",
    "UpstreamFrame",
    "detect_frame_format",
    "decode_upstream_frame",
    "encode_stream_frame",
    "split_stream_payload",
]