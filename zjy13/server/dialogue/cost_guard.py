"""Token 成本熔断：每日/每设备上限 + 费用预警（计划 P1-2）。

## 解决什么问题

现在每轮 LLM 调用都会落一条 ``llm_usage``，但**没有任何闸门**：
写错提示词导致的死循环、被人拿板子狂按、云账号余额被打穿，
都只能事后从 ``usage_summary`` 里看见。本模块在**调用 LLM 之前**看一眼
「今天已经花了多少」，超限就回一句固定的话并落日志，不再请求模型。

## 为什么默认关闭

真机与性能测试正在跑（长稳测试要连续跑几百轮），任何默认开启的上限
都会把别人的测试拦腰打断。因此：

- 三个上限环境变量**一个都没设** → :meth:`CostGuard.from_env` 返回 ``None``，
  调用方（``DialogueServer``）完全不走本模块，行为与现在一致；
- 设了任意一个 → 启用，并按「本地日历日」统计。

## 用量从哪来

不自己记账：直接查 ``llm_usage``（``MemoryStore.usage_total_since``），
与页面上的「记忆与成本」是同一份数据，避免两套账对不上。
**记忆库关闭（``MEMORY=0``）时查不到用量**，此时用量恒为 0、永不熔断——
接入方在启用时应打一条告警（见 ``DialogueServer.__init__``）。

## 环境变量

| 变量 | 含义 | 默认 |
|---|---|---|
| ``ZJY13_COST_DAILY_DEVICE_TOKENS`` | 每设备每日上限（0/未设=不限） | 未设 |
| ``ZJY13_COST_DAILY_TOTAL_TOKENS`` | 全站每日上限（0/未设=不限） | 未设 |
| ``ZJY13_COST_WARN_RATIO`` | 达到上限的多少比例时打预警日志 | 0.8 |
| ``ZJY13_COST_BLOCK_MESSAGE`` | 超限时回给用户的那句话 | 「今天聊够啦…」 |
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

logger = logging.getLogger("dialogue.cost_guard")

ENV_DAILY_DEVICE = "ZJY13_COST_DAILY_DEVICE_TOKENS"
ENV_DAILY_TOTAL = "ZJY13_COST_DAILY_TOTAL_TOKENS"
ENV_WARN_RATIO = "ZJY13_COST_WARN_RATIO"
ENV_BLOCK_MESSAGE = "ZJY13_COST_BLOCK_MESSAGE"

#: 超限时回给用户的固定话术（可用环境变量改，避免把产品文案写死在代码里）。
DEFAULT_BLOCK_MESSAGE = "今天聊够啦，明天再来找我吧～"

#: 用量查询回调：``usage_fn(since_ts, device_key)`` → 该时刻以来的 token 总量；
#: ``device_key`` 为 ``None`` 表示全站。
UsageFn = Callable[[float, "str | None"], int]


@dataclass(slots=True)
class CostLimits:
    """从环境变量读到的限额。全部为 0 表示不限制。"""

    daily_device_tokens: int = 0
    daily_total_tokens: int = 0
    warn_ratio: float = 0.8
    block_message: str = DEFAULT_BLOCK_MESSAGE

    @property
    def enabled(self) -> bool:
        return self.daily_device_tokens > 0 or self.daily_total_tokens > 0

    @classmethod
    def from_env(cls) -> "CostLimits":
        return cls(
            daily_device_tokens=_env_int(ENV_DAILY_DEVICE),
            daily_total_tokens=_env_int(ENV_DAILY_TOTAL),
            warn_ratio=_env_float(ENV_WARN_RATIO, 0.8),
            block_message=(
                os.environ.get(ENV_BLOCK_MESSAGE, "").strip() or DEFAULT_BLOCK_MESSAGE
            ),
        )


@dataclass(slots=True)
class GuardDecision:
    """一次检查的结论。"""

    blocked: bool = False
    #: ``device_limit`` / ``total_limit``；放行时为空
    reason: str = ""
    #: 超限时回给用户的那句话
    message: str = ""
    #: 本次触发的预警（已去重：同一天同一口径只报一次）
    warnings: list[str] = field(default_factory=list)
    #: 供日志/监控用的原始数字
    device_tokens: int = 0
    total_tokens: int = 0

    def __bool__(self) -> bool:  # ``if decision:`` == 是否放行
        return not self.blocked


class CostGuard:
    """每日/每设备 token 上限与预警。

    实例是**有状态**的（记住今天已经报过哪些预警），但状态只影响日志，
    不影响熔断判定，所以多线程/多连接共用一个实例是安全的。
    """

    def __init__(
        self,
        limits: CostLimits,
        *,
        usage_fn: UsageFn,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.limits = limits
        self._usage_fn = usage_fn
        self._clock = clock
        self._warned: set[tuple[str, str]] = set()
        self._warned_day: str = ""

    # ------------------------------------------------------------------

    @classmethod
    def from_env(cls, *, usage_fn: UsageFn) -> "CostGuard | None":
        """按环境变量构造；**没有任何上限被设置时返回 None**（默认关闭）。"""
        limits = CostLimits.from_env()
        if not limits.enabled:
            return None
        logger.info(
            "成本熔断已启用：每设备每日 %s，全站每日 %s，预警比例 %.0f%%",
            limits.daily_device_tokens or "不限",
            limits.daily_total_tokens or "不限",
            limits.warn_ratio * 100,
        )
        return cls(limits, usage_fn=usage_fn)

    @property
    def enabled(self) -> bool:
        return self.limits.enabled

    # ------------------------------------------------------------------

    def _start_of_day(self) -> float:
        """本地时区的今天 00:00（Unix 秒）。"""
        now = datetime.fromtimestamp(self._clock())
        return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    def _day_key(self) -> str:
        return datetime.fromtimestamp(self._clock()).strftime("%Y-%m-%d")

    def check(self, device_key: str) -> GuardDecision:
        """LLM 调用前检查。放行返回 ``blocked=False``。"""
        decision = GuardDecision()
        if not self.limits.enabled:
            return decision

        since = self._start_of_day()
        device_key = (device_key or "").strip()
        total = _safe_int(self._usage_fn, since, None)
        decision.total_tokens = total
        device_used = (
            _safe_int(self._usage_fn, since, device_key) if device_key else 0
        )
        decision.device_tokens = device_used

        # 跨天自动清空「已预警」集合，否则第二天永远不再报。
        day = self._day_key()
        if day != self._warned_day:
            self._warned_day = day
            self._warned.clear()

        decision.warnings = self._collect_warnings(day, device_key, device_used, total)

        if (
            self.limits.daily_device_tokens > 0
            and device_used >= self.limits.daily_device_tokens
        ):
            decision.blocked = True
            decision.reason = "device_limit"
        elif (
            self.limits.daily_total_tokens > 0
            and total >= self.limits.daily_total_tokens
        ):
            decision.blocked = True
            decision.reason = "total_limit"
        if decision.blocked:
            decision.message = self.limits.block_message
        return decision

    def _collect_warnings(
        self, day: str, device_key: str, device_used: int, total: int
    ) -> list[str]:
        """达到预警比例时产出告警文案；同一天同一口径只报一次。"""
        warnings: list[str] = []
        ratio = self.limits.warn_ratio
        if self.limits.daily_device_tokens > 0:
            warn_at = int(self.limits.daily_device_tokens * ratio)
            key = ("device", device_key)
            if device_used >= warn_at and key not in self._warned:
                self._warned.add(key)
                warnings.append(
                    f"设备 {device_key or '(未知)'} 今日 token {device_used}"
                    f" 已达上限 {self.limits.daily_device_tokens} 的 {ratio:.0%}"
                )
        if self.limits.daily_total_tokens > 0:
            warn_at = int(self.limits.daily_total_tokens * ratio)
            key = ("total", "")
            if total >= warn_at and key not in self._warned:
                self._warned.add(key)
                warnings.append(
                    f"全站今日 token {total} 已达上限"
                    f" {self.limits.daily_total_tokens} 的 {ratio:.0%}"
                )
        return warnings


def _safe_int(usage_fn: UsageFn, since: float, device_key: str | None) -> int:
    """查用量；存储层出错时按 0 处理（宁可少熔断，也不要让查询异常打断对话）。"""
    try:
        return max(0, int(usage_fn(since, device_key)))
    except Exception:  # noqa: BLE001
        logger.warning("查询 token 用量失败 device=%s", device_key, exc_info=True)
        return 0


def _env_int(name: str) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return 0
    try:
        return max(0, int(raw))
    except ValueError:
        logger.warning("环境变量 %s=%r 不是整数，已忽略", name, raw)
        return 0


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        logger.warning("环境变量 %s=%r 不是数字，已忽略", name, raw)
        return default
    # 比例必须落在 (0, 1]；写错时回退默认值，避免出现「永远预警」或「永不预警」
    return value if 0 < value <= 1 else default


__all__ = [
    "CostGuard",
    "CostLimits",
    "GuardDecision",
    "DEFAULT_BLOCK_MESSAGE",
    "ENV_DAILY_DEVICE",
    "ENV_DAILY_TOTAL",
    "ENV_WARN_RATIO",
    "ENV_BLOCK_MESSAGE",
]
