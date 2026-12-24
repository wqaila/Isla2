# zjy13 · 技术文档索引

本目录共 41 篇文档，按用途分类如下。项目总览见 [`../README.md`](../README.md)。

> 另有 1 篇不在本目录、但同属技术文档：[`../asr/README.md`](../asr/README.md)
> （本地 ASR 的环境、安装与命令行用法），列在文末「同项目其他文档」。
>
> **2026-12-21 最新状态**：流式 ASR 主机侧（S1-2）已验证通过；12-18 修复真机
> 录音期 WS send error 后，5 轮短测 5/5、20 轮均有 `end`（10 轮 ASR 为空）；
> S1-1 真人近场 20/20 验收、抢话真机时序与 30 分钟长跑仍待做。详见根
> [`docs/项目后续开发计划_修订版.md`](../../docs/项目后续开发计划_修订版.md) 0.4 节。
> `WORKLOG-2026-12-18.md` / `-offline.md` 为最新逐日记录；12-21 的验证产物在
> `artifacts/testing/20261221-s1-1-preflight/` 与 `20261221-s1-2-streaming/`。

## 🗓 工作记录

| 文档 | 内容 |
|---|---|
| [`WORKLOG-2026-12-18.md`](WORKLOG-2026-12-18.md) | **最新逐日记录（2026-12-18）**：录音期状态/动画稳定性 —— 断线回调不再短暂覆盖录音提示、录音时暂停整屏交换并单次重绘状态栏、语音状态读取加锁；构建地址固定 `192.168.43.164:8765`，ESP-IDF 5.5.5 重构后仅写应用分区烧录（不整片擦除） |
| [`WORKLOG-2026-12-18-offline.md`](WORKLOG-2026-12-18-offline.md) | 同日离线包 —— 烧录防呆（比对目标工程 `partitions.csv` 与板子 `0x8000` 分区表，混刷直接拒绝并打印双方偏移）、发布纪律与部署离线包（`zjy13/deploy/`）、默认关闭的安全与数据治理（一机一令牌 / 登录态 / 成本熔断 / 导出与彻底删除）；143 项新增用例全绿，未跑全量套件 |
| [`WORKLOG-2026-12-04.md`](WORKLOG-2026-12-04.md) | 流式音频上传 + 实时识别（v2）落地 —— 8 字节帧、边录边传、三层流水线、两块固件改造；含 7 个坑（分区表误烧与回滚、`session_start` 双任务、`turn_done` 误回 IDLE、2 通道 3200 上限矛盾）与未闭环项。技术方案本身见「协议与固件」区的 `STREAMING-UPGRADE.md` |
| [`WORKLOG-2026-11-25.md`](WORKLOG-2026-11-25.md) | 全面体检「卡在正在回应 + 无声音」—— 12 个缺陷。**真机串口抓到最终根因**：`set_fmt` 兜底把 I2S TX 关掉且不再使能。含静态审计边界的三条教训 |
| [`AUDIT-2026-11-25-stuck-response.md`](AUDIT-2026-11-25-stuck-response.md) | 同日审计报告：11 个缺陷的逐条证据、完整因果链与修复方案（静态部分） |
| [`WORKLOG-2026-11-23.md`](WORKLOG-2026-11-23.md) | 稳定性攻坚 —— 7 个缺陷（TTS 分块超限、播放卡顿、声音变尖、任务栈溢出、心跳饿死、WiFi 重连风暴、填充音空档），含两次误判复盘 |
| [`WORKLOG-2026-11-12.md`](WORKLOG-2026-11-12.md) | 延迟优化（流式 TTS，首块 5106→1685ms）+ 音量 60→85 + 固件烧录 |
| [`SUMMARY-2026-11-09.md`](SUMMARY-2026-11-09.md) | **总览**：今日 12 项修复的成果、不足与遗留，含后续优先级建议 |
| [`WORKLOG-2026-11-09.md`](WORKLOG-2026-11-09.md) | 盘查后修复 12 个问题（多轮上下文、播放看门狗、2ch 降混、wetext 文本前端、依赖与配置模板、心跳与连接上限、语速生效、一键启动）+ CI |
| [`WORKLOG-2026-11-04.md`](WORKLOG-2026-11-04.md) | 无线直连改造、语音链路稳定性、24kHz 音质修复；含 7 个 Bug 与 7 条弯路 |
| [`WORKLOG-2026-11-02.md`](WORKLOG-2026-11-02.md) | 仓库同步、固件崩溃与分片缺陷修复、字库缺字、音量与长按交互 |
| [`development-log.md`](development-log.md) | 开发全记录（模块清单、关键决策、已知问题）。正文截至 2026-10-28，已追加「后续进展」章节 |
| [`PROJECT-SUMMARY.md`](PROJECT-SUMMARY.md) | 完成情况总览、踩坑与修复、当前阻塞。正文截至 2026-10-29，第六/七/十节已按现状改写 |

> 两份文档正文为历史记录，已在文首标注 2026-12-21 时效说明（当前测试数 925/935 与最新进展见 `README.md`）；
> 10-30 之后的逐日细节仍以各份 `WORKLOG` 为准。

## 🐞 故障与审查

| 文档 | 内容 |
|---|---|
| [`FILLER_DOUBLE_SOUND_FIX.md`](FILLER_DOUBLE_SOUND_FIX.md) | 2026-11-19：填充音连发缺陷（板子连响两声语气词）根因与修复 |
| [`PLAN-filler-audio.md`](PLAN-filler-audio.md) | 方案：填充音降低感知延迟 —— **已实施并验证**（2026-11-12，松手到有声音 2.3s → 3ms；11-19 修复连发缺陷） |
| [`BOARD-DEFECTS-2026-11-12.md`](BOARD-DEFECTS-2026-11-12.md) | 板子与固件缺陷排查（无打断/无唤醒词/无 OTA；**打断已由 12-04 流式抢话补上**，唤醒词与 OTA 仍缺） |
| [`FAULT-blackout-and-playback.md`](FAULT-blackout-and-playback.md) | 故障报告：黑屏与播放中断。**5.0 节记录已证实的三个真实根因** |
| [`character-review.md`](character-review.md) | 角色卡审查：已修复 3 个缺陷 + 6 个待决策设计缺陷 |
| [`board-firmware-audit.md`](board-firmware-audit.md) | 板子与现有固件的不足审查 |
| [`firmware-flash-audit-plan.md`](firmware-flash-audit-plan.md) | 烧录前检查方案与问题清单（烧录已完成的记录见 8 节） |

## 🔌 协议与固件

| 文档 | 内容 |
|---|---|
| [`STREAMING-UPGRADE.md`](STREAMING-UPGRADE.md) | **2026-12-21 更新**：流式音频上传 + 实时识别（v2）—— 8 字节包头协议、端侧 100ms 小包、服务端三层流水线（仲裁/会话/后端）、乱序重排、静音兜底、抢话打断、降级策略与验证方法 |
| [`protocol.md`](protocol.md) | WebSocket 通信协议（消息类型、时序、状态机、错误码） |
| [`firmware.md`](firmware.md) | 固件说明（职责边界、数据流、两套串口命令、编译烧录） |
| [`hardware-verification.md`](hardware-verification.md) | 1.85B 硬件资料核实（音频引脚、I2S 格式、4 声道采集） |
| [`esp32-board-report.md`](esp32-board-report.md) | 板子状况报告与固件备份 |

## ✅ 分阶段验收

| 文档 | 内容 |
|---|---|
| [`MEMORY_EVAL.md`](MEMORY_EVAL.md) | 2026-11-30：记忆质量评测集 —— 提取 P/R、检索 Recall@1/@3、MRR、拒答准确率；48 条用例与 CI 阈值 |
| [`TTS_ENGINES.md`](TTS_ENGINES.md) | 2026-11-30：语音引擎（zjy13 :50000 + zjy14 :50001）在 Web 中统一管理 —— 状态/试听/错误语义/边界 |
| [`MEMORY.md`](MEMORY.md) | **2026-12-18 补治理**：长期记忆与 Token 成本 —— 五层对照、规则提取、去重/冲突/版本、注入与预算、CLI 与边界 |
| [`SOAK_BASELINE.md`](SOAK_BASELINE.md) | **2026-12-21 补 S1-1**：连续多轮基线（soak）——「一轮到底」的可判定验收：命令、阈值、`turns.jsonl` 字段与真机首跑 SOP |
| [`asr-plan.md`](asr-plan.md) | 阶段一：本地 ASR 方案 |
| [`asr-report.md`](asr-report.md) | 阶段一：本地 ASR 验收（RTF 0.009） |
| [`stage3-dialogue-loop.md`](stage3-dialogue-loop.md) | 阶段三：终端语音对话闭环 |
| [`tts-report.md`](tts-report.md) | 本地 TTS 验收报告（CosyVoice 3.0） |
| [`tts-performance.md`](tts-performance.md) | CosyVoice3 性能优化实测（含 `token_hop_len` 污染 Bug） |
| [`model-selection.md`](model-selection.md) | DeepSeek 模型选型报告 |

## 🎨 音色与环境

| 文档 | 内容 |
|---|---|
| [`voice-elysia.md`](voice-elysia.md) | 角色音色克隆：素材筛选、`<|endofprompt|>` 前缀坑 |
| [`v2-direction.md`](v2-direction.md) | V2 方案转向分析（本地 TTS 版） |
| [`wsl2-cosyvoice-guide.md`](wsl2-cosyvoice-guide.md) | WSL2 验证与 CosyVoice 部署指南 |
| [`wsl2-gpu-verified.md`](wsl2-gpu-verified.md) | WSL2 GPU 验证结果与网络配置 |

## 📖 操作指南

| 文档 | 内容 |
|---|---|
| [`demo-guide.md`](demo-guide.md) | 演示指南：**方式零 = 板子语音对话（主力）**，另有网页/终端/报告三种纯软件方式 |

## 🔗 同项目其他文档（不在本目录）

| 文档 | 内容 |
|---|---|
| [`../asr/README.md`](../asr/README.md) | 本地 ASR 环境要求（cu128 torch）、安装、命令行用法、输出字段与故障排查 |
| [`../README.md`](../README.md) | 项目总览：架构、实测数据、配置依据、未验证项与下一步 |
