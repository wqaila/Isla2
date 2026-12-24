# AI-Role · ESP32-S3 智能角色语音交互系统

> 架构：**本地 ASR + 云端 LLM + 本地 TTS**（V2 方案）
> 当前角色：**爱莉希雅（Elysia）**，音色来自真实角色语音素材克隆。
> 本文件记录的是**实际跑通的状态**，未验证的部分均明确标注。
>
> **2026-12-21 最新状态**：流式 ASR 主机侧验证（S1-2）通过——真实模型收到 7 条非空
> `asr_partial`、`asr_final` 正确；真机上行断线修复后 5 轮短测 5/5 正常收尾，20 轮
> 均有 `end`、0 断线/悬挂，但其中 10 轮 ASR 为空；**S1-1 真人近场 20/20 验收、
> 抢话真机时序与 30 分钟真机长跑仍待做**。详见 [`docs/STREAMING-UPGRADE.md`](docs/STREAMING-UPGRADE.md)
> 与根 [`docs/项目后续开发计划_修订版.md`](../docs/项目后续开发计划_修订版.md) 0.4 节。

---

## 一、项目进度

| 阶段 | 内容 | 状态 |
| --- | --- | --- |
| — | 云端 LLM 模块 | ✅ 完成，真实 DeepSeek 验证 |
| 一 | 本地 ASR（FunASR Paraformer） | ✅ 完成，RTF 0.009 |
| 二 | 云端 LLM 选型与联调 | ✅ 完成，deepseek-flash |
| 三 | 本地 TTS（CosyVoice3）+ 终端闭环 | ✅ 完成，终端链路端到端约 4~5 秒（板子首块音频约 1.7 秒；整轮含播放约 7~12 秒） |
| 四 | WebSocket 通信 | ✅ 完成，多轮连续对话通过 |
| 四.五 | **角色音色克隆（爱莉希雅）** | ✅ 完成，多音色注册 + 全链路生效 |
| 五 | ESP32 固件 | ✅ **已烧录并验证**（见下方说明） |
| 六 | 整机联调 | ✅ **已跑通**：板子长按说话 → 语音回复（2026-11-04） |
| 七 | **流式音频上传 + 实时识别（v2）** | ✅ 服务端完成；板载 `ai_pet_badge` 已改并烧录，`zjy13_voice` 已改并通过静态验证但**未上板**；主机侧流式模型验证通过（S1-2），真机 12-18 修复上行后 5 轮短测 5/5、20 轮均有 `end`（10 轮 ASR 为空），真人 20/20（S1-1）待验收；见 [`docs/STREAMING-UPGRADE.md`](docs/STREAMING-UPGRADE.md) |

> ⚠️ **关于板子上实际运行的固件**
>
> `zjy13/firmware/`（工程名 `zjy13_voice`，约 974KB / 974,496 B）是本项目自研的协议验证固件，**未上板**；
> **板子上实际运行的是 `yuanma/AI-Pet-Badge-main` 的 `ai_pet_badge` 固件**（约 8.7MB，
> 自带屏幕动画、仪表盘与语音客户端），当前演示与联调都用它。两者共用同一套 WebSocket 协议。
>
> 该固件侧的缺陷修复与踩坑记录见
> [`WORKLOG-2026-11-02.md`](docs/WORKLOG-2026-11-02.md)、[`WORKLOG-2026-11-04.md`](docs/WORKLOG-2026-11-04.md)。

### 板子操作方式（当前可用）

| 操作 | 说明 |
| --- | --- |
| 长按屏幕（约 300ms）| 开始录音，松开发送，随后自动播放爱莉希雅的语音回复 |
| 短按屏幕 | 切换角色动画（不触发录音） |
| `VOL` / `VOL 75` | 查询 / 设置播放音量（0~100，默认 85），屏幕状态行会显示当前音量 |
| 开机 | 自动连 WiFi 与语音服务端，无需人工干预 |

网络与连接细节见 [`WORKLOG-2026-11-04.md`](docs/WORKLOG-2026-11-04.md)。

---

## 二、整体架构

```
┌──────────────┐   WebSocket    ┌─────────────────────────────────┐
│ ESP32-S3     │◄──────────────►│ Windows 电脑                     │
│ 录音/显示/播放 │   JSON + 二进制 │                                 │
└──────────────┘                │  ASR  FunASR Paraformer（GPU）   │
                                │  LLM  DeepSeek 云端 API          │
                                │  TTS  CosyVoice3（WSL2 / GPU）   │
                                └─────────────────────────────────┘
```

### 2.1 流式上行（v2，2026-12-04）

链路从「录完再传」改成「边录边传 + 边收边认」：

```
按下按键 ──audio_start──▶ 建轮（端侧 turn_id，不等应答）
        ──8 字节帧 ×N──▶ 服务端边收边送流式 ASR（100ms 小包，≤3200B/帧）
松手   ──FINAL + audio_end──▶ 收尾出全句 → LLM → TTS
```

| 项 | 旧（整段上传） | 新（流式上行） |
| --- | --- | --- |
| 包头 | 12 字节（magic + CRC32 turn_id） | **8 字节**（turn_id/seq/flags/payload_len） |
| 分包 | 40ms，最大 48KB | **100ms / 单帧 ≤3200 字节**（板载 `ai_pet_badge` 2026-12-18 起降混 mono、单帧 3200B；`zjy13_voice` 4 通道拆 4 帧） |
| 开传时机 | 等 `session_start` 回来 | **发出 `audio_start` 立即开传**（省一次 RTT） |
| 服务端 | 收完整段后离线识别 | 有界队列 + 乱序重排 + 流式解码 |
| 结束 | 只有 `recording_stop` | FINAL 尾包 + `audio_end` + **静音 3.0s 兜底**（2026-12-18 从 0.9s 提高） |
| 打断 | 处理中直接拒绝 | 新轮首包**立即切断**旧轮 TTS 并清播放缓冲（设备侧先静音再采集） |
| 发送超时 | 2000ms | **板载 2500ms**（2026-12-18 从 200ms 提高以覆盖 1.5s TCP RTO；`zjy13_voice` 仍 200ms） |

细节、协议表、抢话时序与验证方法见
[`docs/STREAMING-UPGRADE.md`](docs/STREAMING-UPGRADE.md)。
无板子也能验：`.venv\Scripts\python.exe -m tools.stream_sim --wav tests/audio/asr_example.wav`。

> **板载固件已改完并烧录**：`yuanma/AI-Pet-Badge-main` 的 `ai_pet_badge`（改动在 `voice_client.c`）；
> `zjy13/firmware/`（精简协议验证固件）已完成 v2 改造并通过静态/协议验证，但**未上板**。
> 服务端仍**同时认**旧 12 字节帧与 `recording_start/stop`，所以刷回旧固件也不会失联。
>
> ⚠️ 两套固件**分区表不同**：zjy13 精简固件是 `factory @ 0x10000`（4MB），
> yuanma 是 `factory @ 0x20000`（9MB）。**不要混用 flash_args**，
> 各用各工程的 `idf.py flash` 即可。

| 模块 | 环境 | 依赖 |
| --- | --- | --- |
| ASR | Windows `.venv-asr` | torch 2.8.0+cu128、FunASR 1.4.16 |
| LLM | Windows `.venv` | httpx、PyYAML |
| TTS | WSL2 `~/cosyvoice-venv` | torch 2.8.0+cu128、CosyVoice3 |
| WebSocket | Windows `.venv-asr` | websockets 12.0 |

---

## 三、角色与音色

### 3.1 角色卡

`server/characters/elysia.yaml` —— 爱莉希雅（《崩坏3》真我之律者）。

| 项 | 值 |
| --- | --- |
| 角色 | 爱莉希雅（Elysia） |
| 对用户的称呼 | 舰长 |
| 系统提示词长度 | 1816 字 |
| 示例对话 | 7 组 |
| 绑定音色 | `elysia` |
| 版本 | 1.0 |

保留的原角色卡：`default.yaml`（小满），可随时切换回去。

### 3.2 音色克隆

参考音频来自 `C:\Users\user\Desktop\aili` 的 7 段短音频 + 1 段 21 分钟角色语音合集。

**处理流程**：

```
21 分钟素材
  ↓ tools/prepare_voice_ref.py scan   自动切段 + 打分 + ASR 转写
92 个候选段（按信噪比/时长/削波打分）
  ↓ 人工选定：174.89s~184.59s，9.70s，SNR 60.8dB
归一化到 -3dBFS，导出 24kHz/16bit/单声道
  ↓ ASR 回读校验（文本与音频逐字对齐）
server/characters/voices/elysia/ref_elysia.wav + ref_elysia.txt
  ↓ 服务启动时注册到 CosyVoice3
voice_id = "elysia"
```

**参考文本**：

> 我一直都在努力维持优雅美丽可爱这三者之间恰到好处的平衡这可是身为副首领最重要的职责呀

**实测效果**（真实合成）：

| 文本 | 音频时长 | 合成耗时 | RTF |
| --- | --- | --- | --- |
| 嗯哼~舰长，你好呀！今天也是元气满满的一天呢！ | 5.40s | 3.14s | 0.58 |
| 舰长今天辛苦了，要不要休息一下呢？ | 6.00s | 3.50s | 0.58 |

### 3.3 多音色

服务启动时扫描 `server/characters/voices/` 下每个子目录，自动注册：

| voice_id | 来源 | 说明 |
| --- | --- | --- |
| `xiaoman` | CosyVoice 内置示例音频 | 兜底音色 |
| `elysia` | 角色语音素材克隆 | 当前默认 |

新增音色只需建一个子目录，放入 `ref_*.wav` 和同名 `.txt`，重启服务即可。

---

## 四、环境（本机实测）

| 项 | 值 |
| --- | --- |
| 操作系统 | Windows 10.0.26100 |
| Python（LLM/TTS 侧） | 3.11.9，`zjy13/.venv` |
| Python（ASR 侧） | 3.11.9，`zjy13/.venv-asr` |
| Python（TTS 侧） | 3.10.22，WSL2 内 `~/cosyvoice-venv` |
| GPU | NVIDIA GeForce RTX 5070，12227 MiB，**sm_120** |
| CUDA | 12.8 |
| PyTorch | 2.8.0+cu128（三处环境统一） |
| WSL | Ubuntu-24.04 |

### 关键约束：sm_120

RTX 5070 是 Blackwell 架构，**必须用 CUDA 12.8+ 构建的 PyTorch ≥ 2.7.0**。

陷阱：架构不匹配时 `torch.cuda.is_available()` 仍返回 `True`，简单矩阵乘也能算出结果（走 PTX JIT），极易误判为"GPU 正常"。因此代码里额外校验 `get_arch_list()`。

---

## 五、安装与运行

```powershell
cd D:\xiangmudaima\zjy13
```

### 1. 配置

```powershell
Copy-Item .env.example .env
notepad .env   # 填写 LLM_BASE_URL / LLM_API_KEY
```

关键配置项：

```ini
DEFAULT_CHARACTER_ID=elysia
TTS_VOICE_ID=elysia
LLM_MODEL=deepseek-flash
LLM_THINKING=disabled
```

### 2. 一键启动 TTS + WebSocket（推荐）

```powershell
.\一键启动.bat
```

等价于：

```powershell
.\scripts\start_all.ps1 -BindHost 0.0.0.0
```

脚本会依次完成：前置检查（Python 环境 / `.env` / Clash 代理 / 热点）→
在独立窗口启动 WSL2 的 TTS 并轮询 `/health` 直到就绪 → 启动 WS 服务端并确认端口监听 →
打印访问地址。**顺序不能颠倒**：WS 启动时会做 TTS 健康检查，TTS 没起来会直接退出码 2。

常用参数：

| 参数 | 作用 |
| --- | --- |
| `-BindHost 0.0.0.0` | 让板子能连（默认 `127.0.0.1` 仅本机） |
| `-Status` | 只查看当前状态，不启动 |
| `-Stop` | 停止 TTS 与 WS 进程 |
| `-SkipTTS` / `-SkipWS` | 跳过其中一步（TTS 已在跑时用 `-SkipTTS`） |
| `-TTSTimeout 300` | 首次下载模型时放宽等待（默认 120 秒） |

> 若 TTS 首次启动需要下载文本前端模型（`wetext`），会额外耗时，此时把
> `-TTSTimeout` 调大即可；下载只在第一次发生。

手动启动方式（分两个终端）见下面 3、4 节。

### 3. 手动启动 TTS 服务（WSL2，单独终端）

```powershell
wsl -e bash /mnt/d/xiangmudaima/zjy13/scripts/serve_tts_wsl.sh
```

首次启动约 15~50 秒（加载模型 + 注册音色 + 预热）。

健康检查：

```powershell
curl http://127.0.0.1:50000/health
```

```json
{
  "ok": true,
  "engine": "cosyvoice3",
  "sample_rate": 24000,
  "device": "cuda",
  "voices": [
    {"voice_id": "xiaoman", "is_builtin": true},
    {"voice_id": "elysia", "is_builtin": false}
  ]
}
```

### 4. 跑完整闭环

```powershell
# 文本模式（跳过 ASR）
.\.venv\Scripts\python.exe -m tools.dialogue_loop --text-mode

# 音频模式
.\.venv-asr\Scripts\python.exe -m tools.dialogue_loop "tests\audio\asr_example.wav"
```

### 5. 手动启动 WebSocket 服务（给开发板用）

```powershell
.\.venv-asr\Scripts\python.exe -m server.ws.server --host 127.0.0.1 --port 8765
```

用模拟器测试：

```powershell
.\.venv-asr\Scripts\python.exe -m tools.ws_client_sim --rounds 10
```

### 5.1 连续多轮基线（阶段一验收）

单轮能出声不等于「一轮能正常结束」。这条命令把「连续 N 轮、每轮都正常收尾」
变成可判定的结果（退出码 0/1/2），详见 [`docs/SOAK_BASELINE.md`](docs/SOAK_BASELINE.md)。

```powershell
# 双击也行；默认 20 轮，阈值不达标退出码 1
.\soak_device.bat

# 或显式调用（系统默认 Restricted，必须带 Bypass）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\soak_device.ps1 -Rounds 20
```

产物：

| 文件 | 内容 |
|---|---|
| `logs/soak_rounds.jsonl` | 每轮判定：收尾原因、首块/端到端、音频帧数、`seq` 跳变/重复 |
| `logs/soak_rounds_summary.json` | 汇总 + 阈值判定 |
| `logs/turns.jsonl` | **服务端**每轮 start/end/迟到事件（`TURN_METRICS` 控制） |

板子在线时，用串口驱动**真板子**跑同一套判定（`TALK` / `TALK STOP`）：

```powershell
.\.venv\Scripts\python.exe -m tools.board_soak --rounds 20
```

它验证固件的 I2S 播放与 `playback_done` 上报；产物是 `logs/board_rounds.jsonl`。
两个工具的差别见 [`docs/SOAK_BASELINE.md`](docs/SOAK_BASELINE.md) 第 5.1 节。

服务端还会把**每台设备最近 50 轮对话**写进 `logs/dialogue.db`：
板子断线重连或服务重启后，`ConversationSession` 按 `device_id` 自动恢复上下文
（`DIALOGUE_HISTORY=0` 可关闭）。这是「重连不失忆」的最小切片；
真正的长期记忆（事实提取、检索、冲突处理）已在 5.2 节落地，两者分库存储。

### 5.2 长期记忆与 Token 成本

板子跨会话记住用户：`logs/memory.db`（SQLite）按 `device_id` 存
用户关系 / 共同经历 / 稳定偏好，每轮按相关度注入（top 3、≤300 字）；
每轮 LLM 的 token 用量同时落库，可逐轮/逐日核算。

```powershell
python -m tools.memory_cli stats --device ai-pet-badge
python -m tools.memory_cli list  --device ai-pet-badge
python -m tools.memory_cli usage --device ai-pet-badge --days 7 --by-day
```

Web 管理页在 zjy14 的界面里：侧栏「记忆与成本」（`http://127.0.0.1:5173/memories`），
可检索、按层筛选、软删除、看按日 token 用量；数据来自本服务的
`MEMORY_API_PORT`（默认 8766）。

检索为「BM25 + TF-IDF + 哈希 n-gram 嵌入」三路 RRF 融合，并带同义词规范化
（问「猫咪」也能召回「用户喜欢猫」）。质量由评测集兜底：

```powershell
python -m tools.memory_eval --verbose    # 提取 P/R、Recall@1/@3、MRR、拒答准确率
```

设计、规则提取与边界见 [`docs/MEMORY.md`](docs/MEMORY.md)；
评测说明见 [`docs/MEMORY_EVAL.md`](docs/MEMORY_EVAL.md)。

### 5.3 语音引擎页

zjy14 界面侧栏「语音引擎」（`/engines`）：两个 TTS 引擎（本项目的 `:50000` 与 zjy14 的 `:50001`）
的在线状态、音色、健康延迟，以及选引擎/音色/语速的合成试听。
浏览器只访问本服务的管理 API（`:8766/api/tts/*`），不直接跨端口打引擎。
详见 [`docs/TTS_ENGINES.md`](docs/TTS_ENGINES.md)。

### 6. 单元测试

```powershell
# LLM / TTS / WebSocket / 音色
.\.venv\Scripts\python.exe -m pytest tests -q

# ASR（需要 torch）
.\.venv-asr\Scripts\python.exe -m pytest tests -q
```

实测：**`.venv` 925 passed**，**`.venv-asr` 935 passed**（2026-12-21 重跑；ASR 用例在 asr 环境不会跳过）。

> `conftest.py` 会在缺少 torch 时自动跳过 ASR 引擎测试，
> 因此两个环境都能用一条命令跑完，不会在收集阶段中断。

---

## 六、实测数据

### 6.1 端到端延迟

> **口径**：下表是**终端闭环**（电脑上跑 ASR→LLM→TTS，`tools/dialogue_loop.py`）。
> **板子真实链路**首块音频约 **1.7 秒**就绪（流式 TTS 首块 1685~1710ms），
> 整段语音播放完约 **7~12 秒**（见 [`demo-guide.md`](docs/demo-guide.md)）；6.5 节的 WebSocket 实测为 6.5~8.1 秒。

| 阶段 | 耗时 | 占比 |
| --- | --- | --- |
| ASR | 106 ms | 2.5% |
| LLM 首字 | 909 ms | — |
| LLM 完成 | 1142 ms | 27.0% |
| TTS | 2981 ms | 70.5% |
| **端到端（终端链路）** | **约 4.2~5.0 秒** | |

**TTS 是绝对瓶颈**（LLM 占 TTS 内部 79%）。

#### 2026-11-12 流式改造后的首块延迟

原流程是「整段合成完 → 才开始下发」，8 秒音频要等 4.8 秒，
这段静默占端到端延迟约 74%。改为流式后首块即可开播：

| 指标 | 非流式 | 流式 | 改善 |
| --- | --- | --- | --- |
| 首块可用（34 字文本） | 5106 ms | **1685 ms** | **省 3.42 秒（67%）** |
| 全部合成完成 | 5106 ms | 6464 ms | 慢 1.4s，但与播放并行 |

端到端链路实测（真实 TTS + 真实协议编解码）：

```
playback_start 到达 : 1710 ms
  frames 字段       : 0 (流式模式)
首块音频到达        : 1710 ms
结束标记帧到达      : 7032 ms
turn_done 已收到，链路闭环 ✓
```

> 详见 [`WORKLOG-2026-11-12.md`](docs/WORKLOG-2026-11-12.md)。
> **注意**：流式需要配套固件（`frames=0` + 结束标记帧），旧固件不兼容。

### 6.1.1 音量

默认播放音量 **85**（0~100，原 60）。板载小喇叭效率低，60 在安静环境偏轻；
留 15 余量避免高音量素材破音（实测 100 会破）。运行时可用串口调整：

```
VOL 92     # 更响
VOL 78     # 更稳
```


### 6.2 ASR

```
识别: 欢迎大家来体验达摩院推出的语音识别模型
推理 49.7 ms | RTF 0.009 | 模型加载 1695 ms | 预热 456 ms
```

RTF 0.009 = 比实时快 111 倍，**ASR 不是瓶颈**。

### 6.3 LLM（deepseek-flash，thinking=disabled）

| 指标 | deepseek-flash | deepseek-v4-pro |
| --- | --- | --- |
| 首字延迟 mean | 646 ms | 877 ms |
| 首字延迟 P95 | 984 ms | 1153 ms |
| 总耗时 mean | 996 ms | 1202 ms |

### 6.4 TTS（CosyVoice3-0.5B）

| 指标 | 值 |
| --- | --- |
| 模型加载 | 9.2~11.2 s |
| 预热 | 3.4 s |
| 合成 RTF | 0.58~0.70 |
| 峰值显存 | 3.57 GB |

### 6.5 WebSocket

```
成功 10/10 轮（此前）
端到端均值 6491 ms
累计音频 4544640 字节
0 错误，无串轮，无音频错序
```

本次 5 轮（角色=爱莉希雅，音色=elysia）：

```
成功 5/5 轮
端到端均值 8092 ms
端到端最大 9824 ms
显存 7274 → 7228 MiB（无泄漏）
```

### 6.6 显存并发（V2 第十五节硬要求）

| 状态 | 显存 |
| --- | --- |
| ASR + TTS 同时驻留 | **7286 MiB / 12227 MiB** |
| 仅 TTS | 6177 MiB |
| 推算 ASR | 约 1.1 GB |
| 剩余可用 | 约 4.9 GB |

**结论：12 GB 显存足够，不构成并发风险。**

---

## 七、配置参数依据

| 参数 | 值 | 依据 |
| --- | --- | --- |
| `LLM_REQUEST_TIMEOUT_S` | 20 | 实测 P95 总耗时 1.3s |
| `LLM_TOTAL_TIMEOUT_S` | 45 | 语音场景超过 45s 无交互意义 |
| `LLM_MAX_ATTEMPTS` | 3 | 含首次，累计退避约 1.5s |
| `LLM_BACKOFF_MAX_S` | 4 | 退避上限 |
| `LLM_MAX_TOKENS` | 128 | 约 85 汉字（3 句）。原为 256，实测会偶发长回复、合成长音频加重链路压力，已下调 |

---

## 八、开发中修复的关键问题

| # | 问题 | 根因 | 修复 |
| --- | --- | --- | --- |
| 1 | 角色卡口头禅变成固定开头 | 语义与"不确定"绑定 | 新增 `catchphrase_usage` 约束 |
| 2 | 把"没有长期记忆"误解成"看不见历史" | 角色卡未说明上下文可见 | 新增【本次对话的上下文】段落 |
| 3 | 空历史时编造用户经历 | 纯提示词约束不可靠 | 结构性拦截（`guards.py`） |
| 4 | 重置后 turn_id 重复 | 未换 session_id | 重置时重新生成 |
| 5 | TTS `token_hop_len` 跨调用污染 | 上游实例属性不重置 | 每次合成前重置为 25 |
| 6 | fp16 反而更慢 | 瓶颈在 kernel 调度 | 固定 fp32 |
| 7 | **参考文本缺 `<|endofprompt|>` 前缀** | LLM 前缀错位，token 序列过短 | 服务端自动补前缀 |
| 8 | 音色扫描把 90% 素材判成静音 | 阈值按全局峰值算 | 改为相对噪声底 |
| 9 | 测试在收集阶段整体中断 | `.venv` 缺 numpy | 补齐依赖 + `conftest.py` 精确跳过 |
| 10 | **WS 服务端不传 `voice_id`** | 开发板音色与终端不一致 | 从角色卡解析后传入 |
| 11 | **WS 服务端硬编码小满角色卡** | 与 `.env` 的 elysia 冲突 | 改读 `DEFAULT_CHARACTER_ID` |
| 12 | **板子侧完全没有多轮上下文** | 每轮 `ConversationSession()` 新建，历史为空 | 会话挂到连接上复用（`_dialogue_for`） |
| 13 | **播放卡死需人工 `VOICE STOP`** | 发完音频后超时保护失效 | PLAYING 看门狗，超时自动回 IDLE |
| 14 | **2 通道上行丢掉第二支麦克风** | 降混按 4 通道 `RMNM` 筛通道 | 按实际声道数选通道（`voice_channel_indices`） |
| 15 | **新机器装完 WS 服务起不来** | `requirements.txt` 缺 websockets / numpy | 补齐并锁版本 |
| 16 | **照抄 `.env.example` 复现旧缺陷** | 缺 TTS 键、角色还是 default、token 还是 256 | 对齐 elysia / 128 / 补全 TTS 键 |
| 17 | **心跳超时与连接上限只写在文档里** | 常量定义后从未校验 | 真正实现并加测试 |
| 18 | **`speaking_rate` 只透传不生效** | 从未传给 `synthesize()` | 服务端与终端闭环都传 `speed` |

### 问题 7 详解（最隐蔽的一个）

音色注册**成功**、健康检查**正常**、参考音频格式**完全正确**，但每次合成必然报：

```
RuntimeError: Calculated padded input size per channel: (3).
Kernel size: (4). Kernel size can't be greater than actual input size
```

定位过程：同文本 `xiaoman` 成功 / `elysia` 失败 → 换文本仍失败 → 换音频不换文本仍失败 → 确认是**参考文本**问题。

根因：CosyVoice3 的 `prompt_text` 必须是

```
You are a helpful assistant.<|endofprompt|><参考音频文本>
```

缺前缀时 LLM 前缀错位，生成阶段拿到过短 token 序列，最终在卷积层崩溃。

---

## 九、安全说明

- 密钥只从环境变量/`.env` 读取，代码中无硬编码；`.env` 已忽略。
- 日志只记录 `api_key_set: True/False`，不记录密钥值（有测试断言）。
- 角色卡与用户输入均作为数据进入 `user` 消息，历史中的 `system` 会被丢弃。
- `httpx` 使用 `trust_env=False`，避免系统代理把密钥转发到未知节点。
- TTS 服务只监听 `127.0.0.1`（V2 第六节第 10 条）。
- TTS 不可用时**明确报错，不静默回退云端**（V2 第六节第 7 条）。
- 一机一令牌、管理 API 登录态、每日 token 上限/熔断、记忆导出与彻底删除代码已并入
  （2026-12-18），**除追加式审计台账外默认关闭**；启用方式与部署注意事项见
  [`deploy/README.md`](deploy/README.md) 与 `.env.example`。目前默认静态令牌模式仍是
  共用串，板子 NVS 写令牌与真机鉴权联测尚未完成。

---

## 十、目录结构

```
zjy13/
├─ .env.example
├─ requirements.txt
├─ 一键启动.bat                 # 双击启动 TTS + WS（内部调 scripts/start_all.ps1）
├─ conftest.py                  # pytest 配置（缺 torch 时跳过 ASR 测试）
├─ server/
│  ├─ config.py                 # LLMConfig
│  ├─ llm/                      # 云端 LLM：适配器/流式/重试/去重
│  ├─ dialogue/                 # 角色卡/会话/守卫/文本处理
│  ├─ tts/client.py             # TTS HTTP 客户端
│  ├─ protocol/                 # WebSocket 消息协议
│  ├─ ws/                       # WebSocket 服务端 + 音频处理 + 状态机
│  └─ characters/
│     ├─ elysia.yaml            # 爱莉希雅（当前默认）
│     ├─ default.yaml           # 小满（保留）
│     └─ voices/
│        └─ elysia/
│           ├─ ref_elysia.wav   # 9.70s / 24kHz / 16bit / 单声道
│           └─ ref_elysia.txt   # 参考文本（ASR 回读校验过）
├─ asr/                         # FunASR 封装 + 音频工具
├─ firmware/                    # ESP32-S3 固件（阶段五，974KB；未上板）
│  ├─ CMakeLists.txt
│  ├─ partitions.csv            # 4MB app + 4MB storage
│  ├─ sdkconfig.defaults
│  └─ main/
│     ├─ main.c                 # 入口 + 消息分发 + 录音/播放任务
│     ├─ app_board.h            # 板级引脚（官方 BSP 核实）
│     ├─ app_config.h           # 协议常量（与服务端对齐）
│     ├─ app_protocol.h/.c      # 二进制帧 + 轻量 JSON
│     ├─ app_net.h/.c           # Wi-Fi + WebSocket（退避重连）
│     ├─ app_audio.h/.c         # I2S 录音/播放（半双工）
│     ├─ app_ui.h/.c            # 屏幕显示（默认关闭）
│     └─ app_state.h/.c         # 状态机
├─ scripts/
│  ├─ start_all.ps1             # 一键启动 TTS + WS（含 -Status / -Stop）
│  ├─ tts_server_wsl.py         # CosyVoice3 HTTP 服务（多音色注册）
│  ├─ serve_tts_wsl.sh
│  └─ flash_firmware.ps1        # 烧录 / 还原原厂固件
├─ tools/
│  ├─ prepare_voice_ref.py      # 音色参考音频挑选/导出
│  ├─ dialogue_loop.py          # 完整语音闭环
│  ├─ ws_client_sim.py          # WebSocket 协议模拟器（旧 12 字节帧）
│  ├─ stream_sim.py             # 流式上行（v2）协议模拟器，不带板子验端到端
│  ├─ fw_protocol_equiv.py      # 固件字节级协议等价验证
│  └─ ...
├─ tests/                       # 925 + 935 个测试
├─ docs/                        # 41 篇技术文档
└─ backup/esp32/                # 原厂固件备份（16MB，3 份副本）
```

---

## 十一、未验证项（如实标注）

### 硬件

- [x] ~~**固件未烧录**~~ → **已烧录并跑通**：`ai_pet_badge` 固件（`yuanma`）已上板，端到端语音对话多轮验证
- [x] ~~开发板播放 24000 Hz~~ → **已确认并采用**：设备侧直接 24kHz 直通播放，不再重采样（见 `WORKLOG-2026-11-04.md`）
- [x] ~~I2S 录音（ES7210）~~ → **已实测**：16000 Hz / 2ch / 16bit 采集正常，`VOICE MICCHECK` 可验证
- [x] ~~半双工切换~~ → **已实测**：录音与播放分时复用同一条 I2S，各自 `open` 时重配采样率
- [ ] 4 通道 TDM 实采（当前按 2ch 双麦使用）
- [ ] 麦克风音质、扬声器音质上限、回声处理、电池
  - 注：扬声器口径小，约 300Hz 以下低频基本缺失，属**硬件天花板**，软件已做到无损直通
- [x] ~~真实 Wi-Fi 下的丢包/乱序/重连~~ → **已实测**：WiFi Direct 热点下曾出现上行卡死与断连，
  已通过关闭 WiFi 省电 + 服务端音频节流修复，5 轮 0 失败
- [x] ~~固件分区布局~~ → **已核实**：`yuanma` 是 `factory @ 0x20000`（9MB），
  `zjy13/firmware` 是 `factory @ 0x10000`（4MB），**两者不可混用 flash_args**
  （详见 [`docs/STREAMING-UPGRADE.md`](docs/STREAMING-UPGRADE.md) 7.4 节）

### 软件

- [x] ~~ASR + TTS 同时驻留显存~~ → **已实测：7286 MiB / 12227 MiB，5 轮无泄漏**
- [x] ~~音色绑定到 WebSocket 链路~~ → **已修复并验证合成使用 `elysia`**
- [x] ~~板子侧多轮上下文~~ → **已修复**：会话挂在连接上复用，
  端到端验证第 2 轮带上 `system + user + assistant + user`（此前只有 `system + user`）
- [x] ~~播放卡死需人工复位~~ → **已修复**：PLAYING 看门狗超时自动回 IDLE
- [ ] 长音频（> 1 分钟）连续识别
- [ ] 噪声环境
- [ ] **流式上行（v2）真机语音验收（S1-1）**：主机侧流式 ASR 已验证
  （S1-2：真实模型收到 7 条非空 `asr_partial` + 正确 `asr_final`）；
  12-18 修复录音期 WS send error 后，5 轮短测 5/5 正常收尾，20 轮均有 `end`、
  0 断线/悬挂，但其中 10 轮 ASR 为空。**真人近场 20/20 验收仍待完成**；
  板端 partial 显示与 ≤800ms 首字为 P2 体验项。
- [ ] 打断/取消机制的**真机**端到端验证：服务端已支持 `cancel` 与流式抢话
  （新轮首包即切断旧轮，见 [`docs/STREAMING-UPGRADE.md`](docs/STREAMING-UPGRADE.md)），
  单测已覆盖；`yuanma` 固件也已改完并烧录（`barge_in_flush()`），
  但**还没在真机上按一次**验证时序。

### 音质

- [ ] **爱莉希雅克隆音色的主观听感**（需人工试听）
  - 已排除软件因素：24k 直通后频响完整，剩余差距来自扬声器硬件与音色克隆素材本身
- [ ] 与原始角色声音的相似度评分
- [ ] 长句合成时的稳定性

---

## 十二、下一步

> 阶段五（固件烧录）与阶段六（整机联调）**已完成**，当前可稳定跑通：
> 板子长按说话 → 上传 → ASR → LLM → TTS → 板子播放语音回复。
> 注意：最新一次 12-18 真机复测 20 轮中 10 轮 ASR 为空，S1-1 真人近场 20/20
> 验收尚未通过，不能把“已跑通”写成“全量验收完成”。

当前可继续推进的方向：

1. **音质打磨**（软件侧已无损失，剩余为硬件与素材限制）
   - 试听 `logs/tts/*.wav`，判断音色差异来自 TTS 克隆还是扬声器
   - 如需更接近，可换更长/更干净的参考音频重新克隆音色

2. **长时间稳定性验证**
   - 连续对话 30 分钟以上，观察内存与连接是否劣化
   - 更长音频（> 20 秒）的链路压测

3. **交互增强**
   - 唤醒词（当前需要长按屏幕触发）
   - 打断/取消机制的**真机**端到端验证（代码已就绪，见第十一节）

4. **流式上行（v2）真机验收（S1-1，当前 P0）**

   1. 确认板子与电脑在**同一局域网**（2.4GHz 路由器；11-23 起已废弃移动热点方案，
      Realtek 8851BU 单射频网卡同时连上游 WiFi 与广播 AP 会周期性离信道）。
      板子串口 `VOICE <电脑IP> 8765` 可重连；正常开机自动连接。
   2. 确认 TTS 在跑，然后启动服务端：
      ```powershell
      .\.venv-asr\Scripts\python.exe -m server.ws.server --host 0.0.0.0 --port 8765
      ```
      需要真流式识别时显式设置 `STREAM_ASR=on`（模型已放在
      `_models/paraformer-zh-streaming/`，`auto` 探测失败会静默回退离线）。
   3. 用串口驱动真机跑 S1-1（**必须由人在板子旁逐轮近场说话**，不要用电脑扬声器放 WAV）：
      ```powershell
      .\.venv\Scripts\python.exe -m tools.board_soak `
        --rounds 20 --no-play --record-s 4 --gap 2 `
        --min-spoken-ratio 1.0 --require-close-rate 1.0 `
        --jsonl ..\artifacts\testing\20261221-s1-1-preflight\board_rounds.jsonl `
        --serial-log ..\artifacts\testing\20261221-s1-1-preflight\serial.log
      ```
      通过口径：20/20 有 `end` 且 `reason=playback_done`、20/20 有效 ASR 文本、
      串口日志无 send error/断线。详见 [`docs/SOAK_BASELINE.md`](docs/SOAK_BASELINE.md) 5.1 节。
   4. 板上逐字显示 `asr_partial` 与首 partial ≤800ms 已调整为 P2 体验优化，
      不阻塞 S1-1；主机侧验证记录见根目录 `artifacts/testing/20261221-s1-2-streaming/`。

5. **备用固件路径**（如需回到自研精简固件）

   ```powershell
   cd firmware
   idf.py menuconfig          # 填 Wi-Fi SSID/密码、服务端 IP
   ..\..\scripts\flash_firmware.ps1 -Port COM7 -Build
   ```

> `zjy13/firmware`（`zjy13_voice`）已通过协议一致性验证（65 个静态测试 + 字节级等价测试），
> 但它只是精简的协议固件；日常演示请使用 `yuanma` 的 `ai_pet_badge` 固件。
>
> ⚠️ **两套固件分区表不同，不要混用 flash 命令**：
> `zjy13_voice` 在 `0x10000`（4MB 分区），`ai_pet_badge` 在 `0x20000`（9MB 分区）。
> 各用各工程的 `idf.py flash` 即可；把 zjy13 的 `flash_args` 用到 `ai_pet_badge` 上
> 会连带改写分区表，导致原固件无法启动。
