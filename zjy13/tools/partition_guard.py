"""烧录前分区防呆：目标工程分区表 vs 板子当前分区表。

背景（2026-12-04 事故）：板子上实际跑的是 ``yuanma`` 的 ``ai_pet_badge``
（``factory@0x20000`` / 9MB），而 ``zjy13/firmware`` 是另一套布局
（``factory@0x10000`` / 4MB）。用 ``idf.py flash`` 烧 zjy13 工程时，esptool
会把**目标工程自己的分区表**写到 ``0x8000``，覆盖板子原来的分区表；之后任何
按旧偏移进行的刷写或 OTA 都会把 app 写进错误位置。那次是靠刷录前的 16MB
全盘备份才恢复回来。

所以烧录前必须先回答一个问题：**目标工程的分区布局，和板子上现在这套是不是
同一套？** 不是就拒绝执行，并打印双方偏移。

设计取舍：

- 只做纯解析与比对，不主动碰串口；读板子分区表由
  :func:`read_board_partition_table` 通过注入的 ``runner`` 调 esptool 完成，
  这样单测可以在没有板子的情况下覆盖全部判定逻辑。
- 判定是**严格**的：只要分区集合、类型、偏移、大小有任何一项不同就拒绝。
  放宽一点就会重新踩坑，而"多拒绝一次"的代价只是多花几秒确认。
- 检查本身失败（读不到文件、格式不对、串口被占用）同样不能烧：宁可报错，
  也不假设"应该是同一套"。

退出码：``0`` 一致可烧；``2`` 不一致，拒绝烧录；``1`` 检查本身无法完成。
"""

from __future__ import annotations

import argparse
import json
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

# ----------------------------------------------------------------------
# ESP-IDF 分区表二进制格式（esp-idf/components/partition_table）
# ----------------------------------------------------------------------

#: 分区表固定写在 Flash 的这个偏移
PARTITION_TABLE_OFFSET = 0x8000
#: 读这么多字节足够覆盖默认分区表（ESP-IDF 上限 0xC00）
PARTITION_TABLE_SIZE = 0xC00
#: 每条分区记录 32 字节：magic(2) type(1) subtype(1) offset(4) size(4) label(16) flags(4)
ENTRY_SIZE = 32
ENTRY_MAGIC = 0xAA50

TYPE_APP = 0x00
TYPE_DATA = 0x01

_TYPE_NAMES = {TYPE_APP: "app", TYPE_DATA: "data"}

_APP_SUBTYPES = {
    0x00: "factory",
    0x10: "ota_0",
    0x11: "ota_1",
    0x12: "ota_2",
    0x13: "ota_3",
    0x20: "test",
}

_DATA_SUBTYPES = {
    0x00: "ota",
    0x01: "phy",
    0x02: "nvs",
    0x03: "coredump",
    0x04: "nvs_keys",
    0x05: "efuse",
    0x06: "undefined",
    0x80: "esphttpd",
    0x81: "fat",
    0x82: "spiffs",
    0x83: "littlefs",
}

#: 板子 Flash 容量（ESP32-S3-Touch-LCD-1.85B，16MB）
FLASH_SIZE = 16 * 1024 * 1024


class GuardError(Exception):
    """防呆检查本身无法完成（文件缺失、格式不对、读板子失败）。"""


# ----------------------------------------------------------------------
# 数据结构
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class Partition:
    name: str
    type: str
    subtype: str
    offset: int
    size: int

    @property
    def end(self) -> int:
        return self.offset + self.size

    def describe(self) -> str:
        return (
            f"{self.name}({self.type}/{self.subtype}) "
            f"@{self.offset:#x} +{self.size:#x}"
        )


@dataclass
class PartitionLayout:
    """一套分区布局，来源可能是 csv 或板子上的二进制分区表。"""

    source: str
    partitions: list[Partition] = field(default_factory=list)

    @property
    def apps(self) -> list[Partition]:
        return [p for p in self.partitions if p.type == "app"]

    @property
    def primary_app(self) -> Partition | None:
        """主应用分区：优先 factory，其次 ota_0，再退到第一个 app 分区。"""
        apps = self.apps
        for wanted in ("factory", "ota_0"):
            for p in apps:
                if p.subtype == wanted:
                    return p
        return apps[0] if apps else None

    def get(self, name: str) -> Partition | None:
        for p in self.partitions:
            if p.name == name:
                return p
        return None

    def describe(self) -> str:
        lines = [f"{self.source}:"]
        for p in sorted(self.partitions, key=lambda x: x.offset):
            lines.append(f"  - {p.describe()}")
        return "\n".join(lines)


# ----------------------------------------------------------------------
# 解析
# ----------------------------------------------------------------------


def parse_size(text: str) -> int:
    """解析分区表里的数值：``0x900000`` / ``5168K`` / ``4M`` / ``4096``。"""
    raw = text.strip().lower().replace("_", "")
    if not raw:
        raise GuardError("数值为空")
    mult = 1
    if raw.endswith("k"):
        mult, raw = 1024, raw[:-1]
    elif raw.endswith("m"):
        mult, raw = 1024 * 1024, raw[:-1]
    try:
        base = int(raw, 16) if raw.startswith("0x") else int(raw, 10)
    except ValueError as exc:
        raise GuardError(f"无法解析数值 {text!r}") from exc
    if base < 0:
        raise GuardError(f"数值不能为负：{text!r}")
    return base * mult


def _align_up(value: int, align: int) -> int:
    return (value + align - 1) // align * align


def parse_partitions_csv(path: str | Path) -> PartitionLayout:
    """解析 ESP-IDF 的 ``partitions.csv``。

    偏移留空的分区按 ESP-IDF 的规则顺延（app 对齐 0x10000，data 对齐
    0x1000），这样 ``ai_pet_badge`` 那种 ``model, data, spiffs, , 5168K``
    写法也能得到确定的偏移。
    """
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise GuardError(f"读不到分区表 {p}：{exc}") from exc

    rows: list[tuple[int, str, str, str, str, str]] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        cols = [c.strip() for c in line.split(",")]
        if len(cols) < 5:
            raise GuardError(f"{p}:{lineno} 列数不足 5：{raw!r}")
        name, type_, subtype, offset, size = cols[:5]
        rows.append((lineno, name, type_.lower(), subtype.lower(), offset, size))

    if not rows:
        raise GuardError(f"{p} 里没有任何分区")

    partitions: list[Partition] = []
    cursor = 0
    for lineno, name, type_, subtype, offset, size in rows:
        try:
            sz = parse_size(size)
        except GuardError as exc:
            raise GuardError(f"{p}:{lineno} 分区 {name} 的大小无法解析：{exc}") from exc
        if offset:
            try:
                off = parse_size(offset)
            except GuardError as exc:
                raise GuardError(
                    f"{p}:{lineno} 分区 {name} 的偏移无法解析：{exc}"
                ) from exc
        else:
            off = _align_up(cursor, 0x10000 if type_ == "app" else 0x1000)
        partitions.append(Partition(name, type_, subtype, off, sz))
        cursor = max(cursor, off + sz)

    return PartitionLayout(source=str(p), partitions=partitions)


def parse_partition_table_bin(data: bytes, source: str = "<bin>") -> PartitionLayout:
    """解析板子上 ``0x8000`` 处的二进制分区表。"""
    partitions: list[Partition] = []
    for i in range(0, len(data) - ENTRY_SIZE + 1, ENTRY_SIZE):
        chunk = data[i : i + ENTRY_SIZE]
        magic, ptype, subtype, offset, size = struct.unpack_from("<HBBII", chunk, 0)
        if magic != ENTRY_MAGIC:
            # 0xFFFF 是结束标记，其后是填充
            break
        label = chunk[12:28].split(b"\x00", 1)[0].decode("utf-8", "replace").strip()
        type_name = _TYPE_NAMES.get(ptype, f"0x{ptype:02x}")
        table = _APP_SUBTYPES if ptype == TYPE_APP else _DATA_SUBTYPES
        subtype_name = table.get(subtype, f"0x{subtype:02x}")
        partitions.append(
            Partition(label or f"<未命名{i // ENTRY_SIZE}>", type_name, subtype_name, offset, size)
        )

    if not partitions:
        raise GuardError(f"{source} 里没有解析出分区（不是 ESP-IDF 分区表？）")
    return PartitionLayout(source=source, partitions=partitions)


# ----------------------------------------------------------------------
# 判定
# ----------------------------------------------------------------------


def check_layout_sanity(layout: PartitionLayout, flash_size: int = FLASH_SIZE) -> list[str]:
    """布局自身的体检：分区重叠、越出 Flash 容量。"""
    problems: list[str] = []
    ordered = sorted(layout.partitions, key=lambda p: p.offset)
    for prev, cur in zip(ordered, ordered[1:]):
        if prev.end > cur.offset:
            problems.append(
                f"{layout.source} 内部分区重叠：{prev.name} 结束于 {prev.end:#x}，"
                f"{cur.name} 开始于 {cur.offset:#x}"
            )
    for p in ordered:
        if p.end > flash_size:
            problems.append(
                f"{layout.source} 分区 {p.name} 结束于 {p.end:#x}，超出 Flash 容量 {flash_size:#x}"
            )
    return problems


def compare(target: PartitionLayout, board: PartitionLayout) -> list[str]:
    """比对目标工程与板子当前布局，返回问题列表（空表示一致）。"""
    problems: list[str] = []

    t_app = target.primary_app
    b_app = board.primary_app
    if t_app is None:
        problems.append("目标工程没有 app 分区（factory/ota_0），无法判定烧录位置")
    if b_app is None:
        problems.append("板子分区表里没有 app 分区，读到的可能不是分区表")
    if t_app is not None and b_app is not None and t_app.offset != b_app.offset:
        problems.append(
            f"应用分区偏移不一致：目标 {t_app.name}@{t_app.offset:#x}，"
            f"板子 {b_app.name}@{b_app.offset:#x}"
            "（烧录会改写 0x8000 处的分区表）"
        )

    t_map = {p.name: p for p in target.partitions}
    b_map = {p.name: p for p in board.partitions}
    for name in sorted(set(t_map) | set(b_map)):
        tp, bp = t_map.get(name), b_map.get(name)
        if tp is None and bp is not None:
            problems.append(f"板子有而目标没有的分区：{bp.describe()}")
        elif bp is None and tp is not None:
            problems.append(f"目标有而板子没有的分区：{tp.describe()}")
        elif tp is not None and bp is not None:
            if (tp.type, tp.subtype, tp.offset, tp.size) != (
                bp.type,
                bp.subtype,
                bp.offset,
                bp.size,
            ):
                problems.append(
                    f"分区 {name} 不一致：目标 {tp.describe()}，板子 {bp.describe()}"
                )

    problems.extend(check_layout_sanity(target))
    return problems


# ----------------------------------------------------------------------
# 读板子
# ----------------------------------------------------------------------


def read_board_partition_table(
    port: str,
    python_exe: str | Path,
    *,
    chip: str = "esp32s3",
    runner: Callable[..., Any] = subprocess.run,
) -> PartitionLayout:
    """用 esptool 读板子 ``0x8000`` 处的分区表。

    ``runner`` 可注入，单测里用假 runner 覆盖"读成功"和"读失败"两条路径。
    读失败必须抛 :class:`GuardError`，绝不静默当成"一致"。
    """
    with tempfile.TemporaryDirectory(prefix="zjy13-ptbl-") as tmp:
        out = Path(tmp) / "partition_table.bin"
        cmd = [
            str(python_exe),
            "-m",
            "esptool",
            "--chip",
            chip,
            "--port",
            port,
            "read_flash",
            hex(PARTITION_TABLE_OFFSET),
            hex(PARTITION_TABLE_SIZE),
            str(out),
        ]
        proc = runner(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if getattr(proc, "returncode", 1) != 0:
            detail = (getattr(proc, "stderr", "") or "").strip()
            raise GuardError(
                f"读板子分区表失败（串口被占用 / 板子未响应 / 未进下载模式）：{detail}"
            )
        if not out.is_file():
            raise GuardError("esptool 没有产出分区表文件")
        data = out.read_bytes()

    return parse_partition_table_bin(data, source=f"{port}@0x8000")


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="烧录前分区防呆：目标工程 vs 板子当前布局")
    ap.add_argument("--target", required=True, help="目标工程 partitions.csv")
    ap.add_argument("--board-csv", help="板子当前分区表（csv）；与 --port 二选一")
    ap.add_argument("--port", help="从板子读分区表，例如 COM7")
    ap.add_argument("--python", default=sys.executable, help="跑 esptool 的解释器")
    ap.add_argument("--json", action="store_true", help="输出 JSON，便于脚本判断")
    args = ap.parse_args(argv)

    try:
        target = parse_partitions_csv(args.target)
        if args.board_csv:
            board = parse_partitions_csv(args.board_csv)
        elif args.port:
            board = read_board_partition_table(args.port, args.python)
        else:
            raise GuardError(
                "必须给 --board-csv 或 --port 之一，否则无法知道板子现在是哪套布局"
            )
        problems = compare(target, board)
    except GuardError as exc:
        print(f"[防呆] 检查无法完成，不能烧录：{exc}", file=sys.stderr)
        return 1

    if args.json:
        print(
            json.dumps(
                {
                    "ok": not problems,
                    "target": [
                        {"name": p.name, "type": p.type, "subtype": p.subtype,
                         "offset": p.offset, "size": p.size}
                        for p in target.partitions
                    ],
                    "board": [
                        {"name": p.name, "type": p.type, "subtype": p.subtype,
                         "offset": p.offset, "size": p.size}
                        for p in board.partitions
                    ],
                    "problems": problems,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print("=== 目标工程 ===")
        print(target.describe())
        print("=== 板子当前 ===")
        print(board.describe())
        if problems:
            print("\n[防呆] 布局不一致，拒绝烧录：")
            for item in problems:
                print(f"  - {item}")
        else:
            print("\n[防呆] 布局一致，可以烧录。")

    return 2 if problems else 0


if __name__ == "__main__":  # pragma: no cover - CLI 入口
    raise SystemExit(main())
