# 语音引擎（zjy13 自带 + zjy14 升级）在 Web 中统一管理

> 一句话：两个 TTS 引擎都能在 zjy14 的「语音引擎」页看到状态、切音色、试听。
>
> 代码：`server/tts_api.py`（网关）、`server/memory_api.py`（管理 API 路由）、
> `zjy14/web/src/pages/EnginesPage.tsx`（页面）、`zjy14/web/src/api/tts.ts`（客户端）。

---

## 一、两个引擎

| id | 地址 | 是什么 | 启动方式 |
|---|---|---|---|
| `zjy13` | `http://127.0.0.1:50000` | zjy13 自带的 `scripts/tts_server_wsl.py`（WSL2 里的 CosyVoice3） | `wsl -e bash /mnt/d/xiangmudaima/zjy13/scripts/serve_tts_wsl.sh` |
| `zjy14` | `http://127.0.0.1:50001` | zjy14 的引擎升级（文本前端 / 调度 / 流式增强） | `powershell -ExecutionPolicy Bypass -File zjy14\scripts\start_tts.ps1` |

两者都有 `/health` 与 `/synthesize`（返回 WAV + `x-duration` / `x-total-ms` / `x-rtf` 头），
所以网关只做**转发 + 归一化**，不把两套客户端搬进 Web 进程。

## 二、为什么由 zjy13 管理 API 代理

```
浏览器 :5173/engines
  ├─ GET  /tts/engines      →  zjy13 管理 API :8766/api/tts/engines
  └─ POST /tts/synthesize   →  zjy13 管理 API :8766/api/tts/synthesize
                                     ├─→ :50000（zjy13 引擎）
                                     └─→ :50001（zjy14 引擎）
```

- 浏览器只认一个后端，不用处理两个引擎的 CORS；
- 引擎不可达时，zjy13 返回 **503 + 可读的启动命令**，页面直接展示复制；
- 将来加「引擎对比 / 自动降级」只改网关，不动前端。

## 三、页面能力

| 区块 | 内容 |
|---|---|
| 引擎状态 | 在线/离线、引擎名、设备（cuda/cpu）、GPU、健康延迟、音色列表 |
| 启动提示 | 离线时显示可复制的启动命令；点「复制」进剪贴板 |
| 合成试听 | 选引擎 / 音色 / 语速（0.5~2.0）、输入文本、合成播放 |
| 指标 | 代理端到端耗时（`X-Elapsed-Ms`）、音频大小、引擎 id |

## 四、HTTP 路由

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/tts/engines` | 两个引擎的健康状态 + 默认引擎 |
| GET | `/api/tts/health?engine=` | 单个引擎健康（未知 engine → 400） |
| POST | `/api/tts/synthesize` | body `{text, engine, voice_id?, speed?}` → WAV |

错误语义：

| 状态 | 场景 |
|---|---|
| 400 | 文本为空 / 未知引擎 / JSON 非法 |
| 502 | 引擎返回非 200（合成失败） |
| 503 | 引擎不可达（未启动），响应带 `start_hint` |

## 五、实测（2026-11-30）

| 项 | 结果 |
|---|---|
| 引擎状态 | zjy14 在线（cosyvoice3 / cuda / RTX 5070，健康 123ms）；zjy13 离线（未启动，提示启动命令） |
| 合成（zjy14） | 200，WAV 163 KB / 3.4s，代理耗时 2542ms |
| 合成（zjy13 离线） | 503 + `start_hint`（`wsl -e bash .../serve_tts_wsl.sh`） |
| Vite 代理 | `/engines` 200；`/tts/engines` 返回 2 个引擎；`/tts/synthesize` 200 返回 WAV |
| 前端 | `tsc --noEmit` 0 错误；`vite build` 通过 |

## 六、边界

| # | 项 | 说明 |
|:--:|---|---|
| 1 | **不能在网页里启停引擎进程** | Python 进程树无法拉起 WSL 进程（4.13.x 实测，6 条路径全被拒）；页面给命令、用户执行 |
| 2 | 双引擎同时驻留显存 | 两个 CosyVoice3 各约 3.5~5 GB，12 GB 卡上同时开需实测 |
| 3 | zjy13 引擎是原版 | 无 zjy14 的文本前端/调度增强，长文本质量与延迟略差 |
| 4 | 鉴权默认关闭 | 管理 API 默认只绑回环；跨机使用需 `MEMORY_API_TOKEN` + 反代。2026-12-18 起另有管理登录态（`MEMORY_API_ADMIN_PASSWORD` + `MEMORY_API_SESSION_SECRET`）与审计，均默认关闭 |
