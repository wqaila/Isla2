"""TTS 引擎网关：把两个引擎统一暴露给 Web。

## 两个引擎是什么

| id | 位置 | 说明 |
|---|---|---|
| ``zjy13`` | ``http://127.0.0.1:50000`` | zjy13 自带的 ``scripts/tts_server_wsl.py``（WSL2 里的 CosyVoice3） |
| ``zjy14`` | ``http://127.0.0.1:50001`` | zjy14 的引擎升级（同样是 CosyVoice3，但带文本前端/调度/流式增强） |

两者都有 ``/health`` 与 ``/synthesize``（返回 WAV），所以网关只需要转发与归一化，
不需要把两套客户端代码搬进 Web 进程。

## 为什么由 zjy13 提供

zjy14 的 Web 页面本来就通过 Vite 代理访问 zjy13 的管理端口（记忆 API :8766）。
把 TTS 网关放在同一个管理服务里：

- 浏览器只认一个后端（``/tts/*`` → :8766），不直接跨端口打两个引擎；
- 引擎不可达时，zjy13 能给出**可读的错误**（含启动命令），而不是浏览器 CORS 报错；
- 未来加「引擎切换/对比」只需要改这里，不动前端。

## 边界

网关**不负责启动引擎**：WSL 进程无法从 Python 进程树拉起（见 4.13.x 的实测结论）。
引擎没起来时，接口返回 503 并附带启动命令，由页面展示给用户复制执行。
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger("tts.api")

DEFAULT_TIMEOUT_S = 180.0


@dataclass(slots=True)
class EngineSpec:
    id: str
    label: str
    base_url: str
    start_hint: str = ""
    default_voice: str = "elysia"
    health_path: str = "/health"
    synth_path: str = "/synthesize"

    def url(self, path: str) -> str:
        return f"{self.base_url.rstrip('/')}{path}"


def default_engines() -> dict[str, EngineSpec]:
    """按环境变量构造两个引擎（URL 可改，便于将来搬机器）。"""
    z13 = os.environ.get(
        "TTS_ENGINE_ZJY13_URL", "http://127.0.0.1:50000"
    ).strip() or "http://127.0.0.1:50000"
    z14 = os.environ.get(
        "TTS_ENGINE_ZJY14_URL", "http://127.0.0.1:50001"
    ).strip() or "http://127.0.0.1:50001"
    return {
        "zjy13": EngineSpec(
            id="zjy13",
            label="zjy13 自带引擎（:50000）",
            base_url=z13,
            start_hint=(
                "wsl -e bash /mnt/d/xiangmudaima/zjy13/scripts/serve_tts_wsl.sh"
            ),
        ),
        "zjy14": EngineSpec(
            id="zjy14",
            label="zjy14 引擎升级（:50001）",
            base_url=z14,
            start_hint=(
                "powershell -ExecutionPolicy Bypass "
                "-File zjy14\\scripts\\start_tts.ps1"
            ),
        ),
    }


def _voice_ids(voices: Any) -> list[str]:
    """把两个引擎不同形状的 voices 字段归一化成 id 列表。"""
    result: list[str] = []
    if not isinstance(voices, list):
        return result
    for item in voices:
        if isinstance(item, str):
            result.append(item)
            continue
        if not isinstance(item, dict):
            continue
        name = item.get("voice_id") or item.get("id") or item.get("name")
        if name:
            result.append(str(name))
    return result


class TTSEngineGateway:
    """两个 TTS 引擎的健康检查与合成转发。"""

    def __init__(
        self,
        engines: dict[str, EngineSpec] | None = None,
        *,
        default: str | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        self.engines = engines or default_engines()
        self.default = default or os.environ.get("TTS_ENGINE_DEFAULT", "zjy14")
        if self.default not in self.engines:
            self.default = next(iter(self.engines))
        self.timeout_s = timeout_s

    # ------------------------------------------------------------------

    def health(self, engine_id: str) -> dict[str, Any]:
        spec = self.engines.get(engine_id)
        if spec is None:
            raise KeyError(engine_id)

        started = time.perf_counter()
        base: dict[str, Any] = {
            "id": spec.id,
            "label": spec.label,
            "base_url": spec.base_url,
            "start_hint": spec.start_hint,
            "ok": False,
            "engine": None,
            "device": None,
            "gpu": None,
            "voices": [],
            "error": None,
            "latency_ms": None,
        }
        try:
            # trust_env=False：本地引擎不能走 HTTP_PROXY（实测 Clash 会把 127.0.0.1
            # 的请求也代理掉，返回 502，看起来像"引擎挂了"）。
            with httpx.Client(timeout=3.0, trust_env=False) as client:
                resp = client.get(spec.url(spec.health_path))
            latency = (time.perf_counter() - started) * 1000
            base["latency_ms"] = round(latency, 1)
            if resp.status_code != 200:
                base["error"] = f"health HTTP {resp.status_code}"
                return base
            payload = resp.json()
        except Exception as exc:  # noqa: BLE001 - 任何不可达都归一成 error 文案
            base["error"] = f"{type(exc).__name__}: {exc}"
            return base

        base["ok"] = bool(payload.get("ok", True))
        base["engine"] = payload.get("engine")
        base["device"] = payload.get("device")
        base["gpu"] = payload.get("gpu")
        base["voices"] = _voice_ids(payload.get("voices"))
        base["sample_rate"] = payload.get("sample_rate")
        return base

    def list_engines(self) -> list[dict[str, Any]]:
        return [self.health(engine_id) for engine_id in self.engines]

    # ------------------------------------------------------------------

    def synthesize(
        self,
        engine_id: str,
        text: str,
        *,
        voice_id: str | None = None,
        speed: float = 1.0,
    ) -> tuple[bytes, dict[str, Any]]:
        """调用指定引擎合成，返回 (wav 字节, 元数据)。失败抛 ``EngineError``。"""
        spec = self.engines.get(engine_id)
        if spec is None:
            raise KeyError(engine_id)
        text = (text or "").strip()
        if not text:
            raise ValueError("text 不能为空")

        payload = {
            "text": text,
            "voice_id": voice_id or spec.default_voice,
            "speed": speed,
        }
        started = time.perf_counter()
        try:
            with httpx.Client(
                timeout=self.timeout_s, trust_env=False
            ) as client:
                resp = client.post(spec.url(spec.synth_path), json=payload)
        except Exception as exc:  # noqa: BLE001
            raise EngineUnavailable(
                f"{spec.label} 不可达（{spec.base_url}）。启动命令：{spec.start_hint}"
            ) from exc

        if resp.status_code != 200:
            detail = ""
            try:
                detail = str(resp.json().get("detail") or "")
            except Exception:  # noqa: BLE001
                detail = resp.text[:200]
            raise EngineError(
                f"{spec.label} 合成失败 HTTP {resp.status_code}: {detail}"
            )

        elapsed_ms = (time.perf_counter() - started) * 1000
        meta = {
            "engine_id": spec.id,
            "engine": resp.headers.get("x-engine") or "cosyvoice3",
            "voice_id": resp.headers.get("x-voice-id") or payload["voice_id"],
            "content_type": resp.headers.get("content-type", "audio/wav"),
            "elapsed_ms": round(elapsed_ms, 1),
            "server_ms": _as_float(resp.headers.get("x-total-ms")),
            "duration_s": _as_float(resp.headers.get("x-duration")),
            "rtf": _as_float(resp.headers.get("x-rtf")),
        }
        return resp.content, meta


class EngineError(RuntimeError):
    """引擎返回非 200。"""


class EngineUnavailable(EngineError):
    """引擎不可达（未启动/端口不通）。"""


def _as_float(value: Any) -> float | None:
    try:
        return round(float(value), 3)
    except (TypeError, ValueError):
        return None


def gateway_from_env() -> TTSEngineGateway:
    try:
        timeout = float(os.environ.get("TTS_ENGINE_TIMEOUT_S", DEFAULT_TIMEOUT_S))
    except ValueError:
        timeout = DEFAULT_TIMEOUT_S
    return TTSEngineGateway(
        default_engines(),
        default=os.environ.get("TTS_ENGINE_DEFAULT", "zjy14"),
        timeout_s=max(5.0, timeout),
    )


__all__ = [
    "EngineSpec",
    "EngineError",
    "EngineUnavailable",
    "TTSEngineGateway",
    "default_engines",
    "gateway_from_env",
]
