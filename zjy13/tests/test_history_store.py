"""设备级对话历史（重连不失忆）的回归锁。

背景：zjy13 的会话挂在连接上，断连即失忆。``HistoryStore`` 把「一问一答」
按 ``device_id`` 存进 SQLite，重连时恢复。本文件锁：

1. 存/取/裁剪/损坏数据的容错；
2. ``ConversationSession.restore`` 只接完整的问答对，且轮次编号不撞号；
3. ``DialogueServer`` 在新建会话时恢复、在收尾时落库；
4. 没有 ``device_id`` 的连接不恢复（避免串味）。
"""

from __future__ import annotations

import json
from pathlib import Path

from server.dialogue.character import CharacterCard
from server.dialogue.history_store import HistoryStore
from server.dialogue.session import ConversationSession
from server.ws.server import ClientSession, DialogueServer, ServerConfig

CHAR_DIR = Path(__file__).resolve().parent.parent / "server" / "characters"


class FakeWS:
    remote_address = ("127.0.0.1", 1)

    async def send(self, data: object) -> None:
        pass

    async def close(self) -> None:
        pass


class _TTS:
    class config:  # noqa: N801 - 只为满足 DialogueServer 构造
        default_voice = "elysia"

    last_stream_sample_rate = 24000


def _card() -> CharacterCard:
    return CharacterCard.from_file(CHAR_DIR / "elysia.yaml")


def _server(tmp_path: Path, **kw) -> tuple[DialogueServer, HistoryStore]:
    store = HistoryStore(tmp_path / "dialogue.db")
    server = DialogueServer(
        ServerConfig(),
        llm_client=object(),
        tts_client=_TTS(),
        card=_card(),
        history_store=store,
        **kw,
    )
    return server, store


# ----------------------------------------------------------------------
# 1. 存储层
# ----------------------------------------------------------------------


def test_save_and_load_roundtrip(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "dialogue.db")
    entries = [
        {"user": "你好", "assistant": "舰长好呀"},
        {"user": "今天做什么", "assistant": "陪你聊天呀"},
    ]
    store.save("ai-pet-badge", entries)
    assert store.load("ai-pet-badge") == entries
    assert store.load("other-device") == []


def test_save_trims_to_max_turns(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "dialogue.db", max_turns=2)
    entries = [
        {"user": f"u{i}", "assistant": f"a{i}"} for i in range(5)
    ]
    store.save("dev", entries)
    loaded = store.load("dev")
    assert [e["user"] for e in loaded] == ["u3", "u4"]


def test_corrupted_json_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "dialogue.db"
    store = HistoryStore(path)
    import sqlite3

    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO dialogue_history(device_key, turns_json, updated_at)"
            " VALUES('dev', ?, 0)",
            ("{不是 json",),
        )
        conn.commit()
    assert store.load("dev") == []


def test_disabled_store_writes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "dialogue.db"
    store = HistoryStore(path, enabled=False)
    store.save("dev", [{"user": "a", "assistant": "b"}])
    assert not path.exists()
    assert store.load("dev") == []


# ----------------------------------------------------------------------
# 2. 会话恢复
# ----------------------------------------------------------------------


def test_session_restore_keeps_pairs(tmp_path: Path) -> None:
    card = _card()
    session = ConversationSession(card, client=None)
    restored = session.restore([
        {"user": "第一句", "assistant": "第一答"},
        {"user": "缺一半", "assistant": "  "},          # 不完整，跳过
        {"user": "第二句", "assistant": "第二答"},
    ])
    assert restored == 2
    assert len(session.history_messages()) == 4
    # 恢复的轮次使用 h 前缀，与新连接的 t 前缀轮次天然不撞号
    assert all(t.turn_id.endswith(f"-h{i}") for i, t in enumerate(session.turns, 1))


def test_session_to_entries_only_successful_turns() -> None:
    card = _card()
    session = ConversationSession(card, client=None)

    class _Result:
        text = "答"
        first_token_ms = 1.0
        total_ms = 2.0
        finish_reason = "stop"

    class _LLM:
        async def chat(self, messages, *, turn_id=None, on_delta=None, **kw):
            return _Result()

    session.client = _LLM()
    import asyncio

    asyncio.run(session.send("问"))
    entries = session.to_entries()
    assert entries == [{"user": "问", "assistant": "答"}]


# ----------------------------------------------------------------------
# 3. 服务端接线
# ----------------------------------------------------------------------


def test_reconnect_restores_history(tmp_path: Path) -> None:
    server, store = _server(tmp_path)

    first = ClientSession(ws=FakeWS(), session_id="s1", device_id="ai-pet-badge")
    dialogue = server._dialogue_for(first)
    dialogue.restore([{"user": "我叫阿哲", "assistant": "记住啦"}])
    first.turn_id = "s1-t1"
    server._record_turn_end(first, "playback_done")
    assert store.load("ai-pet-badge") == [{"user": "我叫阿哲", "assistant": "记住啦"}]

    # 模拟断连：清理后新连接（新 session_id，同一 device_id）
    second = ClientSession(ws=FakeWS(), session_id="s2", device_id="ai-pet-badge")
    restored = server._dialogue_for(second)
    assert len(restored.history_messages()) == 2
    assert restored.history_messages()[0].content == "我叫阿哲"


def test_no_device_id_means_no_restore(tmp_path: Path) -> None:
    server, store = _server(tmp_path)
    store.save("ai-pet-badge", [{"user": "a", "assistant": "b"}])

    anonymous = ClientSession(ws=FakeWS(), session_id="s3", device_id="")
    dialogue = server._dialogue_for(anonymous)
    assert dialogue.history_messages() == []


def test_saved_history_survives_new_server_instance(tmp_path: Path) -> None:
    """服务重启：新进程/新 DialogueServer 也要能读回历史。"""
    server, store = _server(tmp_path)
    client = ClientSession(ws=FakeWS(), session_id="s1", device_id="ai-pet-badge")
    dialogue = server._dialogue_for(client)
    dialogue.restore([{"user": "重启前", "assistant": "记住"}])
    client.turn_id = "s1-t1"
    server._record_turn_end(client, "playback_done")

    server2, _ = _server(tmp_path)
    client2 = ClientSession(ws=FakeWS(), session_id="s9", device_id="ai-pet-badge")
    dialogue2 = server2._dialogue_for(client2)
    assert [m.content for m in dialogue2.history_messages()] == ["重启前", "记住"]


def test_database_file_is_created_with_schema(tmp_path: Path) -> None:
    path = tmp_path / "dialogue.db"
    HistoryStore(path)
    assert path.exists()
    import sqlite3

    with sqlite3.connect(path) as conn:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    assert "dialogue_history" in tables
    assert version == 1


def test_json_payload_is_utf8_readable(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "dialogue.db")
    store.save("dev", [{"user": "中文", "assistant": "回答"}])
    import sqlite3

    with sqlite3.connect(tmp_path / "dialogue.db") as conn:
        raw = conn.execute("SELECT turns_json FROM dialogue_history").fetchone()[0]
    assert json.loads(raw)[0]["user"] == "中文"
