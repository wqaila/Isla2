from __future__ import annotations

import hashlib
import json
import urllib.request
from datetime import datetime
from pathlib import Path

RUN = Path(__file__).resolve().parent
ROOT = Path(r"D:\xiangmudaima")
Z13 = ROOT / "zjy13"


def get_json(url: str):
    with urllib.request.urlopen(url, timeout=8) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


def sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


snapshot = {
    "collected_at_local": datetime.now().astimezone().isoformat(timespec="seconds"),
    "endpoints": {},
    "hashes": {},
    "models": {},
}

for name, url in {
    "ws_devices": "http://127.0.0.1:8765/api/devices",
    "tts_health": "http://127.0.0.1:50000/health",
    "memory_health": "http://127.0.0.1:8766/health",
}.items():
    try:
        status, payload = get_json(url)
        snapshot["endpoints"][name] = {"url": url, "status": status, "payload": payload}
    except Exception as exc:  # noqa: BLE001
        snapshot["endpoints"][name] = {"url": url, "error": repr(exc)}

fw = ROOT / "yuanma" / "AI-Pet-Badge-main" / "firmware" / "ai_pet_badge"
for label, path in {
    "ai_pet_badge_app": fw / "build" / "ai_pet_badge.bin",
    "ai_pet_badge_elf": fw / "build" / "ai_pet_badge.elf",
    "bootloader": fw / "build" / "bootloader" / "bootloader.bin",
    "partition_table": fw / "build" / "partition_table" / "partition-table.bin",
    "ota_data": fw / "build" / "ota_data_initial.bin",
    "animations_badge": fw / "main" / "animations.badge",
    "app_desc": ROOT / "zjy13" / "firmware" / "build" / "zjy13_voice.bin",
}.items():
    snapshot["hashes"][label] = {
        "path": str(path),
        "size": path.stat().st_size if path.is_file() else None,
        "sha256": sha256(path),
    }

model_dir = Z13 / "_models" / "iic" / "speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8404-pytorch"
model_files = {}
if model_dir.is_dir():
    for path in sorted(model_dir.rglob("*")):
        if path.is_file():
            model_files[str(path.relative_to(model_dir))] = {
                "size": path.stat().st_size,
                "sha256": sha256(path),
            }
snapshot["models"]["asr_offline"] = {"path": str(model_dir), "files": model_files}

tts_refs = {}
for path in sorted((Z13 / "server" / "characters" / "voices").rglob("*")):
    if path.is_file():
        tts_refs[str(path.relative_to(Z13))] = {"size": path.stat().st_size, "sha256": sha256(path)}
snapshot["models"]["tts_references"] = tts_refs
card = Z13 / "server" / "characters" / "elysia.yaml"
snapshot["models"]["character_card"] = {"path": str(card), "sha256": sha256(card)}

(RUN / "baseline.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({
    "endpoints": {k: v.get("status", v.get("error")) for k, v in snapshot["endpoints"].items()},
    "hashes": {k: (v["size"], (v["sha256"] or "")[:16]) for k, v in snapshot["hashes"].items()},
    "asr_files": len(model_files),
    "tts_refs": len(tts_refs),
}, ensure_ascii=False, indent=2))
