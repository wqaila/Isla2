from __future__ import annotations

import json
import os
import sys
import time
import wave
from pathlib import Path

Z13 = Path(r"D:\xiangmudaima\zjy13")
RUN = Path(__file__).resolve().parent
WORK = RUN / "asr_edge_wavs"
sys.path.insert(0, str(Z13))
os.environ.setdefault("HF_HOME", r"D:\xiangmudaima\zjy13\_models\hf")
os.environ.setdefault("TRANSFORMERS_CACHE", r"D:\xiangmudaima\zjy13\_models\hf\transformers")

from asr.engine import ASREngine  # noqa: E402


def write_wav(path: Path, frames: bytes) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(frames)


sample = Z13 / "tests" / "audio" / "asr_example.wav"
with wave.open(str(sample), "rb") as w:
    rate = w.getframerate()
    channels = w.getnchannels()
    width = w.getsampwidth()
    frames = w.readframes(w.getnframes())
bytes_per_sec = rate * channels * width
target65 = int(bytes_per_sec * 65)
path65 = WORK / "sample_65s.wav"
write_wav(path65, (frames * (target65 // len(frames) + 1))[:target65])
# 5s speech + 10s silence + 5s speech (long pause within one file)
speech5 = frames[: int(bytes_per_sec * 5)]
silence10 = b"\x00" * int(bytes_per_sec * 10)
path_pause = WORK / "pause_5s_10s_5s.wav"
write_wav(path_pause, speech5 + silence10 + speech5)

engine = ASREngine(require_gpu=True, warmup=True)
engine.load()
out = {}
for name, path in (("over_65s", path65), ("long_pause_20s", path_pause)):
    try:
        r = engine.transcribe_file(path, normalize=False)
        out[name] = {
            "audio_duration_s": round(r.audio_duration_s, 3),
            "text": r.text,
            "infer_ms": round(r.infer_ms, 1),
            "total_ms": round(r.total_ms, 1),
            "rtf": round(r.realtime_factor, 4),
        }
    except Exception as exc:  # noqa: BLE001
        out[name] = {"error": f"{type(exc).__name__}: {exc}"}
(RUN / "asr_duration_boundary.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(out, ensure_ascii=False, indent=2))