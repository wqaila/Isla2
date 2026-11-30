"""真机串口驱动（tools/board_soak.py）的判定逻辑回归锁。

真串口与真板子无法进 CI，所以这里只锁两件**纯逻辑**：

1. ``turns.jsonl`` 的解析：只认 ``phase=end``，坏行不能把整份记录带崩；
2. 汇总判定：收尾率、看门狗、悬挂轮、``asr_empty`` 的分桶与阈值。

串口/扬声器/HTTP 部分仍由真机首跑覆盖（见 docs/SOAK_BASELINE.md 5.1）。
"""

from __future__ import annotations

import json
from pathlib import Path

from tools.board_soak import BoardRound, build_parser, read_end_records, summarize


def _args(**over):
    argv: list[str] = []
    for key, value in over.items():
        argv += [f"--{key.replace('_', '-')}", str(value)]
    return build_parser().parse_args(argv)


# ----------------------------------------------------------------------
# 1. turns.jsonl 解析
# ----------------------------------------------------------------------


def test_read_end_records_filters_and_survives_bad_lines(tmp_path: Path) -> None:
    path = tmp_path / "turns.jsonl"
    path.write_text(
        "\n".join([
            json.dumps({"phase": "start", "turn_id": "t1"}),
            json.dumps({"phase": "end", "turn_id": "t1", "reason": "playback_done"}),
            "{not json",
            "",
            json.dumps({"phase": "event", "event": "late_playback_done"}),
            json.dumps({"phase": "end", "turn_id": "t2", "reason": "playback_timeout"}),
        ]),
        encoding="utf-8",
    )
    records = read_end_records(path)
    assert [r["turn_id"] for r in records] == ["t1", "t2"]
    assert all(r["phase"] == "end" for r in records)


def test_read_end_records_missing_file(tmp_path: Path) -> None:
    assert read_end_records(tmp_path / "nope.jsonl") == []


# ----------------------------------------------------------------------
# 2. 汇总判定
# ----------------------------------------------------------------------


def _round(index: int, reason: str | None, *, ok: bool | None = None,
           empty: bool = False, turn_ms: float = 16000.0) -> BoardRound:
    r = BoardRound(index=index, record_s=3.5, reason=reason, turn_ms=turn_ms)
    r.ok = (reason == "playback_done") if ok is None else ok
    r.empty = empty
    r.audio_s = 10.0 if r.ok else 0.0
    return r


def test_summary_passes_on_clean_board_run() -> None:
    rounds = [_round(i, "playback_done") for i in range(1, 6)]
    summary = summarize(rounds, _args())
    assert summary["passed"] is True
    assert summary["close_rate"] == 1.0
    assert summary["failures"] == []


def test_summary_fails_on_watchdog_and_hanging() -> None:
    rounds = [_round(1, "playback_done")]
    rounds.append(_round(2, "playback_timeout"))
    rounds.append(_round(3, None))  # 到超时都没有 end 记录
    summary = summarize(rounds, _args())
    assert summary["passed"] is False
    assert summary["watchdogs"] == [2]
    assert summary["hanging"] == [3]
    assert any("看门狗" in f for f in summary["failures"])
    assert any("悬挂" in f for f in summary["failures"])


def test_summary_excludes_asr_empty_from_close_rate() -> None:
    rounds = [_round(1, "playback_done"), _round(2, "asr_empty", empty=True)]
    summary = summarize(rounds, _args(rounds="2", min_spoken_ratio="0.4"))
    assert summary["spoken_rounds"] == 1
    assert summary["asr_empty"] == [2]
    assert summary["close_rate"] == 1.0
    assert summary["passed"] is True


def test_summary_fails_when_too_few_spoken_rounds() -> None:
    rounds = [_round(1, "playback_done"), _round(2, "asr_empty", empty=True)]
    summary = summarize(rounds, _args(rounds="2"))  # min_spoken_ratio 默认 0.8
    assert summary["passed"] is False
    assert any("有效语音轮" in f for f in summary["failures"])
