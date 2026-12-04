"""流式上行帧协议（8 字节包头）测试。

对应 docs/STREAMING-UPGRADE.md 第三节「传输协议设计」。

锁住的契约（固件与服务端各实现一半，任何一半改动都会让这里红）：

1. 8 字节小端固定包头：turn_id / seq / flags / payload_len
2. payload_len ≤ 3200，声明与实际不符必须拒绝
3. flags 只有 0x0001（FINAL）合法，其余位报错
4. 新旧两种线格式必须能共存并自动嗅探
"""

from __future__ import annotations

import struct

import pytest

from server.protocol import (
    FRAME_FORMAT_AUTO,
    FRAME_FORMAT_LEGACY,
    FRAME_FORMAT_STREAM,
    STREAM_FLAG_FINAL,
    STREAM_HEADER_SIZE,
    STREAM_MAX_PAYLOAD,
    STREAM_PROTOCOL_VERSION,
    AudioFrame,
    BinaryType,
    StreamFrame,
    StreamFrameError,
    decode_upstream_frame,
    detect_frame_format,
    encode_stream_frame,
    split_stream_payload,
)


# ---------------------------------------------------------------------------
# 帧结构
# ---------------------------------------------------------------------------


def test_stream_header_is_8_bytes_little_endian() -> None:
    """帧头必须是 8 字节小端，ESP32 端用同一个 packed struct 解析。"""
    raw = encode_stream_frame(0x1234, 0x0007, b"abc")
    turn, seq, flags, plen = struct.unpack("<HHHH", raw[:8])
    assert (turn, seq, flags, plen) == (0x1234, 7, 0, 3)
    assert len(raw) == STREAM_HEADER_SIZE + 3
    assert raw[8:] == b"abc"


def test_stream_frame_roundtrip() -> None:
    payload = b"\x10\x20" * 800  # 1600 字节
    frame = StreamFrame(turn_id=42, seq=9, flags=STREAM_FLAG_FINAL, payload=payload)
    decoded = StreamFrame.decode(frame.encode())
    assert decoded.turn_id == 42
    assert decoded.seq == 9
    assert decoded.is_final is True
    assert decoded.payload == payload
    assert decoded.payload_len == 1600


def test_stream_final_flag_roundtrip() -> None:
    normal = StreamFrame.decode(encode_stream_frame(1, 0, b"x"))
    final = StreamFrame.decode(encode_stream_frame(1, 1, b"y", final=True))
    assert normal.is_final is False
    assert final.is_final is True


def test_stream_empty_payload_allowed() -> None:
    """尾包可以只有包头（例如低于一帧的残余音频被丢弃时）。"""
    decoded = StreamFrame.decode(encode_stream_frame(3, 4, b"", final=True))
    assert decoded.payload == b""
    assert decoded.is_final is True


def test_stream_max_payload_boundary() -> None:
    """3200 字节（100ms @16k/16bit/mono）必须合法，多一字节必须拒绝。"""
    ok = StreamFrame(turn_id=1, seq=0, payload=b"\x00" * STREAM_MAX_PAYLOAD)
    assert len(ok.encode()) == STREAM_HEADER_SIZE + STREAM_MAX_PAYLOAD

    bad = StreamFrame(turn_id=1, seq=0, payload=b"\x00" * (STREAM_MAX_PAYLOAD + 1))
    with pytest.raises(StreamFrameError, match="音频块过大"):
        bad.encode()


def test_stream_rejects_turn_id_zero() -> None:
    """turn_id=0 保留为无效值（PDF 第三节）。"""
    with pytest.raises(StreamFrameError, match="turn_id"):
        StreamFrame(turn_id=0, seq=0, payload=b"x").encode()

    header = struct.pack("<HHHH", 0, 0, 0, 1)
    with pytest.raises(StreamFrameError, match="保留为无效值"):
        StreamFrame.decode(header + b"x")


def test_stream_rejects_unknown_flags() -> None:
    header = struct.pack("<HHHH", 1, 0, 0x0002, 1)
    with pytest.raises(StreamFrameError, match="未知 flags"):
        StreamFrame.decode(header + b"x")


def test_stream_rejects_oversized_declared() -> None:
    """帧头声明的长度超上限必须拒绝（防越界）。"""
    header = struct.pack("<HHHH", 1, 0, 0, STREAM_MAX_PAYLOAD + 1)
    with pytest.raises(StreamFrameError, match="负载声明过大"):
        StreamFrame.decode(header + b"\x00" * 10)


def test_stream_rejects_incomplete_payload() -> None:
    header = struct.pack("<HHHH", 1, 0, 0, 100)
    with pytest.raises(StreamFrameError, match="负载不完整"):
        StreamFrame.decode(header + b"\x00" * 10)


def test_stream_rejects_short_frame() -> None:
    with pytest.raises(StreamFrameError, match="帧长度不足"):
        StreamFrame.decode(b"\x01\x00\x00")


def test_stream_seq_wraps_at_16bit() -> None:
    decoded = StreamFrame.decode(encode_stream_frame(1, 0x1_0000 + 5, b"x"))
    assert decoded.seq == 5


def test_stream_protocol_version_is_two() -> None:
    """v2 是流式上行专用编号，与 PROTOCOL_VERSION(=1) 不是一回事。"""
    assert STREAM_PROTOCOL_VERSION == 2


# ---------------------------------------------------------------------------
# 新旧格式共存
# ---------------------------------------------------------------------------


def _legacy_frame(payload: bytes = b"hello", *, seq: int = 3, turn: int = 0xDEADBEEF) -> bytes:
    return AudioFrame(
        msg_type=BinaryType.AUDIO_UP, seq=seq, turn_id_short=turn, payload=payload
    ).encode()


def test_detect_legacy_frame() -> None:
    assert detect_frame_format(_legacy_frame()) == FRAME_FORMAT_LEGACY


def test_detect_stream_frame() -> None:
    assert detect_frame_format(encode_stream_frame(5, 0, b"abcd")) == FRAME_FORMAT_STREAM


def test_detect_rejects_garbage() -> None:
    with pytest.raises(StreamFrameError):
        detect_frame_format(b"\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff")


def test_decode_upstream_legacy() -> None:
    frame = decode_upstream_frame(_legacy_frame(b"xyz"))
    assert frame.format == FRAME_FORMAT_LEGACY
    assert frame.legacy is True
    assert frame.turn_id is None
    assert frame.turn_id_short == 0xDEADBEEF
    assert frame.payload == b"xyz"
    assert frame.seq == 3
    assert frame.final is False


def test_decode_upstream_stream() -> None:
    frame = decode_upstream_frame(encode_stream_frame(9, 2, b"pq", final=True))
    assert frame.format == FRAME_FORMAT_STREAM
    assert frame.turn_id == 9
    assert frame.turn_id_short is None
    assert frame.payload == b"pq"
    assert frame.final is True


def test_explicit_format_overrides_sniffing() -> None:
    """设备在 device_hello 里声明过格式时，不做嗅探，避免歧义。"""
    frame = decode_upstream_frame(
        encode_stream_frame(1, 0, b"z"), format=FRAME_FORMAT_STREAM
    )
    assert frame.turn_id == 1

    with pytest.raises(ValueError):
        decode_upstream_frame(_legacy_frame(), format=FRAME_FORMAT_STREAM)


def test_auto_is_default() -> None:
    assert decode_upstream_frame(_legacy_frame()).format == FRAME_FORMAT_LEGACY
    assert FRAME_FORMAT_AUTO == "auto"


# ---------------------------------------------------------------------------
# 分块工具
# ---------------------------------------------------------------------------


def test_split_payload_respects_limit() -> None:
    """4 通道 100ms = 12800 字节，必须拆成 4 个 ≤3200 的帧。"""
    payload = bytes(range(256)) * 50  # 12800
    parts = split_stream_payload(payload)
    assert len(parts) == 4
    assert all(len(p) <= STREAM_MAX_PAYLOAD for p in parts)
    assert b"".join(parts) == payload


def test_split_payload_empty() -> None:
    assert split_stream_payload(b"") == [b""]