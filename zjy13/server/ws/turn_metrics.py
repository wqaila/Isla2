"""每轮对话的落盘指标（JSONL）。

## 为什么需要

2026-11-29 复盘「真机连续多轮」时发现：整条链路每轮的阶段耗时、下发帧数、
收尾原因**只存在于内存快照与滚动控制台日志里**，服务一停就什么都没有。
于是「3 轮下发音频、2 次看门狗、0 次正常收尾」这种结论只能靠人肉数日志行，
既无法回归，也无法作为「稳定性基线」的判定依据。

本模块把一轮对话拆成两条记录写进同一个 JSONL：

- ``phase="start"``：收到 ``recording_start``、分配 turn_id 时写一条。
  它的作用是**让「有开始没有结束」的轮次可被发现** —— 这正是
  「卡在正在回应」最直接的机器可读证据。
- ``phase="end"``：``_finish_turn`` 收尾时写一条，带 ``reason`` 与全部指标。
- ``phase="event"``：异常/迟到事件（如看门狗触发后很久才到的
  ``playback_done``），带 ``event`` 与 ``age_ms``。

## 为什么是 JSONL 而不是 SQLite

这一步的目标是「先能判定」，不是「建库」。JSONL 追加写、无 schema、
崩溃时最多丢最后一行，且可以直接被压测脚本读取做汇总。
阶段二引入会话/记忆落库时，这些字段可以原样搬进表，不需要重设计。

## 失败不影响业务

写盘失败（磁盘满、权限、路径不存在）只打一条 warning，绝不向上抛：
稳定性工具本身不能成为新的不稳定源。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("ws.metrics")

#: 判定「这一轮正常收尾」的唯一原因。
#: 其它原因（playback_timeout / tts_failed / llm_failed / empty_reply …）
#: 一律算失败轮，压测脚本据此算收尾率。
OK_REASONS = frozenset({"playback_done"})

DEFAULT_MAX_BYTES = 8 * 1024 * 1024
DEFAULT_KEEP = 5


@dataclass(slots=True)
class _OpenTurn:
    """一轮的开始时刻与迟到事件累计（仅内存，随 end 写出后丢弃）。"""

    started_mono: float
    started_wall: float
    late_events: list[dict[str, Any]] = field(default_factory=list)


class TurnMetrics:
    """把每轮对话写成 JSONL。

    典型用法（服务端内部）::

        metrics.begin(client, turn_id)
        ...
        metrics.end(client, reason="playback_done", sample_rate=24000)
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        keep: int = DEFAULT_KEEP,
        enabled: bool = True,
    ) -> None:
        self.path = Path(path)
        self.max_bytes = max(0, int(max_bytes))
        self.keep = max(1, int(keep))
        self.enabled = enabled
        self._lock = threading.Lock()
        self._open: dict[str, _OpenTurn] = {}

    # ------------------------------------------------------------------
    # 构造
    # ------------------------------------------------------------------

    @classmethod
    def from_env(
        cls,
        default_path: str | os.PathLike[str],
        *,
        enabled: bool | None = None,
    ) -> "TurnMetrics | None":
        """按环境变量构造；显式关闭时返回 ``None``。

        - ``TURN_METRICS``：``0/false/off/no`` 关闭（默认开启）
        - ``TURN_METRICS_PATH``：输出路径（默认 ``logs/turns.jsonl``）
        - ``TURN_METRICS_MAX_MB``：单文件上限（默认 8）
        """
        if enabled is None:
            raw = os.environ.get("TURN_METRICS", "1").strip().lower()
            enabled = raw not in {"0", "false", "off", "no"}
        if not enabled:
            return None

        path = os.environ.get("TURN_METRICS_PATH", "").strip() or str(default_path)
        try:
            max_mb = float(os.environ.get("TURN_METRICS_MAX_MB", "8"))
        except ValueError:
            max_mb = 8.0
        return cls(path, max_bytes=int(max(0.0, max_mb) * 1024 * 1024))

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------

    def _write(self, record: dict[str, Any]) -> None:
        if not self.enabled:
            return
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._rotate_if_needed()
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(line)
                    fh.write("\n")
            except OSError as exc:  # 磁盘/权限问题不打断对话
                logger.warning("写轮次指标失败 path=%s: %s", self.path, exc)

    def _rotate_if_needed(self) -> None:
        if self.max_bytes <= 0:
            return
        try:
            size = self.path.stat().st_size
        except FileNotFoundError:
            return
        if size < self.max_bytes:
            return
        for index in range(self.keep - 1, 0, -1):
            src = self.path.with_name(f"{self.path.name}.{index}")
            dst = self.path.with_name(f"{self.path.name}.{index + 1}")
            if src.exists():
                os.replace(src, dst)
        os.replace(self.path, self.path.with_name(f"{self.path.name}.1"))

    # ------------------------------------------------------------------
    # 对外 API
    # ------------------------------------------------------------------

    def begin(self, client: Any, turn_id: str) -> None:
        """记录一轮开始。"""
        now_mono = time.perf_counter()
        self._open[turn_id] = _OpenTurn(
            started_mono=now_mono, started_wall=time.time()
        )
        self._write(
            {
                "ts": _iso(time.time()),
                "epoch_ms": int(time.time() * 1000),
                "phase": "start",
                "session_id": _attr(client, "session_id"),
                "device_id": _attr(client, "device_id"),
                "peer": _attr(client, "peer_str"),
                "turn_id": turn_id,
                "turn_index": _attr(client, "turn_counter"),
                "state": _state(client),
            }
        )

    def late(
        self,
        client: Any,
        turn_id: str,
        *,
        event: str,
        age_ms: float | None = None,
        reason: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        """记录一个迟到/异常事件。

        典型场景：看门狗已经把本轮判为 ``playback_timeout``，
        几十秒后板子的 ``playback_done`` 才到。此前只打一行 info，
        无法回答「板子到底播完了没有、晚了多久」。
        """
        record = {
            "ts": _iso(time.time()),
            "epoch_ms": int(time.time() * 1000),
            "phase": "event",
            "event": event,
            "session_id": _attr(client, "session_id"),
            "device_id": _attr(client, "device_id"),
            "peer": _attr(client, "peer_str"),
            "turn_id": turn_id,
            "age_ms": round(age_ms, 1) if age_ms is not None else None,
            "previous_reason": reason,
            "state": _state(client),
        }
        if payload:
            record["payload"] = payload

        opened = self._open.get(turn_id)
        if opened is not None:
            opened.late_events.append(
                {"event": event, "age_ms": record["age_ms"]}
            )
        self._write(record)

    def end(
        self,
        client: Any,
        *,
        reason: str,
        sample_rate: int | None = None,
    ) -> dict[str, Any] | None:
        """记录一轮收尾，返回写出的记录（关闭时返回 ``None``）。"""
        turn_id = _attr(client, "turn_id") or ""
        now_wall = time.time()
        opened = self._open.pop(turn_id, None)

        sent_bytes = int(_attr(client, "sent_bytes") or 0)
        rate = int(sample_rate or 0) or 24000
        duration_s = sent_bytes / float(rate * 2) if sent_bytes else 0.0
        timings = dict(_attr(client, "timings") or {})

        end_mono = time.perf_counter()
        turn_ms = None
        started_at = _attr(client, "turn_started_at")
        if isinstance(started_at, (int, float)):
            turn_ms = (end_mono - float(started_at)) * 1000.0
        elif opened is not None:
            turn_ms = (end_mono - opened.started_mono) * 1000.0

        record: dict[str, Any] = {
            "ts": _iso(now_wall),
            "epoch_ms": int(now_wall * 1000),
            "phase": "end",
            "session_id": _attr(client, "session_id"),
            "device_id": _attr(client, "device_id"),
            "peer": _attr(client, "peer_str"),
            "turn_id": turn_id,
            "turn_index": _attr(client, "turn_counter"),
            "reason": reason,
            "ok": reason in OK_REASONS,
            "state": _state(client),
            "turn_ms": round(turn_ms, 1) if turn_ms is not None else None,
            "timings": {k: _round(v) for k, v in timings.items()},
            "audio": {
                "sample_rate": rate,
                "sent_frames": int(_attr(client, "sent_frames") or 0),
                "sent_bytes": sent_bytes,
                "duration_s": round(duration_s, 3),
                "end_marker_sent": bool(_attr(client, "end_marker_sent")),
                "filler_session_open": bool(_attr(client, "filler_session_open")),
            },
            "asr_text": str(_attr(client, "last_asr_text") or ""),
            "asr_chars": len(str(_attr(client, "last_asr_text") or "")),
            "reply": str(_attr(client, "last_reply_text") or ""),
            "reply_chars": len(str(_attr(client, "last_reply_text") or "")),
            # 本轮 token 用量（DeepSeek/OpenAI 口径）：每轮成本可逐行核算
            "usage": dict(_attr(client, "last_usage") or {}),
            "errors_recent": list(_attr(client, "recent_errors") or [])[-3:],
            "late_events": opened.late_events if opened else [],
        }
        self._write(record)
        return record

    # ------------------------------------------------------------------

    @property
    def open_turn_ids(self) -> list[str]:
        """尚未收尾的轮次（用于诊断「有开始无结束」）。"""
        return list(self._open)


# ----------------------------------------------------------------------


def _attr(client: Any, name: str) -> Any:
    return getattr(client, name, None)


def _state(client: Any) -> str | None:
    state = getattr(client, "state", None)
    value = getattr(state, "state", None)
    return getattr(value, "value", None)


def _round(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 1)
    return value


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch))


__all__ = ["TurnMetrics", "OK_REASONS"]
