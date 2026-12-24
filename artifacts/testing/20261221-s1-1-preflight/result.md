# S1-1 真机语音验收准备记录

日期：2026-12-21  
设备：ESP32-S3 `ai-pet-badge`，串口 COM7  
服务：Windows 主机 `0.0.0.0:8765`

## 已完成的准备

- `/api/devices` 确认板子在线、空闲、心跳正常；服务端为 1 个活跃设备，最近错误数为 0。
- TTS `http://127.0.0.1:50000/health` 返回 `cosyvoice3` / CUDA 正常。
- 为避免 `auto` 模式静默回退，已在当前 WebSocket 服务进程启动环境显式设置 `STREAM_ASR=on`、`STREAM_ASR_MODEL=paraformer-zh-streaming`、`STREAM_ASR_DEVICE=cuda:0`。模型权重位于 `zjy13/_models/paraformer-zh-streaming/`。
- WebSocket 服务重启后，板子已自动重连并回到 idle；服务监听 `0.0.0.0:8765`。
- 扩展 `tools.board_soak`：S1-1 可保存串口原始日志，并在汇总中检查已知的上行发送 / 断线错误。命令使用 `--no-play`，不会播放电脑 WAV。

服务进程日志：`zjy13/logs/ws_service_s1-1_20261221_141910.log`（本地运行日志，不纳入 Git）。

## 真人语音 20 轮

状态：**尚未开始**。此测试必须由板子旁的操作者在每轮录音窗口内近场真人发声；文本工具无法代替真实麦克风输入。不要使用 PC 扬声器播放样例 WAV。

操作者在 `D:\xiangmudaima\zjy13` 下运行：

```powershell
.\.venv\Scripts\python.exe -m tools.board_soak `
  --rounds 20 --no-play --record-s 4 --gap 2 `
  --min-spoken-ratio 1.0 --require-close-rate 1.0 `
  --jsonl ..\artifacts\testing\20261221-s1-1-preflight\board_rounds.jsonl `
  --serial-log ..\artifacts\testing\20261221-s1-1-preflight\serial.log
```

> 注：`board_soak` 需要 `pyserial`（当前安装在 `.venv`，`.venv-asr` 未安装）；输出目录使用实际存在的 `20261221-s1-1-preflight`。

每当脚本提示“请现在近场说话”，在 4 秒窗口里对着板子说同一句短句，例如“今天下午三点我想喝一杯热茶”。脚本随后自动停止录音并等该轮回复播放完成。

## 通过口径

- 20/20 轮在 `logs/turns.jsonl` 有对应 `phase=end`，且 `reason=playback_done`。
- 20/20 轮都有非空且人工核对为有效的 ASR 文本；空串、乱码或与所说短句不符都不算通过。
- 串口日志非空，且没有 send error、上传失败或 Wi-Fi / WebSocket 断线记录。
- 结果文件为 `board_rounds.jsonl`、`board_rounds_summary.json` 和 `serial.log`。

当前没有新增对话轮次，以上仍是测试准备状态，不能据此把 S1-1 标为完成。
