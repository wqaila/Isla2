"""按依赖顺序探活：TTS 引擎 → WS 服务端 → 管理 API。

为什么顺序有意义：WS 服务端启动时会自己做一次 TTS 健康检查，失败直接返回
退出码 2（见 ``server/ws/server.py`` 的 ``main_async``）。把同样的判定放在
systemd 的 ``ExecStartPre`` 里，可以避免"引擎还没起来，WS 已经因为退出码 2
被反复重启"这种噪声。

退出码：

- ``0``  全部通过
- ``2``  TTS 引擎不可用（此时不应该启动 WS）
- ``3``  WS 服务端不可用
- ``4``  管理 API（记忆 + TTS 网关，默认 :8766）不可用

``fetcher`` 可注入，单测不需要真起服务，也不会打真实端口。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Sequence

Fetcher = Callable[[str, float], tuple[int, bytes]]


def http_fetch(url: str, timeout: float) -> tuple[int, bytes]:
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - 固定本机/内网地址
        return resp.status, resp.read()


def _probe(fetcher: Fetcher, url: str, timeout: float) -> tuple[bool, str]:
    try:
        status, body = fetcher(url, timeout)
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return False, f"{url} 不可达: {exc}"
    if status != 200:
        return False, f"{url} 返回 {status}"
    return True, body.decode("utf-8", "replace")[:200]


def check(
    *,
    engine_url: str,
    ws_url: str,
    admin_url: str,
    engine_only: bool = False,
    wait_s: float = 0.0,
    interval_s: float = 2.0,
    timeout_s: float = 3.0,
    fetcher: Fetcher = http_fetch,
) -> tuple[int, list[str]]:
    """返回 (退出码, 说明行)。"""
    notes: list[str] = []

    deadline = time.monotonic() + max(0.0, wait_s)
    while True:
        ok, detail = _probe(fetcher, f"{engine_url.rstrip('/')}/health", timeout_s)
        if ok:
            notes.append(f"[OK] TTS 引擎 {engine_url}")
            break
        if time.monotonic() >= deadline:
            notes.append(f"[失败] TTS 引擎 {detail}")
            return 2, notes
        notes.append(f"[等待] TTS 引擎尚未就绪，{interval_s:.0f}s 后重试")
        time.sleep(interval_s)

    if engine_only:
        return 0, notes

    ok, detail = _probe(fetcher, f"{ws_url.rstrip('/')}/api/devices/health", timeout_s)
    if not ok:
        notes.append(f"[失败] WS 服务端 {detail}")
        return 3, notes
    notes.append(f"[OK] WS 服务端 {ws_url}")

    ok, detail = _probe(fetcher, f"{admin_url.rstrip('/')}/health", timeout_s)
    if not ok:
        notes.append(f"[失败] 管理 API {detail}")
        return 4, notes
    notes.append(f"[OK] 管理 API {admin_url}")

    return 0, notes


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="按依赖顺序探活（引擎 → WS → 管理 API）")
    ap.add_argument(
        "--engine-url",
        default=os.environ.get("TTS_BASE_URL", "http://127.0.0.1:50000"),
        help="TTS 引擎地址（zjy13 自带 :50000，zjy14 引擎 :50001）",
    )
    ap.add_argument("--ws-url", default="http://127.0.0.1:8765")
    ap.add_argument("--admin-url", default="http://127.0.0.1:8766")
    ap.add_argument("--engine-only", action="store_true", help="只查引擎（用于 ExecStartPre）")
    ap.add_argument("--wait", type=float, default=0.0, help="等引擎就绪的最长秒数")
    ap.add_argument("--interval", type=float, default=2.0)
    ap.add_argument("--timeout", type=float, default=3.0)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    code, notes = check(
        engine_url=args.engine_url,
        ws_url=args.ws_url,
        admin_url=args.admin_url,
        engine_only=args.engine_only,
        wait_s=args.wait,
        interval_s=args.interval,
        timeout_s=args.timeout,
    )

    if args.json:
        print(json.dumps({"exit_code": code, "notes": notes}, ensure_ascii=False, indent=2))
    else:
        for line in notes:
            print(line)
    return code


if __name__ == "__main__":  # pragma: no cover - CLI 入口
    raise SystemExit(main())
