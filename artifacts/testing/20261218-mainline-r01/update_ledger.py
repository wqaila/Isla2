from __future__ import annotations

import csv
import json
from pathlib import Path

LEDGER = Path(r"D:\xiangmudaima\docs\testing\测试用例与结果台账.csv")
RUN_ID = "20261218-mainline-r01"
EXECUTED = "2026-12-18"

updates = {
    "HOST-04": {
        "status": "BLOCKED",
        "actual_result": "临时文件32MiB顺序写703.12MB/s、顺序读2920.4MB/s（缓存热）；4KiB随机读200次P50 0.004ms/P95 0.007ms（文件缓存命中），SQLite COUNT P50 0.002ms；未做冷缓存/落盘对比，不能作为磁盘持续吞吐",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/host04_disk.json",
        "notes": "热缓存；冷/热对照与WSL /mnt/d未做",
    },
    "FW-01": {
        "status": "PASS",
        "actual_result": "两套工程均用ESP-IDF 5.5.5重新构建：ai_pet_badge 8979600B、zjy13_voice 974496B；板载app/bootloader/分区表回读SHA-256与ai_pet_badge构建产物完全一致；两套分区表分别核对（factory 0x20000/0x900000与0x10000/0x400000）",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/firmware_identity.json;artifacts/testing/20261218-mainline-r01/flash_verify.json;artifacts/testing/20261218-mainline-r01/image_info_ai_pet_badge.txt;artifacts/testing/20261218-mainline-r01/image_info_zjy13_voice.txt;artifacts/testing/20261218-mainline-r01/build_zjy13_slim.log;artifacts/testing/20261218-mainline-r01/build_final.log",
        "notes": "板上运行ai_pet_badge；zjy13_voice只构建与哈希，不混烧",
    },
    "HW-03": {
        "status": "PASS",
        "actual_result": "COM7闪存Manufacturer=0x20 Device=0x4018、16MB；回读app 8979600B、bootloader 22288B、分区表3072B，三者SHA-256均与构建产物一致；未整片擦除；animations.badge 6898270B已记录哈希",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/flash_id.log;artifacts/testing/20261218-mainline-r01/flash_verify.json;artifacts/testing/20261218-mainline-r01/baseline.json",
        "notes": "只校验使用区域，未读取全部16MB",
    },
    "HW-04": {
        "status": "BLOCKED",
        "actual_result": "空闲heap=6178499B；基准前min_heap=5758676B，10s动画基准后min_heap=5763632B；PSRAM_free=6119196→6118624B；未见分配失败/复位；未做PSRAM/内部RAM全区诊断与录音+播放压力循环",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/board_probe.json;artifacts/testing/20261218-mainline-r01/board_probe.log;artifacts/testing/20261218-mainline-r01/baseline.json",
        "notes": "水位快照不等于RAM诊断验收",
    },
    "HW-06": {
        "status": "BLOCKED",
        "actual_result": "屏幕360x360 RGB565；10.037s动画基准233帧=23.21FPS，HUD 35us/rotate 2us/compose 33029us/present 8485us；未测0/25/50/75/100%亮度、坏点、撕裂与DMA错误",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/board_probe.json;artifacts/testing/20261218-mainline-r01/board_probe.log;artifacts/testing/20261216-connected-r01/board_screen.png",
        "notes": "FPS为固件自报基准，非外录",
    },
    "HW-08": {
        "status": "BLOCKED",
        "actual_result": "单次读取IMU available=true、RTC time_valid=true；未做持续触摸/IMU/RTC/电量轮询与音频控制并发，总线错误率/重试未测",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/board_probe.json;artifacts/testing/20261218-mainline-r01/board_probe.log",
        "notes": "单次快照不满足持续读取要求",
    },
    "HW-16": {
        "status": "BLOCKED",
        "actual_result": "IMU SELF-TEST failures=0；calibrated=false，gyro_enabled=false、orientation_enabled=false；加速度读数正常；未做多姿态偏置/受控动作精度",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/board_probe.json",
        "notes": "软件自检不等于传感器精度验收",
    },
    "HW-17": {
        "status": "BLOCKED",
        "actual_result": "RTC time_valid=true，DASH返回2026-12-18 12:58:28与深圳天气；未做24h漂移、断网和重启恢复/NTP切换",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/board_probe.json;artifacts/testing/20261218-mainline-r01/board_probe.log",
        "notes": "",
    },
    "HW-18": {
        "status": "BLOCKED",
        "actual_result": "SD mounted/readable，total=2677604352B、free=97042432B、root_entries=27、error=ESP_OK；未做文件写入/校验/吞吐/异常卸载",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/board_probe.json",
        "notes": "",
    },
    "ASR-01": {
        "status": "PASS",
        "actual_result": "FunASR 1.4.16 + torch 2.8.0+cu128；RTX 5070 sm_120在arch_list中，arch_match=true、using_gpu=true；model.pt SHA-256=5bba782a...；5.547s样例稳态识别为“欢迎大家来体验达摩院推出的语音识别模型”",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/asr_check_env.json;artifacts/testing/20261218-mainline-r01/asr_bench.json;artifacts/testing/20261218-mainline-r01/asr_weights_sha256.json;artifacts/testing/20261218-mainline-r01/asr_single_sample.json",
        "notes": "只证明GPU与真实模型处理成立；CER/口音质量见ASR-03/04",
    },
    "ASR-02": {
        "status": "PASS",
        "actual_result": "5次模型冷加载1587-1818ms、warmup 46-493ms；5次独立进程冷启动（含加载/预热/单条识别）7563-7896ms；稳态100次同一样例infer P50 57.2/P95 67.0ms，total P50 62.5/P95 79.1ms，RTF 0.01；0空文本/超时",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/asr_bench.json;artifacts/testing/20261218-mainline-r01/asr_cli_cold.json;artifacts/testing/20261218-mainline-r01/asr_bench_stdout.log",
        "notes": "100条为同一5.547s样例重复，只用于稳态时延，不代表内容多样性",
    },
    "TTS-01": {
        "status": "PASS",
        "actual_result": "health 200：engine=cosyvoice3、model=Fun-CosyVoice3-0.5B-2512、sample_rate=24000、device=cuda、arch_match=true、voice=elysia、load_s=9.91/warmup_s=3.56；合成3.76s非空WAV；ASR回读“村长你好呀今天也元气满满呢”（1处近音替换，可懂）",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/tts_batch.json;artifacts/testing/20261218-mainline-r01/tts_known.wav;artifacts/testing/20261218-mainline-r01/tts_known_asr_readback.json;artifacts/testing/20261218-mainline-r01/baseline.json",
        "notes": "health无request_id字段；未用stub/正弦音",
    },
    "TTS-02": {
        "status": "BLOCKED",
        "actual_result": "health load_s=9.91、warmup_s=3.56；已多次真实合成，但未重启引擎做5次冷加载，也未做100请求持续集；不能把本次20+次请求当作100次稳态",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/tts_batch.json;artifacts/testing/20261218-mainline-r01/baseline.json",
        "notes": "",
    },
    "TTS-03": {
        "status": "PASS",
        "actual_result": "真实/synthesize与/synthesize_stream：10/30/65/80/150字均返回200；流式首包1750-2217ms，总耗时3.19-27.91s，块数4-34，最大块间隔1.16-2.26s；150字流式音频30.08s；未出现结束标记缺失/样本重复",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/tts_batch.json;artifacts/testing/20261218-mainline-r01/tts_80_exact_stream.json;artifacts/testing/20261218-mainline-r01/tts_boundary_check.txt;artifacts/testing/20261218-mainline-r01/tts_batch_stdout.log",
        "notes": "每个长度N=1；首包P95对当前样本等于观测值，不外推",
    },
    "TTS-04": {
        "status": "PASS",
        "actual_result": "tts_known.wav 24000Hz/16bit/1ch/3.760s/90240帧；峰值31672、RMS4443、削波0；与health/headers采样率一致；其他长度音频时长与文本正相关",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/tts_batch.json;artifacts/testing/20261218-mainline-r01/tts_known.wav;artifacts/testing/20261218-mainline-r01/tts_10.wav;artifacts/testing/20261218-mainline-r01/tts_80.wav",
        "notes": "",
    },
    "TTS-08": {
        "status": "BLOCKED",
        "actual_result": "speed 0.5/0.8/1.0/1.2/2.0时长6.64/4.20/3.60/2.80/1.86s，单调可解释，峰值17692-26074、削波0；zjy13路由无gain/pause参数，volume与停顿档未测",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/tts_batch.json",
        "notes": "只完成speed分支",
    },
    "TTS-14": {
        "status": "BLOCKED",
        "actual_result": "空白text→400；500字→200；501/2000字→422；未知voice→400；speed 0.4/2.1→422；校验后health仍200；模型未就绪/显存错误未注入",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/tts_batch.json;artifacts/testing/20261218-mainline-r01/tts_boundary_check.txt",
        "notes": "只完成输入校验分支",
    },
    "LLM-01": {
        "status": "PASS",
        "actual_result": "deepseek-flash在线最小请求200；回复36字非占位；usage prompt=1407/completion=29/cached=1152，attempts=1；first_token=557.2ms、total=745.4ms；错误模型名返回400并明确列出支持模型deepseek-flash/deepseek-v4-pro",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/llm_smoke.log;artifacts/testing/20261218-mainline-r01/llm_wrong_model.log;artifacts/testing/20261218-mainline-r01/llm_wrong_model.err",
        "notes": "仅1次成功请求；100/200次性能与费用见LLM-03/09",
    },
    "MEM-01": {
        "status": "BLOCKED",
        "actual_result": "现有48条（提取28/检索20）全部通过：P/R=100%、Recall@1/@3=100%、MRR=1.000、拒答=100%；未构建独立口语/否定/冲突集",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/memory_eval.json;artifacts/testing/20261218-mainline-r01/memory_eval_stdout.log;zjy13/eval/memory_cases.jsonl",
        "notes": "现有小回归不等于开放口语/长叙述",
    },
    "MEM-02": {
        "status": "PASS",
        "actual_result": "20条检索用例（含猫咪/猫同义词、上班/工作、片段、无关/拒答、多相关项）Recall@1=1.0、Recall@3=1.0、MRR=1.0、negative_accuracy=1.0；工具口径为“命中任一正确项”",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/memory_eval.json;zjy13/eval/memory_cases.jsonl",
        "notes": "不冒充完整集合召回率",
    },
    "DB-03": {
        "status": "BLOCKED",
        "actual_result": "用sqlite3 backup API把dialogue.db/memory.db备份到隔离目录；源与备份integrity_check=ok，表集合和行数一致（dialogue 2；memory llm_usage8/memories3/versions0）；未执行恢复替换后的服务查询/合成",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/db_backup_check.json;artifacts/testing/20261218-mainline-r01/backup_dialogue.db;artifacts/testing/20261218-mainline-r01/backup_memory.db",
        "notes": "只验证备份文件完整可查询，未替换线上DB",
    },
    "E2E-01": {
        "status": "FAIL",
        "actual_result": "5次真机TALK（4次有声PC回放、1次静音）均进入录音并产生start记录，0次产生end记录；串口在约322ms后报“Calling abort_connection due to send error”，板卡断线约10s后重连；同服务stream-sim对照通过，故障在板端上行链路或Wi-Fi",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/board_soak.jsonl;artifacts/testing/20261218-mainline-r01/board_soak.log;artifacts/testing/20261218-mainline-r01/board_soak_silence.jsonl;artifacts/testing/20261218-mainline-r01/board_soak_silence.log;artifacts/testing/20261218-mainline-r01/board_soak_retry2.jsonl;artifacts/testing/20261218-mainline-r01/board_soak_retry2.log;artifacts/testing/20261218-mainline-r01/serial_talk_probe.json;artifacts/testing/20261218-mainline-r01/serial_talk_probe.log;zjy13/logs/turns.jsonl;artifacts/testing/20261218-mainline-r01/stream_sim.json",
        "notes": "E2E-01验收20/20，当前0/20；不能判通过",
    },
    "NET-02": {
        "status": "BLOCKED",
        "actual_result": "空闲期间心跳正常（connected_s 100+s、last_heartbeat_s<20s）；但录音开始约0.3s即WebSocket send error并断线重连，30min/语音高负载稳定性未完成",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/serial_talk_probe.json;artifacts/testing/20261218-mainline-r01/board_soak.log",
        "notes": "",
    },
}

with LEDGER.open(encoding="utf-8-sig", newline="") as source:
    reader = csv.DictReader(source)
    fields = list(reader.fieldnames or [])
    rows = list(reader)

seen = set()
for row in rows:
    identifier = row.get("case_id", "")
    update = updates.get(identifier)
    if update:
        seen.add(identifier)
        row.update(update)
        row["owner"] = "DSH lead agent"
        row["run_id"] = RUN_ID
        row["executed_at"] = EXECUTED

missing = sorted(set(updates) - seen)
if missing:
    raise SystemExit(f"missing case ids in ledger: {missing}")

with LEDGER.open("w", encoding="utf-8-sig", newline="") as destination:
    writer = csv.DictWriter(destination, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)

from collections import Counter
counts = Counter(row["status"] for row in rows)
print("updated", len(seen), "cases")
print(dict(counts))
for row in rows:
    if row["case_id"] in updates:
        print(row["case_id"], row["status"], row["actual_result"][:80])