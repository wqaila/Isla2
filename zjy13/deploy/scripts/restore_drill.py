"""恢复演练：把备份真的恢复出来，并逐项校验。

计划 P0-2 要求"恢复演练一次成功"。备份文件存在不等于能恢复：sha256 对不上、
库本身损坏、表行数与备份时不一致，都只有真的恢复一次才会暴露。

本脚本**只读备份、只写临时目录**，不会碰线上库：
1. 按 ``manifest.json`` 逐个把备份复制到 ``--dest``（默认临时目录）；
2. 校验 sha256 与 manifest 一致；
3. ``PRAGMA integrity_check`` 必须为 ok；
4. 各表行数必须与备份时记录的一致。

退出码：``0`` 全部通过；``1`` 有任何一项不通过；``2`` 备份目录/清单不可用。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

from backup_dbs import integrity_ok, sha256_of, table_counts  # noqa: E402


def drill_entry(entry: dict[str, Any], dest: Path) -> tuple[bool, list[str]]:
    problems: list[str] = []
    backup = Path(entry.get("backup", ""))
    if not backup.is_file():
        return False, [f"备份文件不存在: {backup}"]

    restored = dest / backup.name
    shutil.copy2(backup, restored)

    digest = sha256_of(restored)
    if digest != entry.get("sha256"):
        problems.append(f"sha256 不一致：清单 {entry.get('sha256')}，实际 {digest}")

    if not integrity_ok(restored):
        problems.append("integrity_check 未通过")

    expected = entry.get("tables") or {}
    actual = table_counts(restored)
    for name, want in expected.items():
        if want < 0:
            continue  # 备份时不参与比对的表
        got = actual.get(name)
        if got != want:
            problems.append(f"表 {name} 行数不一致：备份时 {want}，恢复后 {got}")

    return not problems, problems


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="恢复演练：校验备份能否真的恢复")
    ap.add_argument("--backup-dir", required=True, help="backup_dbs.py 的输出目录")
    ap.add_argument("--dest", help="恢复到的目录（默认临时目录，结束后清理）")
    args = ap.parse_args(argv)

    backup_dir = Path(args.backup_dir)
    manifest_path = backup_dir / "manifest.json"
    if not manifest_path.is_file():
        print(f"找不到清单: {manifest_path}", file=sys.stderr)
        return 2
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"清单不是合法 JSON: {exc}", file=sys.stderr)
        return 2

    entries = [e for e in manifest.get("entries", []) if e.get("status") == "ok"]
    if not entries:
        print("清单里没有可演练的备份（全部缺失或失败）")
        return 1

    temp: tempfile.TemporaryDirectory[str] | None = None
    if args.dest:
        dest = Path(args.dest)
        dest.mkdir(parents=True, exist_ok=True)
    else:
        temp = tempfile.TemporaryDirectory(prefix="zjy13-drill-")
        dest = Path(temp.name)

    failed = 0
    try:
        for entry in entries:
            ok, problems = drill_entry(entry, dest)
            name = Path(entry.get("backup", "?")).name
            if ok:
                print(f"[通过] {name}")
            else:
                failed += 1
                print(f"[失败] {name}", file=sys.stderr)
                for p in problems:
                    print(f"    - {p}", file=sys.stderr)
    finally:
        if temp is not None:
            temp.cleanup()

    print(f"\n演练 {len(entries)} 个备份，失败 {failed} 个。")
    return 1 if failed else 0


if __name__ == "__main__":  # pragma: no cover - CLI 入口
    raise SystemExit(main())
