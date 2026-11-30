"""记忆与成本的管理命令行。

设备上的记忆不该只有"写"，还要能看、能查、能删、能导出 —— 否则用户无法纠错，
隐私边界也无从谈起（文档「用户隐私」一节明确要求可查看/删除）。

用法（在 zjy13 目录）::

    python -m tools.memory_cli stats   --device ai-pet-badge
    python -m tools.memory_cli list    --device ai-pet-badge
    python -m tools.memory_cli search  --device ai-pet-badge --query "猫"
    python -m tools.memory_cli delete  --device ai-pet-badge --id 3
    python -m tools.memory_cli versions --id 3
    python -m tools.memory_cli export  --device ai-pet-badge --out logs/memories.json
    python -m tools.memory_cli usage   --device ai-pet-badge --days 7

只读命令默认输出中文表格；``export`` 输出 UTF-8 JSON。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass

from server.dialogue.memory_store import LAYERS, MemoryStore  # noqa: E402

DEFAULT_DB = ROOT / "logs" / "memory.db"
DEFAULT_DEVICE = "ai-pet-badge"


def _store(args: argparse.Namespace) -> MemoryStore:
    store = MemoryStore(Path(args.db))
    if not store.enabled:
        raise SystemExit("记忆库未启用")
    return store


def cmd_stats(args: argparse.Namespace) -> int:
    stats = _store(args).stats(args.device)
    print(f"设备 {args.device}")
    print(f"  总记忆   {stats.total}")
    print(f"  有效     {stats.active}")
    for layer in LAYERS:
        count = stats.by_layer.get(layer, 0)
        if count:
            print(f"    {layer:<14}{count}")
    print(f"  已覆盖   {stats.superseded}")
    print(f"  已删除   {stats.deleted}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    records = _store(args).list(
        args.device, layer=args.layer, include_deleted=args.all, limit=args.limit
    )
    if not records:
        print("（没有记忆）")
        return 0
    for record in records:
        status = "" if record.status == "active" else f" [{record.status}]"
        print(f"#{record.id:<3} {record.layer:<13} {record.content}{status}")
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    records = _store(args).search(
        args.device, args.query, limit=args.limit, max_chars=args.max_chars
    )
    if not records:
        print("（没有命中）")
        return 0
    for record in records:
        print(f"#{record.id:<3} {record.layer:<13} {record.content}")
    return 0


def cmd_delete(args: argparse.Namespace) -> int:
    ok = _store(args).delete(args.device, args.id)
    print("已删除（软删除，可恢复）" if ok else "未找到该记忆")
    return 0 if ok else 1


def cmd_versions(args: argparse.Namespace) -> int:
    rows = _store(args).versions(args.id)
    if not rows:
        print("（没有版本记录）")
        return 0
    for row in rows:
        print(f"{row['old_content']}  →  {row['new_content']}  ({row['reason']})")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    records = _store(args).list(
        args.device, include_deleted=True, limit=10000
    )
    payload = {
        "device": args.device,
        "count": len(records),
        "memories": [r.to_dict() for r in records],
    }
    out = Path(args.out) if args.out else ROOT / "logs" / "memories.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已导出 {len(records)} 条到 {out}")
    return 0


def cmd_usage(args: argparse.Namespace) -> int:
    summary = _store(args).usage_summary(device_key=args.device, days=args.days)
    totals = summary["totals"]
    print(f"设备 {args.device} 最近 {args.days} 天")
    print(f"  轮次       {totals.get('turns', 0)}")
    print(f"  输入 token {totals.get('prompt_tokens', 0)}")
    print(f"  输出 token {totals.get('completion_tokens', 0)}")
    print(f"  合计       {totals.get('total_tokens', 0)}")
    cost = summary["cost"]
    print(f"  估算费用   {cost.get('total', 0)} {cost.get('currency', '')}"
          "（需配置 LLM_PRICE_* 才有值）")
    if args.by_day:
        for day in summary["days"]:
            print(
                f"    {day['day']}  轮次 {day['turns']:<4}"
                f" 输入 {day['prompt_tokens']:<8} 输出 {day['completion_tokens']:<8}"
            )
    return 0


def _add_common(p: argparse.ArgumentParser) -> None:
    """设备与库路径放在子命令上，这样 `stats --device X` 也能用。"""
    p.add_argument("--db", default=str(DEFAULT_DB))
    p.add_argument("--device", default=DEFAULT_DEVICE)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="zjy13 记忆与成本管理")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("stats", help="记忆数量按层统计")
    _add_common(p)
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("list", help="列出记忆")
    _add_common(p)
    p.add_argument("--layer", choices=LAYERS, default=None)
    p.add_argument("--all", action="store_true", help="包含已删除/已覆盖")
    p.add_argument("--limit", type=int, default=200)
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("search", help="按相关度检索")
    _add_common(p)
    p.add_argument("--query", required=True)
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--max-chars", type=int, default=300)
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("delete", help="软删除一条记忆")
    _add_common(p)
    p.add_argument("--id", type=int, required=True)
    p.set_defaults(func=cmd_delete)

    p = sub.add_parser("versions", help="查看某条记忆的版本历史")
    _add_common(p)
    p.add_argument("--id", type=int, required=True)
    p.set_defaults(func=cmd_versions)

    p = sub.add_parser("export", help="导出该设备的全部记忆")
    _add_common(p)
    p.add_argument("--out", default="")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("usage", help="token 用量与费用")
    _add_common(p)
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--by-day", action="store_true")
    p.set_defaults(func=cmd_usage)
    return ap


def main() -> int:
    args = build_parser().parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
