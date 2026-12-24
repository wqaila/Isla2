# S1-2 流式 ASR 主机验证记录

日期：2026-12-21  
环境：Windows 11、Python 3.11.9、FunASR 1.4.16、PyTorch 2.8.0+cu128、RTX 5070 / CUDA `cuda:0`

## 模型

- ModelScope ID：`iic/speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8404-online`
- 下载工具：`python tools/fetch_model.py <model_id> --dest _models/paraformer-zh-streaming`
- 服务端解析路径：`zjy13/_models/paraformer-zh-streaming/`，与 `STREAM_ASR_MODEL` 默认值 `paraformer-zh-streaming` 匹配。
- 文件：11 个，合计 889,360,655 bytes；`model.pt` 为 880,716,041 bytes。
- `model.pt` SHA-256：`4fdfb48ed4471777c9a511e96a2acae17f77cac9d709cc756634622769192a64`
- FunASR 加载日志：`Loading ckpt ... status: <All keys matched successfully>`。
- 原 `_models/hub/iic/...-online/` 目录只有 92 字节 `.mdl` 指针文件，不含模型配置或权重。实际模型已放入独立的服务端默认目录。

模型目录位于 `.gitignore` 管理的 `_models/`，不纳入 Git；需要在其他机器复现时运行上述下载命令。

## 强制流式 WebSocket smoke

使用 `STREAM_ASR=on` 对本地真实 WebSocket 服务端运行 `tools.stream_sim`，输入 `tests/audio/asr_example.wav`（5.547 秒、16 kHz 单声道），服务端调用真实 GPU 模型，LLM/TTS 使用项目现有测试替身。

- 服务端选择后端：`funasr-streaming`。
- 收到 7 条非空 `asr_partial`，识别文本逐步扩展。
- 最终 `asr_final`：`欢迎大家来体验达摩院推出的语音识别模型`，与样例文本一致。
- 该次预热后的 smoke 首字 partial 约在 `session_start` 后 1.95 秒出现；因此尚未达到 Sprint 1 的首字 ≤800ms 验收值。
- 这是服务端 + 协议模拟器验证，不代表板上屏幕效果或真人真机通过。

机器可读报告：`artifacts/testing/20261221-s1-2-streaming/smoke.json`。原始运行报告另存于 `zjy13/logs/stream_s1_2_smoke_warm_20261221.json`（运行日志目录受忽略规则管理）。

## 修正的问题

真实模型接入揭示两个已有数据通路问题，已在 `server/ws/stream.py` 修复：

1. `StreamPCMNormalizer` 输出归一化 float32，后端却按 PCM16 解析；现在在后端边界量化为 little-endian PCM16。
2. 静音计时以前在消费者处理音频时才更新。模型首次加载 / 推理慢于收包时，会把队列积压时间误作静音并提前收尾；现在按包到达更新时间，且处理期间或队列有音频时不触发静音收尾。

## 验证

```text
.venv-asr\Scripts\python.exe -m pytest tests/test_stream_session.py tests/test_stream_e2e.py tests/test_stream_sim_integration.py -q
54 passed in 3.85s
```

其中新增覆盖：float32 归一化结果回传为 PCM16，以及慢后端处理时不因队列积压误触发静音收尾。

## 后续体验与整机验收

- 板上收到 partial 后逐字显示、首 partial 延迟 ≤800ms：转为 P2 体验优化，不阻塞 S1-2 或 Sprint 1。
- 真机近场真人语音与 S1-1 20 轮验收：需板子旁操作者逐轮真人发声，不能由样例 WAV 或模拟器替代。
