"""纯 Python 的混合检索：BM25 + TF-IDF + RRF。

## 为什么不用 sklearn / 向量库

zjy13 的运行依赖刻意保持最小（httpx / websockets / numpy / PyYAML）。
记忆条数在几十到几百量级，TF-IDF 与 BM25 在纯 Python 里几十行就能算完，
没必要为它引入 scikit-learn 或常驻几百 MB 的向量库。
zjy9 的混合检索思路（TF-IDF + BM25 + RRF 融合）证明有效，这里按同样思路重写。

## 分词

没有中文分词器，也不引入：用「单字 + 相邻二元组」作为 term。

- 二元组承载语义（"喜欢"、"团子"），是主要信号；
- 单字兜底短查询（"猫""妈"），否则单字查询与任何二元组都不相交；
- 英文/数字按词（小写）。

常见单字（"用""户"）的 IDF 天然很低，不会压过真正的关键词。

## 融合

两路各自排序后做 RRF（Reciprocal Rank Fusion）：

    rrf(d) = Σ 1 / (k + rank_i(d)),  k = 60

RRF 只看名次、不看分数尺度，省掉「BM25 与余弦如何归一」的调参。
最终分 = 名次融合 × 查询词覆盖率 × 层权重 × 置信度 × 时间衰减，
其中覆盖率是硬门槛：只命中 1 个常见字的长记忆不会因为"字多"排到前面。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from .embeddings import canonicalize, embedding_scores

_CLEAN_RE = re.compile(r"[，。！？、,.!?；;：:（）()\[\]【】\"'“”‘’]+")
_TOKEN_RE = re.compile(r"[a-zA-Z0-9]+|[\u4e00-\u9fff]+")

RRF_K = 60
#: 嵌入相似度达到该值才算「强信号」（词典外改写的主要召回来源）。
EMBEDDING_STRONG = 0.75
#: 低于该值的嵌入相似度不参与名次融合（避免哈希碰撞制造出无关候选）。
EMBEDDING_MIN = 0.20


def terms(text: str) -> list[str]:
    """把文本切成检索词：中文单字 + 二元组，英文/数字按词。

    先做同义词规范化：这样「猫咪」与「猫」在 BM25/TF-IDF 层面就是同一个词。
    """
    cleaned = _CLEAN_RE.sub("", canonicalize(text or ""))
    out: list[str] = []
    for token in _TOKEN_RE.findall(cleaned):
        if token.isascii():
            out.append(token.lower())
            continue
        out.extend(token)
        out.extend(token[i : i + 2] for i in range(len(token) - 1))
    return out


def _doc_stats(docs: list[str]) -> tuple[list[Counter], list[int], Counter, float]:
    tfs = [Counter(terms(d)) for d in docs]
    lens = [sum(tf.values()) for tf in tfs]
    df: Counter = Counter()
    for tf in tfs:
        df.update(tf.keys())
    avgdl = (sum(lens) / len(lens)) if lens else 0.0
    return tfs, lens, df, avgdl


def bm25_scores(
    query: str,
    docs: list[str],
    *,
    k1: float = 1.5,
    b: float = 0.75,
) -> list[float]:
    """BM25 分数（长度归一化，避免长记忆靠字数占优）。"""
    if not docs:
        return []
    tfs, lens, df, avgdl = _doc_stats(docs)
    n = len(docs)
    q_terms = Counter(terms(query))
    scores: list[float] = []
    for tf, dl in zip(tfs, lens):
        score = 0.0
        for term, qf in q_terms.items():
            f = tf.get(term, 0)
            if not f:
                continue
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            denom = f + k1 * (1 - b + b * dl / (avgdl or 1.0))
            score += idf * (f * (k1 + 1) / denom) * qf
        scores.append(score)
    return scores


def tfidf_scores(query: str, docs: list[str]) -> list[float]:
    """TF-IDF 余弦相似度。"""
    if not docs:
        return []
    tfs, _, df, _ = _doc_stats(docs)
    n = len(docs)

    def idf(term: str) -> float:
        return math.log((n + 1) / (df.get(term, 0) + 1)) + 1.0

    q_tf = Counter(terms(query))
    q_vec = {t: (1 + math.log(c)) * idf(t) for t, c in q_tf.items()}
    q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0

    scores: list[float] = []
    for tf in tfs:
        d_vec = {t: (1 + math.log(c)) * idf(t) for t, c in tf.items()}
        d_norm = math.sqrt(sum(v * v for v in d_vec.values())) or 1.0
        dot = sum(w * d_vec.get(t, 0.0) for t, w in q_vec.items())
        scores.append(dot / (q_norm * d_norm))
    return scores


def coverage(query: str, doc: str) -> float:
    """查询词在文档中的覆盖率（0~1），用作硬门槛的一部分。"""
    q = set(terms(query))
    if not q:
        return 0.0
    d = set(terms(doc))
    return len(q & d) / len(q)


def _informative(term: str, df: Counter, n_docs: int) -> bool:
    """该词是否足以构成"强信号"。"""
    d = df.get(term, 0)
    if d >= n_docs:
        return False
    if len(term) >= 2:
        return True
    return d <= max(1, n_docs // 2)


@dataclass(slots=True)
class Ranked:
    index: int
    score: float          # 0~1，已归一
    coverage: float
    strong: bool = False  # 命中二元组/稀有词，或嵌入相似度足够高
    embedding_sim: float = 0.0
    bm25_rank: int | None = None
    tfidf_rank: int | None = None
    embedding_rank: int | None = None


def rank(query: str, docs: list[str], *, min_coverage: float = 0.0) -> list[Ranked]:
    """三路混合排序（BM25 + TF-IDF + 哈希嵌入），返回归一化候选。"""
    if not docs or not query.strip():
        return []
    bm25 = bm25_scores(query, docs)
    tfidf = tfidf_scores(query, docs)
    embedding = embedding_scores(query, docs)

    tfs, _, df, _ = _doc_stats(docs)
    q_terms = set(terms(query))

    def order(scores: list[float], *, floor: float = 1e-12) -> dict[int, int]:
        paired = sorted(
            ((i, s) for i, s in enumerate(scores) if s > floor),
            key=lambda p: (-p[1], p[0]),
        )
        return {i: pos for pos, (i, _) in enumerate(paired)}

    bm25_rank = order(bm25)
    tfidf_rank = order(tfidf)
    # 嵌入只在高相似时参与名次：哈希碰撞会产生 0.01 量级的噪声
    embedding_rank = order(embedding, floor=EMBEDDING_MIN)

    results: list[Ranked] = []
    for i in range(len(docs)):
        rrf = 0.0
        if i in bm25_rank:
            rrf += 1.0 / (RRF_K + bm25_rank[i] + 1)
        if i in tfidf_rank:
            rrf += 1.0 / (RRF_K + tfidf_rank[i] + 1)
        if i in embedding_rank:
            rrf += 1.0 / (RRF_K + embedding_rank[i] + 1)
        if rrf <= 0:
            continue
        cov = coverage(query, docs[i])
        if cov < min_coverage:
            continue
        matched = q_terms & set(tfs[i])
        # 强信号：命中了「不是每条记忆都有」的词，且它是二元组/英文词，
        # 或该单字在语料里确实稀少；或嵌入相似度足够高（词典外改写）。
        strong = any(
            _informative(t, df, len(docs)) for t in matched
        ) or embedding[i] >= EMBEDDING_STRONG
        results.append(
            Ranked(
                index=i,
                score=rrf,
                coverage=cov,
                strong=strong,
                embedding_sim=round(embedding[i], 4),
                bm25_rank=bm25_rank.get(i),
                tfidf_rank=tfidf_rank.get(i),
                embedding_rank=embedding_rank.get(i),
            )
        )

    if not results:
        return []
    best = max(r.score for r in results) or 1.0
    for item in results:
        # 名次融合归一 × (0.5 + 0.5×覆盖率)：只命中一个常见字的长文不会靠"词多"胜出
        item.score = (item.score / best) * (0.5 + 0.5 * item.coverage)
    results.sort(key=lambda r: (-r.score, r.index))
    return results


__all__ = [
    "Ranked",
    "bm25_scores",
    "coverage",
    "rank",
    "terms",
    "tfidf_scores",
]
