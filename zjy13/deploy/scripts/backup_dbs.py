"""每日备份 zjy13 / zjy14 的 SQLite 库。

为什么不用 ``cp``：SQLite 在写入过程中直接拷文件，可能拷到"半截事务"或
缺少 WAL 内容的库，恢复时才发现打不开。这里统一走 SQLite 官方 backup API，
并且**只读**打开源库，备份不会干扰正在跑的服务。

备份内容（可用 ``--db`` 覆盖）：
- ``zjy13/logs/dialogue.db``  设备级对话历史
- ``zjy13/logs/memory.db``    长期记忆 + token 用量 + 审计
- ``~/zjy14-data/custom_voice.db``  角色 / 声音档案

产物：``<dest>/<库名>-<时间戳>.db`` + ``<dest>/manifest.json``
（记录来源、字节数、sha256、各表行数），恢复演练脚本按 manifest 校验。

退出码：``0`` 全部成功（含"源库不存在"这种可接受情况）；``1`` 有备份失败。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Sequence

DEFAULT_KEEP_DAYS = 14


def _default_dbs(project_root: Path) -> list[Path]:
    home = Path(os.path.expanduser("~"))
    return [
        project_root / "logs" / "dialogue.db",
        project_root / "logs" / "memory.db",
        home / "zjy14-data" / "custom_voice.db",
    ]


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def table_counts(db_path: Path) -> dict[str, int]:
    """统计每张表的行数，恢复演练用它比对"恢复出来的库和备份时一致"。"""
    counts: dict[str, int] = {}
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ):
            try:
                counts[name] = int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])
            except sqlite3.Error:
                # 个别表（如虚拟表）不支持计数，记 -1 表示"不参与比对"
                counts[name] = -1
    finally:
        conn.close()
    return counts


def integrity_ok(db_path: Path) -> bool:
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        return conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()


def backup_one(src: Path, dest_dir: Path, stamp: str) -> dict[str, Any]:
    if not src.is_file():
        return {"source": str(src), "status": "missing"}

    target = dest_dir / f"{src.stem}-{stamp}.db"
    src_conn = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)
    dst_conn = sqlite3.connect(target)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    return {
        "source": str(src),
        "backup": str(target),
        "status": "ok",
        "bytes": target.stat().st_size,
        "sha256": sha256_of(target),
        "integrity_ok": integrity_ok(target),
        "tables": table_counts(target),
    }


def prune(dest_dir: Path, keep_days: int, now: float | None = None) -> list[str]:
    """删掉超过保留期的备份，返回被删文件名。"""
    if keep_days <= 0:
        return []
    now = time.time() if now is None else now
    removed: list[str] = []
    for path in sorted(dest_dir.glob("*.db")):
        if now - path.stat().st_mtime > keep_days * 86400:
            path.unlink()
            removed.append(path.name)
    return removed


def main(argv: Sequence[str] | None = None) -> int:
    project_root = Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description="备份 zjy13 / zjy14 的 SQLite 库")
    ap.add_argument("--db", action="append", help="要备份的库，可重复；默认三个已知库")
    ap.add_argument(
        "--dest",
        default=str(project_root / "backup" / "db"),
        help="备份目录（默认 zjy13/backup/db）",
    )
    ap.add_argument("--keep-days", type=int, default=DEFAULT_KEEP_DAYS)
    ap.add_argument("--dry-run", action="store_true", help="只列出将要备份的库")
    args = ap.parse_args(argv)

    dbs = [Path(p) for p in args.db] if args.db else _default_dbs(project_root)
    dest = Path(args.dest)

    if args.dry_run:
        for db in dbs:
            print(f"{'存在' if db.is_file() else '缺失'}  {db}")
        print(f"目标目录: {dest}")
        return 0

    dest.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    entries: list[dict[str, Any]] = []
    for db in dbs:
        try:
            entries.append(backup_one(db, dest, stamp))
        except (sqlite3.Error, OSError) as exc:
            # 单个库失败不影响其余库，但整体退出码要非 0，避免"看起来备份了"
            entries.append({"source": str(db), "status": "failed", "error": str(exc)})
    manifest = {
        "generated_at": stamp,
        "keep_days": args.keep_days,
        "entries": entries,
    }
    (dest / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    removed = prune(dest, args.keep_days)

    failed = [e for e in entries if e["status"] not in {"ok", "missing"}]
    for e in entries:
        if e["status"] == "ok":
            flag = "OK" if e.get("integrity_ok") else "完整性异常"
            print(f"[{flag}] {e['source']} -> {e['backup']} ({e['bytes']} B)")
        elif e["status"] == "missing":
            print(f"[跳过] 源库不存在: {e['source']}")
        else:
            print(f"[失败] {e['source']}: {e.get('error', '未知错误')}", file=sys.stderr)
    if removed:
        print(f"清理过期备份 {len(removed)} 个: {', '.join(removed)}")

    return 1 if failed else 0


if __name__ == "__main__":  # pragma: no cover - CLI 入口
    raise SystemExit(main())
