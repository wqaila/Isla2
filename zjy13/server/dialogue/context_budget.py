"""上下文 token 预算：估算 + 裁剪。

## 为什么需要

在此之前，上下文约束只有两处：历史按**条数**（20 条）裁剪、记忆按**字符**注入。
条数与字符都不是 token —— 同一段话，中文与英文的 token 比可差 3 倍。
后果只有两种：要么被模型静默截断（丢人设/丢前文），要么白付 token 钱。

本模块给一个**保守**的估算与一条明确的裁剪顺序：

1. 保留 system（角色卡是身份，不能裁）；
2. 保留本轮 user（否则请求无意义）；
3. 从**最旧**的历史开始丢，直到进预算；
4. 若仍超预算，最后才裁记忆块（记忆可以少给，但不能不给角色卡）。

估算口径：中文 1 字 ≈ 1 token，拉丁文/数字 4 字符 ≈ 1 token，另加每条消息 4 token
的结构开销。**刻意偏高**：宁可少带一点历史，也不要被服务端静默截断。
"""

from __future__ import annotations

import math
import re
from typing import Sequence
_CJK = re.compile(r"[\u4e00-\u9fff]")
_NON_CJK = re.compile(r"[^\u4e00-\u9fff]")
_PER_MESSAGE_OVERHEAD = 4


def estimate_tokens(text: str) -> int:
    """估算一段文本的 token 数（偏保守）。"""
    if not text:
        return 0
    cjk = len(_CJK.findall(text))
    rest = len(_NON_CJK.findall(text))
    return cjk + math.ceil(rest / 4)


def estimate_messages(messages) -> int:
    """估算整个消息列表的 token 数。"""
    total = 0
    count = 0
    for msg in messages:
        total += estimate_tokens(getattr(msg, "content", "") or "")
        count += 1
    return total + count * _PER_MESSAGE_OVERHEAD


def fit_messages(
    messages: Sequence,
    max_tokens: int,
    *,
    memory_marker: str = "【你记得的事",
) -> list:
    """在预算内裁剪消息列表（返回新列表，不修改入参）。

    裁剪顺序：最旧的历史 → 记忆块（整块拿掉）→ 仍超则继续丢历史。
    system 与本轮 user 永远不会被丢弃。
    """
    if max_tokens <= 0 or not messages:
        return list(messages)

    msgs = list(messages)
    if estimate_messages(msgs) <= max_tokens:
        return msgs

    has_system = getattr(msgs[0], "role", "") == "system"
    has_user = getattr(msgs[-1], "role", "") == "user"

    system = msgs[0] if has_system else None
    last_user = msgs[-1] if has_user else None
    if system is not None and last_user is not None:
        middle = msgs[1:-1]
    elif system is not None:
        middle = msgs[1:]
    elif last_user is not None:
        middle = msgs[:-1]
    else:
        middle = msgs[:]

    def assemble(user_msg) -> list:
        out = []
        if system is not None:
            out.append(system)
        out.extend(middle)
        if user_msg is not None:
            out.append(user_msg)
        return out

    # 1) 从最旧的历史开始丢
    while middle and estimate_messages(assemble(last_user)) > max_tokens:
        middle.pop(0)

    # 2) 仍然超 → 把记忆块从本轮 user 里摘掉（ChatMessage 是 frozen，只能新建）
    if (
        last_user is not None
        and estimate_messages(assemble(last_user)) > max_tokens
    ):
        content = getattr(last_user, "content", "") or ""
        index = content.find(memory_marker)
        if index >= 0:
            trimmed = content[:index].rstrip("\n")
            if trimmed:
                last_user = type(last_user)(last_user.role, trimmed)

    return assemble(last_user)


__all__ = ["estimate_messages", "estimate_tokens", "fit_messages"]
