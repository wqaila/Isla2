"""连续多轮基线（soak）的判定逻辑与端到端自检。

这里锁两件事：

1. **判定算法本身**：序号完整性（跳变/重复/回退/轮次错位）与阈值判定，
   错了会让基线给出错误结论，比没有基线更危险。
2. **工具链端到端**：用替身 LLM/TTS 起一个真实的 ``DialogueServer``，
   让 ``tools.soak_device`` 通过真实 WebSocket 跑 3 轮，验证
   每轮 JSONL、汇总 JSON、退出码与服务端 ``turns.jsonl`` 都对得上。

真机跑的是同一条命令，只是把替身换成 DeepSeek + CosyVoice3 与真实板子。
"""

from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path

import pytest

from server.dialogue.character import CharacterCard
from server.protocol import AudioFrame, BinaryType
from server.tts import TTSConfig
from server.ws.server import DialogueServer, ServerConfig
from server.ws.turn_metrics import TurnMetrics
from tools import soak_device
from tools.soak_device import RoundResult, SeqStats, summarize

CHAR_DIR = Path(__file__).resolve().parent.parent / "server" / "characters"
WAV = Path(__file__).resolve().parent / "audio" / "asr_example.wav"


# ----------------------------------------------------------------------
# 1. 序号完整性
# ----------------------------------------------------------------------


def _frame(seq: int, turn_short: int = 0xABCD, payload: bytes = b"\x00\x01") -> AudioFrame:
    return AudioFrame(
        msg_type=BinaryType.AUDIO_DOWN,
        seq=seq,
        turn_id_short=turn_short,
        payload=payload,
    )


def test_seq_contiguous_has_no_errors() -> None:
    stats = SeqStats()
    for seq in (0, 1, 2, 3):
        stats.add(_frame(seq), 0xABCD)
    assert stats.frames == 4
    assert stats.errors == 0
    assert stats.first_seq == 0 and stats.last_seq == 3


def test_seq_gap_and_duplicate_are_detected() -> None:
    stats = SeqStats()
    for seq in (0, 1, 4, 4, 5):
        stats.add(_frame(seq), 0xABCD)
    assert stats.gaps == 1        # 1 -> 4
    assert stats.duplicates == 1  # 4 -> 4
    assert stats.errors == 2
    assert any("跳变" in d for d in stats.details)


def test_seq_backwards_and_wrap() -> None:
    stats = SeqStats()
    for seq in (0, 1, 0):         # 回退
        stats.add(_frame(seq), 0xABCD)
    assert stats.backwards == 1

    wrapped = SeqStats()
    for seq in (65534, 65535, 0, 1):  # uint16 回绕，属于正常
        wrapped.add(_frame(seq), 0xABCD)
    assert wrapped.errors == 0


def test_seq_turn_mismatch_is_detected() -> None:
    stats = SeqStats()
    stats.add(_frame(0, 0x1111), 0x2222)
    assert stats.turn_mismatch == 1
    assert any("轮次错位" in d for d in stats.details)


def test_end_marker_does_not_count_as_audio() -> None:
    stats = SeqStats()
    stats.add(_frame(9, payload=b""), 0xABCD)
    assert stats.frames == 0
    assert stats.errors == 0


# ----------------------------------------------------------------------
# 2. 阈值判定
# ----------------------------------------------------------------------


def _args(**over):
    argv = ["--rounds", "10"]
    for key, value in over.items():
        argv += [f"--{key.replace('_', '-')}", str(value)]
    return soak_device.build_parser().parse_args(argv)


def test_summary_passes_on_clean_rounds() -> None:
    results = []
    for i in range(1, 6):
        r = RoundResult(index=i, close_reason="playback_done", ok=True)
        r.first_audio_ms = 1500.0
        r.e2e_ms = 8000.0
        results.append(r)
    summary = summarize(results, _args())
    assert summary["passed"] is True
    assert summary["close_rate"] == 1.0
    assert summary["e2e_ms"]["p50"] == 8000.0


def test_summary_fails_on_watchdog_and_gap() -> None:
    results = []
    for i in range(1, 5):
        r = RoundResult(index=i, close_reason="playback_done", ok=True)
        r.first_audio_ms = 1500.0
        r.e2e_ms = 8000.0
        results.append(r)
    bad = RoundResult(index=5, close_reason="playback_timeout", ok=False)
    bad.seq.gaps = 2
    results.append(bad)

    summary = summarize(results, _args())
    assert summary["passed"] is False
    assert summary["watchdogs"] == 1
    assert summary["seq_errors"] == 2
    assert any("看门狗" in f for f in summary["failures"])
    assert any("序号错误" in f for f in summary["failures"])


def test_summary_treats_interrupts_as_separate_bucket() -> None:
    normal = RoundResult(index=1, close_reason="playback_done", ok=True)
    interrupted = RoundResult(index=2, kind="interrupt", close_reason="turn_cancelled",
                              cancelled=True)
    summary = summarize([normal, interrupted], _args())
    assert summary["normal_rounds"] == 1
    assert summary["interrupt_rounds"] == 1
    assert summary["close_rate"] == 1.0  # 打断不拉低收尾率


# ----------------------------------------------------------------------
# 3. 端到端：真实 WebSocket + 替身引擎
# ----------------------------------------------------------------------


class FakeLLM:
    async def chat(self, messages, *, turn_id=None, on_delta=None, **kw):
        class _Result:
            text = "舰长好呀，今天也要元气满满哦"
            first_token_ms = 10.0
            total_ms = 20.0
            finish_reason = "stop"

        if on_delta:
            on_delta(_Result.text)
        return _Result()


class FakeTTS:
    def __init__(self, duration_s: float = 0.4) -> None:
        self.config = TTSConfig()
        self.duration_s = duration_s
        self.last_stream_sample_rate = 24000

    async def synthesize_stream(self, text, *, voice_id=None, speed=1.0, **kw):
        chunk = int(24000 * 2 * self.duration_s / 2)
        for _ in range(2):
            yield b"\x00" * chunk


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _wait_ready(url: str, timeout: float = 8.0) -> None:
    import websockets

    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        try:
            ws = await websockets.connect(url, open_timeout=1)
            await ws.close()
            return
        except Exception:  # noqa: BLE001
            if asyncio.get_running_loop().time() >= deadline:
                raise
            await asyncio.sleep(0.1)


def test_soak_e2e_three_rounds(tmp_path: Path) -> None:
    card = CharacterCard.from_file(CHAR_DIR / "elysia.yaml")
    turns_path = tmp_path / "turns.jsonl"
    port = _free_port()
    server = DialogueServer(
        ServerConfig(port=port),
        llm_client=FakeLLM(),
        tts_client=FakeTTS(),
        card=card,
        metrics=TurnMetrics(turns_path),
    )
    server.asr = object()
    server._transcribe_bytes = lambda wav: "你好呀"  # noqa: SLF001

    async def scenario() -> tuple[int, dict, list[dict]]:
        task = asyncio.create_task(server.serve())
        url = f"ws://127.0.0.1:{port}"
        try:
            await _wait_ready(url)
            args = soak_device.build_parser().parse_args([
                "--url", url,
                "--rounds", "3",
                "--interval", "0",
                "--jsonl", str(tmp_path / "rounds.jsonl"),
                "--require-close-rate", "0.9",
            ])
            code = await soak_device.run(args)
        finally:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

        summary = json.loads(
            (tmp_path / "rounds_summary.json").read_text(encoding="utf-8")
        )
        rounds = [
            json.loads(line)
            for line in (tmp_path / "rounds.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        return code, summary, rounds

    code, summary, rounds = asyncio.run(scenario())

    assert WAV.is_file(), "缺少测试音频，端到端用例无法运行"
    assert code == 0, f"基线未通过: {summary['failures']}"
    assert summary["passed"] is True
    assert summary["rounds"] == 3
    assert summary["close_rate"] == 1.0
    assert summary["seq_errors"] == 0
    assert all(r["close_reason"] == "playback_done" for r in rounds)
    assert all(r["seq"]["frames"] > 0 for r in rounds)

    # 服务端侧也必须有 3 条 end 记录，且被判为 ok
    ends = [
        json.loads(line)
        for line in turns_path.read_text(encoding="utf-8").splitlines()
        if json.loads(line)["phase"] == "end"
    ]
    assert len(ends) == 3
    assert all(record["ok"] for record in ends)
    assert {record["reason"] for record in ends} == {"playback_done"}


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
