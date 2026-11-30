/** zjy13 管理 API 里的 TTS 引擎网关（/tts → 127.0.0.1:8766）。
 *
 * 两个引擎：
 *   - zjy13 自带（:50000，WSL 里的 scripts/tts_server_wsl.py）
 *   - zjy14 引擎升级（:50001）
 *
 * 浏览器不直接跨端口打引擎：由 zjy13 转发并归一化错误，
 * 引擎没起来时返回 503 + 启动命令，页面直接展示给用户复制。
 */

export interface EngineHealth {
  id: string;
  label: string;
  base_url: string;
  start_hint: string;
  ok: boolean;
  engine: string | null;
  device: string | null;
  gpu: string | null;
  voices: string[];
  latency_ms: number | null;
  error: string | null;
  sample_rate?: number | null;
}

export interface EnginesResponse {
  engines: EngineHealth[];
  default: string;
}

export interface SynthResult {
  blob: Blob;
  url: string;
  engine: string;
  elapsedMs: number | null;
}

const BASE = import.meta.env.VITE_TTS_BASE || "/tts";

export class TTSError extends Error {
  status: number;
  startHint?: string;

  constructor(message: string, status: number, startHint?: string) {
    super(message);
    this.name = "TTSError";
    this.status = status;
    this.startHint = startHint;
  }
}

async function parseError(res: Response): Promise<never> {
  let message = `TTS 接口返回 ${res.status}`;
  let startHint: string | undefined;
  try {
    const body = (await res.json()) as { error?: string; start_hint?: string };
    if (body.error) message = body.error;
    startHint = body.start_hint;
  } catch {
    /* 非 JSON 错误，保留默认文案 */
  }
  throw new TTSError(message, res.status, startHint);
}

export const ttsApi = {
  async engines(): Promise<EnginesResponse> {
    let res: Response;
    try {
      res = await fetch(`${BASE}/engines`);
    } catch {
      throw new TTSError(
        "连不上 zjy13 管理接口。请确认 zjy13 已启动，且日志里出现「管理 API 已启动」。",
        0,
      );
    }
    if (!res.ok) return parseError(res);
    return (await res.json()) as EnginesResponse;
  },

  async synthesize(
    text: string,
    engine: string,
    opts: { voiceId?: string; speed?: number } = {},
  ): Promise<SynthResult> {
    let res: Response;
    try {
      res = await fetch(`${BASE}/synthesize`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text,
          engine,
          voice_id: opts.voiceId,
          speed: opts.speed ?? 1.0,
        }),
      });
    } catch {
      throw new TTSError("合成请求失败：连不上 zjy13 管理接口。", 0);
    }
    if (!res.ok) return parseError(res);
    const blob = await res.blob();
    const elapsed = Number(res.headers.get("X-Elapsed-Ms") || "");
    return {
      blob,
      url: URL.createObjectURL(blob),
      engine: res.headers.get("X-Engine") || engine,
      elapsedMs: Number.isFinite(elapsed) ? elapsed : null,
    };
  },
};
