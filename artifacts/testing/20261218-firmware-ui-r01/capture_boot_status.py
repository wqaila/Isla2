import sys
import time
from pathlib import Path

import serial

out = Path(r"D:\xiangmudaima\artifacts\testing\20261218-firmware-ui-r01\serial_boot_status.log")
port = sys.argv[1] if len(sys.argv) > 1 else "COM7"
data = bytearray()
with serial.Serial(port, 115200, timeout=0.2) as ser:
    # 打开串口本身会触发 USB_UART_CHIP_RESET；等待并收集启动日志。
    time.sleep(0.2)
    end = time.time() + 5.0
    while time.time() < end:
        chunk = ser.read(4096)
        if chunk:
            data.extend(chunk)
    ser.write(b"STATUS\n")
    ser.flush()
    time.sleep(0.3)
    ser.write(b"DASH\n")
    ser.flush()
    time.sleep(0.3)
    ser.write(b"VOICE STATUS\n")
    ser.flush()
    end = time.time() + 3.0
    while time.time() < end:
        chunk = ser.read(4096)
        if chunk:
            data.extend(chunk)
out.write_bytes(data)
text = data.decode("utf-8", errors="replace")
print(f"captured {len(data)} bytes -> {out}")
for line in text.splitlines():
    if any(k in line for k in (
        "ESP-ROM", "ESP-IDF", "boot:", "cpu_start", "esp_image", "Project",
        "App version", "badge:", "badge_net:", "voice:", "BADGE_", "I (", "W (", "E ("
    )):
        if "wifi:" not in line and "esp_netif" not in line:
            print(line)
