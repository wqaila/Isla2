"""从一轮对话里提取「值得长期记住」的信息（规则版）。

## 为什么先规则、不先 LLM

1. 板上链路每轮已经 9~20 秒，再加一次提取调用会把延迟和成本抬上去；
2. 规则版**可解释、可测试、零成本**，适合先把「提取 → 去重 → 注入」这条链路跑通；
3. 以后换 LLM 提取只需要替换 ``extract_memories`` 的实现，存储/检索不用动。

代价是召回有限：只认「我喜欢/我是/我住在/我们约定/记住…」这类显式表达。
宁可少记，也不要记错 —— 陪伴型应用里，编造用户信息的伤害远大于遗忘。

## 四类信号

| layer | 例 | dedupe_key |
|---|---|---|
| ``preference`` | 我喜欢猫 / 我讨厌香菜 | ``preference:猫`` |
| ``relationship`` | 我是程序员 / 我住在杭州 / 叫我阿哲 | ``relationship:identity`` 等 |
| ``experience`` | 我们说好周末去爬山 / 记住我下周三考试 | ``experience:<内容摘要>`` |
| —— | 提问句（"我喜欢什么来着？"）一律不提取 | —— |

同一 ``dedupe_key`` 再次出现会在存储层覆盖旧值并留版本（见 ``memory_store``）。
"""

from __future__ import annotations

import hashlib
import re
from typing import Iterable

from .memory_store import MemoryCandidate

MAX_OBJECT_CHARS = 40
MAX_PER_TURN = 3

#: 明显是提问/反问，不是陈述
_QUESTION_HINTS = ("吗", "呢", "什么", "为什么", "怎么", "哪", "谁", "多少", "？", "?")

#: 宾语里出现这些说明指代不清，记了反而是噪音
_VAGUE = {"这个", "那个", "这些", "那些", "什么", "东西", "事", "事情", "人"}

_PREFERENCE_RE = re.compile(
    r"我(?:很|最|超|特别|有点|真的)?"
    r"(?P<verb>喜欢|爱|讨厌|不喜欢|害怕|怕|想要|想买|想吃|希望)"
    r"(?P<obj>[^，。！？,.!?；;\n]{1,40})"
)

_RELATIONSHIP_RULES: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"我(?:是一名|是一个|是个|是)(?P<obj>[^，。！？,.!?；;\n]{1,40})"), "identity", "用户是{obj}"),
    # 「住在/来自」后直接是地点；「在…工作/上学」必须带后缀，
    # 否则「我在想事情」会被误记成「用户在 想事情」。
    (re.compile(r"我(?:住在|来自)(?P<obj>[^，。！？,.!?；;\n]{1,40})"), "place", "用户在{obj}"),
    (
        re.compile(
            r"我在(?P<obj>[^，。！？,.!?；;\n]{1,40}?)(?:工作|上班|读书|上学)"
        ),
        "place",
        "用户在{obj}",
    ),
    (re.compile(r"我(?:养了|养着|有一只|有一条)(?P<obj>[^，。！？,.!?；;\n]{1,40})"), "pet", "用户养了{obj}"),
    (re.compile(r"叫我(?P<obj>[^，。！？,.!?；;\n]{1,20})"), "nickname", "用户希望被称呼为{obj}"),
    (re.compile(r"我的名字(?:是|叫)(?P<obj>[^，。！？,.!?；;\n]{1,20})"), "name", "用户的名字是{obj}"),
)

_EXPERIENCE_RULES: tuple[re.Pattern[str], ...] = (
    re.compile(r"记住[了]?[:：]?(?P<obj>[^。！？\n]{2,60})"),
    re.compile(r"(?:别忘了|帮我记着|记一下)[:：]?(?P<obj>[^。！？\n]{2,60})"),
    re.compile(r"我们(?:说好|约定|约好|讲好)[了]?(?P<obj>[^。！？\n]{2,60})"),
    re.compile(r"我(?:答应|承诺)(?:你|过你)?(?P<obj>[^。！？\n]{2,60})"),
)


def _clean(obj: str) -> str:
    text = (obj or "").strip()
    text = re.sub(r"^(?:了|着|过|的)+", "", text)
    text = re.sub(r"(?:了|吧|呀|啊|哦|呢|啦|嘛)+$", "", text)
    return text.strip(" ，。！？,.!?；;、")


def _is_noise(obj: str) -> bool:
    # 正则最多取 40 字；取满 40 字说明原文很可能更长、被截断了，宁可不记
    if not obj or len(obj) >= MAX_OBJECT_CHARS:
        return True
    if any(hint in obj for hint in _QUESTION_HINTS):
        return True
    if obj in _VAGUE:
        return True
    if obj.startswith(("你", "他", "她", "它")):
        return True
    return False


def _slug(text: str, limit: int = 24) -> str:
    cleaned = re.sub(r"[\s，。！？,.!?；;：:（）()\"'“”‘’]+", "", text)
    return cleaned[:limit]


def _experience_key(content: str) -> str:
    digest = hashlib.sha1(content.encode("utf-8")).hexdigest()[:10]
    return f"experience:{digest}"


def extract_memories(
    user_text: str, reply: str = ""  # noqa: ARG001 - 预留：以后从回复里提取角色承诺
) -> list[MemoryCandidate]:
    """从用户这一轮的话里提取候选记忆（最多 3 条，去重后按 confidence 排序）。"""
    text = (user_text or "").strip()
    if not text or len(text) > 200:
        return []

    found: dict[str, MemoryCandidate] = {}

    def put(candidate: MemoryCandidate) -> None:
        if len(found) >= MAX_PER_TURN:
            return
        found.setdefault(candidate.dedupe_key, candidate)

    for match in _PREFERENCE_RE.finditer(text):
        verb = match.group("verb")
        obj = _clean(match.group("obj"))
        # 一句话里塞了两个诉求时（"我喜欢猫了，记住我养了只猫"），
        # 宾语会把后半句一起吞掉；在「记住/别忘了…」处截断。
        for stop in ("记住", "别忘了", "帮我记", "记一下", "我们约定"):
            index = obj.find(stop)
            if index > 0:
                obj = _clean(obj[:index])
                break
        if len(obj) > 20:  # 偏好宾语过长几乎都是没断句的串话
            continue
        if _is_noise(obj):
            continue
        # 同一宾语不同极性 → 同一个 dedupe_key，新值覆盖旧值
        polarity = {
            "喜欢": "喜欢", "爱": "喜欢", "最": "喜欢",
            "讨厌": "讨厌", "不喜欢": "讨厌", "怕": "害怕", "害怕": "害怕",
            "想要": "想要", "想买": "想要", "想吃": "想要", "希望": "希望",
        }.get(verb, verb)
        content = f"用户{polarity}{obj}"
        put(
            MemoryCandidate(
                layer="preference",
                content=content,
                dedupe_key=f"preference:{_slug(obj)}",
                confidence=0.75,
                source=text[:200],
            )
        )

    for pattern, slot, template in _RELATIONSHIP_RULES:
        for match in pattern.finditer(text):
            obj = _clean(match.group("obj"))
            if _is_noise(obj):
                continue
            put(
                MemoryCandidate(
                    layer="relationship",
                    content=template.format(obj=obj),
                    dedupe_key=f"relationship:{slot}",
                    confidence=0.8,
                    source=text[:200],
                )
            )

    for pattern in _EXPERIENCE_RULES:
        for match in pattern.finditer(text):
            obj = _clean(match.group("obj"))
            if _is_noise(obj) or len(obj) < 2:
                continue
            content = f"用户要求记住：{obj}"
            put(
                MemoryCandidate(
                    layer="experience",
                    content=content,
                    dedupe_key=_experience_key(content),
                    confidence=0.65,
                    source=text[:200],
                )
            )

    ordered = sorted(found.values(), key=lambda c: c.confidence, reverse=True)
    return ordered[:MAX_PER_TURN]


def merge_candidates(
    batches: Iterable[list[MemoryCandidate]],
) -> list[MemoryCandidate]:
    """合并多批候选并按 dedupe_key 去重（保留 confidence 更高者）。"""
    merged: dict[str, MemoryCandidate] = {}
    for batch in batches:
        for item in batch:
            current = merged.get(item.dedupe_key)
            if current is None or item.confidence > current.confidence:
                merged[item.dedupe_key] = item
    return sorted(merged.values(), key=lambda c: c.confidence, reverse=True)


__all__ = ["extract_memories", "merge_candidates", "MAX_PER_TURN"]
