from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECT = Path(r'D:\xiangmudaima\zjy13')
sys.path.insert(0, str(PROJECT))

from tools import board_soak


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def main() -> None:
    if (ROOT / 'board_five.jsonl').exists():
        raise RuntimeError('Refusing to overwrite existing five-round evidence')
    stopping = threading.Event()
    gpu_rows = []

    def sample_gpu() -> None:
        while not stopping.is_set():
            result = subprocess.run(
                ['nvidia-smi', '--query-gpu=timestamp,memory.used,memory.free,utilization.gpu,temperature.gpu,power.draw,clocks.gr,clocks.mem', '--format=csv,noheader,nounits'],
                capture_output=True, text=True, timeout=8,
            )
            gpu_rows.append({'at_utc': stamp(), 'csv': result.stdout.strip(), 'exit_code': result.returncode})
            stopping.wait(1)

    original = board_soak.BoardSerial

    class CapturedSerial(original):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.finished = threading.Event()
            self.capture = (ROOT / 'board_five_serial.bin').open('wb')
            self.events = (ROOT / 'board_five_serial_events.jsonl').open('w', encoding='utf-8')
            self.reader = threading.Thread(target=self.read_loop, daemon=True)
            self.reader.start()

        def read_loop(self):
            try:
                while not self.finished.is_set():
                    block = self._ser.read(max(1, min(self._ser.in_waiting, 65536)))
                    if block:
                        self.capture.write(block)
                        self.capture.flush()
                        self.events.write(json.dumps({'at_utc': stamp(), 'monotonic_s': time.monotonic(), 'direction': 'rx', 'text': block.decode('utf-8', errors='replace')}, ensure_ascii=False) + '\n')
                        self.events.flush()
            except Exception as exc:
                self.events.write(json.dumps({'at_utc': stamp(), 'reader_error': str(exc)}) + '\n')

        def send(self, line):
            self.events.write(json.dumps({'at_utc': stamp(), 'monotonic_s': time.monotonic(), 'direction': 'tx', 'command': line}) + '\n')
            self.events.flush()
            super().send(line)

        def close(self):
            self.finished.set()
            self.reader.join(timeout=2)
            super().close()
            self.capture.close()
            self.events.close()

    board_soak.BoardSerial = CapturedSerial
    arguments = board_soak.build_parser().parse_args([
        '--port', 'COM7', '--device-id', 'ai-pet-badge', '--rounds', '5',
        '--record-s', '7', '--gap', '2', '--timeout', '75', '--idle-timeout', '20',
        '--turns', str(PROJECT / 'logs' / 'turns.jsonl'),
        '--jsonl', str(ROOT / 'board_five.jsonl'),
    ])
    started = stamp()
    sampler = threading.Thread(target=sample_gpu, daemon=True)
    sampler.start()
    try:
        with (ROOT / 'board_five_console.txt').open('w', encoding='utf-8') as output:
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                exit_code = board_soak.run(arguments)
    finally:
        stopping.set()
        sampler.join(timeout=10)
        (ROOT / 'board_five_gpu.json').write_text(json.dumps(gpu_rows, indent=2), encoding='utf-8')
        serial_path = ROOT / 'board_five_serial.bin'
        if serial_path.exists():
            (ROOT / 'board_five_serial.log').write_text(serial_path.read_bytes().decode('utf-8', errors='replace'), encoding='utf-8')
    result = {'started_at_utc': started, 'ended_at_utc': stamp(), 'exit_code': exit_code, 'planned_rounds': 5, 'record_s': 7, 'input_wav_duration_s': 5.5466875, 'tts_service': 'existing gateway configuration, port 50000', 'physical_audio_verified_by_human': False, 'external_acoustic_capture': False}
    (ROOT / 'board_five_execution.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result, indent=2))
    print((ROOT / 'board_five_console.txt').read_text(encoding='utf-8'))


if __name__ == '__main__':
    main()
