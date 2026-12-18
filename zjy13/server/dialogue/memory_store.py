"""长期记忆与 Token 成本的存储层（SQLite，单文件）。

## 定位

这是阶段二「记忆 + 成本」的第一层：**能存、能查、能管、能算**。
它不负责"提取什么"（那是 ``memory_extract.py``）+ 不负责"怎么注入"
（``build_messages`` 的 ``memories`` 参数）。三层分开，方便单独测试。

## 记忆分层（对照文档的五层）

| 文档层 | 本模块的 layer | 说明 |
|---|---|---|
| 角色核心设定 | ——（不落库） | 静态，仍在角色卡 YAML 里 |
| 用户关系 | ``relationship`` | 身份、称呼、住址、家人/宠物 |
| 共同经历 | ``experience`` | 约定、承诺、一起做过的事 |
| 稳定偏好 | ``preference`` | 喜欢/讨厌/害怕/想要 |
| 当前会话 | ——（不落库） | 就是 ``dialogue_history`` 里最近 N 轮 |

所以「五层」= 2 层静态（角色卡）+ 2 层长期（本模块）+ 1 层短期（会话历史）。

## 去重、冲突与版本

- ``dedupe_key`` 是**主题键**（如 ``preference:猫``），同一设备内唯一；
- 同一主题再次出现 → 覆盖内容，并把「旧 → 新」写进 ``memory_versions``；
- 内容相同则只更新 ``updated_at``（不算冲突）；
- 删除是软删除（``status='deleted'``），保留可恢复。

## 检索

纯 Python 的混合检索（BM25 + TF-IDF + RRF），见 ``retrieval.py``：
中文按「单字 + 相邻二元组」切词，两路排序后做 RRF 融合，再用覆盖率、
层权重、置信度与时间衰减加权。记忆条数在几十到几百量级，够用且零依赖；
将来换向量检索只需替换 ``retrieval.rank``。

## 成本

``llm_usage`` 每轮一条（prompt/completion/total tokens），支持按设备/天数聚合，
可选按单价折算金额（单价缺省为 0，只统计 token）。

## 审计与彻底删除（P1-6）

- ``memory_audit`` 是**追加式**台账：软删除、彻底删除、导出都写一行
  （谁、何时、哪条、什么动作）。触发器禁止 UPDATE/DELETE，账本不可改写。
- ``purge`` 才是真正的 ``DELETE``：连软删记录与 ``memory_versions`` 一起删，
  用于「用户要求被遗忘」。它**不动 ``llm_usage``**（成本账要留痕），
  也**不动 ``memory_audit``**（删了什么必须留证据）。
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .retrieval import rank

logger = logging.getLogger("dialogue.memory")

SCHEMA_VERSION = 2
LAYERS = ("relationship", "experience", "preference", "fact")

#: 检索时各层的权重：关系与偏好比泛泛的"事实"更值得注入。
LAYER_WEIGHT = {
    "relationship": 1.15,
    "preference": 1.10,
    "experience": 1.0,
    "fact": 0.9,
}


@dataclass(slots=True)
class MemoryCandidate:
    """提取层交给存储层的一条候选记忆。"""

    layer: str
    content: str
    dedupe_key: str
    confidence: float = 0.6
    source: str = ""

    def normalized(self) -> "MemoryCandidate":
        return MemoryCandidate(
            layer=self.layer,
            content=re.sub(r"\s+", "", self.content).strip("，。！？,.!?；;"),
            dedupe_key=re.sub(r"\s+", "", self.dedupe_key).lower(),
            confidence=max(0.0, min(1.0, float(self.confidence))),
            source=self.source[:200],
        )


@dataclass(slots=True)
class MemoryRecord:
    id: int
    device_key: str
    layer: str
    content: str
    dedupe_key: str
    confidence: float
    status: str
    created_at: float
    updated_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "device_key": self.device_key,
            "layer": self.layer,
            "content": self.content,
            "dedupe_key": self.dedupe_key,
            "confidence": self.confidence,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(slots=True)
class MemoryStats:
    total: int = 0
    active: int = 0
    by_layer: dict[str, int] = field(default_factory=dict)
    superseded: int = 0
    deleted: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "active": self.active,
            "by_layer": self.by_layer,
            "superseded": self.superseded,
            "deleted": self.deleted,
        }


# ----------------------------------------------------------------------
# 文本相似度（零依赖）
# ----------------------------------------------------------------------


def bigrams(text: str) -> set[str]:
    """中文按「单字 + 相邻二元组」切分（英文/数字按词）。

    为什么同时收单字：查询常常只有一个字（"猫""妈"），
    若只存二元组，单字查询与任何记忆都不相交，检索会直接失效。
    """
    cleaned = re.sub(r"[\s，。！？、,.!?；;：:（）()\"'“”‘’]+", "", text or "")
    grams: set[str] = set()
    if not cleaned:
        return grams
    for token in re.findall(r"[a-zA-Z0-9]+|[\u4e00-\u9fff]+", cleaned):
        if re.fullmatch(r"[a-zA-Z0-9]+", token):
            grams.add(token.lower())
            continue
        for ch in token:
            grams.add(ch)
        for i in range(len(token) - 1):
            grams.add(token[i : i + 2])
    return grams


def similarity(query: str, content: str) -> float:
    """查询与记忆的重合度。

    分母取 ``min(len(q), 6)``：查一句长话时，命中 1~2 个关键词就该算相关，
    否则长查询永远达不到阈值（短查询仍按自身长度归一）。
    """
    q = bigrams(query)
    if not q:
        return 0.0
    c = bigrams(content)
    if not c:
        return 0.0
    return len(q & c) / float(min(len(q), 6))


# ----------------------------------------------------------------------
# 存储
# ----------------------------------------------------------------------


class MemoryStore:
    """设备级长期记忆 + Token 用量。"""

    def __init__(self, path: str | os.PathLike[str], *, enabled: bool = True) -> None:
        self.path = Path(path)
        self.enabled = enabled
        self._ready = False
        if self.enabled:
            self._init_db()

    @classmethod
    def from_env(cls, default_path: str | os.PathLike[str]) -> "MemoryStore | None":
        """``MEMORY=0`` 关闭；``MEMORY_DB`` 改路径（默认 ``logs/memory.db``）。"""
        raw = os.environ.get("MEMORY", "1").strip().lower()
        if raw in {"0", "false", "off", "no"}:
            return None
        path = os.environ.get("MEMORY_DB", "").strip() or str(default_path)
        return cls(path)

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
                    CREATE TABLE IF NOT EXISTS memories (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        device_key TEXT NOT NULL,
                        layer TEXT NOT NULL,
                        content TEXT NOT NULL,
                        dedupe_key TEXT NOT NULL,
                        confidence REAL NOT NULL DEFAULT 0.6,
                        status TEXT NOT NULL DEFAULT 'active',
                        superseded_by INTEGER,
                        source TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        UNIQUE(device_key, dedupe_key)
                    );
                    CREATE INDEX IF NOT EXISTS idx_mem_device_status
                        ON memories(device_key, status);
                    CREATE TABLE IF NOT EXISTS memory_versions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        memory_id INTEGER NOT NULL,
                        device_key TEXT NOT NULL,
                        old_content TEXT NOT NULL,
                        new_content TEXT NOT NULL,
                        reason TEXT NOT NULL DEFAULT '',
                        changed_at REAL NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS llm_usage (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        device_key TEXT NOT NULL DEFAULT '',
                        turn_id TEXT NOT NULL DEFAULT '',
                        model TEXT NOT NULL DEFAULT '',
                        prompt_tokens INTEGER NOT NULL DEFAULT 0,
                        completion_tokens INTEGER NOT NULL DEFAULT 0,
                        total_tokens INTEGER NOT NULL DEFAULT 0,
                        raw_json TEXT NOT NULL DEFAULT '{}',
                        created_at REAL NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_usage_created
                        ON llm_usage(created_at);
                    -- 追加式审计账：谁、何时、对哪条记忆做了什么。
                    -- 与记忆同库，保证「删记忆 + 写审计」在同一个事务里，
                    -- 不会出现「删了但没记」或「记了但没删」的半截状态。
                    CREATE TABLE IF NOT EXISTS memory_audit (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        at REAL NOT NULL,
                        actor TEXT NOT NULL DEFAULT '',
                        action TEXT NOT NULL,
                        device_key TEXT NOT NULL DEFAULT '',
                        memory_id INTEGER,
                        detail TEXT NOT NULL DEFAULT ''
                    );
                    CREATE INDEX IF NOT EXISTS idx_memory_audit_device
                        ON memory_audit(device_key, at);
                    -- 审计只能追加：UPDATE / DELETE 一律 ABORT。
                    -- 这样「台账被改过」在数据库层面就不成立，而不是靠调用方自觉。
                    CREATE TRIGGER IF NOT EXISTS trg_memory_audit_no_update
                        BEFORE UPDATE ON memory_audit
                        BEGIN SELECT RAISE(ABORT, 'memory_audit 只允许追加'); END;
                    CREATE TRIGGER IF NOT EXISTS trg_memory_audit_no_delete
                        BEFORE DELETE ON memory_audit
                        BEGIN SELECT RAISE(ABORT, 'memory_audit 只允许追加'); END;
                    """
                )
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                conn.commit()
            self._ready = True
        except sqlite3.Error as exc:
            logger.warning("记忆库初始化失败 path=%s: %s", self.path, exc)
            self._ready = False

    # ------------------------------------------------------------------
    # 记忆写入
    # ------------------------------------------------------------------

    def add(self, device_key: str, candidate: MemoryCandidate) -> MemoryRecord | None:
        """写入一条记忆；同主题覆盖并留版本。

        返回落库后的记录（关闭/失败时为 ``None``）。
        """
        if not self._ready or not device_key:
            return None
        item = candidate.normalized()
        if not item.content or not item.dedupe_key:
            return None
        now = time.time()
        try:
            with closing(self._connect()) as conn:
                row = conn.execute(
                    "SELECT * FROM memories WHERE device_key = ? AND dedupe_key = ?",
                    (device_key, item.dedupe_key),
                ).fetchone()
                if row is None:
                    cur = conn.execute(
                        "INSERT INTO memories(device_key, layer, content, dedupe_key,"
                        " confidence, status, source, created_at, updated_at)"
                        " VALUES(?,?,?,?,?, 'active', ?,?,?)",
                        (device_key, item.layer, item.content, item.dedupe_key,
                         item.confidence, item.source, now, now),
                    )
                    memory_id = int(cur.lastrowid)
                else:
                    memory_id = int(row["id"])
                    old_content = str(row["content"])
                    if old_content != item.content or row["status"] != "active":
                        conn.execute(
                            "UPDATE memories SET content = ?, layer = ?, confidence = ?,"
                            " status = 'active', superseded_by = NULL, source = ?,"
                            " updated_at = ? WHERE id = ?",
                            (item.content, item.layer, item.confidence,
                             item.source, now, memory_id),
                        )
                        conn.execute(
                            "INSERT INTO memory_versions(memory_id, device_key,"
                            " old_content, new_content, reason, changed_at)"
                            " VALUES(?,?,?,?,?,?)",
                            (memory_id, device_key, old_content, item.content,
                             "superseded", now),
                        )
                    else:
                        conn.execute(
                            "UPDATE memories SET updated_at = ? WHERE id = ?",
                            (now, memory_id),
                        )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM memories WHERE id = ?", (memory_id,)
                ).fetchone()
        except sqlite3.Error as exc:
            logger.warning("写入记忆失败 device=%s: %s", device_key, exc)
            return None
        return _row_to_record(row) if row else None

    def delete(self, device_key: str, memory_id: int, *, actor: str = "") -> bool:
        """软删除（保留版本与可恢复性），并写一行审计。

        ``actor`` 是「谁在删」——由调用方（管理 API 的登录态）传入；
        留空表示未知（例如内部脚本）。
        """
        if not self._ready:
            return False
        try:
            with closing(self._connect()) as conn:
                cur = conn.execute(
                    "UPDATE memories SET status = 'deleted', updated_at = ?"
                    " WHERE id = ? AND device_key = ? AND status != 'deleted'",
                    (time.time(), memory_id, device_key),
                )
                deleted = cur.rowcount > 0
                if deleted:
                    # 与 UPDATE 同一事务：审计与删除要么都成，要么都不成。
                    self._insert_audit(
                        conn,
                        actor=actor,
                        action="delete",
                        device_key=device_key,
                        memory_id=memory_id,
                        detail="soft",
                    )
                conn.commit()
                return deleted
        except sqlite3.Error as exc:
            logger.warning("删除记忆失败 id=%s: %s", memory_id, exc)
            return False

    def versions(self, memory_id: int) -> list[dict[str, Any]]:
        if not self._ready:
            return []
        try:
            with closing(self._connect()) as conn:
                rows = conn.execute(
                    "SELECT old_content, new_content, reason, changed_at"
                    " FROM memory_versions WHERE memory_id = ? ORDER BY id",
                    (memory_id,),
                ).fetchall()
        except sqlite3.Error:
            return []
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # 导出 / 彻底删除 / 审计（P1-6）
    # ------------------------------------------------------------------

    @staticmethod
    def _insert_audit(
        conn: sqlite3.Connection,
        *,
        actor: str,
        action: str,
        device_key: str,
        memory_id: int | None = None,
        detail: str = "",
    ) -> None:
        """往追加式台账里写一行（调用方负责 commit）。"""
        conn.execute(
            "INSERT INTO memory_audit(at, actor, action, device_key, memory_id, detail)"
            " VALUES(?,?,?,?,?,?)",
            (time.time(), actor[:100], action, device_key, memory_id, detail[:500]),
        )

    def append_audit(
        self,
        *,
        actor: str,
        action: str,
        device_key: str,
        memory_id: int | None = None,
        detail: str = "",
    ) -> bool:
        """对外写审计行（导出等不改数据的动作用）。失败只告警，不抛。"""
        if not self._ready:
            return False
        try:
            with closing(self._connect()) as conn:
                self._insert_audit(
                    conn,
                    actor=actor,
                    action=action,
                    device_key=device_key,
                    memory_id=memory_id,
                    detail=detail,
                )
                conn.commit()
            return True
        except sqlite3.Error as exc:
            logger.warning("写审计失败 action=%s: %s", action, exc)
            return False

    def audit_entries(
        self, device_key: str | None = None, *, limit: int = 200
    ) -> list[dict[str, Any]]:
        """读审计台账（最新在前）。``device_key`` 为空表示全部设备。"""
        if not self._ready:
            return []
        sql = "SELECT * FROM memory_audit"
        args: list[Any] = []
        if device_key:
            sql += " WHERE device_key = ?"
            args.append(device_key)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(max(1, int(limit)))
        try:
            with closing(self._connect()) as conn:
                rows = conn.execute(sql, args).fetchall()
        except sqlite3.Error as exc:
            logger.warning("读审计失败: %s", exc)
            return []
        return [dict(row) for row in rows]

    def export_device(
        self,
        device_key: str,
        *,
        include_deleted: bool = True,
        include_versions: bool = True,
    ) -> dict[str, Any]:
        """导出某设备的全部记忆（JSON 可序列化）。

        默认含软删记录（``status='deleted'``）与每条记忆的版本历史——
        「导出」的意义就是让用户看到我们到底存了什么，而不是只给活着的。
        """
        if not self._ready:
            return {"device": device_key, "count": 0, "memories": []}
        records = self.list(
            device_key, include_deleted=include_deleted, limit=100000
        )
        versions_by_id: dict[int, list[dict[str, Any]]] = {}
        if include_versions:
            try:
                with closing(self._connect()) as conn:
                    rows = conn.execute(
                        "SELECT memory_id, old_content, new_content, reason,"
                        " changed_at FROM memory_versions WHERE device_key = ?"
                        " ORDER BY id",
                        (device_key,),
                    ).fetchall()
            except sqlite3.Error as exc:
                logger.warning("导出版本失败 device=%s: %s", device_key, exc)
                rows = []
            for row in rows:
                versions_by_id.setdefault(int(row["memory_id"]), []).append(dict(row))

        memories: list[dict[str, Any]] = []
        for record in records:
            item = record.to_dict()
            if include_versions:
                item["versions"] = versions_by_id.get(record.id, [])
            memories.append(item)
        return {
            "device": device_key,
            "exported_at": time.time(),
            "include_deleted": include_deleted,
            "include_versions": include_versions,
            "count": len(memories),
            "memories": memories,
        }

    def purge(
        self,
        device_key: str,
        memory_id: int | None = None,
        *,
        actor: str = "",
    ) -> int:
        """彻底删除：真正 ``DELETE``（含软删记录与 ``memory_versions``）。

        :param memory_id: 只删一条；``None`` 表示清空该设备全部记忆。
        :returns: 删掉的 ``memories`` 行数。
        :raises ValueError: ``device_key`` 为空——空设备号意味着
            「删所有设备」，这种误操作必须在这里就挡住。

        不删 ``llm_usage``（成本账）与 ``memory_audit``（删除证据）。
        """
        if not self._ready:
            return 0
        device_key = (device_key or "").strip()
        if not device_key:
            raise ValueError("device_key 不能为空（防止误删全部设备）")
        try:
            with closing(self._connect()) as conn:
                if memory_id is None:
                    versions = conn.execute(
                        "DELETE FROM memory_versions WHERE device_key = ?",
                        (device_key,),
                    ).rowcount
                    removed = conn.execute(
                        "DELETE FROM memories WHERE device_key = ?", (device_key,)
                    ).rowcount
                else:
                    versions = conn.execute(
                        "DELETE FROM memory_versions"
                        " WHERE device_key = ? AND memory_id = ?",
                        (device_key, memory_id),
                    ).rowcount
                    removed = conn.execute(
                        "DELETE FROM memories WHERE device_key = ? AND id = ?",
                        (device_key, memory_id),
                    ).rowcount
                if removed or versions:
                    self._insert_audit(
                        conn,
                        actor=actor,
                        action="purge",
                        device_key=device_key,
                        memory_id=memory_id,
                        detail=f"memories={removed} versions={versions}",
                    )
                conn.commit()
        except sqlite3.Error as exc:
            logger.warning("彻底删除失败 device=%s id=%s: %s", device_key, memory_id, exc)
            return 0
        logger.info(
            "彻底删除记忆 device=%s id=%s 记忆=%d 版本=%d",
            device_key, memory_id, removed, versions,
        )
        return int(removed)

    def usage_total_since(self, since: float, *, device_key: str | None = None) -> int:
        """某时刻以来的 token 总量（成本熔断用；``device_key`` 为空=全站）。"""
        if not self._ready:
            return 0
        sql = "SELECT SUM(total_tokens) FROM llm_usage WHERE created_at >= ?"
        args: list[Any] = [float(since)]
        if device_key:
            sql += " AND device_key = ?"
            args.append(device_key)
        try:
            with closing(self._connect()) as conn:
                row = conn.execute(sql, args).fetchone()
        except sqlite3.Error as exc:
            logger.warning("查询 token 总量失败 device=%s: %s", device_key, exc)
            return 0
        return int(row[0] or 0) if row else 0

    # ------------------------------------------------------------------
    # 检索
    # ------------------------------------------------------------------

    def search(
        self,
        device_key: str,
        query: str,
        *,
        limit: int = 3,
        min_score: float = 0.12,
        max_chars: int = 300,
    ) -> list[MemoryRecord]:
        """按相关度取记忆，受条数与总字符数双重约束。"""
        if not self._ready or not device_key or not query:
            return []
        try:
            with closing(self._connect()) as conn:
                rows = conn.execute(
                    "SELECT * FROM memories WHERE device_key = ? AND status = 'active'"
                    " ORDER BY updated_at DESC LIMIT 500",
                    (device_key,),
                ).fetchall()
        except sqlite3.Error:
            return []

        records = [_row_to_record(row) for row in rows]
        ranked = rank(query, [record.content for record in records])
        scored: list[tuple[float, MemoryRecord]] = []
        now = time.time()
        for item in ranked:
            record = records[item.index]
            # 只命中「用户」这类常见单字、且覆盖率低 → 泛问，不注入
            if not item.strong and item.coverage < 0.25:
                continue
            # 时间衰减：30 天半衰期，避免旧偏好永久压过新事实
            age_days = max(0.0, (now - record.updated_at) / 86400.0)
            recency = 0.5 + 0.5 * math.exp(-age_days / 30.0)
            score = item.score * LAYER_WEIGHT.get(record.layer, 1.0) * (
                0.7 + 0.3 * record.confidence
            ) * recency
            if score >= min_score:
                scored.append((score, record))

        scored.sort(key=lambda pair: (-pair[0], pair[1].id))
        picked: list[MemoryRecord] = []
        used = 0
        for _, record in scored:
            cost = len(record.content)
            if picked and used + cost > max_chars:
                continue
            picked.append(record)
            used += cost
            if len(picked) >= limit:
                break
        return picked

    def list(
        self,
        device_key: str,
        *,
        layer: str | None = None,
        include_deleted: bool = False,
        limit: int = 200,
    ) -> list[MemoryRecord]:
        if not self._ready:
            return []
        sql = "SELECT * FROM memories WHERE device_key = ?"
        args: list[Any] = [device_key]
        if not include_deleted:
            sql += " AND status = 'active'"
        if layer:
            sql += " AND layer = ?"
            args.append(layer)
        sql += " ORDER BY updated_at DESC LIMIT ?"
        args.append(limit)
        try:
            with closing(self._connect()) as conn:
                rows = conn.execute(sql, args).fetchall()
        except sqlite3.Error:
            return []
        return [_row_to_record(r) for r in rows]

    def stats(self, device_key: str) -> MemoryStats:
        stats = MemoryStats()
        if not self._ready:
            return stats
        try:
            with closing(self._connect()) as conn:
                rows = conn.execute(
                    "SELECT layer, status, COUNT(*) AS n FROM memories"
                    " WHERE device_key = ? GROUP BY layer, status",
                    (device_key,),
                ).fetchall()
        except sqlite3.Error:
            return stats
        for row in rows:
            count = int(row["n"])
            stats.total += count
            if row["status"] == "active":
                stats.active += count
                stats.by_layer[row["layer"]] = (
                    stats.by_layer.get(row["layer"], 0) + count
                )
            elif row["status"] == "superseded":
                stats.superseded += count
            elif row["status"] == "deleted":
                stats.deleted += count
        return stats

    # ------------------------------------------------------------------
    # Token 成本
    # ------------------------------------------------------------------

    def record_usage(
        self,
        *,
        device_key: str,
        turn_id: str,
        model: str,
        usage: dict[str, Any],
    ) -> None:
        if not self._ready or not usage:
            return
        prompt = _as_int(usage.get("prompt_tokens"))
        completion = _as_int(usage.get("completion_tokens"))
        total = _as_int(usage.get("total_tokens")) or (prompt + completion)
        if not (prompt or completion or total):
            return
        try:
            with closing(self._connect()) as conn:
                conn.execute(
                    "INSERT INTO llm_usage(device_key, turn_id, model, prompt_tokens,"
                    " completion_tokens, total_tokens, raw_json, created_at)"
                    " VALUES(?,?,?,?,?,?,?,?)",
                    (device_key, turn_id, model, prompt, completion, total,
                     json.dumps(usage, ensure_ascii=False), time.time()),
                )
                conn.commit()
        except (sqlite3.Error, TypeError) as exc:
            logger.warning("记录 token 用量失败 device=%s: %s", device_key, exc)

    def usage_summary(
        self,
        *,
        device_key: str | None = None,
        days: int = 7,
    ) -> dict[str, Any]:
        """按天聚合最近 N 天用量（含可选金额折算）。"""
        since = time.time() - max(1, days) * 86400
        sql = (
            "SELECT date(created_at, 'unixepoch', 'localtime') AS day,"
            " SUM(prompt_tokens) AS prompt, SUM(completion_tokens) AS completion,"
            " SUM(total_tokens) AS total, COUNT(*) AS turns"
            " FROM llm_usage WHERE created_at >= ?"
        )
        args: list[Any] = [since]
        if device_key:
            sql += " AND device_key = ?"
            args.append(device_key)
        sql += " GROUP BY day ORDER BY day"
        try:
            with closing(self._connect()) as conn:
                rows = conn.execute(sql, args).fetchall()
        except sqlite3.Error:
            return {"days": [], "totals": {}, "cost": {}}

        by_day = [
            {
                "day": r["day"],
                "prompt_tokens": int(r["prompt"] or 0),
                "completion_tokens": int(r["completion"] or 0),
                "total_tokens": int(r["total"] or 0),
                "turns": int(r["turns"] or 0),
            }
            for r in rows
        ]
        totals = {
            "prompt_tokens": sum(d["prompt_tokens"] for d in by_day),
            "completion_tokens": sum(d["completion_tokens"] for d in by_day),
            "total_tokens": sum(d["total_tokens"] for d in by_day),
            "turns": sum(d["turns"] for d in by_day),
        }
        prompt_price = _env_float("LLM_PRICE_PROMPT_PER_M", 0.0)
        completion_price = _env_float("LLM_PRICE_COMPLETION_PER_M", 0.0)
        cost = {
            "prompt": round(totals["prompt_tokens"] / 1e6 * prompt_price, 6),
            "completion": round(
                totals["completion_tokens"] / 1e6 * completion_price, 6
            ),
            "total": round(
                totals["prompt_tokens"] / 1e6 * prompt_price
                + totals["completion_tokens"] / 1e6 * completion_price,
                6,
            ),
            "currency": os.environ.get("LLM_PRICE_CURRENCY", "CNY"),
        }
        return {"days": by_day, "totals": totals, "cost": cost}


# ----------------------------------------------------------------------


def _row_to_record(row: sqlite3.Row) -> MemoryRecord:
    return MemoryRecord(
        id=int(row["id"]),
        device_key=str(row["device_key"]),
        layer=str(row["layer"]),
        content=str(row["content"]),
        dedupe_key=str(row["dedupe_key"]),
        confidence=float(row["confidence"]),
        status=str(row["status"]),
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
    )


def _as_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def format_memories(memories: Iterable[MemoryRecord], *, max_chars: int = 300) -> str:
    """把检索结果渲染成注入提示词的一段话（受字符上限约束）。"""
    lines: list[str] = []
    used = 0
    for record in memories:
        line = f"- {record.content}"
        if used + len(line) > max_chars and lines:
            break
        lines.append(line)
        used += len(line)
    if not lines:
        return ""
    return "【你记得的事（长期记忆，可能不完整；不确定时直接问，不要编造）】\n" + "\n".join(lines)


__all__ = [
    "MemoryCandidate",
    "MemoryRecord",
    "MemoryStats",
    "MemoryStore",
    "bigrams",
    "format_memories",
    "similarity",
    "LAYERS",
]
