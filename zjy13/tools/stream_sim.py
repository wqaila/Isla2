"""流式上行（v2）协议模拟器 —— 不用板子也能验证端到端链路。

对应 docs/STREAMING-UPGRADE.md 第七节「验证方式」。

它做的事与固件完全一致：

    1. ``device_hello``（声明 ``audio_frame=stream8`` / ``streaming=true``）
    2. ``audio_start``（带端侧 turn_id）—— **不等** session_start，立刻开传
    3. 每 ``--chunk-ms`` 发一个 8 字节包头 + ≤3200 字节 PCM
    4. 尾包打 FINAL，再补 ``audio_end``
    5. 收 ``asr_partial`` / ``asr_final`` / ``llm_final`` / ``playback_start``

用法：

    # 用仓库自带的示例语音跑一轮
    .venv\\Scripts\\python.exe -m tools.stream_sim --wav tests/audio/asr_example.wav

    # 不按实时节奏，最快速度把协议跑一遍（只验协议，不看延迟收益）
    .venv\\Scripts\\python.exe -m tools.stream_sim --fast

    # 连跑 3 轮，并打印每轮各阶段耗时
    .venv\\Scripts\\python.exe -m tools.stream_sim --turns 3 --report logs/stream_sim.json

    # 抢话打断：第 1 轮播报中立刻发第 2 轮
    .venv\\Scripts\\python.exe -m tools.stream_sim --barge-in

退出码：0 全部轮次拿到 ``asr_final``；1 有轮次失败。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np

from server.protocol import (
    FRAME_FORMAT_STREAM,
    PROTOCOL_VERSION,
    STREAM_CHUNK_MS,
    STREAM_MAX_PAYLOAD,
    STREAM_SAMPLE_RATE,
    encode_stream_frame,
    split_stream_payload,
)
from server.ws.audio import resample_linear

logger = logging.getLogger("stream_sim")

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WAV = ROOT / "tests" / "audio" / "asr_example.wav"


# ---------------------------------------------------------------------------
# 音频准备
# ---------------------------------------------------------------------------


def load_pcm16_mono(path: Path, *, target_sr: int = STREAM_SAMPLE_RATE) -> bytes:
    """把任意 WAV 读成 16k / 16bit / 单声道 PCM（与固件采集格式一致）。"""
    with wave.open(str(path), "rb") as w:
        channels = w.getnchannels()
        width = w.getsampwidth()
        sr = w.getframerate()
        frames = w.readframes(w.getnframes())

    if width != 2:
        raise SystemExit(f"只支持 16bit WAV，实际 {width * 8}bit: {path}")

    data = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    if sr != target_sr and data.size:
        data = resample_linear(data, sr, target_sr)
    pcm = np.clip(data, -1.0, 1.0)
    return np.round(pcm * 32767.0).astype("<i2").tobytes()


def synthetic_pcm(seconds: float = 2.0, *, freq: float = 220.0) -> bytes:
    """没有 WAV 时生成一段正弦（只用于跑通协议，ASR 大概率识别为空）。"""
    n = int(STREAM_SAMPLE_RATE * seconds)
    t = np.arange(n, dtype=np.float32) / STREAM_SAMPLE_RATE
    wave_f = 0.2 * np.sin(2 * np.pi * freq * t)
    return np.round(wave_f * 32767.0).astype("<i2").tobytes()


# ---------------------------------------------------------------------------
# 会话
# ---------------------------------------------------------------------------


class StreamSimClient:
    """一个极简的 v2 客户端。"""

    def __init__(
        self,
        url: str,
        *,
        chunk_ms: int = STREAM_CHUNK_MS,
        pace: bool = True,
        timeout_s: float = 60.0,
    ) -> None:
        self.url = url
        self.chunk_ms = chunk_ms
        self.pace = pace
        self.timeout_s = timeout_s
        self.messages: list[dict[str, Any]] = []
        self.audio_bytes = 0
        self.audio_frames = 0
        self.device_turn = 0
        self.events: dict[str, float] = {}
        #: 按到达顺序记录 (type, 时刻)，多轮时每轮各取一条
        self.timeline: list[tuple[str, float]] = []
        self._seen_types: set[str] = set()

    # ---- 底层 ----

    async def _send_json(self, ws: Any, msg: dict[str, Any]) -> None:
        await ws.send(json.dumps(msg, ensure_ascii=False))

    async def _reader(self, ws: Any, stop: asyncio.Event) -> None:
        """后台收下行消息，记录类型与到达时刻。"""
        try:
            async for raw in ws:
                if isinstance(raw, (bytes, bytearray)):
                    self.messages.append({"type": "binary", "bytes": len(raw)})
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                mtype = str(msg.get("type", ""))
                self.messages.append(msg)
                now = time.perf_counter()
                if mtype:
                    self.timeline.append((mtype, now))
                if mtype and mtype not in self._seen_types:
                    self._seen_types.add(mtype)
                    self.events.setdefault(mtype, now)
                    logger.info("← %s %s", mtype, _brief(msg))
                if mtype == "turn_done" and stop.is_set():
                    return
        except Exception:  # noqa: BLE001 - 连接关闭属正常
            return

    # ---- 单轮 ----

    async def talk(self, ws: Any, pcm: bytes, *, turn: int, final_wait: float = 30.0) -> dict:
        """完整跑一轮：audio_start → 分块 → FINAL → audio_end → 等 asr_final。"""
        self.device_turn = turn
        frames = split_stream_payload(pcm, limit=STREAM_MAX_PAYLOAD)
        chunk_bytes_per_frame = max(
            1, int(STREAM_SAMPLE_RATE * self.chunk_ms / 1000) * 2
        )

        await self._send_json(ws, {
            "type": "audio_start",
            "protocol_version": PROTOCOL_VERSION,
            "turn_id": turn,
            "sample_rate": STREAM_SAMPLE_RATE,
            "channels": 1,
            "bits": 16,
            "encoding": "pcm_s16le",
            "chunk_ms": self.chunk_ms,
            "streaming": True,
            "audio_frame": FRAME_FORMAT_STREAM,
        })
        self.events[f"turn{turn}:audio_start"] = time.perf_counter()
        timeline_mark = len(self.timeline)

        seq = 0
        t0 = time.perf_counter()
        for idx, frame in enumerate(frames):
            is_last = idx == len(frames) - 1
            await ws.send(encode_stream_frame(turn, seq, frame, final=is_last))
            seq += 1
            self.audio_frames += 1
            self.audio_bytes += len(frame)
            if self.pace:
                # 按真实节奏发：每帧大约对应 chunk_bytes_per_frame 个音频字节
                await asyncio.sleep(len(frame) / (STREAM_SAMPLE_RATE * 2))
        elapsed = time.perf_counter() - t0
        self.events[f"turn{turn}:upload_done"] = time.perf_counter()

        logger.info(
            "→ 上传完成 turn=%d 帧=%d 字节=%d 用时=%.2fs（%.1f KB/s）",
            turn, seq, self.audio_bytes, elapsed,
            (self.audio_bytes / max(elapsed, 1e-6)) / 1024,
        )

        await self._send_json(ws, {
            "type": "audio_end",
            "protocol_version": PROTOCOL_VERSION,
            "turn_id": turn,
        })
        self.events[f"turn{turn}:audio_end"] = time.perf_counter()

        # 等 asr_final（VAD 或 audio_end 都会触发）。只看本轮之后到达的那些，
        # 否则第二轮会立刻拿到第一轮的旧记录。
        deadline = time.time() + final_wait
        end = None
        while time.time() < deadline:
            end = next(
                (ts for kind, ts in self.timeline[timeline_mark:]
                 if kind == "asr_final"),
                None,
            )
            if end is not None:
                break
            await asyncio.sleep(0.05)

        if end is not None:
            self.events[f"turn{turn}:asr_final"] = end
        return {
            "turn": turn,
            "frames": seq,
            "bytes": self.audio_bytes,
            "upload_s": round(elapsed, 3),
            "asr_ready_s": round(end - t0, 3) if end else None,
            "ok": end is not None,
        }

    def note_turn_event(self, turn: int, mtype: str) -> None:
        self.events.setdefault(f"turn{turn}:{mtype}", time.perf_counter())


def _brief(msg: dict[str, Any]) -> str:
    """日志里只打关键字段，避免刷屏。"""
    keep = ("text", "code", "message", "turn_id", "reason", "duration_s")
    return str({k: msg[k] for k in keep if k in msg})[:160]


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


async def run(args: argparse.Namespace) -> int:
    import websockets

    if args.wav:
        path = Path(args.wav)
        if not path.is_file():
            logger.error("WAV 不存在: %s", path)
            return 2
        pcm = load_pcm16_mono(path)
        logger.info("音频: %s（%.2fs / %d 字节）", path.name,
                    len(pcm) / (STREAM_SAMPLE_RATE * 2), len(pcm))
    else:
        pcm = synthetic_pcm(args.seconds)
        logger.warning("未指定 --wav，使用合成正弦（识别结果可能为空）")

    url = f"ws://{args.host}:{args.port}{args.path}"
    client = StreamSimClient(url, chunk_ms=args.chunk_ms, pace=not args.fast)
    logger.info("连接 %s", url)

    reports: list[dict[str, Any]] = []
    async with websockets.connect(url) as ws:
        reader = asyncio.create_task(client._reader(ws, asyncio.Event()))
        await client._send_json(ws, {
            "type": "device_hello",
            "protocol_version": PROTOCOL_VERSION,
            "device_id": args.device_id,
            "firmware": "stream-sim/1.0",
            "token": args.token,
            "audio_frame": FRAME_FORMAT_STREAM,
            "streaming": True,
        })
        await asyncio.sleep(0.2)

        for i in range(1, args.turns + 1):
            logger.info("—— 第 %d 轮 ——", i)
            report = await client.talk(ws, pcm, turn=i)
            reports.append(report)
            if not report["ok"]:
                logger.error("第 %d 轮没有拿到 asr_final", i)
                break
            if args.barge_in and i == 1:
                logger.info("触发抢话：立刻开始第 2 轮（旧轮应被取消）")
                continue
            # 等这一轮播完（playback_done 由真实设备发，模拟器只等 turn_done）
            await asyncio.sleep(args.gap)
        await asyncio.sleep(0.5)
        reader.cancel()

    # ---- 汇总 ----
    print()
    print("=" * 62)
    print("流式上行验证结果")
    print("=" * 62)
    for r in reports:
        status = "OK " if r["ok"] else "FAIL"
        print(
            f"  [{status}] turn={r['turn']} 帧={r['frames']} 字节={r['bytes']} "
            f"上传={r['upload_s']}s 首字就绪={r['asr_ready_s']}s"
        )
    types = sorted({m.get("type", "") for m in client.messages if m.get("type")})
    print(f"  收到消息类型: {', '.join(types) or '(无)'}")

    if args.report:
        out = Path(args.report)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(
                {
                    "url": url,
                    "turns": reports,
                    "message_types": types,
                    "frames": client.audio_frames,
                    "bytes": client.audio_bytes,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"  报告已写入 {out}")

    return 0 if reports and all(r["ok"] for r in reports) else 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="流式上行（v2）协议模拟器：验证端到端流式音频上传与实时识别"
    )
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--path", default="/")
    ap.add_argument("--device-id", default="stream-sim")
    ap.add_argument("--token", default="")
    ap.add_argument("--wav", default=str(DEFAULT_WAV),
                    help="测试音频（默认仓库自带示例）；传空串则用合成正弦")
    ap.add_argument("--chunk-ms", type=int, default=STREAM_CHUNK_MS)
    ap.add_argument("--turns", type=int, default=1)
    ap.add_argument("--seconds", type=float, default=2.0,
                    help="不传 --wav 时合成音频的时长")
    ap.add_argument("--fast", action="store_true", help="不按实时节奏发送")
    ap.add_argument("--barge-in", action="store_true", help="第 1 轮后立刻抢话")
    ap.add_argument("--gap", type=float, default=1.5, help="轮次之间的等待（秒）")
    ap.add_argument("--report", default="", help="把结果写成 JSON")
    ap.add_argument("--verbose", "-v", action="store_true")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())