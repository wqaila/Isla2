import sys
import time
from pathlib import Path

try:
    import serial
except ImportError:
    print("pyserial not installed", file=sys.stderr)
    sys.exit(2)

out = Path(r"D:\xiangmudaima\artifacts\testing\20261218-firmware-ui-r01\serial_after_flash.log")
port = sys.argv[1] if len(sys.argv) > 1 else "COM7"
seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 10.0
data = bytearray()
with serial.Serial(port, 115200, timeout=0.2) as ser:
    end = time.time() + seconds
    while time.time() < end:
        chunk = ser.read(4096)
        if chunk:
            data.extend(chunk)
out.write_bytes(data)
print(f"captured {len(data)} bytes -> {out}")
print(data.decode("utf-8", errors="replace")[-4000:])
