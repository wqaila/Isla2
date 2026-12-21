from __future__ import annotations

import argparse
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import serial


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', default='COM7')
    parser.add_argument('--name', required=True)
    parser.add_argument('--commands', nargs='*', default=[])
    parser.add_argument('--seconds', type=float, default=2)
    args = parser.parse_args()
    directory = Path(__file__).resolve().parent
    opened = serial.Serial(port=None, baudrate=115200, timeout=0.1)
    opened.dtr = False
    opened.rts = False
    opened.port = args.port
    records = []
    captured = bytearray()
    with opened:
        for command in [None, *args.commands]:
            started = time.monotonic()
            stamp = datetime.now(timezone.utc).isoformat()
            if command:
                opened.write((command + '\n').encode('ascii'))
                opened.flush()
            block = bytearray()
            while time.monotonic() - started < args.seconds:
                block.extend(opened.read(max(1, min(opened.in_waiting, 65536))))
            captured.extend(block)
            text = block.decode('utf-8', errors='replace')
            parsed = []
            for match in re.finditer(r'(BADGE_[A-Z_]+) (\{[^\r\n]*\})', text):
                try:
                    parsed.append({'type': match[1], 'data': json.loads(match[2])})
                except ValueError:
                    pass
            records.append({'at_utc': stamp, 'command': command, 'duration_s': time.monotonic() - started, 'bytes': len(block), 'responses': parsed})
            print(json.dumps(records[-1], ensure_ascii=True), flush=True)
    (directory / (args.name + '.bin')).write_bytes(captured)
    (directory / (args.name + '.log')).write_text(captured.decode('utf-8', errors='replace'), encoding='utf-8')
    (directory / (args.name + '.json')).write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
