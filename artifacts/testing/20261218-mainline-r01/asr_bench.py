from __future__ import annotations

import json
import math
import os
import statistics
import sys
import time
from pathlib import Path

Z13 = Path(r"D:\xiangmudaima\zjy13")
RUN = Path(__file__).resolve().parent
sys.path.insert(0, str(Z13))
os.environ.setdefault("HF_HOME", r"D:\xiangmudaima\zjy13\_models\hf")
os.environ.setdefault("TRANSFORMERS_CACHE", r"D:\xiangmudaima\zjy13\_models\hf\transformers")

from asr.engine import ASREngine, check_device  # noqa: E402

SAMPLE = Z13 / "tests" / "audio" / "asr_example.wav"


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(p * len(ordered)) - 1))
    return ordered[index]


def stats(values: list[float]) -> dict:
    return {
        "n": len(values),
        "mean": round(statistics.fmean(values), 2),
        "p50": round(percentile(values, 0.50), 2),
        "p95": round(percentile(values, 0.95), 2),
        "max": round(max(values), 2),
        "min": round(min(values), 2),
    }


result = {
    "started_at_local": time.strftime("%Y-%m-%d %H:%M:%S"),
    "sample": str(SAMPLE),
    "sample_sha256_hint": "see collect_baseline.py / asr_weights_sha256.json",
    "cold_loads": [],
    "steady": {},
}

device = check_device(require_gpu=True)
result["device"] = device.to_dict()

engine = None
for index in range(1, 6):
    t0 = time.perf_counter()
    eng = ASREngine(require_gpu=True, warmup=True)
    info = eng.load()
    wall_ms = (time.perf_counter() - t0) * 1000
    result["cold_loads"].append({
        "index": index,
        "load_ms": round(eng.load_ms, 2),
        "warmup_ms": round(eng.warmup_ms, 2) if eng.warmup_ms is not None else None,
        "wall_ms": round(wall_ms, 2),
        "arch_match": info.arch_match,
        "using_gpu": info.using_gpu,
    })
    if engine is None:
        engine = eng
    else:
        del eng

assert engine is not None
rows = []
for index in range(1, 101):
    r = engine.transcribe_file(SAMPLE)
    rows.append({
        "index": index,
        "text": r.text,
        "audio_duration_s": round(r.audio_duration_s, 3),
        "infer_ms": round(r.infer_ms, 2),
        "total_ms": round(r.total_ms, 2),
        "rtf": round(r.realtime_factor, 5),
    })

infer = [row["infer_ms"] for row in rows]
total = [row["total_ms"] for row in rows]
rtf = [row["rtf"] for row in rows]
result["steady"] = {
    "requests": len(rows),
    "texts": sorted({row["text"] for row in rows}),
    "empty_count": sum(1 for row in rows if not row["text"]),
    "infer_ms": stats(infer),
    "total_ms": stats(total),
    "rtf": stats(rtf),
    "first_10": rows[:10],
    "all_rows": rows,
}
result["finished_at_local"] = time.strftime("%Y-%m-%d %H:%M:%S")
(RUN / "asr_bench.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({k: v for k, v in result.items() if k != "steady"}, ensure_ascii=False, indent=2))
print(json.dumps({k: v for k, v in result["steady"].items() if k not in ("all_rows", "first_10")}, ensure_ascii=False, indent=2))
