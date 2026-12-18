"""设备令牌存储：令牌 → device_id 的映射（计划 2.4「一机一令牌」）。

## 解决什么问题

现在 ``ServerConfig.access_token`` 是**所有板子共用的一个静态串**：
任何拿到它的人都能自称任意 ``device_id``，服务端无法回答
「这台设备是谁」「怎么把丢的那台踢掉」。本模块把「令牌 → device_id」
落成一张 SQLite 表，于是：

- 握手时按令牌查出 device_id 并**覆盖客户端自称的 device_id**（见
  ``server/ws/server.py`` 的 ``_on_hello``）；
- 令牌可以按令牌或按 device_id 远程吊销，立即生效（下一轮握手即被拒）；
- 令牌**只存哈希**，数据库文件泄露也拿不到可用的令牌。

## 为什么默认关闭

真机测试正在跑，板子固件还没写 NVS 令牌（见交付说明里的已知缺口）。
因此：``ZJY13_DEVICE_TOKEN_DB`` 未设置时 :meth:`DeviceTokenStore.from_env`
返回 ``None``，``_on_hello`` 走原来的静态串逻辑，**行为与现在完全一致**。

## 用法

    $env:ZJY13_DEVICE_TOKEN_DB = "D:\\zjy13-data\\device_tokens.db"

    store = DeviceTokenStore.from_env()          # 未设置 → None
    token = store.issue("badge-001")             # 明文只在这一次返回
    store.verify(token)                          # VerifyResult(ok=True, device_id=...)
    store.revoke_device("badge-001")             # 丢设备时远程吊销

明文令牌**只在签发时返回一次**，之后无法从库里还原；``token_hint`` 只留
末 4 位供人工辨认。哈希用 SHA-256（可叠加 ``ZJY13_DEVICE_TOKEN_PEPPER``），
令牌本身是高熵随机串，不需要 bcrypt 这类慢哈希。
"""

from __future__ import annotations

import hashlib
import logging
import os
import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger("security.device_tokens")

#: 指向令牌数据库文件的环境变量；**未设置即不启用**。
ENV_DB = "ZJY13_DEVICE_TOKEN_DB"
#: 可选：哈希时混入的 pepper（换了它等于所有旧令牌失效，慎改）。
ENV_PEPPER = "ZJY13_DEVICE_TOKEN_PEPPER"

SCHEMA_VERSION = 1

#: 令牌最短长度。太短的令牌能被离线枚举（库里只有哈希，泄露后可暴力猜）。
MIN_TOKEN_LEN = 16


@dataclass(slots=True)
class TokenRecord:
    """库里的一条令牌（**不含明文**，只有末 4 位提示）。"""

    id: int
    device_id: str
    token_hint: str
    note: str
    created_at: float
    revoked_at: float | None

    @property
    def revoked(self) -> bool:
        return self.revoked_at is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "device_id": self.device_id,
            "token_hint": self.token_hint,
            "note": self.note,
            "created_at": self.created_at,
            "revoked_at": self.revoked_at,
            "revoked": self.revoked,
        }


@dataclass(slots=True)
class VerifyResult:
    """校验结果。``reason`` 是给运维看的可读原因，直接进握手错误消息。"""

    ok: bool
    device_id: str = ""
    reason: str = ""

    def __bool__(self) -> bool:  # 方便写 ``if not store.verify(token):``
        return self.ok


class DeviceTokenStore:
    """令牌 → device_id 的 SQLite 存储。"""

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        pepper: str = "",
        enabled: bool = True,
    ) -> None:
        self.path = Path(path)
        self.pepper = pepper
        self.enabled = enabled
        self._ready = False
        if self.enabled:
            self._init_db()

    # ------------------------------------------------------------------
    # 构造
    # ------------------------------------------------------------------

    @classmethod
    def from_env(cls) -> "DeviceTokenStore | None":
        """按环境变量构造；**未设置 ``ZJY13_DEVICE_TOKEN_DB`` 时返回 None**。

        返回 None 是「默认关闭」的唯一开关：调用方（``DialogueServer``）
        拿到 None 就完全不走本模块，握手逻辑保持原样。
        """
        path = os.environ.get(ENV_DB, "").strip()
        if not path:
            return None
        store = cls(path, pepper=os.environ.get(ENV_PEPPER, ""))
        if not store.ready:
            # 库建不起来时不能让服务「静默放行」，也不能直接崩：
            # 保留对象但校验一律失败（fail-closed），握手会给出可读原因。
            logger.error(
                "设备令牌库不可用 path=%s：一律拒绝握手（fail-closed）", path
            )
        else:
            logger.info("设备令牌库已启用 path=%s", path)
        return store

    @property
    def ready(self) -> bool:
        return self._ready

    # ------------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self) -> None:
        try:
            with closing(self._connect()) as conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS device_tokens (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        token_hash TEXT NOT NULL UNIQUE,
                        device_id TEXT NOT NULL,
                        token_hint TEXT NOT NULL DEFAULT '',
                        note TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL,
                        revoked_at REAL
                    );
                    CREATE INDEX IF NOT EXISTS idx_device_tokens_device
                        ON device_tokens(device_id);
                    """
                )
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                conn.commit()
            self._ready = True
        except sqlite3.Error as exc:
            logger.warning("设备令牌库初始化失败 path=%s: %s", self.path, exc)
            self._ready = False

    def _hash(self, token: str) -> str:
        """令牌 → 存库用的哈希（明文永不落盘）。"""
        material = f"{self.pepper}{token}".encode("utf-8")
        return hashlib.sha256(material).hexdigest()

    @staticmethod
    def _hint(token: str) -> str:
        return token[-4:] if len(token) >= 4 else "****"

    # ------------------------------------------------------------------
    # 签发 / 校验 / 吊销 / 列举
    # ------------------------------------------------------------------

    def issue(
        self,
        device_id: str,
        *,
        token: str | None = None,
        note: str = "",
        replace: bool = True,
    ) -> str:
        """给某设备签发令牌，返回**明文**（只此一次可见）。

        :param token: 板子 NVS 里已有的令牌；``None`` 表示随机生成。
        :param replace: 默认为真——同一设备只保留一个有效令牌，
            重新签发即吊销旧令牌。否则一台设备会攒一堆有效令牌，
            吊销时容易漏掉。
        :raises ValueError: 设备号为空、令牌太短或令牌重复。
        """
        device_id = (device_id or "").strip()
        if not device_id:
            raise ValueError("device_id 不能为空")
        if token is None:
            token = secrets.token_urlsafe(32)
        token = token.strip()
        if len(token) < MIN_TOKEN_LEN:
            raise ValueError(f"令牌长度至少 {MIN_TOKEN_LEN} 位")

        digest = self._hash(token)
        now = time.time()
        try:
            with closing(self._connect()) as conn:
                exists = conn.execute(
                    "SELECT 1 FROM device_tokens WHERE token_hash = ?", (digest,)
                ).fetchone()
                if exists:
                    raise ValueError("该令牌已存在，不能重复签发")
                if replace:
                    conn.execute(
                        "UPDATE device_tokens SET revoked_at = ?"
                        " WHERE device_id = ? AND revoked_at IS NULL",
                        (now, device_id),
                    )
                conn.execute(
                    "INSERT INTO device_tokens(token_hash, device_id, token_hint,"
                    " note, created_at) VALUES(?,?,?,?,?)",
                    (digest, device_id, self._hint(token), note[:200], now),
                )
                conn.commit()
        except sqlite3.Error as exc:
            logger.warning("签发令牌失败 device=%s: %s", device_id, exc)
            raise
        logger.info("已签发设备令牌 device=%s hint=%s", device_id, self._hint(token))
        return token

    def verify(self, token: str) -> VerifyResult:
        """校验令牌并返回它绑定的 device_id。

        失败原因分三类，方便握手直接回可读消息：
        ``缺少令牌`` / ``令牌不存在`` / ``令牌已吊销`` / ``令牌库不可用``。
        """
        if not self._ready:
            return VerifyResult(False, reason="令牌库不可用")
        token = (token or "").strip()
        if not token:
            return VerifyResult(False, reason="缺少令牌")
        digest = self._hash(token)
        try:
            with closing(self._connect()) as conn:
                row = conn.execute(
                    "SELECT device_id, revoked_at FROM device_tokens"
                    " WHERE token_hash = ?",
                    (digest,),
                ).fetchone()
        except sqlite3.Error as exc:
            logger.warning("校验令牌失败: %s", exc)
            return VerifyResult(False, reason="令牌库不可用")
        if row is None:
            return VerifyResult(False, reason="令牌不存在")
        if row["revoked_at"] is not None:
            return VerifyResult(False, reason="令牌已吊销")
        return VerifyResult(True, device_id=str(row["device_id"]))

    def revoke(self, token: str) -> bool:
        """按令牌吊销。返回是否真的吊销了一条有效令牌。"""
        if not self._ready:
            return False
        token = (token or "").strip()
        if not token:
            return False
        digest = self._hash(token)
        try:
            with closing(self._connect()) as conn:
                cur = conn.execute(
                    "UPDATE device_tokens SET revoked_at = ?"
                    " WHERE token_hash = ? AND revoked_at IS NULL",
                    (time.time(), digest),
                )
                conn.commit()
                return cur.rowcount > 0
        except sqlite3.Error as exc:
            logger.warning("吊销令牌失败: %s", exc)
            return False

    def revoke_device(self, device_id: str) -> int:
        """按 device_id 吊销该设备全部有效令牌，返回吊销条数。

        设备丢失/转手时用这个：不需要知道令牌明文。
        """
        if not self._ready:
            return 0
        device_id = (device_id or "").strip()
        if not device_id:
            return 0
        try:
            with closing(self._connect()) as conn:
                cur = conn.execute(
                    "UPDATE device_tokens SET revoked_at = ?"
                    " WHERE device_id = ? AND revoked_at IS NULL",
                    (time.time(), device_id),
                )
                conn.commit()
                count = int(cur.rowcount)
        except sqlite3.Error as exc:
            logger.warning("吊销设备令牌失败 device=%s: %s", device_id, exc)
            return 0
        if count:
            logger.info("已吊销设备令牌 device=%s 条数=%d", device_id, count)
        return count

    def list_tokens(
        self,
        device_id: str | None = None,
        *,
        include_revoked: bool = True,
    ) -> list[TokenRecord]:
        """列举令牌（**永不返回明文**，只有末 4 位提示）。"""
        if not self._ready:
            return []
        sql = "SELECT * FROM device_tokens WHERE 1=1"
        args: list[Any] = []
        if device_id:
            sql += " AND device_id = ?"
            args.append(device_id)
        if not include_revoked:
            sql += " AND revoked_at IS NULL"
        sql += " ORDER BY id"
        try:
            with closing(self._connect()) as conn:
                rows = conn.execute(sql, args).fetchall()
        except sqlite3.Error as exc:
            logger.warning("列举令牌失败: %s", exc)
            return []
        return [
            TokenRecord(
                id=int(r["id"]),
                device_id=str(r["device_id"]),
                token_hint=str(r["token_hint"]),
                note=str(r["note"]),
                created_at=float(r["created_at"]),
                revoked_at=(
                    float(r["revoked_at"]) if r["revoked_at"] is not None else None
                ),
            )
            for r in rows
        ]

    def device_of(self, token: str) -> str:
        """便捷方法：校验通过返回 device_id，否则返回空串。"""
        return self.verify(token).device_id


__all__ = [
    "DeviceTokenStore",
    "TokenRecord",
    "VerifyResult",
    "ENV_DB",
    "ENV_PEPPER",
    "MIN_TOKEN_LEN",
]
