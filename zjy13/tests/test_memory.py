"""长期记忆 + Token 成本（阶段二最小切片）的回归锁。

覆盖四层：

1. **存储**：去重、冲突覆盖与版本、软删除、检索排序/预算、用量聚合；
2. **提取**：四类规则、提问/指代噪音拒绝、单轮上限；
3. **注入**：记忆进 user 消息（不污染 system）、token 预算裁剪；
4. **接线**：服务端一轮写入、下一轮注入，usage 落库。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import numpy as np

from server.dialogue.character import CharacterCard, build_messages
from server.dialogue.context_budget import estimate_messages, estimate_tokens, fit_messages
from server.dialogue.memory_extract import extract_memories
from server.dialogue.memory_store import (
    MemoryCandidate,
    MemoryStore,
    format_memories,
)
from server.dialogue.session import ConversationSession
from server.llm.base import ChatMessage
from server.tts import TTSConfig
from server.ws.audio import AudioFormat, TurnAudio
from server.ws.server import ClientSession, DialogueServer, ServerConfig
from server.ws.states import State
from server.ws.turn_metrics import TurnMetrics

CHAR_DIR = Path(__file__).resolve().parent.parent / "server" / "characters"


# ----------------------------------------------------------------------
# 替身
# ----------------------------------------------------------------------


class FakeWS:
    remote_address = ("127.0.0.1", 1)

    def __init__(self) -> None:
        self.sent: list[object] = []

    async def send(self, data: object) -> None:
        self.sent.append(data)

    async def close(self) -> None:
        pass

    def json_messages(self) -> list[dict]:
        return [json.loads(x) for x in self.sent if isinstance(x, str)]


class CaptureLLM:
    """记录每次请求的消息，返回固定回复与 usage。"""

    def __init__(self) -> None:
        self.calls: list[list[ChatMessage]] = []

    async def chat(self, messages, *, turn_id=None, on_delta=None, **kw):
        self.calls.append(list(messages))

        class _Result:
            text = "记住啦，舰长喜欢猫。"
            model = "fake-model"
            usage = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
            first_token_ms = 1.0
            total_ms = 2.0
            finish_reason = "stop"

        if on_delta:
            on_delta(_Result.text)
        return _Result()


class FakeTTS:
    def __init__(self) -> None:
        self.config = TTSConfig()
        self.last_stream_sample_rate = 24000

    async def synthesize_stream(self, text, *, voice_id=None, speed=1.0, **kw):
        yield b"\x00" * 8192


def _card() -> CharacterCard:
    return CharacterCard.from_file(CHAR_DIR / "elysia.yaml")


def _audio() -> TurnAudio:
    turn = TurnAudio(format=AudioFormat(sample_rate=16000, channels=2))
    turn.append(0, np.zeros(8000, dtype="<i2").tobytes())
    return turn


# ----------------------------------------------------------------------
# 1. 存储
# ----------------------------------------------------------------------


def test_add_list_and_stats(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m.db")
    store.add("dev", MemoryCandidate("preference", "用户喜欢猫", "preference:猫"))
    store.add("dev", MemoryCandidate("relationship", "用户是程序员", "relationship:identity"))
    assert store.stats("dev").active == 2
    assert store.stats("dev").by_layer == {"preference": 1, "relationship": 1}
    assert {m.layer for m in store.list("dev")} == {"preference", "relationship"}


def test_same_content_twice_is_deduped(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m.db")
    first = store.add("dev", MemoryCandidate("preference", "用户喜欢猫", "preference:猫"))
    second = store.add("dev", MemoryCandidate("preference", "用户喜欢猫", "preference:猫"))
    assert first is not None and second is not None
    assert first.id == second.id
    assert len(store.list("dev")) == 1


def test_conflict_overwrites_and_keeps_version(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m.db")
    store.add("dev", MemoryCandidate("preference", "用户喜欢猫", "preference:猫"))
    updated = store.add("dev", MemoryCandidate("preference", "用户讨厌猫", "preference:猫"))
    assert updated is not None and updated.content == "用户讨厌猫"
    records = store.list("dev")
    assert len(records) == 1 and records[0].content == "用户讨厌猫"
    versions = store.versions(records[0].id)
    assert versions and versions[0]["old_content"] == "用户喜欢猫"
    assert versions[0]["new_content"] == "用户讨厌猫"


def test_delete_is_soft_and_hidden(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m.db")
    record = store.add("dev", MemoryCandidate("preference", "用户喜欢猫", "preference:猫"))
    assert record is not None
    assert store.delete("dev", record.id) is True
    assert store.list("dev") == []
    assert len(store.list("dev", include_deleted=True)) == 1
    assert store.stats("dev").deleted == 1
    assert store.search("dev", "猫") == []


def test_search_relevance_and_budget(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m.db")
    store.add("dev", MemoryCandidate("preference", "用户喜欢猫", "preference:猫"))
    store.add("dev", MemoryCandidate("preference", "用户讨厌香菜", "preference:香菜"))
    hits = store.search("dev", "猫")
    assert [r.content for r in hits] == ["用户喜欢猫"]
    assert store.search("dev", "量子力学") == []
    assert len(store.search("dev", "猫", max_chars=3)) == 1  # 至少给一条


def test_search_excludes_superseded_and_deleted(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m.db")
    store.add("dev", MemoryCandidate("preference", "用户喜欢猫", "preference:猫"))
    store.add("dev", MemoryCandidate("preference", "用户讨厌猫", "preference:猫"))
    hits = store.search("dev", "猫")
    assert [r.content for r in hits] == ["用户讨厌猫"]


def test_usage_record_and_summary(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m.db")
    for _ in range(2):
        store.record_usage(
            device_key="dev", turn_id="t1", model="fake",
            usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        )
    summary = store.usage_summary(device_key="dev", days=2)
    assert summary["totals"]["turns"] == 2
    assert summary["totals"]["prompt_tokens"] == 200
    assert summary["totals"]["completion_tokens"] == 40
    assert summary["days"] and summary["days"][0]["total_tokens"] == 240


# ----------------------------------------------------------------------
# 2. 提取
# ----------------------------------------------------------------------


def test_extract_preference() -> None:
    items = extract_memories("我最喜欢猫了")
    assert any(i.layer == "preference" and "猫" in i.content for i in items)


def test_extract_relationship_and_nickname() -> None:
    items = extract_memories("我是程序员，叫我阿哲")
    layers = {i.layer for i in items}
    assert "relationship" in layers
    texts = " ".join(i.content for i in items)
    assert "程序员" in texts and "阿哲" in texts


def test_extract_experience_commitment() -> None:
    items = extract_memories("记住我下周三考试")
    assert any("下周三" in i.content and i.layer == "experience" for i in items)


def test_questions_are_not_memories() -> None:
    assert extract_memories("我喜欢什么来着？") == []
    assert extract_memories("你知道我喜欢什么吗") == []


def test_noise_and_long_text_rejected() -> None:
    assert extract_memories("我喜欢你") == []          # 指代对象是角色，不是偏好
    assert extract_memories("我喜欢" + "很长" * 30) == []


def test_preference_stops_before_next_clause() -> None:
    items = extract_memories("我最喜欢猫了，记住我养了一只叫团子的猫")
    prefs = [i for i in items if i.layer == "preference"]
    assert prefs, items
    assert prefs[0].content == "用户喜欢猫"
    assert prefs[0].dedupe_key == "preference:猫"


def test_same_turn_dedupes_by_key() -> None:
    items = extract_memories("我喜欢猫，我真的很喜欢猫")
    keys = [i.dedupe_key for i in items]
    assert len(keys) == len(set(keys))


# ----------------------------------------------------------------------
# 3. 注入与预算
# ----------------------------------------------------------------------


def test_build_messages_injects_memory_into_user_only() -> None:
    card = _card()
    block = format_memories([])
    assert block == ""
    from server.dialogue.memory_store import MemoryRecord

    record = MemoryRecord(
        id=1, device_key="d", layer="preference", content="用户喜欢猫",
        dedupe_key="preference:猫", confidence=0.8, status="active",
        created_at=0.0, updated_at=0.0,
    )
    block = format_memories([record])
    msgs = build_messages(card, [], "今天天气怎么样", memory_block=block)
    assert "用户喜欢猫" in msgs[-1].content
    assert "用户喜欢猫" not in msgs[0].content  # system 保持稳定前缀


def test_estimate_tokens_reasonable() -> None:
    assert estimate_tokens("你好世界") >= 4
    assert estimate_tokens("hello world") >= 3
    assert estimate_tokens("") == 0


def test_fit_messages_drops_oldest_history() -> None:
    msgs = [ChatMessage("system", "规则" * 200)]
    msgs += [ChatMessage("user", "历史" * 100) for _ in range(5)]
    msgs.append(ChatMessage("user", "本轮" * 50))
    fitted = fit_messages(msgs, max_tokens=300)
    assert fitted[0].role == "system"
    assert fitted[-1].content.startswith("本轮")
    assert len(fitted) < len(msgs)


def test_fit_messages_keeps_system_and_last_user() -> None:
    msgs = [ChatMessage("system", "规则" * 300), ChatMessage("user", "本轮")]
    fitted = fit_messages(msgs, max_tokens=50)
    assert [m.role for m in fitted] == ["system", "user"]


def test_session_injects_memory_and_records_usage(tmp_path: Path) -> None:
    session = ConversationSession(
        _card(),
        CaptureLLM(),
        memory_lookup=lambda text: "【你记得的事】\n- 用户喜欢猫",
        max_prompt_tokens=100000,
    )
    record = asyncio.run(session.send("我今天想养只猫"))
    assert record.ok
    llm = session.client
    assert "用户喜欢猫" in llm.calls[0][-1].content
    assert record.usage["total_tokens"] == 120
    assert record.model == "fake-model"


def test_memory_prevents_empty_history_guard() -> None:
    """有长期记忆时，「你记得我吗」必须交给模型，而不是兜底说我们刚开始聊。"""
    session = ConversationSession(
        _card(),
        CaptureLLM(),
        memory_lookup=lambda text: "【你记得的事】\n- 用户叫阿哲",
    )
    record = asyncio.run(session.send("你还记得我吗"))
    assert not record.guarded
    assert record.assistant_text


# ----------------------------------------------------------------------
# 4. 服务端接线
# ----------------------------------------------------------------------


def _server(tmp_path: Path) -> tuple[DialogueServer, MemoryStore, MemoryStore]:
    memory = MemoryStore(tmp_path / "m.db")
    history = MemoryStore(tmp_path / "h.db") if False else None  # 占位，避免误用
    card = _card()
    server = DialogueServer(
        ServerConfig(),
        llm_client=CaptureLLM(),
        tts_client=FakeTTS(),
        card=card,
        memory_store=memory,
        metrics=TurnMetrics(tmp_path / "turns.jsonl"),
    )
    server.asr = object()
    return server, memory, memory


def test_server_extracts_then_injects_on_next_turn(tmp_path: Path) -> None:
    server, memory, _ = _server(tmp_path)
    # 预置一条无关记忆：让「猫」在语料里成为区分词（单条语料里任何词都不稀有）
    memory.add(
        "ai-pet-badge",
        MemoryCandidate("relationship", "用户住在杭州", "relationship:place"),
    )
    texts = iter(["我喜欢猫", "我家猫今天很乖"])

    server._transcribe_bytes = lambda wav: next(texts)  # noqa: SLF001
    client = ClientSession(ws=FakeWS(), session_id="s-mem", device_id="ai-pet-badge")

    async def run_turn() -> None:
        client.state.reset()
        client.state.to(State.RECORDING)
        client.new_turn()
        client.audio = _audio()
        await server._run_pipeline(client, client.turn_id, 0.0)  # noqa: SLF001
        await server._on_playback_done(  # noqa: SLF001
            client, {"received_bytes": client.expect_audio_bytes}
        )

    async def scenario() -> None:
        await run_turn()
        # 第一轮之后应有偏好记忆
        records = memory.list("ai-pet-badge")
        assert any("猫" in r.content for r in records), records

        await run_turn()

    asyncio.run(scenario())

    llm = server.llm
    assert len(llm.calls) == 2
    second_prompt = "\n".join(m.content for m in llm.calls[1])
    assert "用户喜欢猫" in second_prompt, second_prompt[:500]
    # usage 落库
    assert memory.usage_summary(device_key="ai-pet-badge")["totals"]["turns"] == 2
    # turns.jsonl 里有 usage 字段
    ends = [
        json.loads(line)
        for line in (tmp_path / "turns.jsonl").read_text(encoding="utf-8").splitlines()
        if json.loads(line)["phase"] == "end"
    ]
    assert ends and ends[0]["usage"]["total_tokens"] == 120
