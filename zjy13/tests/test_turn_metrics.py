"""每轮指标落盘（turns.jsonl）的回归锁。

背景：2026-11-29 的「真机连续多轮」复盘发现，服务端每轮指标只存在内存与
滚动控制台里，导致「3 轮下发、2 次看门狗、0 次正常收尾」只能靠人数日志。
``server/ws/turn_metrics.py`` 把这些变成机器可读记录，本文件锁住：

1. 开始/收尾成对写入，字段齐全；
2. ``ok`` 只认 ``playback_done``；
3. 迟到事件被记录，且并入该轮的 ``late_events``；
4. 写盘失败不得影响业务；
5. ``_finish_turn`` 真的会落一条 ``phase=end``。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from server.ws.server import ClientSession, DialogueServer, ServerConfig
from server.ws.states import State
from server.ws.turn_metrics import OK_REASONS, TurnMetrics


# ----------------------------------------------------------------------
# 替身
# ----------------------------------------------------------------------


class FakeWS:
    def __init__(self) -> None:
        self.sent: list[object] = []
        self.remote_address = ("127.0.0.1", 12345)

    async def send(self, data: object) -> None:
        self.sent.append(data)

    async def close(self) -> None:
        pass

    def json_messages(self) -> list[dict]:
        return [json.loads(x) for x in self.sent if isinstance(x, str)]


class _NoLLM:
    async def chat(self, *a, **kw):  # pragma: no cover - 本文件不用 LLM
        raise AssertionError("不应调用 LLM")


def _client(**kw) -> ClientSession:
    return ClientSession(ws=FakeWS(), session_id="sess-metrics", **kw)


def _read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# ----------------------------------------------------------------------
# 1. 成对写入与字段
# ----------------------------------------------------------------------


def test_begin_and_end_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "turns.jsonl"
    metrics = TurnMetrics(path)
    client = _client(device_id="ai-pet-badge", peer_str="192.168.1.2:5000")
    client.new_turn()
    client.turn_id = "sess-metrics-t1"
    client.last_asr_text = "你好呀"
    client.last_reply_text = "舰长好~"
    client.sent_frames = 60
    client.sent_bytes = 245760  # 5.12s @24k
    client.end_marker_sent = True
    client.timings = {"asr_ms": 80.0, "llm_first_ms": 500.0, "tts_first_ms": 1400.0}

    metrics.begin(client, client.turn_id)
    record = metrics.end(client, reason="playback_done", sample_rate=24000)

    lines = _read(path)
    assert [x["phase"] for x in lines] == ["start", "end"]
    assert lines[0]["turn_id"] == "sess-metrics-t1"
    assert lines[0]["device_id"] == "ai-pet-badge"

    assert record is not None
    assert record["ok"] is True
    assert record["reason"] == "playback_done"
    assert record["audio"]["sent_frames"] == 60
    assert record["audio"]["duration_s"] == 5.12
    assert record["turn_ms"] is not None and record["turn_ms"] >= 0
    assert record["asr_chars"] == 3
    assert record["reply_chars"] == 4


def test_only_playback_done_is_ok(tmp_path: Path) -> None:
    metrics = TurnMetrics(tmp_path / "t.jsonl")
    client = _client()
    client.turn_id = "t"
    for reason in ("playback_timeout", "tts_failed", "llm_failed", "empty_reply"):
        assert metrics.end(client, reason=reason)["ok"] is False
    assert metrics.end(client, reason="playback_done")["ok"] is True
    assert OK_REASONS == {"playback_done"}


# ----------------------------------------------------------------------
# 2. 迟到事件
# ----------------------------------------------------------------------


def test_late_event_is_attached_to_the_turn(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    metrics = TurnMetrics(path)
    client = _client()
    client.turn_id = "t2"
    metrics.begin(client, "t2")
    metrics.late(client, "t2", event="late_playback_done", age_ms=23000.0,
                 reason="playback_timeout")

    record = metrics.end(client, reason="playback_timeout")
    assert record is not None
    assert record["late_events"] == [
        {"event": "late_playback_done", "age_ms": 23000.0}
    ]
    events = [x for x in _read(path) if x["phase"] == "event"]
    assert events[0]["event"] == "late_playback_done"
    assert events[0]["previous_reason"] == "playback_timeout"


# ----------------------------------------------------------------------
# 3. 写盘失败不影响业务
# ----------------------------------------------------------------------


def test_write_failure_does_not_raise(tmp_path: Path) -> None:
    # 用目录路径当文件：open() 会抛 IsADirectoryError（OSError 子类）
    metrics = TurnMetrics(tmp_path)
    client = _client()
    client.turn_id = "t3"
    metrics.begin(client, "t3")          # 不得抛
    record = metrics.end(client, reason="playback_done")  # 不得抛
    assert record is not None and record["ok"] is True


# ----------------------------------------------------------------------
# 4. 轮转
# ----------------------------------------------------------------------


def test_rotation_keeps_bounded_files(tmp_path: Path) -> None:
    path = tmp_path / "turns.jsonl"
    metrics = TurnMetrics(path, max_bytes=200, keep=2)
    client = _client()
    for i in range(30):
        client.turn_id = f"t{i}"
        metrics.begin(client, client.turn_id)
        metrics.end(client, reason="playback_done")
    rotated = list(tmp_path.glob("turns.jsonl*"))
    assert len(rotated) <= 3, f"轮转文件过多: {[p.name for p in rotated]}"
    assert path.exists()


# ----------------------------------------------------------------------
# 5. _finish_turn 真的落一条 end
# ----------------------------------------------------------------------


def test_finish_turn_writes_end_record(tmp_path: Path) -> None:
    from server.dialogue.character import CharacterCard

    card = CharacterCard.from_file(
        Path(__file__).resolve().parent.parent / "server" / "characters" / "elysia.yaml"
    )
    metrics = TurnMetrics(tmp_path / "turns.jsonl")

    class _TTS:
        class config:  # noqa: N801 - 只为满足构造
            default_voice = "elysia"

        last_stream_sample_rate = 24000
        speaking_rate = 1.0

    server = DialogueServer(
        ServerConfig(),
        llm_client=_NoLLM(),
        tts_client=_TTS(),
        card=card,
        metrics=metrics,
    )
    client = _client()
    client.state.to(State.RECORDING)
    client.turn_id = "sess-metrics-t9"
    client.turn_started_at = __import__("time").perf_counter()

    asyncio.run(server._finish_turn(client, reason="playback_timeout"))

    records = [x for x in _read(tmp_path / "turns.jsonl") if x["phase"] == "end"]
    assert records and records[-1]["reason"] == "playback_timeout"
    assert records[-1]["ok"] is False
    assert records[-1]["state"] == "idle"
