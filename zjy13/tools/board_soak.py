"""真机（ESP32 徽章）连续多轮驱动与判定。

## 为什么需要它

``tools/soak_device.py`` 扮演的是一块**假板子**：它能验证服务端 + 协议 + TTS，
但永远不经过固件的录音、I2S 播放与 `playback_done` 上报。要验证「真机一轮能正常
收尾」，就得让真板子自己跑。

板子运行的 `ai_pet_badge` 固件提供联调串口命令（见 ``docs/firmware.md`` 第十节）：

    TALK            开始录音
    TALK STOP       停止录音并上传

于是本工具用串口代替手指：`TALK` → （可选）用电脑扬声器播放一段测试语音 →
`TALK STOP` → 等这一轮在服务端 `logs/turns.jsonl` 里落下 ``phase=end`` 记录，
按其中的 ``reason`` 判定，而不是看串口打印。

## 用法

前置：服务端已启动、板子已连上、串口可见（默认 COM7）。

    .\\.venv\\Scripts\\python.exe -m tools.board_soak --rounds 20
    .\\.venv\\Scripts\\python.exe -m tools.board_soak --rounds 5 --no-play --record-s 3

    --play / --no-play   录音时是否用扬声器播测试语音（默认 play）
    --wav                测试语音（默认 tests/audio/asr_example.wav）
    --record-s           每次录音时长（默认 3.5s）
    --gap                两轮之间空多久（默认 2s）

退出码：0 达标 / 1 未达标 / 2 前置条件不满足（串口打不开、服务端不可达、板子不在线）。

## 边界

- 麦克风录到的是**环境声**：房间里没人说话、扬声器也听不清时，ASR 可能为空，
  这一轮会以 ``asr_empty`` 收尾。它仍然是一次有效的「录音→上传→收尾」链路验证，
  但不算一次成功的语音对话 —— 汇总里单独统计，不混进收尾率。
- 串口 DEBUG 输出保存到单独日志；汇总会检查已知的 send error / 断线标记，
  其余内容保留给人工复核。
- 只支持 Windows（``winsound`` / COM 口）。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass

import httpx  # noqa: E402

OK_REASONS = frozenset({"playback_done"})
EMPTY_REASONS = frozenset({"asr_empty"})
SERIAL_FAILURE_MARKERS = (
    "send error",
    "transport_poll_write(0)",
    "esp_transport_write() returned 0",
    "abort_connection",
    "upload failed",
    "wifi disconn",
    "wi-fi disconn",
    "websocket disconn",
    "ws disconn",
    "connection lost",
    "serial-capture-error",
)


# ----------------------------------------------------------------------
# 服务端侧读取
# ----------------------------------------------------------------------


def read_end_records(path: Path) -> list[dict[str, Any]]:
    """读取 turns.jsonl 里的全部 ``phase=end`` 记录（文件不存在时为空）。"""
    if not path.is_file():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if item.get("phase") == "end":
            records.append(item)
    return records


def device_snapshot(url: str, timeout: float = 3.0) -> dict[str, Any] | None:
    try:
        resp = httpx.get(f"{url.rstrip('/')}/api/devices", timeout=timeout)
        resp.raise_for_status()
        return resp.json()
    except Exception:  # noqa: BLE001
        return None


def wait_board_idle(
    url: str,
    device_id: str,
    timeout_s: float,
    *,
    poll_s: float = 0.3,
) -> bool:
    """等板子回到 idle（避免在播放中打断它）。"""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        snap = device_snapshot(url)
        if snap:
            for client in snap.get("clients") or []:
                if client.get("device_id") == device_id:
                    if client.get("state") == "idle" and not client.get("is_busy"):
                        return True
                    break
        time.sleep(poll_s)
    return False


def wait_board_state(
    url: str,
    device_id: str,
    state: str,
    timeout_s: float,
    *,
    poll_s: float = 0.05,
) -> bool:
    """等板子进入指定状态（例如 ``recording``）。"""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        snap = device_snapshot(url, timeout=1.0)
        if snap:
            for client in snap.get("clients") or []:
                if client.get("device_id") == device_id:
                    if client.get("state") == state:
                        return True
                    break
        time.sleep(poll_s)
    return False


# ----------------------------------------------------------------------
# 串口 + 播放
# ----------------------------------------------------------------------


class BoardSerial:
    """极薄的串口封装：只发命令，不解析日志。"""

    def __init__(self, port: str, baud: int = 115200) -> None:
        import serial  # 延迟导入：没装 pyserial 时给出可读错误

        self._ser = serial.Serial()
        self._ser.port = port
        self._ser.baudrate = baud
        self._ser.timeout = 0.2
        self._ser.dtr = False   # 不拉 DTR/RTS：避免复位板子
        self._ser.rts = False
        self._ser.open()
        # 丢掉上电以来的积压日志，避免写命令前缓冲区里全是 DEBUG 行
        self._ser.reset_input_buffer()

    def send(self, line: str) -> None:
        self._ser.write((line + "\r\n").encode("utf-8"))
        self._ser.flush()

    def readline(self) -> bytes:
        """Read one console line while the capture thread owns serial input."""
        return self._ser.readline()

    def close(self) -> None:
        try:
            self._ser.close()
        except Exception:  # noqa: BLE001
            pass


def _play_wav_async(path: Path) -> threading.Thread | None:
    try:
        import winsound
    except ImportError:
        return None
    if not path.is_file():
        return None

    def _run() -> None:
        try:
            winsound.PlaySound(str(path), winsound.SND_FILENAME)
        except Exception:  # noqa: BLE001
            pass

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    return thread


class SerialCapture:
    """Save raw board console output during a run without changing its state."""

    def __init__(self, board: BoardSerial, path: Path) -> None:
        self._board = board
        self._path = path
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._file: Any = None

    def start(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._file = self._path.open("x", encoding="utf-8", errors="replace", buffering=1)
        self._thread = threading.Thread(target=self._capture, daemon=True)
        self._thread.start()

    def _capture(self) -> None:
        assert self._file is not None
        while not self._stop.is_set():
            try:
                raw = self._board.readline()
            except Exception as exc:  # noqa: BLE001
                self._write(f"[serial-capture-error] {type(exc).__name__}: {exc}")
                return
            if not raw:
                continue
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n\x00")
            if line:
                self._write(line)

    def _write(self, line: str) -> None:
        assert self._file is not None
        timestamp = dt.datetime.now().astimezone().isoformat(timespec="milliseconds")
        self._file.write(f"{timestamp} {line}\n")

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        if self._file is not None:
            self._file.flush()
            self._file.close()
            self._file = None

    def __enter__(self) -> "SerialCapture":
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def serial_failure_lines(path: Path) -> list[str]:
    """Return serial lines that indicate an upload or connection failure."""
    if not path.is_file():
        return []
    hits: list[str] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        lowered = line.casefold()
        if any(marker in lowered for marker in SERIAL_FAILURE_MARKERS):
            hits.append(line)
    return hits


# ----------------------------------------------------------------------
# 一轮
# ----------------------------------------------------------------------


@dataclass
class BoardRound:
    index: int
    record_s: float
    reason: str | None = None
    ok: bool = False
    empty: bool = False
    turn_ms: float | None = None
    audio_s: float | None = None
    asr_text: str = ""
    reply: str = ""
    timings: dict[str, Any] = field(default_factory=dict)
    late_events: int = 0
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "record_s": self.record_s,
            "reason": self.reason,
            "ok": self.ok,
            "asr_empty": self.empty,
            "turn_ms": _r(self.turn_ms),
            "audio_s": self.audio_s,
            "asr_text": self.asr_text,
            "reply": self.reply,
            "timings": self.timings,
            "late_events": self.late_events,
            "note": self.note,
        }


def _r(value: float | None) -> float | None:
    return round(value, 1) if value is not None else None


def run_round(
    index: int,
    serial_port: BoardSerial,
    *,
    url: str,
    device_id: str,
    record_s: float,
    timeout_s: float,
    wav: Path | None,
    before_count: int,
    turns_path: Path,
) -> BoardRound:
    result = BoardRound(index=index, record_s=record_s)
    serial_port.send("TALK")
    # 串口命令是异步的：必须确认板子真的进了 RECORDING，否则这一轮会以
    # ``empty_audio`` 收尾（实测 20 轮里出现过 1 次）。最多重试两次。
    entered = wait_board_state(url, device_id, "recording", 2.0)
    if not entered:
        serial_port.send("TALK")
        entered = wait_board_state(url, device_id, "recording", 2.0)
    if not entered:
        result.note = "TALK 未进入录音（固件忙或串口命令丢失）"
        return result

    if wav is not None:
        _play_wav_async(wav)
    time.sleep(record_s)
    serial_port.send("TALK STOP")

    deadline = time.monotonic() + timeout_s
    record: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        ends = read_end_records(turns_path)
        if len(ends) > before_count:
            record = ends[-1]
            break
        time.sleep(0.3)

    if record is None:
        result.note = f"{timeout_s:.0f}s 内没有新的 end 记录"
        return result

    result.reason = str(record.get("reason") or "")
    result.ok = result.reason in OK_REASONS
    result.empty = result.reason in EMPTY_REASONS
    result.turn_ms = record.get("turn_ms")
    result.audio_s = (record.get("audio") or {}).get("duration_s")
    result.asr_text = str(record.get("asr_text") or "")
    result.reply = str(record.get("reply") or "")
    result.timings = record.get("timings") or {}
    result.late_events = len(record.get("late_events") or [])
    return result


# ----------------------------------------------------------------------
# 汇总
# ----------------------------------------------------------------------


def summarize(rounds: list[BoardRound], args: argparse.Namespace) -> dict[str, Any]:
    valid = [r for r in rounds if r.reason is not None]
    spoken = [r for r in valid if not r.empty]
    completed = [r for r in spoken if r.ok]
    empty = [r for r in valid if r.empty]
    watchdogs = [r for r in valid if r.reason == "playback_timeout"]
    hanging = [r for r in rounds if r.reason is None]
    close_rate = len(completed) / len(spoken) if spoken else 0.0

    turn_ms = [float(r.turn_ms) for r in valid if r.turn_ms]
    audio_s = [float(r.audio_s) for r in completed if r.audio_s]

    def p95(values: list[float]) -> float | None:
        if not values:
            return None
        ordered = sorted(values)
        return ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))]

    summary: dict[str, Any] = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "device_id": args.device_id,
        "port": args.port,
        "rounds": len(rounds),
        "spoken_rounds": len(spoken),
        "asr_empty": [r.index for r in empty],
        "completed": len(completed),
        "close_rate": round(close_rate, 4),
        "watchdogs": [r.index for r in watchdogs],
        "hanging": [r.index for r in hanging],
        "late_event_rounds": [r.index for r in rounds if r.late_events],
        "turn_ms": {
            "p50": _r(statistics.median(turn_ms)) if turn_ms else None,
            "p95": _r(p95(turn_ms)),
            "max": _r(max(turn_ms)) if turn_ms else None,
        },
        "audio_s": {
            "p50": _r(statistics.median(audio_s)) if audio_s else None,
            "max": _r(max(audio_s)) if audio_s else None,
        },
        "failed_rounds": [r.index for r in valid if not r.ok and not r.empty],
    }

    failures: list[str] = []
    serial_log = str(getattr(args, "serial_log", "") or "")
    serial_path = Path(serial_log) if serial_log else None
    serial_lines = (
        [line for line in serial_path.read_text(encoding="utf-8", errors="replace").splitlines()
         if line.strip()]
        if serial_path is not None and serial_path.is_file()
        else []
    )
    serial_errors = serial_failure_lines(serial_path) if serial_path is not None else []
    summary["serial_log"] = serial_log or None
    summary["serial_lines"] = len(serial_lines) if serial_path is not None else None
    summary["serial_error_lines"] = serial_errors

    attempted = len(rounds)
    if attempted and len(spoken) < attempted * args.min_spoken_ratio:
        failures.append(
            f"有效语音轮 {len(spoken)}/{attempted} 低于要求 "
            f"{args.min_spoken_ratio:.0%}（ASR 多为空：麦克风没听到声音）"
        )
    if close_rate < args.require_close_rate:
        failures.append(
            f"收尾率 {close_rate:.1%} < 要求 {args.require_close_rate:.0%}"
        )
    if len(watchdogs) > args.max_watchdogs:
        failures.append(f"看门狗 {len(watchdogs)} 次 > 允许 {args.max_watchdogs}")
    if len(hanging) > args.max_hanging:
        failures.append(f"悬挂轮 {len(hanging)} > 允许 {args.max_hanging}")
    if serial_path is not None and not serial_path.is_file():
        failures.append("串口日志文件不存在，无法确认 send error / 掉线")
    elif serial_path is not None and not serial_lines:
        failures.append("串口日志为空，无法确认 send error / 掉线")
    if serial_errors:
        failures.append(f"串口日志发现 {len(serial_errors)} 条发送 / 连接异常")

    summary["thresholds"] = {
        "require_close_rate": args.require_close_rate,
        "max_watchdogs": args.max_watchdogs,
        "max_hanging": args.max_hanging,
        "min_spoken_ratio": args.min_spoken_ratio,
    }
    summary["failures"] = failures
    summary["passed"] = not failures
    return summary


def print_summary(summary: dict[str, Any], rounds: list[BoardRound]) -> None:
    print()
    print("=" * 78)
    print(" 真机连续多轮基线")
    print("=" * 78)
    print(f" 设备           {summary['device_id']} @ {summary['port']}")
    print(f" 轮次           {summary['rounds']}（有效语音 {summary['spoken_rounds']}）")
    print(f" 正常收尾       {summary['completed']}/{summary['spoken_rounds']}"
          f"（{summary['close_rate']:.1%}）")
    if summary["asr_empty"]:
        print(f" ASR 为空       {summary['asr_empty']}（麦克风没听到有效语音）")
    if summary["watchdogs"]:
        print(f" 看门狗         {summary['watchdogs']}")
    if summary["hanging"]:
        print(f" 悬挂轮         {summary['hanging']}")
    if summary["turn_ms"]["p50"] is not None:
        print(f" 单轮耗时       P50 {summary['turn_ms']['p50']}ms / "
              f"P95 {summary['turn_ms']['p95']}ms")
    if summary["audio_s"]["p50"] is not None:
        print(f" 回复音频       P50 {summary['audio_s']['p50']}s / "
              f"max {summary['audio_s']['max']}s")
    if summary["late_event_rounds"]:
        print(f" 有迟到事件     {summary['late_event_rounds']}")

    bad = [r for r in rounds if not r.ok and not r.empty]
    if bad:
        print()
        print(" 失败轮明细：")
        for r in bad:
            print(f"   #{r.index:<3} {r.reason or 'hanging':<18} "
                  f"asr={r.asr_text[:20]!r}")
    print()
    print(" 判定：通过 ✅" if summary["passed"] else " 判定：不通过 ❌")
    if not summary["passed"]:
        for item in summary["failures"]:
            print(f"   - {item}")
    print("=" * 78)


# ----------------------------------------------------------------------
# 入口
# ----------------------------------------------------------------------


def run(args: argparse.Namespace) -> int:
    snap = device_snapshot(args.url)
    if snap is None:
        print(f"服务端不可达：{args.url}/api/devices", file=sys.stderr)
        return 2
    online = [
        c.get("device_id") for c in (snap.get("clients") or [])
        if c.get("device_id") == args.device_id
    ]
    if not online:
        print(f"板子 {args.device_id} 不在线；当前在线："
              f"{[c.get('device_id') for c in (snap.get('clients') or [])]}",
              file=sys.stderr)
        return 2

    try:
        board = BoardSerial(args.port, args.baud)
    except Exception as exc:  # noqa: BLE001
        print(f"打不开串口 {args.port}: {exc}", file=sys.stderr)
        return 2

    wav = Path(args.wav) if args.play else None
    if wav is not None and not wav.is_file():
        print(f"测试语音不存在: {wav}", file=sys.stderr)
        board.close()
        return 2

    turns_path = Path(args.turns)
    out_jsonl = Path(args.jsonl)
    out_jsonl.parent.mkdir(parents=True, exist_ok=True)
    serial_log = Path(args.serial_log) if args.serial_log else out_jsonl.with_name(
        out_jsonl.stem + "_serial.log"
    )
    args.serial_log = str(serial_log)
    rounds: list[BoardRound] = []
    capture = SerialCapture(board, serial_log)
    try:
        capture.start()
    except OSError as exc:
        board.close()
        print(f"无法创建串口日志 {serial_log}: {exc}", file=sys.stderr)
        return 2
    try:
        print(f"板子在线，串口 {args.port} 已打开；日志 {serial_log}；开始 {args.rounds} 轮")
        for index in range(1, args.rounds + 1):
            if not wait_board_idle(args.url, args.device_id, timeout_s=args.idle_timeout):
                print(f"--- 第 {index} 轮：板子未回到 idle，跳过")
                rounds.append(BoardRound(index=index, record_s=0, note="未回到 idle"))
                continue
            before = len(read_end_records(turns_path))
            speech_hint = "；请现在近场说话" if not args.play else "；播放测试 WAV"
            print(f"--- 第 {index}/{args.rounds} 轮：录音 {args.record_s}s{speech_hint} ---")
            result = run_round(
                index,
                board,
                url=args.url,
                device_id=args.device_id,
                record_s=args.record_s,
                timeout_s=args.timeout,
                wav=wav,
                before_count=before,
                turns_path=turns_path,
            )
            rounds.append(result)
            print(f"    收尾={result.reason} 音频={result.audio_s}s "
                  f"耗时={result.turn_ms}ms asr={result.asr_text[:24]!r}")
            with out_jsonl.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(result.to_dict(), ensure_ascii=False) + "\n")
            time.sleep(max(0.0, args.gap))
    finally:
        capture.close()
        board.close()

    summary = summarize(rounds, args)
    summary_path = out_jsonl.with_name(out_jsonl.stem + "_summary.json")
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print_summary(summary, rounds)
    print(f" 明细 {out_jsonl}")
    print(f" 汇总 {summary_path}")
    return 0 if summary["passed"] else 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="真机连续多轮基线（串口驱动）")
    ap.add_argument("--port", default="COM7")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--device-id", default="ai-pet-badge")
    ap.add_argument("--url", default="http://127.0.0.1:8765")
    ap.add_argument("--turns", default=str(ROOT / "logs" / "turns.jsonl"))
    ap.add_argument("--rounds", type=int, default=20)
    ap.add_argument("--record-s", type=float, default=3.5)
    ap.add_argument("--gap", type=float, default=2.0)
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--idle-timeout", type=float, default=30.0)
    ap.add_argument("--wav", default=str(ROOT / "tests" / "audio" / "asr_example.wav"))
    ap.add_argument("--play", dest="play", action="store_true", default=True)
    ap.add_argument("--no-play", dest="play", action="store_false")
    ap.add_argument("--jsonl", default=str(ROOT / "logs" / "board_rounds.jsonl"))
    ap.add_argument("--serial-log", default="", help="串口原始日志路径（默认与 --jsonl 同名）")
    ap.add_argument("--require-close-rate", type=float, default=0.95)
    ap.add_argument("--max-watchdogs", type=int, default=0)
    ap.add_argument("--max-hanging", type=int, default=0)
    ap.add_argument("--min-spoken-ratio", type=float, default=0.8)
    return ap


def main() -> int:
    args = build_parser().parse_args()
    if args.rounds <= 0:
        print("--rounds 必须 >= 1", file=sys.stderr)
        return 2
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
