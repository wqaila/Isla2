"""轻量嵌入 + 同义词规范化的回归锁。

这里锁的是**可解释的确定性**：

1. 规范词：猫咪→猫、上班→工作，且不会把「可爱」改坏；
2. 哈希嵌入：维度固定、L2 归一、同文同向量（跨进程一致）；
3. 相似度：同义/同形 > 无关；单字查询也能命中；
4. 三路融合：同义改写能被 `rank` / `MemoryStore.search` 召回；
5. 开关：`MEMORY_EMBED=0` 时嵌入路径关闭（退回两路）。
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from server.dialogue.embeddings import HashingEmbedder, canonicalize, embedding_scores
from server.dialogue.memory_store import MemoryCandidate, MemoryStore
from server.dialogue.retrieval import rank, terms


# ----------------------------------------------------------------------
# 1. 同义词规范化
# ----------------------------------------------------------------------


def test_canonicalize_pet_and_work() -> None:
    assert canonicalize("猫咪") == "猫"
    assert canonicalize("小猫") == "猫"
    assert canonicalize("上班") == "工作"
    assert canonicalize("打工") == "工作"


def test_canonicalize_longest_match_first() -> None:
    # 「猫咪」必须先整体匹配，不能被「喵」之类短词切碎
    assert canonicalize("猫咪很可爱") == "猫很可爱"


def test_canonicalize_does_not_corrupt_common_words() -> None:
    # 只收多字词条：单字「爱」不参与替换
    assert canonicalize("可爱") == "可爱"
    assert canonicalize("爱好") == "喜欢"


def test_canonicalize_idempotent_and_empty() -> None:
    once = canonicalize("猫咪上班")
    assert canonicalize(once) == once
    assert canonicalize("") == ""
    assert canonicalize("，。！") == ""


def test_terms_use_canonical_form() -> None:
    assert "猫" in terms("猫咪")
    assert "工作" in terms("上班")


# ----------------------------------------------------------------------
# 2. 哈希嵌入
# ----------------------------------------------------------------------


def test_embedding_dim_and_norm() -> None:
    embedder = HashingEmbedder(dim=64)
    matrix = embedder.fit_transform(["用户喜欢猫", "用户是程序员"])
    assert matrix.shape == (2, 64)
    assert np.allclose(np.linalg.norm(matrix, axis=1), 1.0)


def test_embedding_is_deterministic() -> None:
    text = "用户养了一只叫团子的猫"
    v1 = HashingEmbedder(dim=32).fit_transform([text])[0]
    v2 = HashingEmbedder(dim=32).fit_transform([text])[0]
    assert np.allclose(v1, v2)


def test_embedding_similarity_prefers_related() -> None:
    scores = embedding_scores("养猫", ["用户养了一只叫团子的猫", "用户是程序员"])
    assert scores[0] > scores[1]


def test_embedding_handles_single_char_query() -> None:
    scores = embedding_scores("猫", ["用户喜欢猫", "用户住在杭州"])
    assert scores[0] > 0.2
    assert scores[1] < scores[0]


def test_embedding_disabled_by_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEMORY_EMBED", "0")
    assert embedding_scores("猫", ["用户喜欢猫"]) == [0.0]


# ----------------------------------------------------------------------
# 3. 三路融合 + 存储层
# ----------------------------------------------------------------------


def test_rank_matches_synonym_query() -> None:
    docs = ["用户喜欢猫", "用户是程序员", "用户住在杭州"]
    ranked = rank("猫咪", docs)
    assert ranked and ranked[0].index == 0
    assert ranked[0].strong is True


def test_rank_matches_work_synonym() -> None:
    docs = ["用户住在杭州", "用户在杭州工作"]
    ranked = rank("上班", docs)
    assert ranked and ranked[0].index == 1


def test_rank_embedding_sim_exposed() -> None:
    ranked = rank("养猫", ["用户养了一只叫团子的猫", "用户是程序员"])
    assert ranked[0].embedding_sim > 0


def _store(tmp_path: Path) -> MemoryStore:
    store = MemoryStore(tmp_path / "m.db")
    store.add("dev", MemoryCandidate("preference", "用户喜欢猫", "preference:猫"))
    store.add("dev", MemoryCandidate("relationship", "用户是程序员", "relationship:identity"))
    store.add("dev", MemoryCandidate("relationship", "用户在杭州工作", "relationship:place"))
    return store


def test_store_search_synonym(tmp_path: Path) -> None:
    hits = _store(tmp_path).search("dev", "猫咪")
    assert hits and hits[0].content == "用户喜欢猫"


def test_store_search_synonym_work(tmp_path: Path) -> None:
    hits = _store(tmp_path).search("dev", "上班")
    assert hits and "工作" in hits[0].content


def test_store_search_unrelated_still_empty(tmp_path: Path) -> None:
    assert _store(tmp_path).search("dev", "量子力学") == []
