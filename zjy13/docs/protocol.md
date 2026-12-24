# WebSocket 通信协议

> 对应 V2 第十一节、第十二节。客户端（ESP32 固件）与服务端共用 `server/protocol/messages.py`。
> 协议版本：**1**

---

## 〇、版本对应表（发布前必须同步）

| 服务端提交 / 版本 | JSON 信封 `PROTOCOL_VERSION` | 流式上行 `STREAM_PROTOCOL_VERSION` | 固件 | 固件侧协议版本 | 板子分区布局 |
| --- | --- | --- | --- | --- | --- |
| `f6b255c`（v4.19.0，流式上行 v2） | 1 | 2 | `ai_pet_badge`（板上实际运行） | `PROTO_VERSION` = 1（`voice_client.c`） | factory@0x20000 / 9MB |
| `f6b255c` | 1 | 2 | `zjy13_voice`（协议验证用，**未上板**） | `APP_PROTOCOL_VERSION` = 1（`app_config.h`） | factory@0x10000 / 4MB |
| `a6c18a5` / `19cc24d`（2026-12-21，未发版） | 1 | 2 | `ai_pet_badge`（板上实际运行） | `PROTO_VERSION` = 1（`voice_client.c`） | factory@0x20000 / 9MB |

> 12-18 修复未改变协议编号（JSON 1 / 流式 2），只调整固件发送超时 2500ms、lwIP 缓冲、
> 上行 1 通道（mono）3200B/100ms 单帧、服务端静音兜底 3.0s，并补 ASR 退化文本过滤；
> 当前 head 为 `19cc24d`。发布前按 [`deploy/RELEASE.md`](../deploy/RELEASE.md) 继续同步本表。

三点必须记住：

1. **JSON 信封版本（1）与流式上行版本（2）是两套编号**，不要混用。流式上行
   帧头固定 8 字节（`turn_id` / `seq` / `flags` / `plen`，各 uint16），
   与固件侧 `STREAM_HDR_SIZE` 由 `tests/test_firmware_protocol.py` 逐项比对；
   `tools/fw_protocol_equiv.py` 目前只覆盖旧 12 字节链路。
2. **`device_hello.firmware` 不能当版本依据**：`zjy13_voice` 填的是
   `esp_app_get_description()->version`（真实 app 版本），而 `ai_pet_badge`
   目前硬编码 `"1.0"`。板子真实版本看 `idf.py` 打印的 App version。
3. **两套固件分区表不同**，混刷会覆盖 `0x8000` 处的分区表。刷录走
   `scripts/flash_firmware.ps1`（烧录前做分区防呆，`-DryRun` 只做检查）。

---

## 一、为什么用 WebSocket

| 方案 | 判断 | 原因 |
| --- | --- | --- |
| HTTP 轮询 | ❌ | 延迟高，服务端不能主动推 |
| HTTP 长轮询 | ❌ | 每轮重连，开销大 |
| **WebSocket** | ✅ | 双向、长连接、二进制友好 |
| MQTT | ⚠️ | 需 broker，增加部署复杂度 |
| TCP 裸 socket | ❌ | 要自己实现帧协议、心跳、重连 |

**核心需求**：服务端要主动推送 ASR 结果、LLM 流式片段、TTS 音频；开发板要持续上传录音。
HTTP 的一问一答模型做不到。

---

## 二、消息分两类

### 2.1 控制消息（JSON 文本帧）

统一信封：

```json
{
  "type": "asr_final",
  "protocol_version": 1,
  "session_id": "abc123",
  "turn_id": "abc123-t1",
  "seq": 5,
  ...业务字段
}
```

| 字段 | 必需 | 说明 |
| --- | --- | --- |
| `type` | ✅ | 消息类型 |
| `protocol_version` | ✅ | 必须为 1，不匹配服务端会断开 |
| `session_id` | 服务端出站必带 | 会话标识 |
| `turn_id` | 轮次内必带 | 轮次标识，用于丢弃过期响应 |
| `seq` | 服务端出站带 | 递增序号，客户端可用于丢包检测 |

### 2.2 音频（二进制帧）

**不使用 JSON**（V2 第十一节第 5 条明确要求）。原因：

- 16kHz 单声道 16bit，1 秒 = 32 KB
- Base64 编码后变 43 KB（+33%）
- 再加 JSON 转义与解析开销

**帧格式（小端，固定 12 字节头）**：

```
偏移  长度  字段            说明
0     1     magic = 0xA5    帧标识，用于区分音频帧
1     1     msg_type        0x01=上行录音, 0x02=下行TTS
2     2     seq             块序号（uint16，回绕）
4     4     turn_id_short   轮次短ID（uint32，CRC32 压缩）
8     4     payload_len     负载字节数
12    N     payload         PCM s16le 裸数据
```

**总长度 = 12 + payload_len**

C 语言解析（ESP32 端）：

```c
typedef struct __attribute__((packed)) {
    uint8_t  magic;       // 0xA5
    uint8_t  msg_type;
    uint16_t seq;
    uint32_t turn_short;
    uint32_t payload_len;
} ws_audio_header_t;      // 12 字节
```

#### 2.2.1 流式上行帧（v2，2026-12-04 新增）

> 完整设计与验证见 [`STREAMING-UPGRADE.md`](STREAMING-UPGRADE.md)。

流式上行把包头压到 **8 字节**，并且 `turn_id` 由**端侧**生成
（按下按键即可开传，省掉等 `session_start` 的一次往返）：

```
偏移  长度  字段            说明
0     2     turn_id         uint16，端侧生成，1~65535（0 保留无效）
2     2     seq             uint16，轮内包序号，从 0 起
4     2     flags           uint16，0x0000 普通块 / 0x0001 尾包 FINAL
6     2     payload_len     uint16，≤ 3200 字节
8     N     payload         PCM s16le
```

配套 JSON 信令（替代 `recording_start/stop` 的流式版本）：

```jsonc
{"type":"audio_start","protocol_version":1,"turn_id":7,"sample_rate":16000,
 "channels":4,"bits":16,"chunk_ms":100,"streaming":true,"audio_frame":"stream8"}
{"type":"audio_end","protocol_version":1,"turn_id":7}
```

**两种帧并存**：服务端按「magic + 精确长度」识别旧 12 字节帧，
其余按 8 字节帧解析；设备也可在 `device_hello` 里显式声明
`audio_frame="stream8"` 来跳过嗅探。

两套固件（`zjy13/firmware` 精简固件、`yuanma` 的 `ai_pet_badge`）
自 2026-12-04 起**都已改用 v2 上行**并声明 `stream8`。
服务端仍保留旧帧解析路径，刷回旧固件也不会失联。

| 差异点 | 旧（整段上传） | 新（流式上行） |
| --- | --- | --- |
| 包头 | 12 字节，带 magic | 8 字节，无 magic |
| 轮次标识 | `uint32 CRC32(turn_id)`（需先收 `session_start`） | `uint16` 端侧自增 |
| 单包上限 | 48 KB | **3200 字节** |
| 结束信号 | `recording_stop` | FINAL 尾包 + `audio_end` + 静音兜底 |
| 中间结果 | 无 | `asr_partial`（仅流式客户端） |

---

## 三、消息类型

### 3.1 开发板 → 电脑

| 类型 | 时机 | 关键字段 |
| --- | --- | --- |
| `device_hello` | 连接后立即 | `device_id`, `firmware`, `token` |
| `recording_start` | 按下按钮（旧协议/兼容） | `sample_rate`, `channels`, `bits`, `encoding`, `channel_layout` |
| `audio_chunk` | 录音中持续（旧协议） | 二进制帧，见上 |
| `recording_stop` | 松开按钮（旧协议） | — |
| `audio_start` | 按下按钮（流式 v2） | `turn_id`, `sample_rate`, `channels`, `bits`, `chunk_ms`, `streaming`, `audio_frame` |
| `audio_end` | 松开按钮（流式 v2） | `turn_id` |
| `playback_done` | 播完 | `received_bytes`, `received_frames`（可选，用于校验） |
| `cancel` | 用户取消 | `turn_id` |
| `heartbeat` | 每 20 秒 | — |

### 3.2 电脑 → 开发板

| 类型 | 时机 | 关键字段 |
| --- | --- | --- |
| `server_hello` | 握手应答 | `audio_in`, `audio_out`, `limits` |
| `session_start` | 开始录音（旧协议；流式 v2 不再等它） | `state` |
| `asr_partial` | 流式中间结果 | `turn_id`, `text`（仅声明 `streaming`/`stream8` 的设备下发） |
| `asr_final` | 识别完成 | `text`, `duration_s` |
| `llm_start` | 开始生成 | — |
| `llm_delta` | 流式片段 | `text`（可能多次） |
| `llm_final` | 生成完成 | `text`, `first_token_ms`, `total_ms` |
| `tts_start` | 开始合成 | — |
| `playback_start` | 音频就绪 | `sample_rate`, `duration_s`, `bytes`, `frames`, `frame_bytes` |
| `tts_audio` | 音频数据 | 二进制帧 |
| `turn_done` | 本轮结束 | `reason`, `state` |
| `turn_cancelled` | 已取消 | `reason` |
| `heartbeat_ack` | 心跳应答 | — |
| `error` | 出错 | `code`, `message`, `retryable`, `fatal` |

---

## 四、一次完整对话的时序

```
开发板                              电脑
  │                                  │
  │──── device_hello ───────────────>│
  │<─── server_hello ────────────────│  告知音频格式
  │                                  │
  │  [用户按下按钮]                   │
  │──── recording_start ────────────>│
  │<─── session_start ───────────────│  返回 turn_id
  │──── audio_chunk (二进制) ───────>│  ← 边录边传
  │──── audio_chunk (二进制) ───────>│
  │──── recording_stop ─────────────>│
  │                                  │  ASR 识别
  │<─── asr_final ───────────────────│  开发板立即显示文本
  │                                  │  LLM 生成
  │<─── llm_start ───────────────────│
  │<─── llm_delta ───────────────────│  ← 流式，可边收边显示
  │<─── llm_final ───────────────────│
  │                                  │  TTS 合成
  │<─── tts_start ───────────────────│
  │<─── playback_start ──────────────│  含总字节数与帧数
  │<─── tts_audio (二进制) ──────────│  ← 多帧
  │<─── tts_audio (二进制) ──────────│
  │                                  │
  │  [开发板播放]                     │
  │──── playback_done ──────────────>│  上报接收量
  │<─── turn_done ───────────────────│
  │                                  │
  │  [回到待机]                       │
```

**流式上行 v2 时序（当前板载固件）**：

```
开发板                              电脑
  │──── device_hello (stream8) ─────>│
  │──── audio_start(turn_id=7) ─────>│  ← 端侧自增，立即开传
  │──── 8 字节流式帧 × N ───────────>│  ← 100ms 单声道 3200B/帧，服务端边收边认
  │<─── asr_partial × N ─────────────│  ← 可选，逐字显示
  │──── FINAL 尾包 + audio_end ─────>│  ← 任一到达即收尾（静音 3.0s 兜底）
  │<─── asr_final → llm_* → tts_* ───│  ← 回复/音频下发同旧链路
  │──── playback_done ──────────────>│
  │<─── turn_done ───────────────────│
```

旧 12 字节 / `recording_start/stop` 链路仍被服务端兼容，用于旧固件回退。

**关键点**：

1. **`turn_id` 贯穿全程** —— 过期响应靠它丢弃
2. **`asr_final` 先到** —— 用户立刻看到"听懂了"
3. **`playback_done` 由开发板上报** —— 服务端才知道何时能收下一轮
4. **音频完整性校验** —— `playback_done` 带 `received_bytes`，服务端比对
5. **音频下发按播放进度节流（2026-11-04 新增）** —— 见 4.1

### 4.1 音频下发节流（重要，2026-11-04 新增）

**协议消息本身没变**，但**发送节奏变了**，实现方必须注意。

**问题**：原先服务端把整段音频全速推完（`for ...: await send_audio(...)`），
16 秒音频（约 780KB）在几秒内灌满链路，在 WiFi Direct / 移动热点下会触发
`transport_poll_write` 超时并断连（服务端表现为「轮次被取消」）。

**现在的做法**：按**播放进度**限速，允许领先播放进度 2 秒：

```python
lead_sec = 2.0
for off in range(0, len(pcm), step):
    played_sec = time.perf_counter() - play_start
    sent_sec = (off + step) / bytes_per_sec     # bytes_per_sec = sample_rate * 2
    ahead = sent_sec - played_sec
    if ahead > lead_sec:
        await asyncio.sleep(ahead - lead_sec)
    await self.send_audio(client, pcm[off:off + step], seq)
```

**对实现方的要求**：

| 项 | 要求 |
| --- | --- |
| 客户端缓冲 | 至少能容纳 **2 秒**音频（当前实现为 8 秒环形缓冲，留足余量） |
| 客户端计时 | **不能**假设 `playback_start` 之后音频会立刻发完；`音频已下发` 日志现在出现在**发送完成**时，会随播放推进 |
| 超时设置 | 若客户端有整体超时，需覆盖「音频时长 + 数秒」 |

---

## 五、音频格式协商

### 5.1 服务端期望（`server_hello.audio_in`）

```json
{
  "sample_rate": 16000,
  "channels": 4,
  "bits": 16,
  "encoding": "pcm_s16le"
}
```

### 5.2 开发板实际格式（硬件核实结果）

ESP32-S3-Touch-LCD-1.85B 的 ES7210 输出 **4 通道交错**，布局 `RMNM`：

| 通道 | 内容 | 用途 |
| --- | --- | --- |
| 0 | Reference | **回声参考，不是人声** |
| 1 | Mic1 | 人声 |
| 2 | 未知 | 参与降混 |
| 3 | Mic2 | 人声 |

**服务端处理**：

```
4ch 原始 → 取通道 1/2/3（丢弃 0）→ 降混单声道 → 重采样到 16kHz → ASR
```

**实测验证**：若错误地对 4 通道取平均，电平会被回声参考拉高 **3.5 倍**，
识别结果变差。代码在 `server/ws/audio.py`，有测试锁定。

### 5.3 下行音频

TTS 输出 24000 Hz / 16bit / 单声道，按 4096 字节切帧下发。

**开发板需注意**：24000 Hz 与 BSP 默认的 22050 Hz 不同，需要：
- 重采样，或
- 播放时配置 I2S 为 24000 Hz

---

## 六、大小限制

| 项 | 限制 | 说明 |
| --- | --- | --- |
| 单条 JSON | 64 KB | 超限服务端丢弃 |
| 单个音频块 | **48 KB** | 覆盖 48kHz/4ch/100ms 极端情况 |
| 单轮音频总量 | 60 秒 | 超限报 `audio_buffer_overflow` |
| 单轮文本 | 1000 字符 | 超限报 `text_too_long` |

### 推荐分块时长

协议在 `server_hello.limits.recommended_chunk_ms` 返回 `[20, 40, 60]`。

**实测计算**：

| 配置 | 每块字节 |
| --- | --- |
| 16kHz / 1ch / 20ms | 640 |
| 16kHz / 4ch / 60ms | 7680 |
| 48kHz / 4ch / 100ms | 38400 |

**建议开发板按 20-60ms 分块**：既控制延迟，又省 ESP32 内存。

---

## 七、状态机

```
IDLE → RECORDING → ASR_PROCESSING → LLM_PROCESSING
     → TTS_PROCESSING → PLAYING → IDLE
     ↘ FILLER（填充音占位，后台继续 ASR/LLM/TTS）↗
```

| 当前 | 可进入 |
| --- | --- |
| IDLE | RECORDING, ERROR |
| RECORDING | ASR_PROCESSING, FILLER, IDLE, ERROR |
| ASR_PROCESSING | LLM_PROCESSING, IDLE, ERROR |
| LLM_PROCESSING | TTS_PROCESSING, IDLE, ERROR |
| TTS_PROCESSING | PLAYING, IDLE, ERROR |
| FILLER | ASR_PROCESSING, LLM_PROCESSING, TTS_PROCESSING, PLAYING, IDLE, ERROR |
| PLAYING | IDLE, ERROR |
| **ERROR** | **IDLE**（必须有恢复路径） |

**半双工与抢话**：旧 `recording_start` 路径在 `RECORDING` 及之后的状态返回 `turn_busy`；
流式 v2 新轮首包（`audio_start`/8 字节帧）允许在 `FILLER`/`PLAYING` 时打断旧轮并清播放缓冲，
设备侧先本地静音再采集（`barge_in_flush()`）。

---

## 八、错误码

| 错误码 | 可重试 | 说明 |
| --- | --- | --- |
| `protocol_version_mismatch` | ❌ | 版本不符，**fatal，连接会断开** |
| `bad_message` | ❌ | 消息格式错误 |
| `not_hello` | ❌ | 未握手就发其他消息 |
| `unknown_type` | ❌ | 未知消息类型 |
| `no_such_turn` | ❌ | 引用了不存在的 turn_id |
| `turn_busy` | ✅ | 当前状态不接受新录音（旧协议路径） |
| `stream_stale_turn` | ❌ | 流式帧属于过期轮次 |
| `stream_no_turn` | ❌ | 未收到对应 `audio_start` 的流式帧 |
| `stream_payload_too_large` | ❌ | 流式单帧负载超 3200 字节 |
| `audio_too_large` | ❌ | 单个音频块超限 |
| `audio_buffer_overflow` | ❌ | 单轮音频超限 |
| `text_too_long` | ❌ | 文本超限 |
| `asr_failed` | ❌ | 识别失败 |
| `asr_empty` | ❌ | 未识别到语音 |
| `llm_failed` | ✅ | LLM 调用失败 |
| `tts_failed` | ✅ | TTS 合成失败 |
| `tts_unavailable` | ✅ | TTS 服务未启动 |
| `cancelled` | ❌ | 本轮被取消 |
| `internal` | ✅ | 服务端内部错误 |

**`fatal=true`** 表示客户端应断开重连（协议不兼容，继续通信无意义）。

---

## 九、连接管理

| 项 | 值 |
| --- | --- |
| 心跳间隔 | 20 秒（客户端主动发） |
| 心跳超时 | **45 秒**无消息则断开（2026-11-25 从 30 提到 45） |
| 单轮超时 | **120 秒**（2026-11-19 从 60 提到 120） |
| 最大连接数 | 4（可配） |

服务端使用 `websockets` 的 `ping_interval=20, ping_timeout=20`。

---

## 十、访问控制

V2 第十七节要求"不能默认允许任意网络设备无限调用"。

实现：

1. **`device_hello.token`** 字段校验，服务端配置 `--token` 启用（默认共享静态串）
2. **监听地址**：默认 `127.0.0.1`，要局域网访问需显式改 `--host 0.0.0.0`
3. **连接数上限**：`max_connections`（已实际校验，超限拒绝）
4. **2026-12-18 新增（除审计外默认关闭）**：一机一令牌
   （`ZJY13_DEVICE_TOKEN_DB`，只存哈希、可吊销，启用后 `device_id` 由令牌决定）、
   管理 API 登录态（`MEMORY_API_ADMIN_PASSWORD` + `MEMORY_API_SESSION_SECRET`）、
   每日 token 上限/熔断、记忆导出/彻底删除/追加式审计；详见 `.env.example` 与
   [`deploy/README.md`](../deploy/README.md)。

> ⚠️ 默认共享 `--token` 是明文比对，**仅适用于可信局域网**；
> 板子 NVS 写入一机一令牌与真机鉴权联测尚未完成。生产环境应启用 TLS + 一机一令牌。

---

## 十一、实测结果

### 显存并发（V2 第十五节硬要求，2026-10-28 首次实测）

ASR（Windows 侧）与 TTS（WSL2 侧）**同时驻留**运行：

| 状态 | 显存占用 |
| --- | --- |
| ASR + TTS 同时驻留 | **7286 MiB / 12227 MiB** |
| 仅 TTS（停掉 ASR 后） | 6177 MiB |
| 推算 ASR 单独占用 | 约 1.1 GB |
| 剩余可用 | 约 4.9 GB |

连续 5 轮对话前后：**7274 MiB → 7228 MiB（-46 MiB）**，无泄漏迹象。

结论：12 GB 显存足够 ASR 与 TTS 并存，**不构成并发风险**。

### 单轮（本地模拟器，真实 ASR/LLM/TTS，角色=爱莉希雅，音色=elysia）

| 阶段 | 时间点 |
| --- | --- |
| ASR 完成 | 120 ms |
| LLM 首字 | 约 1000 ms |
| LLM 完成 | 1178 ms |
| TTS 完成 | 5142 ms |
| 完成 | 5590 ms |

音频：97 帧 / 395520 字节 / 8.24 秒（客户端收到与服务端声明**完全一致**）

### 5 轮连续对话（本次实测）

```
成功 5/5 轮
端到端均值 8092 ms
端到端最大 9824 ms
累计音频 2762880 字节
显存 7274 → 7228 MiB（无泄漏）
```

### 10 轮连续对话（此前实测）

```
成功 10/10 轮
端到端均值 6491 ms
端到端最大 9697 ms
累计音频 4544640 字节
```

**0 错误，无串轮，无音频错序。** 满足 V2 第二十节验收标准第 10 条。

### 音色绑定验证

服务端日志确认合成使用角色卡绑定的音色：

```
启动 WebSocket 服务 ws://127.0.0.1:8799 (字符=爱莉希雅)
TTS 完成 turn=bc8f271fc8d6-t64294 音频=8.24s 耗时=5142ms RTF=0.624
# WSL 侧：synthesize ok voice=elysia chars=40 dur=8.24s total=5564ms rtf=0.675
```

---

## 十二、开发过程中发现的三个缺陷

### 缺陷 1：音频块上限估算错误

**现象**：`音频块过大: 12800 > 8192`

**原因**：按单声道估算上限（8192），但 ES7210 是 **4 通道**，同数据量是 4 倍。

**修复**：上限提到 48 KB，并在协议里返回 `recommended_chunk_ms` 引导分块。

### 缺陷 2：客户端提前退出导致丢帧

**现象**：服务端发 126 帧，客户端只收 105 帧。

**原因**：客户端收到 `playback_start` 就立即回 `playback_done`，
服务端收到后发 `turn_done`，客户端立刻退出循环——剩余音频还在路上。

**修复**：
- 客户端改为**收齐所有帧后**再发 `playback_done`
- `playback_start` 增加 `frames` 字段告知总帧数
- `playback_done` 上报 `received_bytes`，服务端比对，不一致则报错

### 缺陷 3：模拟器跨轮状态污染

**现象**：第 2 轮起不再发 `playback_done`，服务端等到 2 分钟超时。

**原因**：`_playback_reported` 标志只在构造时置 False，`start_recording` 没重置。

**修复**：每轮开始重置该标志与期望值。

> 这三个缺陷都是**协议层面**的问题，不是实现细节。
> 说明"先写模拟器验证协议"这个做法是对的——如果直接上固件，
> 每个 bug 都要重新烧录才能发现。

---

## 十三、如何测试

### 启动服务端

```powershell
# 需先启动 WSL 的 TTS 服务
wsl -e bash /mnt/d/xiangmudaima/zjy13/scripts/serve_tts_wsl.sh

# 另一个终端启动 WebSocket 服务
cd D:\xiangmudaima\zjy13
.\.venv-asr\Scripts\python.exe -m server.ws.server --host 127.0.0.1 --port 8765
```

### 用模拟器测试

```powershell
# 握手 + 心跳
.\.venv-asr\Scripts\python.exe -m tools.ws_client_sim --hello-only

# 坏消息
.\.venv-asr\Scripts\python.exe -m tools.ws_client_sim --bad-message

# 完整一轮
.\.venv-asr\Scripts\python.exe -m tools.ws_client_sim

# 10 轮连续
.\.venv-asr\Scripts\python.exe -m tools.ws_client_sim --rounds 10

# 取消
.\.venv-asr\Scripts\python.exe -m tools.ws_client_sim --cancel-after 0.3
```

### 单元测试

```powershell
.\.venv-asr\Scripts\python.exe -m pytest tests/test_protocol.py tests/test_ws_audio.py -q
```

---

## 十四、未验证项

> **2026-11-04 更新**：以下按实际验证进度重新标注。

- [x] ~~**真实 ESP32 固件**~~ → 已在真实硬件上跑通（`ai_pet_badge` 固件，多轮对话）
- [x] ~~**Wi-Fi 丢包/乱序**~~ → 已实测：WiFi Direct 热点下曾出现上行卡死与断连，
  通过关闭 WiFi 省电 + 音频下发节流修复，5 轮 0 失败
- [x] ~~**连接中断恢复**~~ → 已实测：板子断线后自动重连，服务端重启后板子也能自动接回
- [ ] **并发多设备**：只测了单连接
- [ ] **TLS**：当前明文 ws://
- [x] ~~**开发板播放 24000 Hz**~~ → 已确认并采用：设备直接 24kHz 播放，无需重采样
  （实测播放时长 / TTS 时长 = 1.01）

### 已解决（2026-10-28）

- [x] **ASR + TTS 同时驻留显存**：实测 7286 MiB / 12227 MiB，无泄漏
- [x] **音色绑定**：服务端此前未传 `voice_id`，已修复并验证合成使用 `elysia`

### 已解决（2026-11-04）

- [x] **长音频下发断连**：改为按播放进度节流（见 4.1），16s 音频 5 轮 0 失败
- [x] **二进制帧未分片重组**：客户端曾把每个 `DATA` 事件当完整帧，
  导致 `magic` 校验失败、只播约 1 秒；服务端协议不变，客户端需按
  `payload_offset` / `payload_len` 累积（见 [`WORKLOG-2026-11-02.md`](WORKLOG-2026-11-02.md)）
