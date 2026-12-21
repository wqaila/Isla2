from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
import serial

RUN = Path(__file__).resolve().parent
URL = "http://127.0.0.1:8765/api/devices"

ser = serial.Serial()
ser.port = "COM7"
ser.baudrate = 115200
ser.timeout = 0.2
ser.dtr = False
ser.rts = False
ser.open()
ser.reset_input_buffer()
raw = bytearray()
states = []


def read_for(seconds: float) -> str:
    end = time.time() + seconds
    data = bytearray()
    while time.time() < end:
        chunk = ser.read(4096)
        if chunk:
            data.extend(chunk)
    raw.extend(data)
    return data.decode("utf-8", "replace")


def send(text: str) -> None:
    ser.write((text + "\n").encode("ascii"))
    ser.flush()


def poll_state(label: str) -> None:
    try:
        clients = httpx.get(URL, timeout=3, trust_env=False).json().get("clients") or []
        for client in clients:
            if client.get("device_id") == "ai-pet-badge":
                states.append({
                    "at": label,
                    "time": time.strftime("%H:%M:%S"),
                    "state": client.get("state"),
                    "connected_s": client.get("connected_s"),
                    "last_heartbeat_s": client.get("last_heartbeat_s"),
                    "errors": client.get("errors_recent"),
                })
    except Exception as exc:  # noqa: BLE001
        states.append({"at": label, "time": time.strftime("%H:%M:%S"), "error": repr(exc)})


read_for(1.0)
send("STATUS")
print(read_for(1.5)[-1200:])
poll_state("before talk")
send("TALK")
for index in range(12):
    text = read_for(1.0)
    poll_state(f"talk+{index + 1}s")
    if text:
        for line in text.splitlines():
            if any(k in line for k in ("voice:", "BADGE_VOICE", "Wi-Fi disconnected", "ESP-ROM", "boot:", "rst:", "Guru", "panic", "BADGE_STATUS")):
                print(line)
send("TALK STOP")
for index in range(8):
    text = read_for(1.0)
    poll_state(f"stop+{index + 1}s")
    if text:
        for line in text.splitlines():
            if any(k in line for k in ("voice:", "BADGE_VOICE", "Wi-Fi disconnected", "ESP-ROM", "boot:", "rst:", "Guru", "panic", "BADGE_STATUS")):
                print(line)
ser.close()
(RUN / "serial_talk_probe.log").write_bytes(raw)
(RUN / "serial_talk_probe.json").write_text(json.dumps(states, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(states, ensure_ascii=False, indent=2))