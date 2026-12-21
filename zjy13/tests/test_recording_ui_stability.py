"""录音状态锁存、录音期动画暂停与单次状态栏重绘的回归测试（2026-12-18）。

背景：
- 录音中断线时，断线回调以前会把状态立刻切成 CONNECTING，
  屏幕在“在听你说”和“语音连接中”之间短暂闪一下；
- 录音期间动画任务持续交换整屏图像，在 QSPI 无 TE 的屏幕上
  会放大条纹/错位，但完全不刷新又看不到“在听你说”；
- 仪表盘刷新线程读取语音状态/音量时曾游离在 state_mux 之外；
- 构建时自动连接地址必须固定为当前联调服务端 192.168.43.164:8765。

本文件锁住这些约束，避免被改回去。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BADGE_ROOT = PROJECT_ROOT.parent / "yuanma" / "AI-Pet-Badge-main"
MAIN_C = BADGE_ROOT / "firmware" / "ai_pet_badge" / "main" / "main.c"
VOICE_C = BADGE_ROOT / "firmware" / "ai_pet_badge" / "main" / "voice_client.c"
DASHBOARD_C = BADGE_ROOT / "firmware" / "ai_pet_badge" / "main" / "badge_dashboard.c"
CONFIGURE_PY = BADGE_ROOT / "tools" / "configure_badge_network.py"
WIFI_HEADER = BADGE_ROOT / "firmware" / "ai_pet_badge" / "main" / "wifi_config.h"


def _read(path: Path) -> str:
    if not path.is_file():
        pytest.skip(f"文件不在预期位置: {path}")
    return path.read_text(encoding="utf-8", errors="replace")


def _fn_body(src: str, signature: str, size: int = 5000) -> str:
    match = re.search(signature + r"\s*\n?\s*\{", src)
    assert match, f"找不到函数: {signature}"
    start = match.start()
    brace = src.index("{", start)
    depth = 0
    for i in range(brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[start:i + 1]
    pytest.fail(f"函数未闭合: {signature}")


def test_disconnect_keeps_recording_ui_latched_until_record_task_exits() -> None:
    """断线回调必须保留录音提示，且由录音任务退出时再收口。"""
    src = _read(VOICE_C)
    body = _fn_body(src, r"static void ws_event\(void \*arg, esp_event_base_t base, int32_t id, void \*data\)", 9000)
    disc_start = body.index("WEBSOCKET_EVENT_DISCONNECTED")
    disc = body[disc_start:disc_start + 2600]
    assert "state_apply(ST_CONNECTING, recording_was_active)" in disc, (
        "断线回调没有把录音提示锁存到 CONNECTING 状态"
    )
    assert "s_recording_ui_active = false" not in disc, (
        "断线回调不能再直接清掉录音提示"
    )

    record_body = _fn_body(src, r"static void recording_end_state\(void\)", 1600)
    assert "ST_CONNECTING" in record_body and "badge_dashboard_voice(1)" in record_body, (
        "录音任务退出时没有把断线后的状态收口为“语音连接中”"
    )
    assert "state_transition_from(ST_RECORDING, done_state, false)" in record_body
    assert "state_transition_from(ST_CONNECTING, ST_CONNECTING, false)" in record_body
    assert "s_connected ? ST_IDLE : ST_CONNECTING" in record_body


def test_voice_state_reads_are_locked() -> None:
    """语音状态读取必须走统一的临界区快照。"""
    src = _read(VOICE_C)
    assert "static portMUX_TYPE s_state_mux" in src
    assert "portENTER_CRITICAL(&s_state_mux)" in src
    now_body = _fn_body(src, r"bool voice_recording_now\(void\)", 500)
    assert "portENTER_CRITICAL(&s_state_mux)" in now_body
    assert "portEXIT_CRITICAL(&s_state_mux)" in now_body
    ui_body = _fn_body(src, r"static void ui_sync\(void\)", 900)
    assert "portENTER_CRITICAL(&s_state_mux)" in ui_body
    assert "recording_ui" in ui_body


def test_dashboard_reads_voice_state_under_state_mutex() -> None:
    """dashboard 的 voice_state/volume 快照必须在 state_mux 内读取。"""
    src = _read(DASHBOARD_C)
    body = _fn_body(src, r"static void refresh\(lv_timer_t \*timer\)", 2600)
    exit_pos = body.index("portEXIT_CRITICAL(&state_mux);")
    head = body[:exit_pos]
    assert "int voice_state = state.voice_state;" in head
    assert "int volume = state.volume;" in head
    assert "state.voice_state" not in body[exit_pos:]
    assert "state.volume" not in body[exit_pos:]


def test_animation_pauses_during_recording_and_redraws_dashboard_once() -> None:
    """录音期间停止循环整屏交换，只在进入录音时刷新并重绘一帧。"""
    main_src = _read(MAIN_C)
    body = _fn_body(main_src, r"static void animation_task\(void \*arg\)", 3500)
    assert "voice_recording_now()" in body
    assert "voice_was_recording" in body
    assert "badge_dashboard_refresh_now();" in body
    # 进入录音分支里只能出现一次 present，且 continue 防止继续动画交换
    rec_start = body.index("if (voice_recording_now())")
    rec_end = body.index("if (voice_was_recording)", rec_start)
    rec_branch = body[rec_start:rec_end]
    assert rec_branch.count("badge_scene_present(") == 1
    assert "continue;" in rec_branch
    # 保持上一帧姿态，不能用 0 参数把角色瞬移回默认位置
    assert "scene_dx" in rec_branch and "scene_lean" in rec_branch

    dashboard_src = _read(DASHBOARD_C)
    assert "void badge_dashboard_refresh_now(void)" in dashboard_src
    assert "bsp_display_lock(-1);" in _fn_body(
        dashboard_src, r"void badge_dashboard_refresh_now\(void\)", 500
    )


def test_build_time_autoconnect_is_pinned_to_current_server() -> None:
    """构建时默认自动连接地址固定为当前 192.168.43.164:8765。"""
    src = _read(CONFIGURE_PY)
    host = re.search(r"DEFAULT_VOICE_HOST\s*=\s*'([^']+)'", src)
    port = re.search(r"DEFAULT_VOICE_PORT\s*=\s*'([^']+)'", src)
    assert host and host.group(1) == "192.168.43.164"
    assert port and port.group(1) == "8765"
    header = _read(WIFI_HEADER)
    assert '#define BADGE_VOICE_AUTOCONNECT_HOST "192.168.43.164"' in header
    assert "#define BADGE_VOICE_AUTOCONNECT_PORT 8765" in header


def test_build_scripts_use_matching_esp_idf_5_5_5() -> None:
    """仓库构建/烧录脚本默认指向 ESP-IDF 5.5.5，而不是旧的 5.5.3。"""
    enter = _read(BADGE_ROOT / "tools" / "Enter-Idf.ps1")
    assert "esp-idf-5.5.5" in enter
    assert "5.5.3" not in enter
    flash = _read(BADGE_ROOT / "tools" / "Flash-Badge.ps1")
    assert "C:\\Espressif" not in flash
