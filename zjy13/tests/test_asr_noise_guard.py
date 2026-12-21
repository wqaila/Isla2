"""ASR 退化幻觉过滤与板端发送超时修复的回归测试（2026-12-18）。"""

from __future__ import annotations

import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
VOICE_C = (
    PROJECT_ROOT.parent / "yuanma" / "AI-Pet-Badge-main"
    / "firmware" / "ai_pet_badge" / "main" / "voice_client.c"
)
SERVER_PY = PROJECT_ROOT / "server" / "ws" / "server.py"


def test_noise_degenerate_transcript_is_dropped() -> None:
    from asr.engine import sanitize_transcript

    assert sanitize_transcript("对对对对对") == ""
    assert sanitize_transcript("嗯嗯嗯嗯嗯") == ""
    assert sanitize_transcript("对对对对对。") == ""
    assert sanitize_transcript("嗯的好的的好的") == ""
    assert sanitize_transcript("欢迎大家来体验达摩院推出的语音识别模型") == "欢迎大家来体验达摩院推出的语音识别模型"
    assert sanitize_transcript("哈哈哈") == "哈哈哈"
    assert sanitize_transcript("") == ""


def test_ws_server_filters_transcript_before_llm() -> None:
    src = SERVER_PY.read_text(encoding="utf-8")
    idx = src.index("def _start_turn_pipeline")
    filter_idx = src.index("sanitize_transcript(text)", idx)
    llm_idx = src.index("# ---- LLM ----", idx)
    assert filter_idx < llm_idx, "ASR 结果未在进入 LLM 前过滤退化幻觉"


def test_stream_tx_timeout_tolerates_wifi_write_stall() -> None:
    src = VOICE_C.read_text(encoding="utf-8")
    match = re.search(r"#define\s+STREAM_TX_TIMEOUT_MS\s+(\d+)", src)
    assert match, "缺少 STREAM_TX_TIMEOUT_MS"
    timeout = int(match.group(1))
    assert 1000 <= timeout <= 3000, (
        f"发送超时 {timeout}ms 过短会触发 poll_write select 超时并断线；"
        "过长会阻塞录音采集"
    )