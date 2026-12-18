"""检查监听端口的暴露面：受保护端口只能绑回环，公网只允许指定端口。

计划 P0-2 的验收口径是"端口扫描显示仅暴露 443"。这条不能靠人肉记着，
所以做成可重复执行的脚本：

- 受保护端口（WS / 管理 API / TTS 引擎 / ASR）只要不是绑在回环地址上就算违规；
- 其它对外监听的端口如果不在白名单里（默认 ``443,80``）同样算违规。

默认用 ``ss -ltnp``；``--ss-output`` 可以喂一份已抓好的输出（单测与离线复核用），
避免在别人的机器上执行命令。

退出码：``0`` 合规；``1`` 有违规；``2`` 抓不到监听信息。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

#: 这些端口只能绑回环
DEFAULT_PROTECTED = "8765,8766,50000,50001,50002"
#: 允许对外监听的端口
DEFAULT_ALLOW_PUBLIC = "443,80"

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


@dataclass(frozen=True)
class Listener:
    host: str
    port: int
    raw: str

    @property
    def is_loopback(self) -> bool:
        host = self.host.lower()
        return host in _LOOPBACK_HOSTS or host.startswith("127.")


def split_addr(local: str) -> tuple[str, int] | None:
    """把 ``ss`` 的本地地址列拆成 (host, port)。

    需要同时处理 ``0.0.0.0:8765``、``[::]:443``、``[::1]:8765``、``*:22``。
    """
    if not local:
        return None
    if local.startswith("["):
        host, _, rest = local[1:].partition("]")
        if not rest.startswith(":"):
            return None
        port_text = rest[1:]
    else:
        if ":" not in local:
            return None
        host, _, port_text = local.rpartition(":")
    try:
        return host, int(port_text)
    except ValueError:
        return None


def parse_ss(text: str) -> list[Listener]:
    listeners: list[Listener] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4 or parts[0] != "LISTEN":
            continue
        local = parts[3]
        addr = split_addr(local)
        if addr is None:
            continue
        listeners.append(Listener(host=addr[0], port=addr[1], raw=line.strip()))
    return listeners


def _ports(text: str) -> set[int]:
    return {int(p) for p in text.split(",") if p.strip()}


def evaluate(
    listeners: Sequence[Listener],
    protected: set[int],
    allow_public: set[int],
) -> list[str]:
    problems: list[str] = []
    for item in listeners:
        if item.port in protected and not item.is_loopback:
            problems.append(
                f"受保护端口 {item.port} 绑在 {item.host}（应只绑回环）: {item.raw}"
            )
        elif not item.is_loopback and item.port not in allow_public:
            problems.append(f"端口 {item.port} 对外监听但不在白名单: {item.raw}")
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="检查监听端口暴露面")
    ap.add_argument("--ss-output", help="已抓好的 `ss -ltnp` 输出文件（不执行命令）")
    ap.add_argument("--protected", default=DEFAULT_PROTECTED)
    ap.add_argument("--allow-public", default=DEFAULT_ALLOW_PUBLIC)
    args = ap.parse_args(argv)

    if args.ss_output:
        text = Path(args.ss_output).read_text(encoding="utf-8", errors="replace")
    else:
        try:
            proc = subprocess.run(
                ["ss", "-ltnp"], capture_output=True, text=True, encoding="utf-8", errors="replace"
            )
        except FileNotFoundError:
            print("找不到 ss 命令；请在 Linux 上运行，或用 --ss-output 喂输出", file=sys.stderr)
            return 2
        if proc.returncode != 0:
            print(f"ss 执行失败: {proc.stderr.strip()}", file=sys.stderr)
            return 2
        text = proc.stdout

    listeners = parse_ss(text)
    if not listeners:
        print("没有解析到任何 LISTEN 记录，无法判定", file=sys.stderr)
        return 2

    problems = evaluate(listeners, _ports(args.protected), _ports(args.allow_public))
    for item in listeners:
        scope = "回环" if item.is_loopback else "对外"
        print(f"[{scope}] {item.host}:{item.port}")

    if problems:
        print("\n暴露面不合规：", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1

    print("\n暴露面合规：受保护端口都在回环，对外只有白名单端口。")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI 入口
    raise SystemExit(main())
