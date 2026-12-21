import time
from pathlib import Path

import serial

out = Path(r"D:\xiangmudaima\artifacts\testing\20261218-firmware-ui-r01\serial_voice_addr_check.log")
data = bytearray()
with serial.Serial("COM7", 115200, timeout=0.2) as ser:
    # 打开串口可能触发 USB_UART_CHIP_RESET，先等板子启动并清掉启动日志。
    time.sleep(4.5)
    ser.read(65536)
    ser.write(b"VOICE 192.168.43.164 8765\n")
    ser.flush()
    time.sleep(1.5)
    ser.write(b"VOICE STATUS\n")
    ser.flush()
    time.sleep(0.5)
    ser.write(b"VOICE STOP\n")
    ser.flush()
    time.sleep(0.5)
    ser.write(b"VOICE STATUS\n")
    ser.flush()
    end = time.time() + 2.0
    while time.time() < end:
        chunk = ser.read(4096)
        if chunk:
            data.extend(chunk)
out.write_bytes(data)
text = data.decode("utf-8", errors="replace")
print(f"captured {len(data)} bytes -> {out}")
for line in text.splitlines():
    if "BADGE_VOICE" in line or "voice:" in line or "voice " in line or "192.168.43.164" in line:
        print(line)
