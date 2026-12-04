# 流式音频上传与实时识别（方案 v2）实施记录

> 对应需求文档：`次元星徽：流式音频上传与实时识别技术方案.pdf`
> 实施日期：2026-12-04 · 范围：**zjy13**（服务端 + 本工程固件 + 工具 + 测试）
>
> 一句话：把「录完一整段再上传、服务端从头识别」的串行链路，改成
> 「端侧边录边传（100ms 小包）+ 服务端边收边认（流式 ASR）」的并行流水线。

---

## 一、改造前的时间去哪了

一次真机交互约 7~12 秒，其中**纯等待**集中在两处：

| 阶段 | 改造前 | 问题 |
|---|---|---|
| 录音 | 板子本地缓存整段 16k/4ch PCM | 服务端完全空闲，用户说话的时间被浪费 |
| 松手后 | 一次性上传整段（40ms/块，最大 60s） | 大块集中发送，内存与分片风险 |
| 上传完 | 服务端从头跑整段离线识别 | 又一段 0.5~1.5s 串行等待 |

改造后这三段时间被**重叠**掉：说话期间服务端就在识别，松手时只剩
「最后 100~200ms 的尾包 + 收尾」需要处理。

---

## 二、协议设计（`server/protocol/stream.py`）

### 2.1 8 字节包头

```
偏移  长度  字段            说明
0     2     turn_id         uint16，端侧生成，1~65535（0 保留为无效）
2     2     seq             uint16，轮内包序号，从 0 起
4     2     flags           uint16，0x0000 普通块 / 0x0001 尾包 FINAL
6     2     payload_len     uint16，纯 PCM 字节数，≤3200
8     N     payload         PCM s16le
```

全部小端。固件侧同一个 packed struct（`app_stream_header_t`），
两侧各有 `_Static_assert` 兜住尺寸，测试里还有一条跨语言常量比对。

**为什么 3200 而不是 12800**：3200 = 100ms @ 16kHz/16bit/**单声道**。
本板是 4 通道，100ms 实际 12800 字节，所以端侧把 100ms 的块**拆成 4 帧**发。
好处是发送缓冲固定 3208 字节、全程复用一块静态内存（PDF 第二节的要求），
代价只是每 25ms 一次小包（比 100ms 更细，延迟只会更好）。

### 2.2 JSON 控制信令

```jsonc
// 按下按键（端侧立刻发，不等应答）
{"type":"audio_start","protocol_version":1,"turn_id":7,"sample_rate":16000,
 "channels":4,"bits":16,"encoding":"pcm_s16le","chunk_ms":100,
 "streaming":true,"audio_frame":"stream8"}

// 尾包 FINAL 之后 / 松手时补发，形成双重结束确认
{"type":"audio_end","protocol_version":1,"turn_id":7}
```

### 2.3 与旧协议共存（**关键**）

板子上实际跑的是 `yuanma/AI-Pet-Badge-main` 的 `ai_pet_badge` 固件，
它发的是旧的 12 字节帧（`0xA5` magic + `uint32 turn_id_short` + `uint32 len`），
用 `recording_start` / `recording_stop`。**升级服务端不能把在跑的板子弄哑**，因此：

| 机制 | 说明 |
|---|---|
| 自动嗅探 | `detect_frame_format()`：旧帧靠 magic + `12+payload_len == 帧长` 强判据，其余按流式帧解析 |
| 显式声明 | 新固件在 `device_hello` 里带 `audio_frame="stream8"` / `streaming=true`，服务端据此**跳过嗅探**（避免 turn_id 恰好落在 magic 区间时的歧义） |
| 双入口 | `audio_start/audio_end` 与 `recording_start/recording_stop` 都能建轮/收轮 |
| 旧链路也享受流式 | `recording_start` 建轮时同样创建流式会话，旧帧按其 `turn_id_short`（CRC32）校验归属后喂进去 |

> 旧固件不会收到 `asr_partial`（`stream_proto=False`），避免它把未知类型当成错误。

---

## 三、固件改造（`firmware/main/`）

| 文件 | 改动 |
|---|---|
| `app_config.h` | 新增 `APP_STREAM_*` 常量（8 字节头 / 3200 上限 / 100ms / FINAL / 200ms 发送超时） |
| `app_protocol.h/.c` | `app_stream_header_t` + `app_proto_encode_stream()` / `app_proto_decode_stream()` / `app_proto_build_audio_start()` / `app_proto_build_audio_end()` |
| `app_net.h/.c` | 新增 `app_ws_send_bin_timeout()`；旧 `app_ws_send_bin()` 退化为 1s 超时的包装 |
| `main.c` | 录音循环改为「攒满 100ms → 切片 → 直发」；尾包 FINAL；`audio_start` 后**立即开采集** |

几处刻意的设计：

1. **端侧生成 turn_id**：单调递增、`65535 → 1` 回绕（0 跳过）。
   不用时间戳取模 —— 快速连按会撞号，服务端会把新轮当成旧轮丢弃。
2. **不等 `session_start`**：`audio_start` 发出后立刻 `app_audio_record_start()`。
   这是延迟收益的主要来源（省一次 RTT）之一。
3. **200ms 短超时发送**：网络抖动时宁可丢这一包，也绝不阻塞 I2S 采集线程。
4. **尾包冲刷**：松手时把不足 100ms 的残余打上 FINAL 立刻发出，
   一块都没发过则跳过（避免服务端收到空轮）。
5. **软错误不打断本轮**：服务端回 `stream_stale_turn` 等流式软错误时，
   固件只记日志，不再走 `handle_error` 的「复位 + 1.5s 等待」路径。

---

## 四、服务端流水线（`server/ws/stream.py`）

三层结构，对应 PDF 第六章第 2 节：

```
DeviceAudioStreamManager   轮次仲裁（同步、零 await，逐包决策）
  └─ TurnASRSession        有界队列 + 乱序重排 + 静音看门狗 + 收尾
       └─ StreamingASRBackend   推理后端（可替换）
```

### 4.1 轮次仲裁

- 每台设备**同一时刻只允许 1 个活跃会话**（PDF 第八章细节 3：显存安全）；
- `classify()` 用 uint16 **串行号比较**（`(b-a) mod 65536 < 32768`），
  所以 `65535 → 1` 回绕时仍能正确判「新轮」；
- 非活跃轮次的包直接丢弃并计数，绝不串进新一轮。

### 4.2 乱序重排（PDF 第八章细节 1）

Wi-Fi 下 `seq=5` 可能比 `seq=4` 早到几毫秒。策略：

1. 首包到达后**先等一个重排窗口（默认 40ms）**再决定起点 ——
   否则「seq=1 先到、seq=0 后到」会把 0 判成迟到包；
2. 出现缺口时最多等 40ms，超时则记一次 `gaps` 并快进到下一个小包；
3. 重复包按串行号丢弃，不重复喂给模型。

### 4.3 有界队列（PDF 第六章）

- 上限 100 帧（≈10 秒音频）；
- 满了**丢最老的一帧**，绝不阻塞收包协程 ——
  实时对话里新音频永远比旧音频有价值；
- 消费协程用 `asyncio.to_thread` 跑推理，网络 I/O 与 GPU 推理完全解耦。

### 4.4 双重收尾兜底（PDF 第四节）

任一条到达即出全句：

| 触发 | 来源 |
|---|---|
| 尾包 `FINAL` | 端侧尾包冲刷 |
| `audio_end` | 端侧松手 |
| 静音 900ms（`STREAM_VAD_SILENCE_MS`） | 服务端看门狗 |

静音触发时服务端会先下发 `turn_cancelled{reason:"silence_timeout"}` 让端侧停手，
再自己推进 ASR → LLM。

### 4.5 抢话打断（PDF 第五章）

新 `audio_start`（或新 turn_id 的首帧）到达时：

```
① 停填充音 → ② 取消旧轮流水线任务 → ③ 丢弃旧流式会话（释放推理 cache）
→ ④ 下发 turn_cancelled{flush_playback:true}（固件停播 + 清空播放环形缓冲）
→ ⑤ 建新轮、回 session_start、开始收新一轮音频
```

顺序上「先静默后采集」由**单条收包循环**天然保证：`_on_audio_start` 处理完之后
才会读到后续音频帧，所以新一轮不会录进上一轮的残留播报（PDF 第八章细节 2）。

---

## 五、识别后端与降级

`StreamingASRBackend` 接口两个实现：

| 后端 | 何时使用 | 能力 |
|---|---|---|
| `FunASRStreamingBackend` | 本地存在 `paraformer-zh-streaming` 模型 | 真正边收边认，600ms 出一块中间结果 |
| `BufferedOfflineBackend` | 模型不在本机（**当前默认**） | 攒整段后调现有离线 ASR；上行仍是流式 |

> **诚实标注**：本机 `_models/` 里目前只有离线
> `speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8404-pytorch`
> 和 `speech_fsmn_vad`，**没有** `paraformer-zh-streaming`。
> 所以现在跑起来是 `auto` 模式下的离线兜底：
> **上行流式 + 松手后一次离线识别**，比改造前省掉整段上传与一次 RTT，
> 但没有「说话期间就出字」的效果。把流式模型放进
> `_models/paraformer-zh-streaming/`（或设 `STREAM_ASR_MODEL` 指向可下载的 id），
> 重启即自动切换，无需改代码。

模型文件级缓存 + 全局推理锁（`_MODEL_CACHE` / `_MODEL_LOCK`）：
模型只加载一次，每轮只新建一个轻量 `cache` 字典，轮次结束/被打断即销毁。

### 配置项（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `STREAM_ASR` | `auto` | `auto` / `on`（必须流式）/ `off`（强制离线，用于 A/B） |
| `STREAM_ENABLED` | `1` | 总开关，0 则完全回到老链路 |
| `STREAM_ASR_MODEL` | `paraformer-zh-streaming` | 模型 id 或本地目录名 |
| `STREAM_ASR_DEVICE` | `cuda:0` | 推理设备（回落到 `ASR_DEVICE`） |
| `STREAM_ASR_CHUNK` | `0,10,5` | 流式分块参数（≈600ms 一步） |
| `STREAM_VAD_SILENCE_MS` | `900` | 静音自动收尾阈值 |
| `STREAM_REORDER_MS` | `40` | 乱序重排窗口 |
| `STREAM_QUEUE_MAX` | `100` | 单轮接收队列上限 |
| `STREAM_PARTIALS` | `1` | 是否下发 `asr_partial` |

---

## 六、代码地图

| 位置 | 职责 |
|---|---|
| `server/protocol/stream.py` | 8 字节帧编解码、格式嗅探、统一 `UpstreamFrame` |
| `server/ws/stream.py` | 仲裁 / 会话 / 归一化 / 后端 / 降级 |
| `server/ws/server.py` | `_on_audio_start`、`_on_audio_end`、`_on_stream_frame`、`_begin_stream_turn`、`_finish_stream`、`_flush_stream`、`_auto_finalize_turn`、`_start_turn_pipeline`；`_run_pipeline` 里「流式命中」快路径 |
| `firmware/main/main.c` | `stream_upload()` 切片发送 + 新录音循环 |
| `tools/stream_sim.py` | 协议模拟器（不带板子验证端到端） |

---

## 七、怎么验证

### 7.1 单元 / 集成测试（不需要硬件）

```powershell
cd zjy13
.venv\Scripts\python.exe -m pytest tests/test_stream_protocol.py tests/test_stream_session.py `
    tests/test_stream_e2e.py tests/test_stream_sim_integration.py tests/test_firmware_protocol.py -q
```

- `test_stream_protocol.py`：帧结构、边界、嗅探、新旧共存
- `test_stream_session.py`：乱序、重复、缺口、溢出、静音兜底、取消、降级、归一化
- `test_stream_e2e.py`：`audio_start → 帧 → audio_end/FINAL → asr_final → LLM` 全流程（含抢话、过期包、旧固件兼容）
- `test_stream_sim_integration.py`：**真起 WebSocket 服务**，用模拟器客户端跑通
- `test_firmware_protocol.py`：C 侧常量与 Python 侧逐项比对

### 7.2 模拟器（有服务端、无板子）

```powershell
# 终端 A：起服务
.venv\Scripts\python.exe -m server.ws.server --host 0.0.0.0 --port 8765

# 终端 B：跑一轮（用仓库自带示例语音）
.venv\Scripts\python.exe -m tools.stream_sim --wav tests/audio/asr_example.wav --report logs/stream_sim.json
```

正常输出里应能看到 `session_start` → `asr_partial`（有流式模型时）→
`asr_final` → `llm_final` → `playback_start`，并在结尾打印每轮的
「上传耗时 / 首字就绪耗时」。

### 7.3 固件侧

```powershell
# 语法检查（不依赖完整 idf.py build 的子进程管道）
.\scripts\build_firmware.ps1    # 完整构建（需要 ESP-IDF 环境）
```

`main.c / app_protocol.c / app_net.c` 已完成 xtensa 交叉编译器的
`-fsyntax-only` 校验（使用 `build/compile_commands.json` 里的真实编译参数）。

### 7.4 板子上跑的 yuanma 固件（已改并已烧录）

```powershell
cd ..\yuanma\AI-Pet-Badge-main\firmware\ai_pet_badge
idf.py build
idf.py -p COM7 flash
```

该工程与 zjy13 精简固件的**分区表不同**（`factory @ 0x20000`，9MB），
所以**不要**把 zjy13 的 `flash_args` 用到这里 —— 会把分区表一起改写。
本工程自身的 `idf.py flash` 用的是它自己的分区表，是安全的。

---

## 八、已知限制与下一步

1. ~~**板子上跑的 yuanma 固件尚未改**~~ → **已完成并已烧录**（2026-12-04）。
   改动全部在 `yuanma/AI-Pet-Badge-main/firmware/ai_pet_badge/main/voice_client.c`：

   | 项 | 改动 |
   | --- | --- |
   | 帧头 | 12 字节旧头 → **8 字节流式头**（`STREAM_HDR_SIZE`） |
   | 轮次号 | 端侧 `s_device_turn` 自增（65535→1 回绕），**不再等 `session_start`** |
   | 分包 | `CHUNK_MS` 40 → **100**；2 通道下 6400 字节由 `stream_send_pcm()` 切成 2 帧（≤3200） |
   | 发送超时 | 2000ms → **200ms**（`STREAM_TX_TIMEOUT_MS`） |
   | 开始/结束 | `recording_start/stop` → **`audio_start` / `audio_end`**；尾包打 `FINAL` |
   | 抢话 | 播报中允许开口：先本地静音清缓冲再采集（`barge_in_flush()`） |
   | 实时字幕 | 新增 `asr_partial` 处理（只刷新显示，不推进状态机） |
   | 缓冲 | 发送缓冲固定 3208 字节；内部 RAM 不足时回落 PSRAM |

   其中三处**必须这样改**的坑（都已处理）：
   - `session_start` 里**不能再** `xTaskCreate(record_loop)`，否则会有两个
     录音任务同时推流（现在它只登记服务端 `turn_id`，供下行播放校验）；
   - `turn_cancelled` / `turn_done` **不能无条件** `s_state = ST_IDLE`，
     否则抢话时会把刚开的新一轮打断；
   - 服务端静音收尾（`reason` 含 `silence`）与旧轮被打断要**区别对待**。

2. **流式模型未下载**：见第五章，当前为离线兜底。跑通真流式需要
   `paraformer-zh-streaming` 权重入库。
3. **下行仍是 12 字节帧**：本次只改上行为流式；下行 TTS 已按 128ms 分块推流，
   收益边际有限，暂不动（避免同时改两端扩大回归面）。
4. ~~**`asr_partial` 只有新固件会显示**~~ → 两端都已支持：
   `yuanma` 固件收到 `asr_partial` 会打 `BADGE_VOICE {"partial":...}`
   并把文本送到屏幕；服务端只在设备声明过 `streaming`/`stream8` 时才下发。
5. **VAD 用的是静音计时，不是 fsmn-vad 模型**：
   `_models/` 里有 `fsmn_vad`，但端到端接进流式解码需要额外一版对齐工作；
   当前 900ms 静音阈值已能覆盖「松手信号丢失」的兜底需求。
6. **真机端到端尚未实测**（2026-12-04）：代码已改、已编译、已烧录、
   已确认板子正常启动；但收发链路需要主机热点 + 服务端同时在线才能验证。
   验证命令见 7.1~7.4，真机日志应出现
   `开始录音 device_turn=N` → `尾包已发出` → `识别:` → `回复:`。