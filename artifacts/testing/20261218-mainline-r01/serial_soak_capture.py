from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import httpx
import serial

RUN = Path(__file__).resolve().parent
URL = "http://127.0.0.1:8765/api/devices"
TURNS = Path(r"D:\xiangmudaima\zjy13\logs\turns.jsonl")
WAV = RUN / "tts_10.wav"

raw = bytearray()
lock = threading.Lock()
stop = threading.Event()
ser = serial.Serial()
ser.port = "COM7"
ser.baudrate = 115200
ser.timeout = 0.05
ser.dtr = False
ser.rts = False
ser.open()
ser.reset_input_buffer()


def reader() -> None:
    while not stop.is_set():
        try:
            data = ser.read(4096)
        except Exception:
            break
        if data:
            with lock:
                raw.extend(data)


threading.Thread(target=reader, daemon=True).start()


def send(text: str) -> None:
    ser.write((text + "\r\n").encode("ascii"))
    ser.flush()


def device() -> dict | None:
    try:
        snap = httpx.get(URL, timeout=3, trust_env=False).json()
    except Exception:
        return None
    for client in snap.get("clients") or []:
        if client.get("device_id") == "ai-pet-badge":
            return client
    return None


def wait_state(state: str, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        client = device()
        if client and client.get("state") == state:
            return True
        time.sleep(0.1)
    return False


def end_count() -> int:
    if not TURNS.is_file():
        return 0
    count = 0
    for line in TURNS.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            if json.loads(line).get("phase") == "end":
                count += 1
        except json.JSONDecodeError:
            pass
    return count


def play_wav() -> None:
    try:
        import winsound

        winsound.PlaySound(str(WAV), winsound.SND_FILENAME)
    except Exception:
        pass


rounds = []
for index in range(1, 6):
    # wait idle
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        client = device()
        if client and client.get("state") == "idle":
            break
        time.sleep(0.2)
    before = end_count()
    send("TALK")
    entered = wait_state("recording", 2.0)
    if not entered:
        send("TALK")
        entered = wait_state("recording", 2.0)
    if not entered:
        rounds.append({"index": index, "entered": False, "reason": "talk_not_entered"})
        continue
    threading.Thread(target=play_wav, daemon=True).start()
    time.sleep(3.5)
    send("TALK STOP")
    deadline = time.monotonic() + 50
    record = None
    while time.monotonic() < deadline:
        if end_count() > before:
            lines = TURNS.read_text(encoding="utf-8", errors="replace").splitlines()
            for line in reversed(lines):
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if item.get("phase") == "end":
                    record = item
                    break
            break
        time.sleep(0.3)
    rounds.append({
        "index": index,
        "entered": True,
        "reason": record.get("reason") if record else None,
        "turn_ms": record.get("turn_ms") if record else None,
        "asr_text": record.get("asr_text") if record else None,
        "playback_ms": (record.get("timings") or {}).get("playback_ms") if record else None,
    })
    time.sleep(1.0)

stop.set()
try:
    ser.close()
except Exception:
    pass
(RUN / "serial_soak_capture.log").write_bytes(raw)
(RUN / "serial_soak_capture.json").write_text(json.dumps(rounds, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(rounds, ensure_ascii=False, indent=2))
text = raw.decode("utf-8", "replace")
for marker in ("poll_write", "send error", "WebSocket 错误", "上传失败", "ESP-ROM", "rst:", "Guru", "panic", "Wi-Fi disconnected", "reason 201"):
    print(marker, text.count(marker))