# 连续多轮基线（soak）—— 真机「一轮到底」的可判定验收

> 一句话：把「连续 N 轮，每轮都正常收尾」从人工数日志变成**一条命令 + 一个退出码**。
>
> 结果写两处：客户端 `logs/soak_rounds.jsonl`（每轮判定）、服务端 `logs/turns.jsonl`（每轮收尾原因与迟到事件）。

---

## 一、为什么先做这一步

`docs/WORKLOG-2026-11-25.md` 第七节遗留第 1 条写着：

> 长时间稳定性：**只跑了单轮验证。30 分钟连续对话未做**

而 2026-11-25 09:58–10:08 那次真机会话的日志（`_ws_service.err.log`）是：

| 事实 | 证据 |
|---|---|
| 下发 3 轮音频 | `音频已下发 t1 / t2 / t3` |
| 2 次播放看门狗 | `播放看门狗触发 t1 20s`、`t2 21s` |
| 0 次正常收尾 | 全文件无 `reason=playback_done` 的收尾 |
| 5 条「迟到的 playback_done」 | 看门狗之后 1 秒才陆续到达 |

也就是说：**能出声 ≠ 一轮能正常结束**。在这条链路稳定之前，记忆、并发、部署都建立在流沙上——
所以它是后续所有工作的前置，而不是"以后再补的测试"。

---

## 二、一条命令

前置：服务端已在跑（`一键启动.bat`），板子在线（或只测服务端时板子可不在）。

```powershell
# 双击也行：soak_device.bat
.\scripts\soak_device.ps1 -Rounds 20
```

等价于：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\soak_device.ps1 -Rounds 20
```

> 系统默认执行策略是 Restricted，**必须**带 `-ExecutionPolicy Bypass`
> （`.bat` 已经带好；直接跑 `.ps1` 会被拒绝加载）。

常用变体：

| 目的 | 命令 |
|---|---|
| 留样做音色漂移评估 | `-DumpPcm logs\soak_pcm`（每轮一个 wav） |
| 播放中打断 | `-InterruptEvery 5`（每 5 轮打断一次，不计入收尾率） |
| 断线重连 | `-ReconnectEvery 10` |
| 更长基线 | `-Rounds 100 -Interval 0.5`（约 20 分钟） |
| 只测协议（不查服务健康） | `-SkipHealthCheck` |

---

## 三、判定口径

| 指标 | 默认阈值 | 说明 |
|---|---|---|
| 收尾率 | ≥ 95% | 正常轮中 `turn_done.reason == playback_done` 的占比 |
| 看门狗 | = 0 | `reason == playback_timeout` |
| 序号错误 | = 0 | 下行音频 `seq` 跳变 / 重复 / 回退 / 轮次错位 |
| 端到端 P95 | ≤ 15000 ms | 从发 `recording_stop` 到 `turn_done` |
| 首块 P95 | ≤ 3000 ms | 到第一块下行音频 |

任一不达标 → 退出码 `1`；服务端不可达 → 退出码 `2`；全部达标 → `0`。
阈值都可用参数覆盖（`-RequireCloseRate` / `-MaxWatchdogs` / `-MaxSeqErrors` /
`-MaxP95E2eMs` / `-MaxP95FirstAudioMs`）。

> 首次真机跑完 20 轮后，**按实测值校准阈值再写进文档**。默认值是"能接受"而不是"实测过"。

---

## 四、两个文件怎么对照看

### 客户端 `logs/soak_rounds.jsonl`（每轮一行）

```json
{"index":3,"kind":"normal","close_reason":"playback_done","ok":true,
 "first_audio_ms":1447.0,"e2e_ms":7417.0,"audio_frames":95,"audio_bytes":337920,
 "audio_s":7.04,"seq":{"frames":95,"gaps":0,"duplicates":0,"backwards":0,"turn_mismatch":0}}
```

`logs/soak_rounds_summary.json` 是同一批数据的汇总 + 判定结果。

### 服务端 `logs/turns.jsonl`（每轮 start / end 两条）

| 字段 | 用途 |
|---|---|
| `phase=start` | 收到录音即写。**只有 start 没有 end = 卡住** |
| `phase=end` | 收尾时写，含 `reason`、`ok`、`timings`、`audio`、`asr_text`、`reply` |
| `phase=event` | 迟到事件。`late_playback_done` 的 `age_ms` 回答「板子晚了多久」 |

`reason` 取值与处置：

| reason | 含义 | 下一步 |
|---|---|---|
| `playback_done` | 正常收尾 | — |
| `playback_timeout` | 看门狗触发 | 看同轮 `late_events.age_ms`：有值=握手晚；无值=板子没播完 |
| `tts_failed` / `tts_unavailable` | 合成失败 | 查 zjy14 `/api/v1/system/status` 的排队/拒绝计数 |
| `llm_failed` | 云端失败 | 查 retry 日志与代理回退 |
| `cancelled` / `interrupted:*` | 主动打断 | 正常，不计失败 |
| `hanging`（仅客户端侧） | 到超时都没有 `turn_done` | 对照服务端是否有对应 `end`，没有就是服务端卡住 |

---

## 五、真机首跑 SOP

1. `.\一键启动.bat` → 确认输出里有 `TTS 就绪` 与 `监控端点已启用`；
2. 看 `http://127.0.0.1:8765/api/devices`：板子在线、`heartbeat_ok: true`；
3. 跑 `soak_device.bat`（默认 20 轮，约 3 分钟）；
4. 先看汇总的 3 个数：**收尾率 / 看门狗 / 序号错误**；
5. 不达标就按上表对 `logs/turns.jsonl` 找第一处 `reason != playback_done`，
   连同 `timings` 与 `late_events` 一起定位——这是"从现象到根因"的最短路径；
6. 修完复跑同一命令，20 轮 → 100 轮，把两次汇总贴进当日工作记录。

### 5.1 让板子自己跑：串口驱动（`tools/board_soak.py`）

`soak_device` 扮演的是**假板子**（`device_id=soak-sim`），验证不到固件的
录音、I2S 播放和 `playback_done` 上报。要让真板子跑，用串口代替手指：

```powershell
# S1-1：真人近场说话；每次看到提示后在 4 秒窗口内说完同一句短句
# 不播放电脑 WAV；ASR 与正常回复都要求 20/20；同步保存串口日志
# 注意：board_soak 需要 pyserial（当前安装在 .venv，不在 .venv-asr）
.\.venv\Scripts\python.exe -m tools.board_soak `
  --rounds 20 --no-play --record-s 4 --gap 2 `
  --min-spoken-ratio 1.0 --require-close-rate 1.0 `
  --jsonl ..\artifacts\testing\20261221-s1-1-preflight\board_rounds.jsonl `
  --serial-log ..\artifacts\testing\20261221-s1-1-preflight\serial.log

# 房间安静、只想验收尾链路：不放测试语音，ASR 为空不算有效语音轮
.\.venv\Scripts\python.exe -m tools.board_soak --rounds 10 --no-play
```

它做四件事：`TALK` →（可选）扬声器播 `tests/audio/asr_example.wav` →
`TALK STOP` → 等 `turns.jsonl` 里出现新的 `end` 记录。`--no-play` 时脚本会在每轮提示真人近场说话。串口原始输出保存到 `--serial-log`，汇总也会检查已知的发送 / 断线错误；S1-1 需要人工逐条核对 ASR 文本是否真是有效识别，不把乱码或空串算通过。

S1-1 验收要求 20/20 轮有效 ASR 且正常回复收尾（`playback_done`），服务端每轮有对应 `end`，串口日志无发送错误或掉线。建议同一句短句重复说，方便逐轮核对；不要用电脑扬声器替代真人声音。

两个工具的分工：

| 工具 | 扮演谁 | 验证什么 | 跑不了什么 |
|---|---|---|---|
| `soak_device` | 假板子（soak-sim） | 服务端 + 协议 + 真实 ASR/LLM/TTS + 填充音 + 看门狗 | 固件录音/播放 |
| `board_soak` | 手指（串口 `TALK`） | 上面全部 **+ 固件 I2S 播放与 `playback_done` 上报** | 稳定 Wi-Fi/供电 |

> 真机上 ASR 收的是**环境声**：房间安静时 `asr_empty` 会出现，汇总里单列，
> 不混进收尾率；但有效语音轮太少（默认 <80%）会判不通过 —— 说明麦克风没听到东西，
> 先解决声学问题再谈稳定性。

---

## 六、边界（别把模拟器当真机）

- 模拟器不经过 I2S / 功放 / 麦克风，**不验证**声音是否真的响、是否卡顿、缓冲是否溢出；
- 它验证的是「服务端 + 协议 + 填充音 + 看门狗 + 状态机」这一段；
- 真机跑同一条命令，差异就只剩固件侧 —— 这正是把问题**定位到段**的价值；
- 打断场景下返回值是 `turn_cancelled`，属预期，不计入收尾率；
- 若某轮 `audio_frames == 0` 且 `close_reason == playback_done`，说明服务端发了结束标记
  却没发音频，属于服务端缺陷，应直接判失败（当前靠"音频帧数"人工看，后续可加硬断言）。

---

## 七、2026-11-30 首次实测记录

环境：RTX 5070 / WSL2 CosyVoice3（zjy14 `:50001`）/ zjy13 `0.0.0.0:8765` /
固件 `ai-pet-badge`（串口 COM7），服务端每轮落 `logs/turns.jsonl`。

### 7.1 模拟器 20 轮（真实 ASR + DeepSeek + CosyVoice3，模拟板子）

| 指标 | 结果 |
|---|---|
| 正常收尾 | **20/20（100%）** |
| 序号错误 | 0（2312 帧，无跳变/重复/回退/轮次错位） |
| 首块延迟 | P50 **508ms** / P95 **519ms** |
| 端到端 | P50 **9.66s** / P95 **11.43s** |
| 累计音频 | 190.98s（每轮 6.0~10.8s） |

判定通过。产物：`logs/soak_rounds_summary.json`、`logs/soak_pcm/`（20 段 wav）。

### 7.2 真机 20 轮（串口 `TALK` / `TALK STOP`，真固件播放）

| 指标 | 结果 |
|---|---|
| 正常收尾 | **20/20（100%）** |
| 看门狗 | **0** |
| 悬挂轮 / 迟到事件 | 0 / 0 |
| 单轮耗时（含 3.5s 录音） | P50 **19.1s** / P95 **22.1s** |
| 回复音频 | P50 **12.5s** / max 16.5s |

判定通过。产物：`logs/board_rounds_summary.json`。

### 7.3 真机 100 轮长跑（第一次）

| 指标 | 结果 |
|---|---|
| 正常收尾 | **99/100（99%）** |
| 看门狗 | **1 次**（第 39 轮） |
| 单轮耗时 | P50 **19.8s** / P95 **23.9s** |
| 回复音频 | P50 **13.1s** / max 19.1s |

判定**不通过**（看门狗 1 > 0）。第 39 轮不是随机抖动，而是一个确定的缺陷：

> 慢回合（LLM 首字 4.5s）里填充音只有 0.77s，板子播完就上报 `playback_done`
> 并关闭了播放会话；服务端此时在 `TTS_PROCESSING`，把消息当"迟到"忽略；
> 正文 PCM 仍按旧会话推流 → 板子 `s_playing=false` 整段丢弃 → 看门狗。

修法：标记 `filler_finished_early`，正文首块到达时重发 `playback_start`
（回归测试 `tests/test_filler_early_done.py`）。修复后复跑真机 **10/10 收尾、0 看门狗**。

### 7.4 音色一致性（20 段真实 TTS）

| 指标 | 值 |
|---|---|
| 均值 | **0.8656**（>0.85 判「同一人」） |
| 极差 | 0.0577 |
| 每轮斜率 | +0.00048（无漂移） |

### 7.5 重连不失忆

重启服务端后首轮日志出现 `恢复设备历史 device=ai-pet-badge 轮=10`，
`logs/dialogue.db` 由 10 轮增长到 12 轮。会话落库生效。

### 7.6 结论与下一步

1. **收尾链路在真机上已闭环**（20 轮 20/20；100 轮 99/100，唯一失败已定位并修复）。
2. **真机 19s 里播放占大头**：回复音频 P50 12.5~13.1s。延迟第一杠杆是回复长度/句数。
3. **测试语音没进麦克风**：ASR 文本是环境声。收尾判定不受影响，但「指定文本 → ASR」
   仍需另做（提高音量/贴近板子，或人工朗读）。
4. 下一步：把「慢 LLM + 填充音提前收尾」做成故障注入用例，不要只靠长跑偶遇。

---

## 八、这件事做完之后

1. 基线达标（20 轮 ≥95%、0 看门狗）→ 扩到 100 轮，作为阶段一交付证据；
2. 会话/记忆落库（已完成最小切片：`logs/dialogue.db`）；
3. 再谈多设备并发：`max_connections=4` 但 GPU 单槽，先把"单设备稳定"变成前提。
