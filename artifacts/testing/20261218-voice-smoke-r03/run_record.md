# 真机语音冒烟 r03

- 运行日期：2026-12-18（Asia/Shanghai）
- 服务链路：zjy13 WebSocket `0.0.0.0:8765` → zjy13 TTS `127.0.0.1:50000`
- TTS：Fun-CosyVoice3-0.5B-2512，CUDA / RTX 5070，音色 `elysia`
- 板卡：`ai-pet-badge`，串口 COM7，WS 心跳正常
- 初始设备状态：`idle`，累计轮次 0，错误 0
- 初始检查：2026-12-18 09:10:53（Asia/Shanghai）
- 本轮目标：由板卡长按录音，验证音频上传、ASR、LLM、TTS、下行播放及各阶段耗时

## 测试结果

结论：`FAIL / INCOMPLETE`。zjy13 服务和板卡网络链路正常，但本轮没有一次完整成功并播完的对话。

- 首个 120 秒监控窗口结束时，WS API 计数为 11 轮、11 个错误；监控期间设备经历 idle、recording、LLM、TTS、playing 等状态。
- 之后服务端继续记录输入；2026-12-18 09:20:37 查询时，当前 WS 进程计数为 18 轮、18 个错误，1 个客户端在线并处于 idle，心跳正常。
- 紧接着的 60 秒复查窗口仅看到 idle，没有新录音触发；见 `watch_board_retry.log`。
- 错误主要是短音频导致的 `asr_failed`、`cancelled` 和 `interrupted:barge_in` / `barge_in_busy`。ASR 接到过约 50 ms 的片段（服务端最短要求 200 ms）。
- 有一条部分链路记录：会话 `112f8dd97ac2`，ASR 文本为“没有”，ASR 记录 0.2 ms，LLM 首 token 1660.2 ms、LLM 总计 2049.4 ms，TTS 首音频 1636.0 ms；音频下发 3.85 s / 47 帧 / 184784 字节。结束原因是 `interrupted:barge_in`，`playback_ms` 为空，不能作为完整成功轮次或可靠 ASR 性能结果。
- 另两条记录分别识别为噪声样文本和“hello…”片段，输出不足 1 秒且同样被 `barge_in` 打断。
- 最终没有任何 `ok=true` 的完整轮次，也没有可用的完整播放耗时。总错误与多次新录音同时出现，现阶段不能给出合格的端到端延迟或识别准确率结论。
- 2026-12-18 09:21:53，新会话 `7477a0e853c0` 收到一段有效语音，ASR 识别为“喂喂喂”；ASR 74.2 ms、LLM 首 token / 总耗时 2114.9 / 2557.2 ms、TTS 首音频 1576.8 ms。服务端下发 10.214 s / 124 帧 / 490250 字节，随后以 `interrupted:barge_in` 结束，`playback_ms` 为空，因此仍未确认板端播完。
- 紧接的 `7477a0e853c0-t2` 在 1364.7 ms 后以 `error` 结束；ASR 计时 83.8 ms，没有下发音频。服务端记录非法状态转换 `idle → asr_processing`，这表明旧轮被打断后存在异步状态竞态，需继续抓取 `cancel`、新录音和播放完成消息的顺序。
- 2026-12-18 09:36:17，`dc186cd7f666-t1` 在 1276.0 ms 后以 `error` 结束，ASR 计时 102.8 ms、没有下发音频；再次记录非法状态转换 `idle → asr_processing`。09:36:36，另一个会话 `7d67055de6bc-t1` 在 1006.5 ms 后以 `asr_failed` 结束，输入只有 0.050 s，低于服务端 0.2 s 的最短时长；也没有下发音频。
- 09:26:22—09:27:52 的 90 秒复测窗口每 0.5 秒只读 `/api/devices`，仅观察到 `idle`，没有录音、轮次或播放。结束累计为连接 7、轮次 19、错误 19；详见 `watch_board_resume.log`。本窗口没有新增性能样本。
- 09:45:46—09:47:46 的 120 秒复测窗口同样仅观察到 `idle`，没有录音、轮次或播放；计数保持连接 9、轮次 21、错误 21。详见 `watch_board_manual_retry2.log`。新增的两条服务端记录发生在 09:36，早于该监控窗口。
- 09:48:37 快照显示在线 1 台、`ai-pet-badge` 状态 `idle`、心跳正常；板卡 peer 为 `192.168.43.252:62377`。Windows 到该板卡地址的 4 次 ping 全部收到回复，平均 19 ms、丢包 0%。TTS `/health` 返回成功；WS `/api/devices` 返回 200。

## 板卡与服务实测参数

- 板卡：ESP32-S3，ESP-IDF 5.5.5；固件标识 `v4.13.2-3-g6f11dbd-dirty`，构建时间 2026-12-04 11:04:56。
- 板载存储/运行参数：16 MB Flash、8 MB PSRAM、双核、240 MHz、芯片版本 0.2。
- 串口：COM7，USB VID:PID `303A:1001`。
- WS：zjy13 `0.0.0.0:8765`，输入 16 kHz / 4 声道，输出 24 kHz；设备 `ai-pet-badge`，私网 peer `192.168.43.252`。
- TTS：`Fun-CosyVoice3-0.5B-2512`，音色 `elysia`，RTX 5070 / CUDA，Torch `2.8.0+cu128`，采样率 24 kHz；健康检查给出的模型加载 9.67 s、预热 3.9 s。
- 服务端确认有 LLM 和 TTS 活动，但本轮因抢占中断，以上阶段数据只能作为部分链路观测。

## 串口与监控记录

- 原始 WS 监控：`watch_board.log`（120 秒）。第二次只读监控：`watch_board_retry.log`（60 秒，仅 idle）。服务端逐轮指标源文件：`D:\xiangmudaima\zjy13\logs\turns.jsonl`。
- Wi-Fi 恢复后的只读复测：`watch_board_resume.log`（90 秒）和 `watch_board_manual_retry2.log`（120 秒，均仅 idle）；09:21 与 09:36 的逐轮记录保留在 zjy13 `logs/turns.jsonl`。本次监控没有打开 COM7。
- 为读取 `VOICE STATUS`，本轮打开 COM7 并发送了只读状态命令；串口随即输出 ESP32-S3 启动日志，复位原因 `USB_UART_CHIP_RESET`，板卡随后重新连上 WS。无法仅凭日志排除串口打开触发了复位，后续改用 WS HTTP 状态接口，不再打开 COM7。
- 本轮未修改源代码。没有通过串口再次发命令，也没有停止用户已有的 zjy13 TTS/WS 服务。

## 后续复测条件

下一轮需要由操作者在监控期间只触发一次录音：按住屏幕说 2–4 秒完整短句，松手后不再触摸，等待设备播完。仅靠 Wi-Fi 状态接口无法远程触发板端麦克风。通过条件是同一 `turn_id` 有 `reason=completed` / `playback_done` 和有效 `playback_ms`，板端回到 idle，且播放期间没有新录音。若仍出现短音频或状态转换异常，抓取 WebSocket 入站 `audio_start`、`audio_end`、`cancel`、`playback_done` 的时间和 `turn_id`；优先检查迟到 cancel 是否重置了新轮状态。当前证据不足以直接改固件。
