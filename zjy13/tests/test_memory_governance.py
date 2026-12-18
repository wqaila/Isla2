"""记忆导出 / 彻底删除 / 审计台账（计划 P1-6）的存储层回归锁。

全部用 ``tmp_path`` 里的临时 SQLite，**不碰线上库**。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from server.dialogue.memory_store import MemoryCandidate, MemoryStore


@pytest.fixture()
def store(tmp_path: Path) -> MemoryStore:
    s = MemoryStore(tmp_path / "memory.db")
    s.add("dev", MemoryCandidate("preference", "用户喜欢猫", "preference:猫"))
    s.add("dev", MemoryCandidate("relationship", "用户是程序员", "relationship:identity"))
    s.add("other", MemoryCandidate("preference", "另一台设备", "preference:狗"))
    return s


# ----------------------------------------------------------------------
# 审计
# ----------------------------------------------------------------------


def test_soft_delete_writes_audit_row(store: MemoryStore) -> None:
    target = store.list("dev")[0].id
    assert store.delete("dev", target, actor="alice") is True

    entries = store.audit_entries("dev")
    assert len(entries) == 1
    row = entries[0]
    assert row["action"] == "delete"
    assert row["actor"] == "alice"
    assert row["memory_id"] == target
    assert row["device_key"] == "dev"
    assert row["at"] > 0


def test_delete_without_actor_still_audited(store: MemoryStore) -> None:
    """老调用方不传 actor 也不能丢审计行（谁未知就留空）。"""
    target = store.list("dev")[0].id
    assert store.delete("dev", target) is True
    assert store.audit_entries("dev")[0]["actor"] == ""


def test_failed_delete_writes_nothing(store: MemoryStore) -> None:
    """删不存在的 / 跨设备的记录不能留下「删了」的假账。"""
    assert store.delete("dev", 99999, actor="alice") is False
    other_id = store.list("other")[0].id
    assert store.delete("dev", other_id, actor="alice") is False
    assert store.audit_entries() == []


def test_audit_is_append_only(store: MemoryStore) -> None:
    """触发器必须拦住 UPDATE / DELETE：台账不可改写。"""
    store.append_audit(actor="alice", action="export", device_key="dev")
    with sqlite3.connect(store.path) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE memory_audit SET actor = 'mallory'")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM memory_audit")
    assert len(store.audit_entries()) == 1


def test_audit_entries_limit_and_order(store: MemoryStore) -> None:
    for i in range(5):
        store.append_audit(actor=f"u{i}", action="export", device_key="dev")
    entries = store.audit_entries("dev", limit=2)
    assert len(entries) == 2
    # 最新在前
    assert entries[0]["actor"] == "u4"


def test_audit_scoped_by_device(store: MemoryStore) -> None:
    store.append_audit(actor="a", action="export", device_key="dev")
    store.append_audit(actor="b", action="export", device_key="other")
    assert len(store.audit_entries("dev")) == 1
    assert len(store.audit_entries()) == 2


# ----------------------------------------------------------------------
# 彻底删除
# ----------------------------------------------------------------------


def test_purge_removes_memories_and_versions(store: MemoryStore) -> None:
    """同主题覆盖会写版本；彻底删除必须连版本一起删干净。"""
    store.add("dev", MemoryCandidate("preference", "用户喜欢狗", "preference:猫"))
    target = store.list("dev")[0].id
    assert store.versions(target)  # 覆盖过 → 有版本

    removed = store.purge("dev", target, actor="alice")
    assert removed == 1
    assert store.list("dev", include_deleted=True) == [
        r for r in store.list("dev", include_deleted=True) if r.id != target
    ]
    assert store.versions(target) == []

    with sqlite3.connect(store.path) as conn:
        left = conn.execute(
            "SELECT COUNT(*) FROM memory_versions WHERE memory_id = ?", (target,)
        ).fetchone()[0]
    assert left == 0


def test_purge_removes_soft_deleted_rows(store: MemoryStore) -> None:
    """软删记录平时看不见，但「被遗忘」必须连它一起删。"""
    target = store.list("dev")[0].id
    store.delete("dev", target, actor="alice")
    assert any(r.id == target for r in store.list("dev", include_deleted=True))

    assert store.purge("dev", target, actor="alice") == 1
    assert all(r.id != target for r in store.list("dev", include_deleted=True))


def test_purge_whole_device_keeps_other_devices(store: MemoryStore) -> None:
    removed = store.purge("dev", actor="alice")
    assert removed == 2
    assert store.list("dev", include_deleted=True) == []
    assert len(store.list("other", include_deleted=True)) == 1


def test_purge_writes_audit_but_keeps_ledger(store: MemoryStore) -> None:
    """删除要留证据：审计行在、llm_usage 也在。"""
    store.record_usage(
        device_key="dev", turn_id="t1", model="m",
        usage={"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
    )
    store.purge("dev", actor="alice")

    entries = store.audit_entries("dev")
    assert entries[0]["action"] == "purge"
    assert entries[0]["actor"] == "alice"
    assert "memories=2" in entries[0]["detail"]
    assert store.usage_total_since(0, device_key="dev") == 5


def test_purge_rejects_empty_device(store: MemoryStore) -> None:
    """空 device_key 意味着「删所有设备」，必须当场挡住。"""
    with pytest.raises(ValueError):
        store.purge("", actor="alice")
    assert len(store.list("dev", include_deleted=True)) == 2


def test_purge_missing_row_writes_no_audit(store: MemoryStore) -> None:
    assert store.purge("dev", 99999, actor="alice") == 0
    assert store.audit_entries("dev") == []


# ----------------------------------------------------------------------
# 导出
# ----------------------------------------------------------------------


def test_export_includes_deleted_and_versions(store: MemoryStore) -> None:
    store.add("dev", MemoryCandidate("preference", "用户喜欢狗", "preference:猫"))
    target = store.list("dev")[0].id
    store.delete("dev", target, actor="alice")

    payload = store.export_device("dev")
    assert payload["device"] == "dev"
    assert payload["count"] == 2
    assert payload["include_deleted"] is True
    by_id = {m["id"]: m for m in payload["memories"]}
    assert by_id[target]["status"] == "deleted"
    assert by_id[target]["versions"], "覆盖过的记忆应带版本历史"
    assert by_id[target]["versions"][0]["old_content"] == "用户喜欢猫"
    assert "exported_at" in payload


def test_export_can_skip_versions_and_deleted(store: MemoryStore) -> None:
    target = store.list("dev")[0].id
    store.delete("dev", target, actor="alice")
    payload = store.export_device("dev", include_deleted=False, include_versions=False)
    assert payload["count"] == 1
    assert "versions" not in payload["memories"][0]


def test_export_other_device_not_leaked(store: MemoryStore) -> None:
    payload = store.export_device("dev")
    assert all(m["device_key"] == "dev" for m in payload["memories"])


# ----------------------------------------------------------------------
# 用量查询（成本熔断的数据源）
# ----------------------------------------------------------------------


def test_usage_total_since(store: MemoryStore) -> None:
    store.record_usage(
        device_key="dev", turn_id="t1", model="m",
        usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    )
    store.record_usage(
        device_key="other", turn_id="t2", model="m",
        usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    )
    assert store.usage_total_since(0, device_key="dev") == 15
    assert store.usage_total_since(0) == 17
    # 未来的时间点 → 没有记录
    import time

    assert store.usage_total_since(time.time() + 60) == 0
