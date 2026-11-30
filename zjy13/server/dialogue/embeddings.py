"""轻量嵌入 + 同义词规范化（零依赖、离线可跑）。

## 为什么不用预训练向量模型

zjy13 的运行环境刻意保持最小（httpx / websockets / numpy / PyYAML）。
bge / m3e 这类中文嵌入模型动辄 100MB+，还要 onnxruntime 或 torch；
而记忆库只有几十到几百条、单机陪伴场景，投入与收益不匹配。

本模块用两个**确定性**手段补「同义改写检索不到」：

1. **同义词规范化（词典）**：把「猫咪 / 小猫 / 喵」都归一成「猫」，
   「上班 / 打工」归成「工作」。规范后再走 BM25/TF-IDF，同义改写天然可召回。
   词表只收多字词条 —— 单字（爱 / 怕）歧义太大，宁缺勿滥。
2. **哈希 n-gram 嵌入**：字符 1~3 gram 做带符号哈希（signed hashing），
   按语料 IDF 加权后 L2 归一，得到 256 维稠密向量，余弦相似度作为第三路检索。
   它对「整词未命中、但片段高度重合」的改写更宽容（如「养猫」vs「猫」）。

## 明确的能力边界

- 词典覆盖的同义词 → 能召回；**词典外的近义/蕴含 → 仍然召回不到**；
- 哈希嵌入是**词形**层面的，不理解语义（「开心」和「难过」字面不像，就分不出来）；
- 要真正语义级检索，需要换成预训练嵌入模型；本模块的接口
  （``embedding_scores``）就是留给那天的替换点。

## 确定性

哈希用 blake2b + 固定 seed，跨进程/跨机器结果一致；不依赖 Python 的
``hash()``（它带随机盐，会让检索结果每次重启都变）。
"""

from __future__ import annotations

import hashlib
import math
import os
import re
from collections import Counter

import numpy as np

#: 同义词 → 规范词。只收多字词条：单字替换会把「可爱」改成「可喜欢」。
SYNONYMS: dict[str, str] = {
    # 宠物
    "猫咪": "猫", "小猫": "猫", "喵喵": "猫", "喵": "猫",
    "狗狗": "狗", "小狗": "狗", "汪": "狗",
    "兔子": "兔", "小兔": "兔",
    # 工作 / 学习
    "上班": "工作", "打工": "工作", "上班族": "工作", "加班": "工作",
    "上学": "学习", "读书": "学习", "念书": "学习",
    "测验": "考试", "考级": "考试", "笔试": "考试",
    "毕业": "毕业", "论文": "论文",
    # 喜好 / 情绪
    "喜爱": "喜欢", "中意": "喜欢", "钟意": "喜欢", "爱好": "喜欢",
    "厌恶": "讨厌", "反感": "讨厌", "烦人": "讨厌",
    "恐惧": "害怕", "惊恐": "害怕", "畏惧": "害怕",
    "开心": "开心", "高兴": "开心", "快乐": "开心",
    "难过": "难过", "伤心": "难过", "低落": "难过",
    "疲惫": "累", "疲劳": "累", "好累": "累",
    # 居住 / 地点
    "居住": "住", "家住": "住",
    "故乡": "老家", "家乡": "老家",
    # 食物
    "香菜": "香菜", "芫荽": "香菜",
    "火锅": "火锅", "麻辣烫": "火锅",
    "奶茶": "奶茶", "珍珠奶茶": "奶茶",
    "咖啡": "咖啡", "拿铁": "咖啡",
    # 时间 / 约定
    "明天": "明天", "明日": "明天",
    "周末": "周末", "双休": "周末",
    "约定": "约定", "说好": "约定", "约好": "约定", "讲好": "约定",
    "记住": "记住", "记得": "记住", "别忘了": "记住",
    # 称呼
    "名字": "名字", "姓名": "名字", "称呼": "称呼",
    "舰长": "舰长", "主人": "主人",
    # 游戏 / 爱好
    "游戏": "游戏", "打游戏": "游戏", "玩游戏": "游戏",
    "动漫": "动漫", "动画": "动漫", "二次元": "动漫",
    "音乐": "音乐", "听歌": "音乐",
    "运动": "运动", "健身": "运动", "跑步": "运动",
    # 其他常见
    "手机": "手机", "电话": "电话",
    "生日": "生日", "出生": "生日",
    "公司": "公司", "单位": "公司",
    "杭州": "杭州", "上海": "上海", "北京": "北京",
}

_MAX_SYNONYM_LEN = max(len(word) for word in SYNONYMS)

_CLEAN_RE = re.compile(r"[，。！？、,.!?；;：:（）()\[\]【】\"'“”‘’]+")

DEFAULT_DIM = 256
DEFAULT_NGRAMS = (1, 2, 3)


def canonicalize(text: str) -> str:
    """把同义词替换成规范词（最长匹配优先）。

    只做**一次**替换：先把长词换成规范词，再处理短词，避免
    「猫咪」先被「喵」之类短词切碎。
    """
    cleaned = _CLEAN_RE.sub("", text or "")
    if not cleaned:
        return ""
    result: list[str] = []
    index = 0
    while index < len(cleaned):
        matched = None
        for size in range(min(_MAX_SYNONYM_LEN, len(cleaned) - index), 0, -1):
            piece = cleaned[index : index + size]
            if piece in SYNONYMS:
                matched = piece
                break
        if matched is not None:
            result.append(SYNONYMS[matched])
            index += len(matched)
        else:
            result.append(cleaned[index])
            index += 1
    return "".join(result)


def _ngrams(text: str, sizes: tuple[int, ...]) -> list[str]:
    """字符 n-gram（英文/数字先按词，再按整词参与）。

    单字词（「猫」「累」）不足最小 n 时退回单字，否则短查询会得到零向量。
    """
    cleaned = canonicalize(text).lower()
    grams: list[str] = []
    for token in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", cleaned):
        if token.isascii():
            grams.append(token)
            continue
        produced = False
        for size in sizes:
            if len(token) < size:
                continue
            produced = True
            grams.extend(token[i : i + size] for i in range(len(token) - size + 1))
        if not produced:
            grams.append(token)
    return grams


def _hash_bucket(gram: str, dim: int, seed: int) -> tuple[int, float]:
    digest = hashlib.blake2b(
        f"{seed}:{gram}".encode("utf-8"), digest_size=8
    ).digest()
    value = int.from_bytes(digest, "little")
    return value % dim, (1.0 if (value >> 63) & 1 else -1.0)


class HashingEmbedder:
    """带符号哈希的 n-gram 嵌入（IDF 加权 + L2 归一）。"""

    def __init__(
        self,
        dim: int = DEFAULT_DIM,
        ngrams: tuple[int, ...] = DEFAULT_NGRAMS,
        seed: int = 0x5EED,
    ) -> None:
        self.dim = max(32, int(dim))
        self.ngrams = tuple(ngrams)
        self.seed = seed

    # ------------------------------------------------------------------

    def _counts(self, text: str) -> Counter:
        return Counter(_ngrams(text, self.ngrams))

    def _raw(self, counts: Counter, idf: np.ndarray) -> np.ndarray:
        vector = np.zeros(self.dim, dtype=np.float64)
        for gram, tf in counts.items():
            bucket, sign = _hash_bucket(gram, self.dim, self.seed)
            vector[bucket] += sign * (1.0 + math.log(tf)) * idf[bucket]
        return vector

    def fit_transform(self, docs: list[str]) -> np.ndarray:
        """按语料 IDF 编码，返回 (N, dim) 的 L2 归一矩阵。"""
        if not docs:
            return np.zeros((0, self.dim), dtype=np.float64)
        counts = [self._counts(doc) for doc in docs]
        df = np.zeros(self.dim, dtype=np.float64)
        for counter in counts:
            seen = {_hash_bucket(g, self.dim, self.seed)[0] for g in counter}
            for bucket in seen:
                df[bucket] += 1
        idf = np.log((len(docs) + 1) / (df + 1.0)) + 1.0
        matrix = np.zeros((len(docs), self.dim), dtype=np.float64)
        for i, counter in enumerate(counts):
            vector = self._raw(counter, idf)
            norm = np.linalg.norm(vector)
            matrix[i] = vector / norm if norm > 0 else vector
        self._idf = idf
        return matrix

    def transform(self, query: str) -> np.ndarray:
        """编码单条查询（需要先 ``fit_transform`` 建立 IDF）。"""
        idf = getattr(self, "_idf", np.ones(self.dim, dtype=np.float64))
        vector = self._raw(self._counts(query), idf)
        norm = np.linalg.norm(vector)
        return vector / norm if norm > 0 else vector


def embedding_scores(
    query: str,
    docs: list[str],
    *,
    dim: int | None = None,
) -> list[float]:
    """查询与每篇文档的余弦相似度（0~1 截断）。"""
    if not docs or not query.strip():
        return [0.0] * len(docs)
    if os.environ.get("MEMORY_EMBED", "1").strip().lower() in {"0", "false", "off", "no"}:
        return [0.0] * len(docs)
    try:
        dim_value = int(os.environ.get("MEMORY_EMBED_DIM", dim or DEFAULT_DIM))
    except (TypeError, ValueError):
        dim_value = dim or DEFAULT_DIM
    embedder = HashingEmbedder(dim=dim_value)
    matrix = embedder.fit_transform(docs)
    query_vector = embedder.transform(query)
    if not np.any(query_vector):
        return [0.0] * len(docs)
    scores = matrix @ query_vector
    return [float(max(0.0, min(1.0, score))) for score in scores]


__all__ = [
    "DEFAULT_DIM",
    "HashingEmbedder",
    "SYNONYMS",
    "canonicalize",
    "embedding_scores",
]
