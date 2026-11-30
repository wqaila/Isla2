"""对话历史的设备级持久化（最小切片）。

## 解决什么问题

zjy13 的 ``ConversationSession`` 挂在连接上：**连接一断、服务一重启，多轮上下文就没了**。
板子重连后问「你还记得我刚才说的吗」，只能得到「我们刚开始聊」——
这正是 2026-11-30 复盘里被标为「阶段二前置」的缺口。

本模块只做一件事：把「每台设备最近 N 轮对话」存进 SQLite，
重连时按 ``device_id`` 恢复。**不是长期记忆**（不提取事实、不做检索、不做冲突处理），
长期记忆是下一层的事；先把「重连不失忆」这条最短路径补上。

## 设计取舍

| 取舍 | 理由 |
|---|---|
| 按 ``device_id`` 存，不按 ``session_id`` | 重连换的是 session_id，设备没变 |
| 存"一问一答"对，不存 token/turn_id | 恢复只需要能拼回上下文；其余字段属指标，已在 ``turns.jsonl`` |
| 只保留最近 N 轮（默认 50） | 上下文窗口本来就按条数裁剪（20 条），存更多没意义 |
| 写失败只告警 | 持久化不能成为新的不稳定源 |
| 每次收尾整条 UPSERT | 数据量极小（每设备几十 KB），换取实现简单、无增量状态 |

## 表结构

``dialogue_history(device_key TEXT PRIMARY KEY, turns_json TEXT, updated_at REAL)``，
``PRAGMA user_version = 1`` 预留给后续迁移。
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

logger = logging.getLogger("dialogue.history")

SCHEMA_VERSION = 1
DEFAULT_MAX_TURNS = 50


class HistoryStore:
    """设备级对话历史存储（SQLite）。"""

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        max_turns: int = DEFAULT_MAX_TURNS,
        enabled: bool = True,
    ) -> None:
        self.path = Path(path)
        self.max_turns = max(1, int(max_turns))
        self.enabled = enabled
        self._ready = False
        if self.enabled:
            self._init_db()

    # ------------------------------------------------------------------

    @classmethod
    def from_env(
        cls,
        default_path: str | os.PathLike[str],
        *,
        enabled: bool | None = None,
    ) -> "HistoryStore | None":
        """按环境变量构造；关闭时返回 ``None``。

        - ``DIALOGUE_HISTORY``：``0/false/off/no`` 关闭（默认开启）
        - ``DIALOGUE_HISTORY_DB``：数据库路径（默认 ``logs/dialogue.db``）
        - ``DIALOGUE_HISTORY_MAX_TURNS``：每设备保留轮数（默认 50）
        """
        if enabled is None:
            raw = os.environ.get("DIALOGUE_HISTORY", "1").strip().lower()
            enabled = raw not in {"0", "false", "off", "no"}
        if not enabled:
            return None

        path = os.environ.get("DIALOGUE_HISTORY_DB", "").strip() or str(default_path)
        try:
            max_turns = int(os.environ.get("DIALOGUE_HISTORY_MAX_TURNS", "50"))
        except ValueError:
            max_turns = DEFAULT_MAX_TURNS
        return cls(path, max_turns=max_turns)

    # ------------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self) -> None:
        try:
            with closing(self._connect()) as conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS dialogue_history ("
                    " device_key TEXT PRIMARY KEY,"
                    " turns_json TEXT NOT NULL,"
                    " updated_at REAL NOT NULL)"
                )
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                conn.commit()
            self._ready = True
        except sqlite3.Error as exc:
            logger.warning("对话历史库初始化失败 path=%s: %s", self.path, exc)
            self._ready = False

    # ------------------------------------------------------------------

    def load(self, device_key: str) -> list[dict[str, str]]:
        """读取某设备的最近对话（损坏数据返回空列表）。"""
        if not self.enabled or not self._ready or not device_key:
            return []
        try:
            with closing(self._connect()) as conn:
                row = conn.execute(
                    "SELECT turns_json FROM dialogue_history WHERE device_key = ?",
                    (device_key,),
                ).fetchone()
        except sqlite3.Error as exc:
            logger.warning("读取对话历史失败 device=%s: %s", device_key, exc)
            return []
        if not row:
            return []
        try:
            data: Any = json.loads(row[0])
        except (TypeError, json.JSONDecodeError):
            logger.warning("对话历史 JSON 损坏，已忽略 device=%s", device_key)
            return []
        if not isinstance(data, list):
            return []
        entries: list[dict[str, str]] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            user = str(item.get("user") or "").strip()
            assistant = str(item.get("assistant") or "").strip()
            if user and assistant:
                entries.append({"user": user, "assistant": assistant})
        return entries[-self.max_turns:]

    def save(self, device_key: str, entries: list[dict[str, str]]) -> None:
        """整条覆盖写入；只保留最近 ``max_turns`` 轮。"""
        if not self.enabled or not self._ready or not device_key:
            return
        trimmed = entries[-self.max_turns:]
        try:
            payload = json.dumps(trimmed, ensure_ascii=False)
            with closing(self._connect()) as conn:
                conn.execute(
                    "INSERT INTO dialogue_history(device_key, turns_json, updated_at)"
                    " VALUES(?, ?, ?)"
                    " ON CONFLICT(device_key) DO UPDATE SET"
                    " turns_json = excluded.turns_json,"
                    " updated_at = excluded.updated_at",
                    (device_key, payload, time.time()),
                )
                conn.commit()
        except (sqlite3.Error, TypeError, ValueError) as exc:
            logger.warning("写入对话历史失败 device=%s: %s", device_key, exc)

    def clear(self, device_key: str) -> None:
        if not self.enabled or not self._ready or not device_key:
            return
        try:
            with closing(self._connect()) as conn:
                conn.execute(
                    "DELETE FROM dialogue_history WHERE device_key = ?",
                    (device_key,),
                )
                conn.commit()
        except sqlite3.Error as exc:
            logger.warning("清空对话历史失败 device=%s: %s", device_key, exc)


__all__ = ["HistoryStore", "DEFAULT_MAX_TURNS", "SCHEMA_VERSION"]
