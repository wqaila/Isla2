"""板端上行降混单声道修复的回归测试（2026-12-18）。

实测弱 Wi-Fi 下 2 通道 6400B/100ms（拆 2 帧）会在第 4~6 帧后持续写阻塞，
触发 esp_websocket_client poll_write 超时并 abort_connection。固件在采集后
先按 (L+R)/2 降混为 1 通道，每 100ms 只发 1 帧 3200B，服务端直接按 mono 处理。
"""

from __future__ import annotations

import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
VOICE_C = (
    PROJECT_ROOT.parent / "yuanma" / "AI-Pet-Badge-main"
    / "firmware" / "ai_pet_badge" / "main" / "voice_client.c"
)


def test_uplink_is_mono_and_single_frame() -> None:
    src = VOICE_C.read_text(encoding="utf-8")
    assert re.search(r"#define\s+UPLINK_CHANNELS\s+1\b", src)
    assert "downmix_capture_to_mono" in src
    assert "stream_send_pcm(s_mic_buf, UPLINK_CHUNK_BYTES, false)" in src
    assert "stream_send_pcm(s_mic_buf, CHUNK_BYTES" not in src
    assert "MIC_SAMPLE_RATE, UPLINK_CHANNELS, MIC_BITS" in src
    assert "(left + right) / 2" in src


def test_uplink_timeout_is_bounded_but_not_200ms() -> None:
    src = VOICE_C.read_text(encoding="utf-8")
    m = re.search(r"#define\s+STREAM_TX_TIMEOUT_MS\s+(\d+)", src)
    assert m
    assert 1000 <= int(m.group(1)) <= 3000