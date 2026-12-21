from __future__ import annotations

import json
import time
from pathlib import Path

import httpx

RUN = Path(__file__).resolve().parent
text = (
    "舰长今天辛苦了，要不要先休息一下呢？我一直都在这里陪着你呀。"
    "今天也要记得好好吃饭，别总是忙到忘记时间。等忙完了我们再一起聊聊天吧。今天也要开心哦！"
) * 2
text = text[:80]
base = "http://127.0.0.1:50000"

started = time.perf_counter()
first = None
times: list[float] = []
sizes: list[int] = []
pcm = bytearray()
pending = bytearray()
headers = {}
with httpx.Client() as client:
    with client.stream(
        "POST",
        base + "/synthesize_stream",
        json={"text": text, "voice_id": "elysia", "speed": 1.0},
        timeout=240,
    ) as response:
        headers = {k: response.headers.get(k) for k in ("x-sample-rate", "x-engine", "x-voice-id")}
        for raw in response.iter_raw():
            pending.extend(raw)
            while len(pending) >= 4:
                length = int.from_bytes(pending[:4], "big")
                if len(pending) < 4 + length:
                    break
                payload = pending[4:4 + length]
                del pending[:4 + length]
                now = (time.perf_counter() - started) * 1000
                times.append(now)
                if length:
                    if first is None:
                        first = now
                    sizes.append(length)
                    pcm.extend(payload)
total = (time.perf_counter() - started) * 1000
sample_rate = int(headers.get("x-sample-rate") or 24000)
duration = (len(pcm) / 2) / sample_rate
gaps = [round(times[i + 1] - times[i], 1) for i in range(len(times) - 1)]
result = {
    "chars": len(text),
    "status": 200,
    "first_ms": round(first, 1) if first is not None else None,
    "total_ms": round(total, 1),
    "duration_s": round(duration, 3),
    "chunks": len(sizes),
    "max_chunk": max(sizes),
    "max_gap_ms": max(gaps) if gaps else None,
    "rtf": round((total / 1000) / duration, 4),
    "headers": headers,
}
(RUN / "tts_80_exact_stream.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(result, ensure_ascii=False, indent=2))