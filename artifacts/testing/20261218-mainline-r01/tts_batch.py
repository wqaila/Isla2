from __future__ import annotations

import io
import json
import math
import time
import wave
from pathlib import Path

import httpx

RUN = Path(__file__).resolve().parent
BASE = "http://127.0.0.1:50000"


def wav_info(data: bytes) -> dict:
    with wave.open(io.BytesIO(data), "rb") as wav:
        frames = wav.readframes(wav.getnframes())
        import array

        samples = array.array("h")
        samples.frombytes(frames)
        if len(samples) % 2 == 0:
            samples = samples[::2]
        peak = max(abs(x) for x in samples) if samples else 0
        rms = math.sqrt(sum(x * x for x in samples) / len(samples)) if samples else 0.0
        return {
            "sample_rate": wav.getframerate(),
            "channels": wav.getnchannels(),
            "bits_per_sample": wav.getsampwidth() * 8,
            "frames": wav.getnframes(),
            "duration_s": round(wav.getnframes() / wav.getframerate(), 3),
            "peak_int16": peak,
            "rms_int16": round(rms, 1),
            "clipped_samples": sum(1 for x in samples if abs(x) >= 32767),
        }


def synth(text: str, *, speed: float = 1.0, voice: str = "elysia", timeout: float = 240) -> dict:
    started = time.perf_counter()
    with httpx.Client() as client:
        try:
            resp = client.post(
                f"{BASE}/synthesize",
                json={"text": text, "voice_id": voice, "speed": speed},
                timeout=timeout,
            )
        except Exception as exc:  # noqa: BLE001
            return {"status": None, "error": repr(exc), "total_ms": round((time.perf_counter() - started) * 1000, 1)}
    total_ms = (time.perf_counter() - started) * 1000
    if resp.status_code != 200:
        return {"status": resp.status_code, "error": resp.text[:400], "total_ms": round(total_ms, 1)}
    info = wav_info(resp.content)
    return {
        "status": 200,
        "total_ms": round(total_ms, 1),
        "rtf": round((total_ms / 1000) / info["duration_s"], 4) if info["duration_s"] else None,
        "headers": {
            k: resp.headers.get(k)
            for k in ("x-sample-rate", "x-duration", "x-total-ms", "x-rtf", "x-engine", "x-voice-id")
        },
        "audio": info,
        "bytes": len(resp.content),
        "content": resp.content,
    }


def synth_stream(text: str, *, speed: float = 1.0, timeout: float = 240) -> dict:
    started = time.perf_counter()
    first_ms = None
    chunk_times: list[float] = []
    chunk_sizes: list[int] = []
    pcm = bytearray()
    headers = {}
    pending = bytearray()
    total_ms = None
    with httpx.Client() as client:
        try:
            with client.stream(
                "POST",
                f"{BASE}/synthesize_stream",
                json={"text": text, "voice_id": "elysia", "speed": speed},
                timeout=timeout,
            ) as resp:
                headers = {k: resp.headers.get(k) for k in ("x-sample-rate", "x-engine", "x-voice-id")}
                if resp.status_code != 200:
                    body = resp.read().decode("utf-8", "replace")
                    return {"status": resp.status_code, "error": body[:400]}
                for raw in resp.iter_raw():
                    if not raw:
                        continue
                    pending.extend(raw)
                    while len(pending) >= 4:
                        length = int.from_bytes(pending[:4], "big")
                        if len(pending) < 4 + length:
                            break
                        payload = bytes(pending[4:4 + length])
                        del pending[:4 + length]
                        now = (time.perf_counter() - started) * 1000
                        if length == 0:
                            chunk_times.append(now)
                            continue
                        if first_ms is None:
                            first_ms = now
                        chunk_times.append(now)
                        chunk_sizes.append(length)
                        pcm.extend(payload)
            total_ms = (time.perf_counter() - started) * 1000
        except Exception as exc:  # noqa: BLE001
            return {"status": None, "error": repr(exc), "first_ms": first_ms}
    sample_rate = int(headers.get("x-sample-rate") or 24000)
    duration = (len(pcm) / 2) / sample_rate
    gaps = [round(chunk_times[i + 1] - chunk_times[i], 1) for i in range(len(chunk_times) - 1)]
    return {
        "status": 200,
        "first_ms": round(first_ms, 1) if first_ms is not None else None,
        "total_ms": round(total_ms, 1),
        "duration_s": round(duration, 3),
        "rtf": round((total_ms / 1000) / duration, 4) if duration else None,
        "chunks": len(chunk_sizes),
        "max_chunk": max(chunk_sizes) if chunk_sizes else 0,
        "max_gap_ms": max(gaps) if gaps else None,
        "headers": headers,
        "pcm_bytes": len(pcm),
    }


texts = {
    "10": "你好呀今天天气真不错",
    "30": "舰长今天辛苦了，要不要先休息一下呢？我一直都在这里陪着你呀。",
    "80": ("舰长今天辛苦了，要不要先休息一下呢？我一直都在这里陪着你呀。今天也要记得好好吃饭，别总是忙到忘记时间。等忙完了我们再一起聊聊天吧。")[:80],
    "150": ("舰长今天辛苦了，要不要先休息一下呢？我一直都在这里陪着你呀。今天也要记得好好吃饭，别总是忙到忘记时间。等忙完了我们再一起聊聊天吧。" * 4)[:150],
}
texts = {k: v[:int(k)] for k, v in texts.items()}

result = {
    "started_at_local": time.strftime("%Y-%m-%d %H:%M:%S"),
    "base_url": BASE,
    "health": None,
    "known_sentence": {},
    "stream_vs_buffered": {},
    "speed": {},
    "invalid": {},
}

with httpx.Client() as client:
    h = client.get(f"{BASE}/health", timeout=10)
    result["health"] = {"status": h.status_code, "payload": h.json()}

known = "舰长你好呀，今天也元气满满呢！"
known_result = synth(known)
if known_result.get("status") == 200:
    (RUN / "tts_known.wav").write_bytes(known_result.pop("content"))
result["known_sentence"]["buffered"] = known_result
known_stream = synth_stream(known)
result["known_sentence"]["stream"] = known_stream

for label, text in texts.items():
    buffered = synth(text)
    if buffered.get("status") == 200 and label in ("10", "80"):
        (RUN / f"tts_{label}.wav").write_bytes(buffered.pop("content"))
    else:
        buffered.pop("content", None)
    streamed = synth_stream(text)
    result["stream_vs_buffered"][label] = {
        "chars": len(text),
        "text": text,
        "buffered": buffered,
        "stream": streamed,
    }

for speed in (0.8, 1.0, 1.2, 0.5, 2.0):
    item = synth("舰长今天辛苦了，要不要休息一下呢？", speed=speed)
    item.pop("content", None)
    result["speed"][str(speed)] = item

for label, payload in {
    "empty": {"text": "   ", "voice_id": "elysia", "speed": 1.0},
    "too_long": {"text": "测" * 2000, "voice_id": "elysia", "speed": 1.0},
    "unknown_voice": {"text": "你好", "voice_id": "not-a-voice", "speed": 1.0},
    "speed_low": {"text": "你好", "voice_id": "elysia", "speed": 0.4},
    "speed_high": {"text": "你好", "voice_id": "elysia", "speed": 2.1},
}.items():
    try:
        with httpx.Client() as client:
            resp = client.post(f"{BASE}/synthesize", json=payload, timeout=30)
        result["invalid"][label] = {"status": resp.status_code, "body": resp.text[:300]}
    except Exception as exc:  # noqa: BLE001
        result["invalid"][label] = {"status": None, "error": repr(exc)}

with httpx.Client() as client:
    result["health_after"] = {"status": client.get(f"{BASE}/health", timeout=10).status_code}

result["finished_at_local"] = time.strftime("%Y-%m-%d %H:%M:%S")
(RUN / "tts_batch.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({
    "health": result["health"],
    "known_sentence": result["known_sentence"],
    "stream_vs_buffered": {
        k: {
            "chars": v["chars"],
            "buffered_status": v["buffered"].get("status"),
            "buffered_total_ms": v["buffered"].get("total_ms"),
            "buffered_duration_s": v["buffered"].get("audio", {}).get("duration_s"),
            "stream_status": v["stream"].get("status"),
            "stream_first_ms": v["stream"].get("first_ms"),
            "stream_total_ms": v["stream"].get("total_ms"),
            "stream_duration_s": v["stream"].get("duration_s"),
            "stream_chunks": v["stream"].get("chunks"),
            "stream_max_gap_ms": v["stream"].get("max_gap_ms"),
        }
        for k, v in result["stream_vs_buffered"].items()
    },
    "speed": {
        k: {
            "status": v.get("status"),
            "total_ms": v.get("total_ms"),
            "duration_s": v.get("audio", {}).get("duration_s"),
            "rtf": v.get("rtf"),
            "peak": v.get("audio", {}).get("peak_int16"),
            "rms": v.get("audio", {}).get("rms_int16"),
            "clipped": v.get("audio", {}).get("clipped_samples"),
        }
        for k, v in result["speed"].items()
    },
    "invalid": result["invalid"],
    "health_after": result["health_after"],
}, ensure_ascii=False, indent=2))