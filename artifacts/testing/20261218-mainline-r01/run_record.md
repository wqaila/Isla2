# 20261218-mainline-r01 测试批次完整记录

## 1. 批次与运行环境

| 项目 | 记录 |
|---|---|
| run_id | `20261218-mainline-r01` |
| 日期 / 操作者 | 2026-12-18 / DSH lead agent |
| 主机 | Intel Core Ultra 7 265K / 32 GiB DDR5 / RTX 5070 12227 MiB / Windows 11 10.0.26100 |
| 服务 | zjy13 WS `0.0.0.0:8765`；zjy13 TTS `127.0.0.1:50000`；记忆 API `127.0.0.1:8766`；网页 `127.0.0.1:5173` |
| 板卡 | ai-pet-badge / ESP32-S3 rev v0.2 / COM7 / 16 MB Flash / 8 MB PSRAM / peer 192.168.43.252 |
| 主机网络 | WLAN 192.168.43.164/24 |
| 最终固件 | ai_pet_badge 8,979,552 B SHA-256 `feb0fac63b832152e7b5847a8e04e513fbeaafeff04e7f2b4ad450da2d8957a1`，ESP-IDF v5.5.5，app 回读匹配=True |
| 离线回归 | zjy13 `.venv` 777 passed（`pytest_zjy13_final.log`） |

## 2. 缺陷与修复记录

- 根因：`STREAM_TX_TIMEOUT_MS=200ms` 短于 lwIP TCP RTO 1500ms；Wi-Fi 丢包时 `poll_write: select` 超时，esp_websocket_client abort 连接。
- 修复：发送超时 200→2500ms；lwIP TCP_SND_BUF 5760→32768、TCP_WND 5760→16384、RECVMBOX 6→12；上行 2ch 降混 mono（3200B/100ms 单帧，audio_start channels=1）；服务端静音兜底 0.9→3.0s；ASR 退化重复文本过滤（引擎 + 服务端 LLM 前）。
- 最终固件只写应用分区 `0x20000`（`app-flash`，未整片擦除）；构建/烧录/回读日志见 `build_fix4_rto.log`、`flash_fix4_rto.log`、`read_flash_app_final.log`、`flash_verify_final.json`。

## 3. 修复复测

### 3.1 串口抓取 5 轮

| 轮次 | reason | turn_ms | playback_ms | asr_text |
|---|---|---:|---:|---|
| 1 | playback_done | 15632.7 | 8654.7 | 嗯 |
| 2 | playback_done | 21516.7 | 13522.8 | hello |
| 3 | playback_done | 21429.1 | 13396.0 | 对有一十的十的十的是的是的二的证据 |
| 4 | playback_done | 19156.7 | 11447.4 | g零一零三三三三三零三零三 |
| 5 | asr_empty | 3707.6 | None |  |

串口错误计数：poll_write=0、send error=0、上传失败=0、Wi-Fi掉线=0、ESP-ROM=0、panic=0。

### 3.2 board_soak 汇总

| 批次 | 轮次 | 有效语音 | 正常收尾 | 收尾率 | 悬挂 | P50/P95 turn_ms | 回复音频P50/max | 判定 |
|---|---:|---:|---:|---:|---:|---|---|---|
| 5轮 | 5 | 5 | 5 | 1.0 | [] | 18332.7 / 20877.0 | 11.9 / 16.1 | True |
| 20轮 | 20 | 10 | 10 | 1.0 | [] | 11496.0 / 23919.1 | 12.2 / 14.5 | False |

20 轮中 20/20 均有 end 记录；10 轮 `playback_done`、10 轮 `asr_empty`（PC 扬声器耦合未被麦克风听清，非链路错误），0 悬挂/断线。

## 4. 模型与服务实测数据

### 4.1 ASR

- 设备：NVIDIA GeForce RTX 5070；arch_match=True；using_gpu=True；funasr=1.4.16；torch=2.8.0+cu128
- 5 次冷加载：load_ms=[1710.07, 1587.0, 1700.49, 1800.17, 1817.56]；warmup_ms=[493.38, 48.74, 67.75, 46.3, 88.74]
- 100 次稳态：infer P50/P95/max=57.2/66.98/112.62 ms；total P50/P95/max=62.5/79.13/117.93 ms；RTF P50/P95=0.01/0.01；空文本=0
- 5 次进程冷启动：7563–7896 ms（`asr_cli_cold.json`）
- 非法/边界：
  - empty_0s: ASRError: 音频过短（0.000s < 0.2s），拒绝识别: D:\xiangmudaima\artifacts\testing\20261218-mainline-r01\asr_edge_wavs\empty_0s.wav
  - short_0.1s: ASRError: 音频过短（0.100s < 0.2s），拒绝识别: D:\xiangmudaima\artifacts\testing\20261218-mainline-r01\asr_edge_wavs\short_0.1s.wav
  - silence_1s: ASRError: 音频几乎静音（峰值 0.000000），可能是空录音: D:\xiangmudaima\artifacts\testing\20261218-mainline-r01\asr_edge_wavs\silence_1s.wav
  - noise_1s: text=''
  - tone_440_1s: text=''
  - corrupt: EOFError: 
- 时长：1/5/15/30/60s 均识别；65s 未拒绝但末句轻微错字；5s+10s静音+5s两段均识别（`asr_duration_boundary.json`）。

### 4.2 TTS

- health：{"ok": true, "engine": "cosyvoice3", "model": "Fun-CosyVoice3-0.5B-2512", "sample_rate": 24000, "device": "cuda", "gpu": "NVIDIA GeForce RTX 5070", "arch_match": true, "torch": "2.8.0+cu128", "load_s": 9.91, "warmup_s": 3.56, "prompt_cached": true, "voice_id": "elysia", "voices": [{"voice_id": "elysia", "ref_wav": "/mnt/d/xiangmudaima/zjy13/server/characters/voices/elysia/ref_elysia.wav", "is_builtin": false}]}
- 已知句 buffered：{"status": 200, "total_ms": 3159.2, "rtf": 0.8402, "headers": {"x-sample-rate": "24000", "x-duration": "3.760", "x-total-ms": "3047.6", "x-rtf": "0.8105", "x-engine": "cosyvoice3", "x-voice-id": "elysia"}, "audio": {"sample_rate": 24000, "channels": 1, "bits_per_sample": 16, "frames": 90240, "duration_s": 3.76, "peak_int16": 31672, "rms_int16": 4443.0, "clipped_samples": 0}, "bytes": 180524}；stream：{"status": 200, "first_ms": 1711.3, "total_ms": 3209.2, "duration_s": 3.36, "rtf": 0.9551, "chunks": 5, "max_chunk": 49152, "max_gap_ms": 1493.8, "headers": {"x-sample-rate": "24000", "x-engine": "cosyvoice3", "x-voice-id": "elysia"}, "pcm_bytes": 161280}
- 多长度（buffered/stream）：
  - 10字（实际10）：buffered 2034.8 ms / 2.56 s；stream first 2028.8 ms / total 3188.8 ms / 2.92 s / chunks 4 / max_gap 1155.6 ms
  - 30字（实际30）：buffered 4778.7 ms / 5.84 s；stream first 1876.9 ms / total 5879.8 ms / 5.84 s / chunks 7 / max_gap 1575.5 ms
  - 80字（实际65）：buffered 7374.0 ms / 12.4 s；stream first 1801.2 ms / total 12702.6 ms / 13.24 s / chunks 15 / max_gap 2082.7 ms
  - 150字（实际150）：buffered 19828.6 ms / 12.44 s；stream first 1745.4 ms / total 27914.9 ms / 30.08 s / chunks 34 / max_gap 2263.1 ms
- 80字精确流式：{"chars": 80, "status": 200, "first_ms": 2217.4, "total_ms": 16544.1, "duration_s": 15.88, "chunks": 17, "max_chunk": 49152, "max_gap_ms": 2174.7, "rtf": 1.0418, "headers": {"x-sample-rate": "24000", "x-engine": "cosyvoice3", "x-voice-id": "elysia"}}
- speed：{"0.8": {"duration_s": 4.2, "total_ms": 2238.5, "peak": 25413, "clipped": 0}, "1.0": {"duration_s": 3.6, "total_ms": 2984.2, "peak": 26074, "clipped": 0}, "1.2": {"duration_s": 2.8, "total_ms": 2837.0, "peak": 19736, "clipped": 0}, "0.5": {"duration_s": 6.64, "total_ms": 2658.1, "peak": 25839, "clipped": 0}, "2.0": {"duration_s": 1.86, "total_ms": 3070.0, "peak": 17692, "clipped": 0}}
- 输入校验：{"empty": {"status": 400, "body": "{\"detail\":\"text is empty\"}"}, "too_long": {"status": 422, "body": "{\"detail\":[{\"type\":\"string_too_long\",\"loc\":[\"body\",\"text\"],\"msg\":\"String should have at most 500 characters\",\"input\":\"测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测测"}, "unknown_voice": {"status": 400, "body": "{\"detail\":\"unknown voice_id 'not-a-voice', available: ['elysia']\"}"}, "speed_low": {"status": 422, "body": "{\"detail\":[{\"type\":\"greater_than_equal\",\"loc\":[\"body\",\"speed\"],\"msg\":\"Input should be greater than or equal to 0.5\",\"input\":0.4,\"ctx\":{\"ge\":0.5}}]}"}, "speed_high": {"status": 422, "body": "{\"detail\":[{\"type\":\"less_than_equal\",\"loc\":[\"body\",\"speed\"],\"msg\":\"Input should be less than or equal to 2\",\"input\":2.1,\"ctx\":{\"le\":2.0}}]}"}}
- 并发/取消：{"concurrency": {"1": {"requested": 1, "ok": 1, "errors": [], "wall_ms": 2350.2, "total_ms_p50": 2345.6, "total_ms_p95": 2345.6, "total_ms_max": 2345.6}, "2": {"requested": 2, "ok": 2, "errors": [], "wall_ms": 4760.2, "total_ms_p50": 4758.1, "total_ms_p95": 4758.5, "total_ms_max": 4758.5}, "4": {"requested": 4, "ok": 4, "errors": [], "wall_ms": 8242.4, "total_ms_p50": 5256.2, "total_ms_p95": 8240.4, "total_ms_max": 8240.4}, "8": {"requested": 8, "ok": 8, "errors": [], "wall_ms": 17711.4, "total_ms_p50": 17704.1, "total_ms_p95": 17707.8, "total_ms_max": 17707.8}}, "cancel": {"first_payload_before_close_ms": 1812.4, "closed_at_ms": 1812.6, "health_after": {"status": 200, "payload": {"ok": true, "engine": "cosyvoice3", "model": "Fun-CosyVoice3-0.5B-2512", "sample_rate": 24000, "device": "cuda", "gpu": "NVIDIA GeForce RTX 5070", "arch_match": true, "torch": "2.8.0+cu128", "load_s": 10.4, "warmup_s": 4.03, "prompt_cached": true, "voice_id": "elysia", "voices": [{"voice_id": "elysia", "ref_wav": "/mnt/d/xiangmudaima/zjy13/server/characters/voices/elysia/ref_elysia.wav", "is_builtin": false}]}}, "followup": {"index": 99, "status": 200, "total_ms": 2337.9, "bytes": 46124, "error": null}}}

### 4.3 LLM / 记忆 / DB / 协议

- LLM：deepseek-flash 200；first_token=557.2ms、total=745.4ms；usage prompt=1407/completion=29/cached=1152；错误模型名返回 400 并列出 deepseek-flash/deepseek-v4-pro。
- 记忆：48 条回归 P/R=100%、Recall@1/@3=100%、MRR=1.000、拒答=100%；20 条检索用例通过；MEM-03 流程 add→update→versions→delete→search empty→reopen preserved。
- DB 备份：dialogue.db/memory.db 源与备份 integrity_check=ok，表/行数一致；备份文件 `backup_dialogue.db`、`backup_memory.db`。
- 协议模拟：旧协议客户端 4ch 1 轮 playback_done（12.05s 音频，turn_done 13293ms）；stream8 模拟 2 轮通过并触发 barge_in。

## 5. 台账中本批 30 项

| 用例 | 状态 | 实测结果 | 证据 |
|---|---|---|---|
| HOST-04 | BLOCKED | 临时文件32MiB顺序写703.12MB/s、顺序读2920.4MB/s（缓存热）；4KiB随机读200次P50 0.004ms/P95 0.007ms（文件缓存命中），SQLite COUNT P50 0.002ms；未做冷缓存/落盘对比，不能作为磁盘持续吞吐 | artifacts/testing/20261218-mainline-r01/host04_disk.json |
| HW-03 | PASS | COM7 Flash Manufacturer=0x20 Device=0x4018、16MB；最终app 8979552B回读SHA-256与构建产物一致（feb0fac...），bootloader 22288B/分区表3072B此前回读哈希一致且本次未改写；未整片擦除；animations.badge 6898270B已记录 | artifacts/testing/20261218-mainline-r01/flash_id.log;artifacts/testing/20261218-mainline-r01/flash_verify.json;artifacts/testing/20261218-mainline-r01/flash_verify_final.json;artifacts/testing/20261218-mainline-r01/read_flash_app_final.log;artifacts/testing/20261218-mainline-r01/baseline.json |
| HW-04 | BLOCKED | 空闲heap=6178499B；基准前min_heap=5758676B，10s动画基准后min_heap=5763632B；PSRAM_free=6119196→6118624B；未见分配失败/复位；未做PSRAM/内部RAM全区诊断与录音+播放压力循环 | artifacts/testing/20261218-mainline-r01/board_probe.json;artifacts/testing/20261218-mainline-r01/board_probe.log;artifacts/testing/20261218-mainline-r01/baseline.json |
| HW-06 | BLOCKED | 屏幕360x360 RGB565；10.037s动画基准233帧=23.21FPS，HUD 35us/rotate 2us/compose 33029us/present 8485us；未测0/25/50/75/100%亮度、坏点、撕裂与DMA错误 | artifacts/testing/20261218-mainline-r01/board_probe.json;artifacts/testing/20261218-mainline-r01/board_probe.log;artifacts/testing/20261216-connected-r01/board_screen.png |
| HW-08 | BLOCKED | 单次读取IMU available=true、RTC time_valid=true；未做持续触摸/IMU/RTC/电量轮询与音频控制并发，总线错误率/重试未测 | artifacts/testing/20261218-mainline-r01/board_probe.json;artifacts/testing/20261218-mainline-r01/board_probe.log |
| HW-16 | BLOCKED | IMU SELF-TEST failures=0；calibrated=false，gyro_enabled=false、orientation_enabled=false；加速度读数正常；未做多姿态偏置/受控动作精度 | artifacts/testing/20261218-mainline-r01/board_probe.json |
| HW-17 | BLOCKED | RTC time_valid=true，DASH返回2026-12-18 12:58:28与深圳天气；未做24h漂移、断网和重启恢复/NTP切换 | artifacts/testing/20261218-mainline-r01/board_probe.json;artifacts/testing/20261218-mainline-r01/board_probe.log |
| HW-18 | BLOCKED | SD mounted/readable，total=2677604352B、free=97042432B、root_entries=27、error=ESP_OK；未做文件写入/校验/吞吐/异常卸载 | artifacts/testing/20261218-mainline-r01/board_probe.json |
| FW-01 | PASS | 两套工程均用ESP-IDF 5.5.5构建：最终ai_pet_badge 8979552B（SHA-256 feb0fac63b832152e7b5847a8e04e513fbeaafeff04e7f2b4ad450da2d8957a1），zjy13_voice 974496B；最终固件app仅写0x20000后回读SHA-256与构建产物一致，bootloader/分区表哈希同前一致；两套分区表分别核对 | artifacts/testing/20261218-mainline-r01/firmware_identity.json;artifacts/testing/20261218-mainline-r01/flash_verify.json;artifacts/testing/20261218-mainline-r01/flash_verify_final.json;artifacts/testing/20261218-mainline-r01/flash_fix4_rto.log;artifacts/testing/20261218-mainline-r01/build_fix4_rto.log;artifacts/testing/20261218-mainline-r01/image_info_ai_pet_badge.txt;artifacts/testing/20261218-mainline-r01/image_info_zjy13_voice.txt |
| NET-02 | BLOCKED | 空闲期间心跳正常（connected_s 100+s、last_heartbeat_s<20s）；但录音开始约0.3s即WebSocket send error并断线重连，30min/语音高负载稳定性未完成 | artifacts/testing/20261218-mainline-r01/serial_talk_probe.json;artifacts/testing/20261218-mainline-r01/board_soak.log |
| PRO-08 | BLOCKED | 新服务下：旧协议客户端模拟（4通道、12字节帧）1轮播放完成，下行12.05s音频，turn_done 13293ms；stream8模拟器2轮通过并触发第1轮turn_cancelled(barge_in)；未刷旧固件到真实板卡、未起旧服务端验证反向兼容 | artifacts/testing/20261218-mainline-r01/ws_client_sim.log;artifacts/testing/20261218-mainline-r01/stream_sim_2turns.json;artifacts/testing/20261218-mainline-r01/stream_sim_2turns.log |
| ASR-01 | PASS | FunASR 1.4.16 + torch 2.8.0+cu128；RTX 5070 sm_120在arch_list中，arch_match=true、using_gpu=true；model.pt SHA-256=5bba782a...；5.547s样例稳态识别为“欢迎大家来体验达摩院推出的语音识别模型” | artifacts/testing/20261218-mainline-r01/asr_check_env.json;artifacts/testing/20261218-mainline-r01/asr_bench.json;artifacts/testing/20261218-mainline-r01/asr_weights_sha256.json;artifacts/testing/20261218-mainline-r01/asr_single_sample.json |
| ASR-02 | PASS | 5次模型冷加载1587-1818ms、warmup 46-493ms；5次独立进程冷启动（含加载/预热/单条识别）7563-7896ms；稳态100次同一样例infer P50 57.2/P95 67.0ms，total P50 62.5/P95 79.1ms，RTF 0.01；0空文本/超时 | artifacts/testing/20261218-mainline-r01/asr_bench.json;artifacts/testing/20261218-mainline-r01/asr_cli_cold.json;artifacts/testing/20261218-mainline-r01/asr_bench_stdout.log |
| ASR-07 | PASS | 空0s/0.1s/1s静音被明确拒绝，损坏WAV报EOFError，440Hz纯音返回空；1s纯噪声原输出“对对对对对/嗯的好的的好的”，新增sanitize_transcript过滤后引擎返回空，live stream_sim噪声轮收到asr_empty错误且turn_done=asr_empty，无LLM/TTS调用 | artifacts/testing/20261218-mainline-r01/asr_edge_cases.json;artifacts/testing/20261218-mainline-r01/asr_edge_cases_final.log;artifacts/testing/20261218-mainline-r01/stream_sim_noise_after_fix2.log;artifacts/testing/20261218-mainline-r01/stream_sim_noise_after_fix2.json;artifacts/testing/20261218-mainline-r01/asr_edge_wavs |
| ASR-08 | BLOCKED | 1/5/15/30/60s连续样例均完整识别（infer 53.9-100.3ms）；5s语音+10s静音+5s语音的长停顿两段均识别；65s引擎未拒绝并完成推理但末句出现轻微错字；未测服务端/固件超上限拒绝路径 | artifacts/testing/20261218-mainline-r01/asr_edge_cases.json;artifacts/testing/20261218-mainline-r01/asr_duration_boundary.json;artifacts/testing/20261218-mainline-r01/asr_edge_wavs |
| LLM-01 | PASS | deepseek-flash在线最小请求200；回复36字非占位；usage prompt=1407/completion=29/cached=1152，attempts=1；first_token=557.2ms、total=745.4ms；错误模型名返回400并明确列出支持模型deepseek-flash/deepseek-v4-pro | artifacts/testing/20261218-mainline-r01/llm_smoke.log;artifacts/testing/20261218-mainline-r01/llm_wrong_model.log;artifacts/testing/20261218-mainline-r01/llm_wrong_model.err |
| TTS-01 | PASS | health 200：engine=cosyvoice3、model=Fun-CosyVoice3-0.5B-2512、sample_rate=24000、device=cuda、arch_match=true、voice=elysia、load_s=9.91/warmup_s=3.56；合成3.76s非空WAV；ASR回读“村长你好呀今天也元气满满呢”（1处近音替换，可懂） | artifacts/testing/20261218-mainline-r01/tts_batch.json;artifacts/testing/20261218-mainline-r01/tts_known.wav;artifacts/testing/20261218-mainline-r01/tts_known_asr_readback.json;artifacts/testing/20261218-mainline-r01/baseline.json |
| TTS-02 | BLOCKED | health load_s=9.91、warmup_s=3.56；已多次真实合成，但未重启引擎做5次冷加载，也未做100请求持续集；不能把本次20+次请求当作100次稳态 | artifacts/testing/20261218-mainline-r01/tts_batch.json;artifacts/testing/20261218-mainline-r01/baseline.json |
| TTS-03 | PASS | 真实/synthesize与/synthesize_stream：10/30/65/80/150字均返回200；流式首包1750-2217ms，总耗时3.19-27.91s，块数4-34，最大块间隔1.16-2.26s；150字流式音频30.08s；未出现结束标记缺失/样本重复 | artifacts/testing/20261218-mainline-r01/tts_batch.json;artifacts/testing/20261218-mainline-r01/tts_80_exact_stream.json;artifacts/testing/20261218-mainline-r01/tts_boundary_check.txt;artifacts/testing/20261218-mainline-r01/tts_batch_stdout.log |
| TTS-04 | PASS | tts_known.wav 24000Hz/16bit/1ch/3.760s/90240帧；峰值31672、RMS4443、削波0；与health/headers采样率一致；其他长度音频时长与文本正相关 | artifacts/testing/20261218-mainline-r01/tts_batch.json;artifacts/testing/20261218-mainline-r01/tts_known.wav;artifacts/testing/20261218-mainline-r01/tts_10.wav;artifacts/testing/20261218-mainline-r01/tts_80.wav |
| TTS-08 | BLOCKED | speed 0.5/0.8/1.0/1.2/2.0时长6.64/4.20/3.60/2.80/1.86s，单调可解释，峰值17692-26074、削波0；zjy13路由无gain/pause参数，volume与停顿档未测 | artifacts/testing/20261218-mainline-r01/tts_batch.json |
| TTS-12 | BLOCKED | 对zjy13 TTS HTTP发1/2/4/8并发短句：全部200（1/2/4/8成功），总墙钟2.35/4.76/8.24/17.71s，中位请求耗时2.35/4.76/5.26/17.70s，呈串行排队；服务无活动槽1/2配置项、无队列计数/拒绝明细，不能证明槽位容量与上限可解释 | artifacts/testing/20261218-mainline-r01/tts_concurrency_cancel.json;artifacts/testing/20261218-mainline-r01/tts_concurrency_cancel.log |
| TTS-13 | PASS | 流式合成120字，首块约1812.4ms到达后立即关闭HTTP连接；1.5s后health 200（模型就绪），随后新合成请求200、46124字节、2.34s完成；未见僵尸请求长期占位 | artifacts/testing/20261218-mainline-r01/tts_concurrency_cancel.json;artifacts/testing/20261218-mainline-r01/tts_concurrency_cancel.log |
| TTS-14 | BLOCKED | 空白text→400；500字→200；501/2000字→422；未知voice→400；speed 0.4/2.1→422；校验后health仍200；模型未就绪/显存错误未注入 | artifacts/testing/20261218-mainline-r01/tts_batch.json;artifacts/testing/20261218-mainline-r01/tts_boundary_check.txt |
| MEM-01 | BLOCKED | 现有48条（提取28/检索20）全部通过：P/R=100%、Recall@1/@3=100%、MRR=1.000、拒答=100%；未构建独立口语/否定/冲突集 | artifacts/testing/20261218-mainline-r01/memory_eval.json;artifacts/testing/20261218-mainline-r01/memory_eval_stdout.log;zjy13/eval/memory_cases.jsonl |
| MEM-02 | PASS | 20条检索用例（含猫咪/猫同义词、上班/工作、片段、无关/拒答、多相关项）Recall@1=1.0、Recall@3=1.0、MRR=1.0、negative_accuracy=1.0；工具口径为“命中任一正确项” | artifacts/testing/20261218-mainline-r01/memory_eval.json;zjy13/eval/memory_cases.jsonl |
| MEM-03 | PASS | 隔离MemoryStore：写偏好“用户喜欢猫”→同dedupe_key改“用户喜欢狗”（同一id，版本记录old/new）→检索“狗”命中→软删除返回true→检索/列表为空→版本仍可追溯；重开存储后删除状态与版本保留 | artifacts/testing/20261218-mainline-r01/mem_store_flow.json;artifacts/testing/20261218-mainline-r01/mem_store_flow.db |
| MEM-04 | BLOCKED | 隔离MemoryStore重开后删除状态/版本保留；另一device_key写入同dedupe_key得到独立id，原设备检索隔离为空；未覆盖真实WS重连、服务重启、多轮问答和不同角色卡 | artifacts/testing/20261218-mainline-r01/mem_store_flow.json;artifacts/testing/20261218-mainline-r01/mem_store_flow.db |
| DB-03 | BLOCKED | 用sqlite3 backup API把dialogue.db/memory.db备份到隔离目录；源与备份integrity_check=ok，表集合和行数一致（dialogue 2；memory llm_usage8/memories3/versions0）；未执行恢复替换后的服务查询/合成 | artifacts/testing/20261218-mainline-r01/db_backup_check.json;artifacts/testing/20261218-mainline-r01/backup_dialogue.db;artifacts/testing/20261218-mainline-r01/backup_memory.db |
| E2E-01 | BLOCKED | 根因已修：发送超时200→2500ms跨过lwIP TCP RTO 1500ms、TCP发送缓冲5760→32768、上行降混单声道3200B/100ms单帧、服务端静音兜底900ms→3.0s。20轮真机TALK全部产生end记录（10 playback_done、10 asr_empty，0悬挂/断线）；5轮串口抓取poll_write/send error/上传失败/Wi-Fi掉线均为0；5轮board_soak 5/5 playback_done。PC扬声器耦合偶发听不清，未完成真人说话20/20与外录可听验证 | artifacts/testing/20261218-mainline-r01/board_soak_fix4_20r.jsonl;artifacts/testing/20261218-mainline-r01/board_soak_fix4_20r.log;artifacts/testing/20261218-mainline-r01/board_soak_fix4_5r.jsonl;artifacts/testing/20261218-mainline-r01/board_soak_fix4_5r.log;artifacts/testing/20261218-mainline-r01/serial_soak_capture.json;artifacts/testing/20261218-mainline-r01/serial_soak_capture.log;artifacts/testing/20261218-mainline-r01/serial_soak_capture_fix4.log;artifacts/testing/20261218-mainline-r01/serial_talk_probe.log |

## 6. 证据文件索引

- `asr_bench.json`（27999 B）
- `asr_bench.py`（3069 B）
- `asr_bench_stderr.log`（121098 B）
- `asr_bench_stdout.log`（4734 B）
- `asr_check_env.json`（2914 B）
- `asr_cli_cold.json`（438 B）
- `asr_cli_cold_1.log`（12764 B）
- `asr_cli_cold_2.log`（12764 B）
- `asr_cli_cold_3.log`（12764 B）
- `asr_cli_cold_4.log`（12764 B）
- `asr_cli_cold_5.log`（12764 B）
- `asr_duration_boundary.err`（5954 B）
- `asr_duration_boundary.json`（1066 B）
- `asr_duration_boundary.log`（1552 B）
- `asr_duration_boundary.py`（2075 B）
- `asr_edge_cases.err`（10626 B）
- `asr_edge_cases.json`（3186 B）
- `asr_edge_cases.log`（5142 B）
- `asr_edge_cases.py`（3548 B）
- `asr_edge_cases_after_fix.err`（10626 B）
- `asr_edge_cases_after_fix.log`（5132 B）
- `asr_edge_cases_final.err`（10626 B）
- `asr_edge_cases_final.log`（5132 B）
- `asr_single_sample.json`（12804 B）
- `asr_weights_sha256.json`（2590 B）
- `backup_dialogue.db`（20480 B）
- `backup_memory.db`（32768 B）
- `baseline.json`（5519 B）
- `board_probe.json`（3651 B）
- `board_probe.log`（517048 B）
- `board_probe.py`（2838 B）
- `board_soak.err`（0 B）
- `board_soak.jsonl`（654 B）
- `board_soak.log`（1912 B）
- `board_soak_fix1_r1.jsonl`（298 B）
- `board_soak_fix1_r1.log`（1472 B）
- `board_soak_fix1_r1_summary.json`（648 B）
- `board_soak_fix1_silence3000_r1.jsonl`（218 B）
- `board_soak_fix1_silence3000_r1.log`（1584 B）
- `board_soak_fix1_silence3000_r1_summary.json`（764 B）
- `board_soak_fix2_5r.jsonl`（2003 B）
- `board_soak_fix2_5r.log`（2368 B）
- `board_soak_fix2_5r_summary.json`（665 B）
- `board_soak_fix2_default_r1.jsonl`（244 B）
- `board_soak_fix2_default_r1.log`（1568 B）
- `board_soak_fix2_default_r1_summary.json`（764 B）
- `board_soak_fix2_default_r2.jsonl`（548 B）
- `board_soak_fix2_default_r2.log`（1532 B）
- `board_soak_fix2_default_r2_summary.json`（611 B）
- `board_soak_fix2_r1.jsonl`（218 B）
- `board_soak_fix2_r1.log`（1536 B）
- `board_soak_fix2_r1_summary.json`（764 B）
- `board_soak_fix2_silence3000_r1.jsonl`（607 B）
- `board_soak_fix2_silence3000_r1.log`（1548 B）
- `board_soak_fix2_silence3000_r1_summary.json`（611 B）
- `board_soak_fix4_20r.jsonl`（8639 B）
- `board_soak_fix4_20r.log`（4906 B）
- `board_soak_fix4_20r_summary.json`（788 B）
- `board_soak_fix4_5r.jsonl`（2850 B）
- `board_soak_fix4_5r.log`（2230 B）
- `board_soak_fix4_5r_summary.json`（600 B）
- `board_soak_retry2.jsonl`（218 B）
- `board_soak_retry2.log`（1446 B）
- `board_soak_retry2_summary.json`（672 B）
- `board_soak_silence.jsonl`（218 B）
- `board_soak_silence.log`（1536 B）
- `board_soak_silence_summary.json`（764 B）
- `board_soak_summary.json`（779 B）
- `build_fix1.log`（39394 B）
- `build_fix2.log`（541904 B）
- `build_fix3_mono.log`（6742 B）
- `build_fix4_rto.log`（6742 B）
- `build_zjy13_slim.log`（24372 B）
- `collect_baseline.py`（3281 B）
- `db_backup_check.json`（1549 B）
- `db_backup_check.py`（2187 B）
- `firmware_identity.json`（825 B）
- `firmware_identity_final.json`（885 B）
- `fix_summary.json`（3227 B）
- `flash_app_read.bin`（8979600 B）
- `flash_app_read_final.bin`（8979552 B）
- `flash_bootloader_read.bin`（22288 B）
- `flash_compare.py`（1334 B）
- `flash_fix1.log`（35934 B）
- `flash_fix2.log`（35934 B）
- `flash_fix3_mono.log`（35934 B）
- `flash_fix4_rto.log`（35934 B）
- `flash_id.log`（880 B）
- `flash_partition_read.bin`（3072 B）
- `flash_verify.json`（1633 B）
- `flash_verify_final.json`（678 B）
- `host04_disk.json`（544 B）
- `host04_disk.py`（2709 B）
- `image_info_ai_pet_badge.txt`（3058 B）
- `image_info_zjy13_voice.txt`（3050 B）
- `llm_smoke.err`（1212 B）
- `llm_smoke.log`（1636 B）
- `llm_wrong_model.err`（2564 B）
- `llm_wrong_model.log`（864 B）
- `mem_store_flow.db`（32768 B）
- `mem_store_flow.json`（2525 B）
- `mem_store_flow.py`（2551 B）
- `memory_eval.json`（542 B）
- `memory_eval_stderr.log`（0 B）
- `memory_eval_stdout.log`（976 B）
- `probe_services.py`（605 B）
- `pytest_zjy13_final.log`（1828 B）
- `read_flash_app.log`（121734 B）
- `read_flash_app_final.log`（121734 B）
- `read_flash_bootloader.log`（1154 B）
- `read_flash_partition.log`（916 B）
- `run_manifest.json`（6947 B）
- `serial_soak_capture.json`（870 B）
- `serial_soak_capture.log`（308900 B）
- `serial_soak_capture.py`（4009 B）
- `serial_soak_capture_fix4.log`（1874 B）
- `serial_talk_probe.json`（3372 B）
- `serial_talk_probe.log`（71934 B）
- `serial_talk_probe.py`（2450 B）
- `serial_talk_probe_fix1.log`（6302 B）
- `serial_talk_probe_fix2.log`（15054 B）
- `server_slice.txt`（6283 B）
- `stream_sim.err`（2262 B）
- `stream_sim.json`（388 B）
- `stream_sim.log`（720 B）
- `stream_sim_2turns.json`（563 B）
- `stream_sim_2turns.log`（3652 B）
- `stream_sim_noise_after_fix.json`（386 B）
- `stream_sim_noise_after_fix.log`（2994 B）
- `stream_sim_noise_after_fix2.json`（367 B）
- `stream_sim_noise_after_fix2.log`（3148 B）
- `tts_10.wav`（122924 B）
- `tts_80.wav`（595244 B）
- `tts_80_exact_stream.json`（303 B）
- `tts_80_exact_stream.py`（2250 B）
- `tts_batch.json`（11660 B）
- `tts_batch.py`（9292 B）
- `tts_batch_stderr.log`（0 B）
- `tts_batch_stdout.log`（10274 B）
- `tts_boundary_check.txt`（422 B）
- `tts_concurrency_cancel.err`（0 B）
- `tts_concurrency_cancel.json`（4330 B）
- `tts_concurrency_cancel.log`（3496 B）
- `tts_concurrency_cancel.py`（4181 B）
- `tts_known.wav`（180524 B）
- `tts_known_asr_readback.err`（9866 B）
- `tts_known_asr_readback.json`（3242 B）
- `update_ledger.log`（4518 B）
- `update_ledger.py`（13523 B）
- `update_ledger_batch2.py`（6264 B）
- `update_ledger_batch3.py`（4785 B）
- `write_run_record.py`（10548 B）
- `ws_client_sim.log`（2846 B）
- `ws_fix4_server.log`（217652 B）
- `ws_fix_server.log`（25006 B）
- `ws_fix_server_default.log`（68262 B）
- `ws_fix_server_final.log`（88082 B）
- `ws_fix_server_silence3000.log`（78536 B）
- `ws_log_recovered_tail.txt`（1083992 B）
- `ws_log_tail.txt`（1242565 B）
