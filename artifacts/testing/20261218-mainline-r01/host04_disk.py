from __future__ import annotations

import json
import os
import random
import sqlite3
import statistics
import time
from pathlib import Path

RUN = Path(__file__).resolve().parent
TEMP = RUN / "_host04_seq.tmp"
SIZE = 32 * 1024 * 1024
BLOCK = 4 * 1024


def pct(values: list[float], p: float) -> float:
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p * (len(values) - 1))))]


result = {
    "volume": str(RUN.drive),
    "free_bytes_before": None,
    "sequential": {},
    "random_read": {},
    "sqlite": {},
}
usage = __import__("shutil").disk_usage(RUN.drive)
result["free_bytes_before"] = usage.free

started = time.perf_counter()
with TEMP.open("wb") as handle:
    for _ in range(SIZE // BLOCK):
        handle.write(b"\xa5" * BLOCK)
    handle.flush()
    os.fsync(handle.fileno())
write_s = time.perf_counter() - started
result["sequential"]["write_mb_s"] = round((SIZE / (1024 * 1024)) / write_s, 2)
result["sequential"]["write_s"] = round(write_s, 3)

started = time.perf_counter()
with TEMP.open("rb") as handle:
    while handle.read(BLOCK * 8):
        pass
read_s = time.perf_counter() - started
result["sequential"]["read_mb_s"] = round((SIZE / (1024 * 1024)) / read_s, 2)
result["sequential"]["read_s"] = round(read_s, 3)

latencies = []
rng = random.Random(20261218)
with TEMP.open("rb") as handle:
    for _ in range(200):
        offset = rng.randrange(0, SIZE - BLOCK)
        handle.seek(offset)
        t0 = time.perf_counter()
        handle.read(BLOCK)
        latencies.append((time.perf_counter() - t0) * 1000)
result["random_read"] = {
    "n": len(latencies),
    "p50_ms": round(statistics.median(latencies), 3),
    "p95_ms": round(pct(latencies, 0.95), 3),
    "max_ms": round(max(latencies), 3),
    "iops": round(1000 / statistics.fmean(latencies), 1),
}
TEMP.unlink(missing_ok=True)

backup = RUN / "backup_dialogue.db"
if backup.is_file():
    conn = sqlite3.connect(backup)
    try:
        samples = []
        for _ in range(50):
            t0 = time.perf_counter()
            conn.execute("SELECT COUNT(*) FROM dialogue_history").fetchone()
            samples.append((time.perf_counter() - t0) * 1000)
        result["sqlite"] = {
            "db": str(backup),
            "n": len(samples),
            "p50_ms": round(statistics.median(samples), 3),
            "p95_ms": round(pct(samples, 0.95), 3),
            "max_ms": round(max(samples), 3),
        }
    finally:
        conn.close()
result["free_bytes_after"] = __import__("shutil").disk_usage(RUN.drive).free
(RUN / "host04_disk.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(result, ensure_ascii=False, indent=2))