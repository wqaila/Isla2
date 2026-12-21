from __future__ import annotations

import argparse
import re
import time
from pathlib import Path

import serial
from PIL import Image


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', default='COM7')
    parser.add_argument('--out', required=True)
    parser.add_argument('--timeout', type=float, default=60)
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    port = serial.Serial(port=None, baudrate=115200, timeout=0.2)
    port.dtr = False
    port.rts = False
    port.port = args.port
    try:
        port.open()
        port.reset_input_buffer()
        time.sleep(0.3)
        port.write(b'SHOT\n')
        port.flush()
        deadline = time.monotonic() + min(10, args.timeout)
        header = b''
        while time.monotonic() < deadline:
            line = port.readline()
            if line.startswith(b'BADGE_SNAPSHOT '):
                header = line.strip()
                break
        match = re.fullmatch(rb'BADGE_SNAPSHOT (\d+) (\d+) (\d+) (\d+)', header)
        if match is None:
            raise RuntimeError(f'snapshot header missing/invalid: {header!r}')
        width, height, stride, size = (int(part) for part in match.groups())
        if size != width * height * 2 or stride < width * 2:
            raise RuntimeError(f'unexpected dimensions/stride: {width}x{height}, stride={stride}, size={size}')
        pixels = bytearray()
        deadline = time.monotonic() + args.timeout
        while len(pixels) < size and time.monotonic() < deadline:
            block = port.read(min(4096, size - len(pixels)))
            if block:
                pixels.extend(block)
        if len(pixels) != size:
            raise RuntimeError(f'short snapshot: {len(pixels)}/{size}')
        trailing = port.read(128)
        (root / 'screen_rgb565.bin').write_bytes(pixels)
        image = Image.new('RGB', (width, height))
        decoded = bytearray(width * height * 3)
        for index in range(width * height):
            value = pixels[index * 2] | pixels[index * 2 + 1] << 8
            red = (value >> 11) & 0x1F
            green = (value >> 5) & 0x3F
            blue = value & 0x1F
            offset = index * 3
            decoded[offset] = red * 255 // 31
            decoded[offset + 1] = green * 255 // 63
            decoded[offset + 2] = blue * 255 // 31
        image.frombytes(bytes(decoded))
        output = Path(args.out)
        output.parent.mkdir(parents=True, exist_ok=True)
        image.save(output)
        print(f'width={width} height={height} stride={stride} bytes={size} end_marker={b"BADGE_SNAPSHOT_END" in trailing} image={output}')
    finally:
        port.close()


if __name__ == '__main__':
    main()
