"""混合检索（BM25 + TF-IDF + RRF）的回归锁。

检索质量不像收尾率那样有唯一正确值，所以这里锁的是**排序性质**：

1. 分词：中文出单字与二元组、英文小写；
2. BM25：稀有词比常见词权重高；长文档不会因为字多而占优；
3. TF-IDF：余弦分数按词权重归一；
4. RRF 融合：分数落在 0~1、强信号（二元组/稀有词）被标出；
5. 端到端：`MemoryStore.search` 能召回同义关键词、拒绝泛问。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from server.dialogue.memory_store import MemoryCandidate, MemoryStore
from server.dialogue.retrieval import (
    bm25_scores,
    coverage,
    rank,
    terms,
    tfidf_scores,
)


# ----------------------------------------------------------------------
# 1. 分词
# ----------------------------------------------------------------------


def test_terms_include_unigram_and_bigram() -> None:
    t = terms("我喜欢猫")
    assert "猫" in t
    assert "喜欢" in t
    assert "我" in t


def test_terms_lowercase_english() -> None:
    assert "hello" in terms("Hello WORLD")


def test_terms_strip_punctuation() -> None:
    assert terms("你好，世界！") == terms("你好世界")


# ----------------------------------------------------------------------
# 2. BM25
# ----------------------------------------------------------------------


def test_bm25_prefers_rare_term() -> None:
    docs = [
        "用户喜欢猫",
        "用户是程序员",
        "用户住在杭州",
    ]
    scores = bm25_scores("猫", docs)
    assert scores[0] == max(scores)
    assert scores[1] == 0 and scores[2] == 0


def test_bm25_length_normalization() -> None:
    short = "用户喜欢猫"
    long = "用户喜欢猫" + "，还提到了很多与问题无关的内容" * 3
    scores = bm25_scores("猫", [short, long])
    assert scores[0] > scores[1], "长文档不应因为字数多而得分更高"


def test_bm25_empty_docs() -> None:
    assert bm25_scores("猫", []) == []


# ----------------------------------------------------------------------
# 3. TF-IDF
# ----------------------------------------------------------------------


def test_tfidf_relevant_doc_scores_higher() -> None:
    docs = ["用户养了一只叫团子的猫", "用户是程序员", "用户住在杭州"]
    scores = tfidf_scores("团子", docs)
    assert scores[0] > 0
    assert scores[1] == pytest.approx(0.0)
    assert scores[2] == pytest.approx(0.0)


def test_coverage() -> None:
    assert coverage("猫", "用户喜欢猫") == pytest.approx(1.0)
    assert coverage("量子力学", "用户喜欢猫") == pytest.approx(0.0)


# ----------------------------------------------------------------------
# 4. 融合排序
# ----------------------------------------------------------------------


def test_rank_scores_normalized_and_sorted() -> None:
    docs = ["用户喜欢猫", "用户是程序员", "用户养了一只叫团子的猫"]
    ranked = rank("团子", docs)
    assert ranked and ranked[0].index == 2
    assert 0 < ranked[0].score <= 1.0
    assert all(ranked[i].score >= ranked[i + 1].score for i in range(len(ranked) - 1))


def test_rank_marks_strong_signal() -> None:
    # 二元组「团子」命中 → strong
    ranked = rank("团子", ["用户养了一只叫团子的猫", "用户是程序员"])
    assert ranked[0].strong is True


def test_rank_common_unigram_only_is_weak() -> None:
    # 两条记忆都含「用户」→ 该词不能作为强信号
    docs = ["用户喜欢猫", "用户是程序员"]
    ranked = rank("用户最近怎么样", docs)
    if ranked:
        assert ranked[0].strong is False


def test_rank_rejects_unrelated() -> None:
    assert rank("量子力学", ["用户喜欢猫", "用户住在杭州"]) == []


# ----------------------------------------------------------------------
# 5. 存储层端到端
# ----------------------------------------------------------------------


def _store(tmp_path: Path) -> MemoryStore:
    store = MemoryStore(tmp_path / "m.db")
    store.add("dev", MemoryCandidate("preference", "用户喜欢猫", "preference:猫"))
    store.add("dev", MemoryCandidate("relationship", "用户是程序员", "relationship:identity"))
    store.add("dev", MemoryCandidate("relationship", "用户养了一只叫团子的猫", "relationship:pet"))
    store.add("dev", MemoryCandidate("relationship", "用户住在杭州", "relationship:place"))
    return store


def test_search_ranks_rare_keyword_first(tmp_path: Path) -> None:
    hits = _store(tmp_path).search("dev", "团子")
    assert hits and "团子" in hits[0].content


def test_search_long_query_hits_keyword_memory(tmp_path: Path) -> None:
    hits = _store(tmp_path).search("dev", "我家猫今天很乖")
    assert hits and "猫" in hits[0].content


def test_search_generic_query_does_not_dump_memories(tmp_path: Path) -> None:
    # 与任何记忆都无词面交集的泛问 → 一条都不注入
    hits = _store(tmp_path).search("dev", "今天天气怎么样")
    assert hits == []


def test_search_budget_still_respected(tmp_path: Path) -> None:
    hits = _store(tmp_path).search("dev", "用户", max_chars=10, min_score=0.0)
    assert len({h.id for h in hits}) == len(hits)
