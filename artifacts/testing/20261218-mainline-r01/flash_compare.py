from __future__ import annotations

import hashlib
import json
from pathlib import Path

RUN = Path(__file__).resolve().parent
FW = Path(r"D:\xiangmudaima\yuanma\AI-Pet-Badge-main\firmware\ai_pet_badge\build")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


pairs = {
    "app": (FW / "ai_pet_badge.bin", RUN / "flash_app_read.bin"),
    "partition_table": (FW / "partition_table" / "partition-table.bin", RUN / "flash_partition_read.bin"),
    "bootloader": (FW / "bootloader" / "bootloader.bin", RUN / "flash_bootloader_read.bin"),
}
result = {"built": {}, "flash": {}, "match": {}}
for name, (built, readback) in pairs.items():
    result["built"][name] = {
        "path": str(built),
        "size": built.stat().st_size,
        "sha256": sha(built),
    }
    result["flash"][name] = {
        "path": str(readback),
        "size": readback.stat().st_size if readback.is_file() else None,
        "sha256": sha(readback) if readback.is_file() else None,
    }
    result["match"][name] = (
        result["built"][name]["sha256"] == result["flash"][name]["sha256"]
    )
result["all_match"] = all(result["match"].values())
(RUN / "flash_verify.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(result, ensure_ascii=False, indent=2))