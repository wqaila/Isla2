"""Token 成本熔断（计划 P1-2）的回归锁。

重点锁三件事：
1. **默认不限制**：三个上限环境变量一个都没设 → ``from_env()`` 返回 None；
2. 超限只影响「这一次 LLM 调用」，且回的是固定话术；
3. 预警一天只报一次，跨天自动恢复。
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from server.dialogue.cost_guard import (
    DEFAULT_BLOCK_MESSAGE,
    ENV_BLOCK_MESSAGE,
    ENV_DAILY_DEVICE,
    ENV_DAILY_TOTAL,
    ENV_WARN_RATIO,
    CostGuard,
    CostLimits,
)

DAY = 86400.0


def _usage(table: dict[str | None, int]):
    """造一个按 device_key 查用量的假存储（None = 全站）。"""

    def fn(since: float, device_key: str | None) -> int:
        assert since > 0
        return table.get(device_key, 0)

    return fn


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (ENV_DAILY_DEVICE, ENV_DAILY_TOTAL, ENV_WARN_RATIO, ENV_BLOCK_MESSAGE):
        monkeypatch.delenv(name, raising=False)


# ----------------------------------------------------------------------
# 默认关闭
# ----------------------------------------------------------------------


def test_from_env_returns_none_when_no_limit_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_env(monkeypatch)
    assert CostGuard.from_env(usage_fn=_usage({})) is None


def test_limits_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    limits = CostLimits.from_env()
    assert limits.enabled is False
    assert limits.block_message == DEFAULT_BLOCK_MESSAGE
    assert limits.warn_ratio == 0.8


def test_from_env_enabled_by_either_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv(ENV_DAILY_DEVICE, "1000")
    assert CostGuard.from_env(usage_fn=_usage({})) is not None

    _clear_env(monkeypatch)
    monkeypatch.setenv(ENV_DAILY_TOTAL, "5000")
    assert CostGuard.from_env(usage_fn=_usage({})) is not None


def test_bad_env_values_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    """写错值不能把服务搞挂，也不能变成「限 0 = 不限」之外的怪行为。"""
    _clear_env(monkeypatch)
    monkeypatch.setenv(ENV_DAILY_DEVICE, "abc")
    monkeypatch.setenv(ENV_WARN_RATIO, "5")  # 比例必须在 (0,1]
    limits = CostLimits.from_env()
    assert limits.daily_device_tokens == 0
    assert limits.warn_ratio == 0.8
    assert limits.enabled is False


def test_disabled_guard_never_blocks() -> None:
    guard = CostGuard(CostLimits(), usage_fn=_usage({None: 10**9, "dev": 10**9}))
    decision = guard.check("dev")
    assert decision.blocked is False and decision.warnings == []


# ----------------------------------------------------------------------
# 熔断
# ----------------------------------------------------------------------


def test_blocks_over_device_limit() -> None:
    guard = CostGuard(
        CostLimits(daily_device_tokens=1000),
        usage_fn=_usage({"dev": 1000, None: 1000}),
    )
    decision = guard.check("dev")
    assert decision.blocked and decision.reason == "device_limit"
    assert decision.message == DEFAULT_BLOCK_MESSAGE
    assert decision.device_tokens == 1000


def test_allows_under_device_limit() -> None:
    guard = CostGuard(
        CostLimits(daily_device_tokens=1000), usage_fn=_usage({"dev": 999, None: 999})
    )
    assert guard.check("dev").blocked is False


def test_blocks_over_total_limit_even_if_device_is_small() -> None:
    guard = CostGuard(
        CostLimits(daily_device_tokens=10_000, daily_total_tokens=5000),
        usage_fn=_usage({"dev": 10, None: 5000}),
    )
    decision = guard.check("dev")
    assert decision.blocked and decision.reason == "total_limit"


def test_unknown_device_only_checks_total() -> None:
    """没有 device_id 的连接不能按设备限额（否则所有匿名连接互相连坐）。"""
    guard = CostGuard(
        CostLimits(daily_device_tokens=10, daily_total_tokens=100),
        usage_fn=_usage({None: 50}),
    )
    decision = guard.check("")
    assert decision.blocked is False
    assert decision.device_tokens == 0


def test_block_message_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv(ENV_DAILY_TOTAL, "10")
    monkeypatch.setenv(ENV_BLOCK_MESSAGE, "今天到此为止啦")
    guard = CostGuard.from_env(usage_fn=_usage({None: 99}))
    assert guard is not None
    decision = guard.check("dev")
    assert decision.blocked and decision.message == "今天到此为止啦"


def test_usage_lookup_failure_does_not_block() -> None:
    """存储层出问题时要「少熔断」：查询异常不能让对话整体失败。"""

    def boom(since: float, device_key: str | None) -> int:
        raise RuntimeError("db down")

    guard = CostGuard(CostLimits(daily_total_tokens=1), usage_fn=boom)
    assert guard.check("dev").blocked is False


# ----------------------------------------------------------------------
# 预警
# ----------------------------------------------------------------------


def test_warning_fires_once_per_day() -> None:
    guard = CostGuard(
        CostLimits(daily_device_tokens=1000, warn_ratio=0.8),
        usage_fn=_usage({"dev": 900, None: 900}),
    )
    first = guard.check("dev")
    assert first.warnings and "已达上限" in first.warnings[0]
    assert guard.check("dev").warnings == []


def test_warning_resets_next_day() -> None:
    now = [time.time()]
    table = {"dev": 900, None: 900}
    guard = CostGuard(
        CostLimits(daily_device_tokens=1000, warn_ratio=0.8),
        usage_fn=lambda since, key: table.get(key, 0),
        clock=lambda: now[0],
    )
    assert guard.check("dev").warnings
    assert guard.check("dev").warnings == []
    now[0] += DAY  # 跨天：明天重新报一次
    assert guard.check("dev").warnings


def test_no_warning_below_ratio() -> None:
    guard = CostGuard(
        CostLimits(daily_device_tokens=1000, warn_ratio=0.8),
        usage_fn=_usage({"dev": 700, None: 700}),
    )
    assert guard.check("dev").warnings == []


def test_decision_truthiness() -> None:
    """``if decision:`` 表示放行——接入点就是这么写的。"""
    guard = CostGuard(CostLimits(daily_total_tokens=10), usage_fn=_usage({None: 0}))
    assert bool(guard.check("dev")) is True


def test_env_names_are_namespaced() -> None:
    """限额变量必须带 ZJY13_ 前缀，避免和别的服务的同名变量打架。"""
    for name in (ENV_DAILY_DEVICE, ENV_DAILY_TOTAL, ENV_WARN_RATIO, ENV_BLOCK_MESSAGE):
        assert name.startswith("ZJY13_")


def test_usage_fn_receives_start_of_local_day() -> None:
    """统计口径是「本地日历日」，不是「最近 24 小时」。"""
    seen: list[Any] = []

    def fn(since: float, device_key: str | None) -> int:
        seen.append(since)
        return 0

    now = time.time()
    guard = CostGuard(CostLimits(daily_total_tokens=10), usage_fn=fn, clock=lambda: now)
    guard.check("dev")
    assert seen and seen[0] <= now
    # 当天 00:00 一定早于现在，且不早于 24 小时前
    assert now - seen[0] < DAY
