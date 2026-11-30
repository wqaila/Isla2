/** zjy13 记忆管理 API 客户端。
 *
 * 数据源是 zjy13 的独立管理端口（默认 127.0.0.1:8766），不是 zjy14 自己：
 * 记忆与成本属于「设备侧」的数据，zjy14 只是 TTS 引擎。
 *
 * 开发时走 Vite 代理 `/memory → http://127.0.0.1:8766`（见 vite.config.ts）；
 * 生产可用 `VITE_MEMORY_BASE` 指到绝对地址（后端已开 CORS）。
 */

export type MemoryLayer = "relationship" | "experience" | "preference" | "fact";

export interface MemoryRecord {
  id: number;
  device_key: string;
  layer: MemoryLayer | string;
  content: string;
  dedupe_key: string;
  confidence: number;
  status: string;
  created_at: number;
  updated_at: number;
}

export interface MemoryList {
  device: string;
  count: number;
  memories: MemoryRecord[];
}

export interface MemoryStats {
  total: number;
  active: number;
  by_layer: Record<string, number>;
  superseded: number;
  deleted: number;
}

export interface MemoryUsageDay {
  day: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  turns: number;
}

export interface MemoryUsage {
  days: MemoryUsageDay[];
  totals: {
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
    turns: number;
  };
  cost: { prompt: number; completion: number; total: number; currency: string };
}

const BASE = import.meta.env.VITE_MEMORY_BASE || "/memory";

export class MemoryApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "MemoryApiError";
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, init);
  } catch (exc) {
    throw new MemoryApiError(
      `连不上记忆服务（${BASE}）。请确认 zjy13 已启动，且日志里出现「记忆 API 已启动」。`,
      0,
    );
  }
  if (!res.ok) {
    let detail = "";
    try {
      const body = (await res.json()) as { error?: string };
      detail = body.error ?? "";
    } catch {
      detail = "";
    }
    throw new MemoryApiError(
      `记忆接口返回 ${res.status}${detail ? `：${detail}` : ""}`,
      res.status,
    );
  }
  return (await res.json()) as T;
}

function qs(params: Record<string, string | number | boolean | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === "") continue;
    search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export const memoryApi = {
  list(
    device: string,
    opts: { layer?: string; query?: string; includeDeleted?: boolean; limit?: number } = {},
  ): Promise<MemoryList> {
    return request<MemoryList>(
      `/api/memories${qs({
        device_id: device,
        layer: opts.layer,
        query: opts.query,
        all: opts.includeDeleted ? "1" : "",
        limit: opts.limit,
      })}`,
    );
  },

  stats(device: string): Promise<MemoryStats> {
    return request<MemoryStats>(`/api/memories/stats${qs({ device_id: device })}`);
  },

  usage(device: string, days = 7): Promise<MemoryUsage> {
    return request<MemoryUsage>(
      `/api/memories/usage${qs({ device_id: device, days })}`,
    );
  },

  remove(device: string, id: number): Promise<{ deleted: boolean; id: number }> {
    return request(`/api/memories/${id}${qs({ device_id: device })}`, {
      method: "DELETE",
    });
  },

  exportAll(device: string): Promise<{
    device: string;
    count: number;
    memories: MemoryRecord[];
  }> {
    return request(`/api/memories/export${qs({ device_id: device })}`);
  },
};
