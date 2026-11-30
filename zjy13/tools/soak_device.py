"""真机连续多轮压测（soak）与可判定基线。

## 为什么单独一个工具

``tools/ws_client_sim.py`` 能跑 ``--rounds N``，但它的产物是**打印给人看的**：
没有落盘、没有序号完整性校验、没有成功判定，也没有「这一轮为什么失败」。
于是「连续 20 轮到底稳不稳」只能靠人肉数日志 —— 这正是 2026-11-25
真机复盘卡住的地方（``docs/WORKLOG-2026-11-25.md`` 遗留第 1 条）。

本工具在模拟器之上补齐三件事：

1. **每轮落盘**：JSONL（给机器）+ ``summary.json``（给判定），
   服务端侧的对应记录是 ``logs/turns.jsonl``（``server/ws/turn_metrics.py``）。
2. **完整性校验**：下行音频的 ``seq`` 跳变 / 重复 / 回退 / 轮次错位，
   以及「收到音频但没有任何收尾消息」的悬挂轮次。
3. **退出码即结论**：收尾率、看门狗次数、P95 延迟、序号错误数任一不达标
   就返回 1，可直接挂到 CI 或一键脚本里。

## 用法

对着**已在运行**的服务（真机或模拟器都行）::

    python -m tools.soak_device --rounds 20 --interval 1.0

    # 每 5 轮插一次「播放中打断」，每 10 轮重连一次
    python -m tools.soak_device --rounds 20 --interrupt-every 5 --reconnect-every 10

    # 保存每轮下行 PCM 用于音色/音质离线评估
    python -m tools.soak_device --rounds 10 --dump-pcm logs/soak_pcm

判定阈值（不达标退出码 1）::

    --require-close-rate 0.95   正常收尾（turn_done.reason=playback_done）占比
    --max-watchdogs 0           播放看门狗次数
    --max-seq-errors 0          seq 跳变/重复/回退/轮次错位
    --max-p95-e2e-ms 15000      端到端 P95
    --max-p95-first-audio-ms 3000  首块音频 P95

## 与真机的关系

本工具扮演开发板：握手 → 录音 → 上传 → 收 ASR/LLM/TTS 消息 → 收音频帧 →
回报 ``playback_done``。它**不能替代真机**（不验证 I2S、功放、缓冲溢出），
但能把「服务端 + 协议 + 填充音 + 看门狗」这一段先跑稳，并给出可回归的基线；
真机上再跑同一条命令，差异就只剩固件侧。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
import wave
from collections import Counter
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

import websockets  # noqa: E402

from server.protocol import (  # noqa: E402
    BINARY_MAGIC,
    CANCEL,
    ERROR,
    RECORDING_STOP,
    TURN_CANCELLED,
    TURN_DONE,
    AudioFrame,
    Envelope,
    turn_id_to_short,
)
from tools.ws_client_sim import DeviceSimulator  # noqa: E402

DEFAULT_TIMEOUT_S = 150.0


# ----------------------------------------------------------------------
# 序号完整性
# ----------------------------------------------------------------------


@dataclass
class SeqStats:
    """下行音频帧的序号完整性。"""

    frames: int = 0
    gaps: int = 0
    duplicates: int = 0
    backwards: int = 0
    turn_mismatch: int = 0
    first_seq: int | None = None
    last_seq: int | None = None
    details: list[str] = field(default_factory=list)

    def add(self, frame: AudioFrame, expected_short: int | None) -> None:
        if frame.payload == b"":
            return
        self.frames += 1
        seq = int(frame.seq)
        if expected_short is not None and frame.turn_id_short != expected_short:
            self.turn_mismatch += 1
            if len(self.details) < 5:
                self.details.append(
                    f"轮次错位 seq={seq} 帧turn={frame.turn_id_short:08X} "
                    f"期望={expected_short:08X}"
                )

        if self.last_seq is None:
            self.first_seq = seq
            self.last_seq = seq
            return

        delta = (seq - self.last_seq) & 0xFFFF
        if delta == 0:
            self.duplicates += 1
            if len(self.details) < 5:
                self.details.append(f"重复 seq={seq}")
        elif delta != 1:
            if delta < 0x8000:
                self.gaps += 1
                detail = f"跳变 {self.last_seq}->{seq}（间隔 {delta}）"
            else:
                self.backwards += 1
                detail = f"回退 {self.last_seq}->{seq}"
            if len(self.details) < 5:
                self.details.append(detail)
        self.last_seq = seq

    @property
    def errors(self) -> int:
        return self.gaps + self.duplicates + self.backwards + self.turn_mismatch

    def to_dict(self) -> dict[str, Any]:
        return {
            "frames": self.frames,
            "gaps": self.gaps,
            "duplicates": self.duplicates,
            "backwards": self.backwards,
            "turn_mismatch": self.turn_mismatch,
            "first_seq": self.first_seq,
            "last_seq": self.last_seq,
            "details": self.details,
        }


# ----------------------------------------------------------------------
# 每轮结果
# ----------------------------------------------------------------------


@dataclass
class RoundResult:
    index: int
    kind: str = "normal"          # normal / interrupt / reconnect
    close_reason: str | None = None
    ok: bool = False
    cancelled: bool = False
    errors: list[dict[str, Any]] = field(default_factory=list)
    seq: SeqStats = field(default_factory=SeqStats)
    audio_frames: int = 0
    audio_bytes: int = 0
    first_audio_ms: float | None = None
    e2e_ms: float | None = None
    asr_text: str = ""
    reply_text: str = ""
    wall_s: float = 0.0
    notes: list[str] = field(default_factory=list)

    @property
    def duration_s(self) -> float:
        return self.audio_bytes / 2 / 24000

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "kind": self.kind,
            "close_reason": self.close_reason,
            "ok": self.ok,
            "cancelled": self.cancelled,
            "first_audio_ms": _r(self.first_audio_ms),
            "e2e_ms": _r(self.e2e_ms),
            "wall_s": round(self.wall_s, 2),
            "audio_frames": self.audio_frames,
            "audio_bytes": self.audio_bytes,
            "audio_s": round(self.duration_s, 2),
            "asr_text": self.asr_text,
            "reply_text": self.reply_text,
            "seq": self.seq.to_dict(),
            "errors": self.errors,
            "notes": self.notes,
        }


def _r(value: float | None) -> float | None:
    return round(value, 1) if value is not None else None


# ----------------------------------------------------------------------
# 一轮的执行
# ----------------------------------------------------------------------


async def run_round(
    sim: DeviceSimulator,
    *,
    index: int,
    wav: Path,
    chunk_ms: int,
    timeout_s: float,
    interrupt_after_ms: float | None,
    dump_pcm: list[bytes] | None,
) -> RoundResult:
    """跑一轮完整对话，返回结构化结果。

    与 ``DeviceSimulator.stop_recording`` 的区别：本函数在收音频的同时
    做序号校验、可选的「播放中打断」，并把每个下行帧存进 ``dump_pcm``。
    """
    result = RoundResult(index=index)
    started = await sim.start_recording()
    turn_id = str(started.get("turn_id") or "")
    expected_short = turn_id_to_short(turn_id) if turn_id else None

    sent = await sim.send_audio_wav(Path(wav), chunk_ms=chunk_ms)
    result.notes.append(f"上传 {sent} 块")

    t0 = time.perf_counter()
    await sim.ws.send(json.dumps(Envelope(type=RECORDING_STOP).to_dict(),
                                 ensure_ascii=False))
    first_audio_at: float | None = None
    interrupted = False

    while True:
        try:
            raw = await asyncio.wait_for(sim.ws.recv(), timeout=timeout_s)
        except asyncio.TimeoutError:
            result.notes.append(f"{timeout_s:.0f}s 内未收到 turn_done")
            result.close_reason = "client_timeout"
            break
        except websockets.exceptions.ConnectionClosed:
            result.notes.append("连接在轮次中途断开")
            result.close_reason = "disconnected"
            break

        if isinstance(raw, (bytes, bytearray)):
            data = bytes(raw)
            frame: AudioFrame | None = None
            if data and data[0] == BINARY_MAGIC:
                try:
                    frame = AudioFrame.decode(data)
                except ValueError as exc:
                    result.notes.append(f"非法音频帧: {exc}")
            if frame is not None and frame.payload:
                result.seq.add(frame, expected_short)
                result.audio_frames += 1
                result.audio_bytes += len(frame.payload)
                if result.first_audio_ms is None:
                    result.first_audio_ms = (time.perf_counter() - t0) * 1000
                    first_audio_at = time.perf_counter()
                if dump_pcm is not None:
                    dump_pcm.append(frame.payload)
            # 交给模拟器：它负责在收到结束标记后回报 playback_done
            sim._on_binary(data, t0)  # noqa: SLF001 - 复用协议处理，避免重复实现

            if (
                interrupt_after_ms is not None
                and not interrupted
                and first_audio_at is not None
                and (time.perf_counter() - first_audio_at) * 1000 >= interrupt_after_ms
            ):
                interrupted = True
                result.kind = "interrupt"
                await sim.ws.send(
                    json.dumps(Envelope(type=CANCEL).to_dict(), ensure_ascii=False)
                )
            continue

        msg = json.loads(raw)
        mtype = msg.get("type")
        if mtype in ("asr_final",):
            result.asr_text = str(msg.get("text") or "")
        elif mtype in ("llm_final",):
            result.reply_text = str(msg.get("text") or "")
        elif mtype == ERROR:
            result.errors.append(msg)
        # 逐条交给模拟器维护状态（含 turn_done 判定）
        done = await sim._on_json(msg, t0)  # noqa: SLF001
        if mtype == TURN_DONE:
            # Envelope.to_dict() 把 payload 摊平到顶层，reason 不在 payload 里
            result.close_reason = str(msg.get("reason") or "")
            result.e2e_ms = (time.perf_counter() - t0) * 1000
            result.ok = result.close_reason == "playback_done"
            break
        if mtype == TURN_CANCELLED:
            result.close_reason = "turn_cancelled"
            result.cancelled = True
            result.e2e_ms = (time.perf_counter() - t0) * 1000
            break
        if done:  # fatal error
            result.close_reason = "fatal_error"
            break

    result.wall_s = time.perf_counter() - t0
    # 服务端可能稍后才发完收尾，给一点余量再进入下一轮
    await asyncio.sleep(0.05)
    return result


# ----------------------------------------------------------------------
# 汇总与判定
# ----------------------------------------------------------------------


def summarize(results: list[RoundResult], args: argparse.Namespace) -> dict[str, Any]:
    normal = [r for r in results if r.kind != "interrupt"]
    interrupts = [r for r in results if r.kind == "interrupt"]
    completed = [r for r in normal if r.ok]
    watchdogs = [r for r in results if r.close_reason == "playback_timeout"]
    hanging = [r for r in results if r.close_reason in (None, "client_timeout", "disconnected")]

    close_rate = len(completed) / len(normal) if normal else 0.0
    seq_errors = sum(r.seq.errors for r in results)
    first_audio = [r.first_audio_ms for r in completed if r.first_audio_ms]
    e2e = [r.e2e_ms for r in completed if r.e2e_ms]
    reasons = Counter(r.close_reason or "hanging" for r in results)

    def p95(values: list[float]) -> float | None:
        if not values:
            return None
        ordered = sorted(values)
        idx = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
        return ordered[idx]

    summary: dict[str, Any] = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "target": args.url,
        "rounds": len(results),
        "normal_rounds": len(normal),
        "interrupt_rounds": len(interrupts),
        "completed": len(completed),
        "close_rate": round(close_rate, 4),
        "reasons": dict(reasons),
        "watchdogs": len(watchdogs),
        "hanging": [r.index for r in hanging],
        "seq_errors": seq_errors,
        "seq_detail": {
            "frames": sum(r.seq.frames for r in results),
            "gaps": sum(r.seq.gaps for r in results),
            "duplicates": sum(r.seq.duplicates for r in results),
            "backwards": sum(r.seq.backwards for r in results),
            "turn_mismatch": sum(r.seq.turn_mismatch for r in results),
        },
        "first_audio_ms": {
            "p50": _r(statistics.median(first_audio)) if first_audio else None,
            "p95": _r(p95(first_audio)),
            "max": _r(max(first_audio)) if first_audio else None,
        },
        "e2e_ms": {
            "p50": _r(statistics.median(e2e)) if e2e else None,
            "p95": _r(p95(e2e)),
            "max": _r(max(e2e)) if e2e else None,
        },
        "audio_total_s": round(sum(r.duration_s for r in results), 2),
        "failed_rounds": [r.index for r in results if not r.ok and r.kind != "interrupt"],
    }

    failures: list[str] = []
    if close_rate < args.require_close_rate:
        failures.append(
            f"收尾率 {close_rate:.1%} < 要求 {args.require_close_rate:.0%}"
        )
    if len(watchdogs) > args.max_watchdogs:
        failures.append(f"看门狗 {len(watchdogs)} 次 > 允许 {args.max_watchdogs}")
    if seq_errors > args.max_seq_errors:
        failures.append(f"序号错误 {seq_errors} > 允许 {args.max_seq_errors}")
    p95_e2e = summary["e2e_ms"]["p95"]
    if p95_e2e is not None and p95_e2e > args.max_p95_e2e_ms:
        failures.append(
            f"端到端 P95 {p95_e2e:.0f}ms > 允许 {args.max_p95_e2e_ms}ms"
        )
    p95_first = summary["first_audio_ms"]["p95"]
    if p95_first is not None and p95_first > args.max_p95_first_audio_ms:
        failures.append(
            f"首块 P95 {p95_first:.0f}ms > 允许 {args.max_p95_first_audio_ms}ms"
        )

    summary["thresholds"] = {
        "require_close_rate": args.require_close_rate,
        "max_watchdogs": args.max_watchdogs,
        "max_seq_errors": args.max_seq_errors,
        "max_p95_e2e_ms": args.max_p95_e2e_ms,
        "max_p95_first_audio_ms": args.max_p95_first_audio_ms,
    }
    summary["failures"] = failures
    summary["passed"] = not failures
    return summary


def print_summary(summary: dict[str, Any], results: list[RoundResult]) -> None:
    print()
    print("=" * 78)
    print(" 连续多轮基线")
    print("=" * 78)
    print(f" 目标           {summary['target']}")
    print(f" 轮次           {summary['rounds']}（普通 {summary['normal_rounds']} / "
          f"打断 {summary['interrupt_rounds']}）")
    print(f" 正常收尾       {summary['completed']}/{summary['normal_rounds']}"
          f"（{summary['close_rate']:.1%}）")
    if summary["reasons"]:
        print(" 收尾原因       " + ", ".join(
            f"{k}={v}" for k, v in sorted(summary["reasons"].items())
        ))
    if summary["seq_detail"]["frames"]:
        d = summary["seq_detail"]
        print(f" 下行音频       {d['frames']} 帧 / {summary['audio_total_s']}s"
              f"，跳变 {d['gaps']} 重复 {d['duplicates']} 回退 {d['backwards']}"
              f" 轮次错位 {d['turn_mismatch']}")
    if summary["first_audio_ms"]["p50"] is not None:
        print(f" 首块延迟       P50 {summary['first_audio_ms']['p50']}ms / "
              f"P95 {summary['first_audio_ms']['p95']}ms")
    if summary["e2e_ms"]["p50"] is not None:
        print(f" 端到端         P50 {summary['e2e_ms']['p50']}ms / "
              f"P95 {summary['e2e_ms']['p95']}ms")
    if summary["hanging"]:
        print(f" 悬挂轮次       {summary['hanging']}（有开始无收尾）")

    bad = [r for r in results if not r.ok and r.kind != "interrupt"]
    if bad:
        print()
        print(" 失败轮明细：")
        for r in bad:
            extra = r.seq.details or []
            print(f"   #{r.index:<3} {r.close_reason or 'hanging':<18}"
                  f" 音频 {r.audio_frames} 帧"
                  f" 首块 {_r(r.first_audio_ms)}ms"
                  + (f"  {extra[0]}" if extra else ""))

    print()
    if summary["passed"]:
        print(" 判定：通过 ✅")
    else:
        print(" 判定：不通过 ❌")
        for item in summary["failures"]:
            print(f"   - {item}")
    print("=" * 78)


# ----------------------------------------------------------------------
# 入口
# ----------------------------------------------------------------------


async def run(args: argparse.Namespace) -> int:
    wavs = _resolve_wavs(args)
    if not wavs:
        print(f"找不到 WAV: {args.wav}", file=sys.stderr)
        return 2

    out_jsonl = Path(args.jsonl) if args.jsonl else ROOT / "logs" / "soak_rounds.jsonl"
    out_jsonl.parent.mkdir(parents=True, exist_ok=True)
    dump_dir = Path(args.dump_pcm) if args.dump_pcm else None
    if dump_dir is not None:
        dump_dir.mkdir(parents=True, exist_ok=True)

    sim = DeviceSimulator(args.url, token=args.token, device_id=args.device_id,
                          out_channels=args.in_channels,
                          out_sample_rate=args.in_sample_rate)
    results: list[RoundResult] = []
    try:
        await sim.connect()
        print(f"已连接 {args.url}，开始 {args.rounds} 轮（间隔 {args.interval}s）")
        for index in range(1, args.rounds + 1):
            wav = wavs[(index - 1) % len(wavs)]
            kind = "normal"
            if args.reconnect_every and index > 1 and (index - 1) % args.reconnect_every == 0:
                kind = "reconnect"
                print(f"--- 第 {index} 轮：先重连 ---")
                await sim.close()
                await asyncio.sleep(0.5)
                await sim.connect()
            interrupt = (
                args.interrupt_after_ms
                if args.interrupt_every and index % args.interrupt_every == 0
                else None
            )
            pcm: list[bytes] | None = [] if dump_dir is not None else None
            print(f"--- 第 {index}/{args.rounds} 轮 [{kind}] {wav.name} ---")
            result = await run_round(
                sim,
                index=index,
                wav=wav,
                chunk_ms=args.chunk_ms,
                timeout_s=args.timeout,
                interrupt_after_ms=interrupt,
                dump_pcm=pcm,
            )
            results.append(result)
            print(
                f"    收尾={result.close_reason} 音频={result.audio_frames} 帧"
                f" 首块={_r(result.first_audio_ms)}ms 端到端={_r(result.e2e_ms)}ms"
            )
            if result.seq.errors:
                print(f"    !! 序号错误 {result.seq.errors}: {result.seq.details}")
            if pcm:
                _write_pcm_wav(dump_dir / f"round_{index:03d}.wav", b"".join(pcm))
            _append_jsonl(out_jsonl, result)
            await asyncio.sleep(max(0.0, args.interval))
    finally:
        await sim.close()

    summary = summarize(results, args)
    summary_path = out_jsonl.with_name(out_jsonl.stem + "_summary.json")
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print_summary(summary, results)
    print(f" 明细 {out_jsonl}")
    print(f" 汇总 {summary_path}")
    return 0 if summary["passed"] else 1


def _resolve_wavs(args: argparse.Namespace) -> list[Path]:
    if args.wav_dir:
        return sorted(Path(args.wav_dir).glob("*.wav"))
    path = Path(args.wav)
    return [path] if path.is_file() else []


def _append_jsonl(path: Path, result: RoundResult) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(result.to_dict(), ensure_ascii=False) + "\n")


def _write_pcm_wav(path: Path, pcm: bytes, sample_rate: int = 24000) -> None:
    if not pcm:
        return
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="真机连续多轮压测与判定基线")
    ap.add_argument("--url", default="ws://127.0.0.1:8765")
    ap.add_argument("--token", default="")
    ap.add_argument("--device-id", default="soak-sim")
    ap.add_argument("--rounds", type=int, default=20)
    ap.add_argument("--interval", type=float, default=1.0, help="轮间空闲秒数")
    ap.add_argument("--wav", default=str(ROOT / "tests" / "audio" / "asr_example.wav"))
    ap.add_argument("--wav-dir", default="", help="目录下的 wav 轮流使用（更接近真实多轮）")
    ap.add_argument("--chunk-ms", type=int, default=100)
    ap.add_argument("--in-channels", type=int, default=4)
    ap.add_argument("--in-sample-rate", type=int, default=16000)
    ap.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S)
    ap.add_argument("--jsonl", default="", help="每轮明细输出（默认 logs/soak_rounds.jsonl）")
    ap.add_argument("--dump-pcm", default="", help="保存每轮下行 PCM 的目录")
    ap.add_argument("--interrupt-every", type=int, default=0,
                    help="每 N 轮插一次播放中打断（0=关闭）")
    ap.add_argument("--interrupt-after-ms", type=float, default=0.0,
                    help="收到首块音频后多少毫秒发 cancel（默认 0=立刻，模拟播放中打断）")
    ap.add_argument("--reconnect-every", type=int, default=0,
                    help="每 N 轮先断线重连一次（0=关闭）")
    ap.add_argument("--require-close-rate", type=float, default=0.95)
    ap.add_argument("--max-watchdogs", type=int, default=0)
    ap.add_argument("--max-seq-errors", type=int, default=0)
    ap.add_argument("--max-p95-e2e-ms", type=float, default=15000.0)
    ap.add_argument("--max-p95-first-audio-ms", type=float, default=3000.0)
    return ap


def main() -> int:
    args = build_parser().parse_args()
    if args.rounds <= 0:
        print("--rounds 必须 >= 1", file=sys.stderr)
        return 2
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
