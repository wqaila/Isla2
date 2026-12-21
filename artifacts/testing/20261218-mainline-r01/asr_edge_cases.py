from __future__ import annotations

import json
import math
import random
import sys
import time
import wave
from pathlib import Path

Z13 = Path(r"D:\xiangmudaima\zjy13")
RUN = Path(__file__).resolve().parent
WORK = RUN / "asr_edge_wavs"
WORK.mkdir(exist_ok=True)
sys.path.insert(0, str(Z13))

import os
os.environ.setdefault("HF_HOME", r"D:\xiangmudaima\zjy13\_models\hf")
os.environ.setdefault("TRANSFORMERS_CACHE", r"D:\xiangmudaima\zjy13\_models\hf\transformers")

from asr.engine import ASREngine  # noqa: E402


def write_wav(path: Path, frames: bytes, rate: int = 16000, channels: int = 1) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)


sample = Z13 / "tests" / "audio" / "asr_example.wav"
with wave.open(str(sample), "rb") as w:
    rate = w.getframerate()
    channels = w.getnchannels()
    width = w.getsampwidth()
    sample_frames = w.readframes(w.getnframes())
bytes_per_sec = rate * channels * width

files = {}
write_wav(WORK / "empty_0s.wav", b"")
write_wav(WORK / "short_0.1s.wav", b"\x00" * int(bytes_per_sec * 0.1))
write_wav(WORK / "silence_1s.wav", b"\x00" * int(bytes_per_sec * 1.0))
rng = random.Random(20261218)
noise = b"".join(int(rng.gauss(0, 200)).to_bytes(2, "little", signed=True) for _ in range(int(rate * 1.0)))
write_wav(WORK / "noise_1s.wav", noise)
sine = b"".join(
    int(8000 * math.sin(2 * math.pi * 440 * i / rate)).to_bytes(2, "little", signed=True)
    for i in range(int(rate * 1.0))
)
write_wav(WORK / "tone_440_1s.wav", sine)
(WORK / "corrupt.wav").write_bytes(b"RIFF\x10\x00\x00\x00WAVEfmt not-a-real-wav")
for seconds in (1, 5, 15, 30, 60):
    target = int(bytes_per_sec * seconds)
    data = (sample_frames * (target // len(sample_frames) + 1))[:target]
    write_wav(WORK / f"sample_{seconds}s.wav", data)

engine = ASREngine(require_gpu=True, warmup=True)
engine.load()
result = {
    "started_at_local": time.strftime("%Y-%m-%d %H:%M:%S"),
    "invalid_cases": {},
    "duration_cases": {},
}
for name in ("empty_0s", "short_0.1s", "silence_1s", "noise_1s", "tone_440_1s", "corrupt"):
    path = WORK / f"{name}.wav"
    entry = {"bytes": path.stat().st_size}
    try:
        r = engine.transcribe_file(path)
        entry.update({
            "text": r.text,
            "audio_duration_s": round(r.audio_duration_s, 3),
            "infer_ms": round(r.infer_ms, 1),
            "rtf": round(r.realtime_factor, 4),
        })
    except Exception as exc:  # noqa: BLE001
        entry["error"] = f"{type(exc).__name__}: {exc}"
    result["invalid_cases"][name] = entry

for seconds in (1, 5, 15, 30, 60):
    path = WORK / f"sample_{seconds}s.wav"
    t0 = time.perf_counter()
    try:
        r = engine.transcribe_file(path, normalize=False)
        result["duration_cases"][str(seconds)] = {
            "text": r.text,
            "audio_duration_s": round(r.audio_duration_s, 3),
            "infer_ms": round(r.infer_ms, 1),
            "total_ms": round(r.total_ms, 1),
            "rtf": round(r.realtime_factor, 4),
            "wall_ms": round((time.perf_counter() - t0) * 1000, 1),
        }
    except Exception as exc:  # noqa: BLE001
        result["duration_cases"][str(seconds)] = {"error": f"{type(exc).__name__}: {exc}"}
result["finished_at_local"] = time.strftime("%Y-%m-%d %H:%M:%S")
(RUN / "asr_edge_cases.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(result, ensure_ascii=False, indent=2))