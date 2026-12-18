"""设备令牌存储（计划 2.4「一机一令牌」）的回归锁。

重点锁三件事：
1. **默认关闭**：``ZJY13_DEVICE_TOKEN_DB`` 未设置时 ``from_env()`` 返回 None；
2. **明文不落库**：库里只有哈希，文件字节里也搜不到明文；
3. **吊销立即生效**：按令牌 / 按 device_id 两条路都要能踢掉设备。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from server.security.device_tokens import (
    ENV_DB,
    ENV_PEPPER,
    MIN_TOKEN_LEN,
    DeviceTokenStore,
)


@pytest.fixture()
def store(tmp_path: Path) -> DeviceTokenStore:
    return DeviceTokenStore(tmp_path / "tokens.db")


# ----------------------------------------------------------------------
# 默认关闭
# ----------------------------------------------------------------------


def test_from_env_returns_none_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """未设置环境变量 → None，调用方完全不走本模块（行为与现在一致）。"""
    monkeypatch.delenv(ENV_DB, raising=False)
    assert DeviceTokenStore.from_env() is None


def test_from_env_enabled_when_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "tokens.db"
    monkeypatch.setenv(ENV_DB, str(db))
    store = DeviceTokenStore.from_env()
    assert store is not None and store.ready
    assert db.exists()


def test_from_env_reads_pepper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """pepper 参与哈希：同一个令牌在两个库里算出的哈希不同。"""
    monkeypatch.setenv(ENV_DB, str(tmp_path / "a.db"))
    a = DeviceTokenStore.from_env()
    monkeypatch.setenv(ENV_PEPPER, "pepper")
    monkeypatch.setenv(ENV_DB, str(tmp_path / "b.db"))
    b = DeviceTokenStore.from_env()
    assert a is not None and b is not None
    assert a._hash("x" * 32) != b._hash("x" * 32)


# ----------------------------------------------------------------------
# 签发 / 校验
# ----------------------------------------------------------------------


def test_issue_then_verify(store: DeviceTokenStore) -> None:
    token = store.issue("badge-001")
    result = store.verify(token)
    assert result.ok and result.device_id == "badge-001"
    assert result.reason == ""


def test_verify_rejects_empty_unknown_and_revoked(store: DeviceTokenStore) -> None:
    token = store.issue("badge-001")
    assert store.verify("").reason == "缺少令牌"
    assert store.verify("nope-" + "x" * 32).reason == "令牌不存在"

    assert store.revoke(token) is True
    assert store.verify(token).reason == "令牌已吊销"
    # 重复吊销返回 False（幂等）
    assert store.revoke(token) is False


def test_token_plaintext_never_stored(store: DeviceTokenStore, tmp_path: Path) -> None:
    """库里只存哈希：即便数据库文件被拷走也拿不到可用令牌。"""
    token = store.issue("badge-001", note="实验室第一台")
    for path in tmp_path.iterdir():
        raw = path.read_bytes()
        assert token.encode("utf-8") not in raw, f"{path.name} 里出现了明文令牌"

    with sqlite3.connect(store.path) as conn:
        row = conn.execute(
            "SELECT token_hash, token_hint FROM device_tokens"
        ).fetchone()
    assert row is not None
    assert row[0] == store._hash(token)
    assert row[1] == token[-4:]


def test_issue_rejects_bad_input(store: DeviceTokenStore) -> None:
    with pytest.raises(ValueError):
        store.issue("")
    with pytest.raises(ValueError):
        store.issue("badge-001", token="short")
    token = store.issue("badge-001")
    with pytest.raises(ValueError):
        store.issue("badge-002", token=token)  # 同一令牌不能绑两台设备


def test_issue_replaces_previous_token(store: DeviceTokenStore) -> None:
    """重新签发即吊销旧令牌：一台设备不该攒一堆有效令牌。"""
    old = store.issue("badge-001")
    new = store.issue("badge-001")
    assert store.verify(old).reason == "令牌已吊销"
    assert store.verify(new).ok

    # replace=False 时保留旧令牌（板子 NVS 烧录期需要过渡）
    keep_old = store.issue("badge-002")
    keep_new = store.issue("badge-002", replace=False)
    assert store.verify(keep_old).ok and store.verify(keep_new).ok


def test_revoke_device(store: DeviceTokenStore) -> None:
    """设备丢失时按 device_id 吊销，不需要知道令牌明文。"""
    first = store.issue("badge-001")
    second = store.issue("badge-001", replace=False)
    other = store.issue("badge-002")

    assert store.revoke_device("badge-001") == 2
    assert not store.verify(first).ok and not store.verify(second).ok
    assert store.verify(other).ok
    assert store.revoke_device("badge-001") == 0  # 已吊销的不再计数


def test_list_tokens_has_no_plaintext(store: DeviceTokenStore) -> None:
    token = store.issue("badge-001", note="n1")
    store.issue("badge-002")
    store.revoke_device("badge-002")

    active = store.list_tokens(include_revoked=False)
    assert [r.device_id for r in active] == ["badge-001"]
    every = store.list_tokens()
    assert len(every) == 2
    assert all(token not in r.to_dict().values() for r in every)
    assert {r.device_id for r in every} == {"badge-001", "badge-002"}
    assert any(r.revoked for r in every)


def test_min_token_len_enforced() -> None:
    assert MIN_TOKEN_LEN >= 16


# ----------------------------------------------------------------------
# 库不可用时 fail-closed
# ----------------------------------------------------------------------


def test_broken_store_rejects_everything(tmp_path: Path) -> None:
    """库建不起来时必须拒绝握手，而不是静默放行。"""
    directory = tmp_path / "not-a-file"
    directory.mkdir()
    store = DeviceTokenStore(directory)  # 路径是目录 → sqlite 打不开
    assert store.ready is False
    assert store.verify("x" * 32).ok is False
    assert store.verify("x" * 32).reason == "令牌库不可用"
    assert store.revoke_device("badge-001") == 0
    assert store.list_tokens() == []
