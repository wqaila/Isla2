from __future__ import annotations

import concurrent.futures
import json
import statistics
import time
from pathlib import Path

import httpx

RUN = Path(__file__).resolve().parent
BASE = "http://127.0.0.1:50000"
TEXT = "你好，今天天气不错。"


def one_synth(index: int, text: str = TEXT) -> dict:
    t0 = time.perf_counter()
    try:
        with httpx.Client() as client:
            r = client.post(
                f"{BASE}/synthesize",
                json={"text": text, "voice_id": "elysia", "speed": 1.0},
                timeout=180,
            )
        return {
            "index": index,
            "status": r.status_code,
            "total_ms": round((time.perf_counter() - t0) * 1000, 1),
            "bytes": len(r.content),
            "error": None if r.status_code == 200 else r.text[:200],
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "index": index,
            "status": None,
            "total_ms": round((time.perf_counter() - t0) * 1000, 1),
            "bytes": 0,
            "error": repr(exc),
        }


result = {
    "started_at_local": time.strftime("%Y-%m-%d %H:%M:%S"),
    "text": TEXT,
    "concurrency": {},
    "cancel": {},
}
for level in (1, 2, 4, 8):
    t0 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=level) as pool:
        rows = list(pool.map(one_synth, range(level)))
    wall_ms = round((time.perf_counter() - t0) * 1000, 1)
    ok = [r for r in rows if r["status"] == 200]
    result["concurrency"][str(level)] = {
        "requested": level,
        "ok": len(ok),
        "errors": [r for r in rows if r["status"] != 200],
        "wall_ms": wall_ms,
        "total_ms_p50": round(statistics.median([r["total_ms"] for r in rows]), 1),
        "total_ms_p95": round(sorted(r["total_ms"] for r in rows)[max(0, int(round(0.95 * (len(rows) - 1))))], 1),
        "total_ms_max": round(max(r["total_ms"] for r in rows), 1),
        "rows": rows,
    }

# Cancel/disconnect during a streaming synthesis, then verify a new request succeeds.
text_long = "舰长今天辛苦了，要不要先休息一下呢？我一直都在这里陪着你呀。今天也要记得好好吃饭，别总是忙到忘记时间。等忙完了我们再一起聊聊天吧。" * 2
t0 = time.perf_counter()
first_payload_ms = None
try:
    with httpx.Client() as client:
        with client.stream(
            "POST",
            f"{BASE}/synthesize_stream",
            json={"text": text_long[:120], "voice_id": "elysia", "speed": 1.0},
            timeout=180,
        ) as resp:
            pending = b""
            for raw in resp.iter_raw():
                pending += raw
                while len(pending) >= 4:
                    n = int.from_bytes(pending[:4], "big")
                    if len(pending) < 4 + n:
                        break
                    pending = pending[4 + n:]
                    if n:
                        first_payload_ms = round((time.perf_counter() - t0) * 1000, 1)
                        break
                if first_payload_ms is not None:
                    break
            # Exiting the context closes the HTTP connection while the server may still be generating.
except Exception as exc:  # noqa: BLE001
    result["cancel"]["stream_error"] = repr(exc)
result["cancel"]["first_payload_before_close_ms"] = first_payload_ms
result["cancel"]["closed_at_ms"] = round((time.perf_counter() - t0) * 1000, 1)
time.sleep(1.5)
with httpx.Client() as client:
    h = client.get(f"{BASE}/health", timeout=10)
    result["cancel"]["health_after"] = {"status": h.status_code, "payload": h.json() if h.status_code == 200 else h.text[:200]}
follow = one_synth(99, "你好呀。")
result["cancel"]["followup"] = follow
result["finished_at_local"] = time.strftime("%Y-%m-%d %H:%M:%S")
(RUN / "tts_concurrency_cancel.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({
    "concurrency": {
        k: {key: val for key, val in v.items() if key != "rows"}
        for k, v in result["concurrency"].items()
    },
    "cancel": result["cancel"],
}, ensure_ascii=False, indent=2))