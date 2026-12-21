from __future__ import annotations

import json
import re
import time
from pathlib import Path

import serial

RUN = Path(__file__).resolve().parent
port = serial.Serial()
port.port = "COM7"
port.baudrate = 115200
port.timeout = 0.2
port.dtr = False
port.rts = False
port.open()
port.reset_input_buffer()

raw = bytearray()
parsed = {}


def read_for(seconds: float) -> str:
    end = time.time() + seconds
    data = bytearray()
    while time.time() < end:
        chunk = port.read(4096)
        if chunk:
            data.extend(chunk)
    raw.extend(data)
    return data.decode("utf-8", "replace")


def command(text: str, wait_s: float = 1.0) -> str:
    port.write((text + "\n").encode("ascii"))
    port.flush()
    return read_for(wait_s)


# Drain boot noise and collect a clean device snapshot.
parsed["pre_drain"] = read_for(0.5)
parsed["status_before"] = command("STATUS", 1.5)
parsed["dashboard"] = command("DASH", 1.0)
parsed["imu"] = command("IMU", 1.0)
parsed["sd"] = command("SD", 1.0)
parsed["voice_status_before"] = command("VOICE STATUS", 1.0)
parsed["selftest"] = command("IMU SELFTEST", 2.0)
parsed["bench_start"] = command("IMU BENCH", 1.0)
parsed["bench"] = read_for(12.0)
parsed["status_after_bench"] = command("STATUS", 1.5)
parsed["dashboard_after_bench"] = command("DASH", 1.0)
parsed["voice_status_after_bench"] = command("VOICE STATUS", 1.0)

port.close()
(RUN / "board_probe.log").write_bytes(raw)


def extract_lines(key: str, prefix: str) -> list[dict]:
    out = []
    for line in parsed.get(key, "").splitlines():
        line = line.strip()
        if prefix in line:
            start = line.find(prefix)
            body = line[start + len(prefix):].strip()
            try:
                out.append(json.loads(body))
            except json.JSONDecodeError:
                out.append({"raw": body})
    return out


summary = {
    "collected_at_local": time.strftime("%Y-%m-%d %H:%M:%S"),
    "status_before": extract_lines("status_before", "BADGE_STATUS "),
    "dashboard_before": extract_lines("dashboard", "BADGE_DASHBOARD "),
    "imu": extract_lines("imu", "BADGE_IMU "),
    "sd": extract_lines("sd", "BADGE_SD "),
    "voice_before": extract_lines("voice_status_before", "BADGE_VOICE "),
    "selftest": extract_lines("selftest", "BADGE_SELFTEST "),
    "benchmark": extract_lines("bench", "BADGE_BENCHMARK "),
    "render": extract_lines("bench", "BADGE_RENDER "),
    "status_after_bench": extract_lines("status_after_bench", "BADGE_STATUS "),
    "dashboard_after_bench": extract_lines("dashboard_after_bench", "BADGE_DASHBOARD "),
    "voice_after_bench": extract_lines("voice_status_after_bench", "BADGE_VOICE "),
}
(RUN / "board_probe.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(summary, ensure_ascii=False, indent=2))