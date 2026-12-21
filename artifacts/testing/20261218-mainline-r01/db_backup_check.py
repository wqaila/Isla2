from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

RUN = Path(__file__).resolve().parent
Z13 = Path(r"D:\xiangmudaima\zjy13")
SOURCES = {
    "dialogue": Z13 / "logs" / "dialogue.db",
    "memory": Z13 / "logs" / "memory.db",
}

result = {"started_at_local": time.strftime("%Y-%m-%d %H:%M:%S"), "databases": {}}
for name, source in SOURCES.items():
    entry = {"source": str(source), "exists": source.is_file()}
    backup_path = RUN / f"backup_{name}.db"
    if source.is_file():
        src = sqlite3.connect(source)
        dst = sqlite3.connect(backup_path)
        try:
            src.backup(dst)
            dst.commit()
            entry["backup_path"] = str(backup_path)
            entry["backup_bytes"] = backup_path.stat().st_size
            entry["source_integrity"] = src.execute("PRAGMA integrity_check").fetchone()[0]
            tables = [row[0] for row in src.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )]
            entry["tables"] = tables
            entry["row_counts"] = {
                table: src.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                for table in tables
            }
        finally:
            src.close()
            dst.close()
        restored = sqlite3.connect(backup_path)
        try:
            entry["backup_integrity"] = restored.execute("PRAGMA integrity_check").fetchone()[0]
            entry["backup_tables"] = [
                row[0] for row in restored.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                )
            ]
            entry["backup_row_counts"] = {
                table: restored.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                for table in entry["backup_tables"]
            }
        finally:
            restored.close()
    result["databases"][name] = entry
result["finished_at_local"] = time.strftime("%Y-%m-%d %H:%M:%S")
(RUN / "db_backup_check.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(result, ensure_ascii=False, indent=2))