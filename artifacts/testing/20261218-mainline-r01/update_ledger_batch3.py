from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path

LEDGER = Path(r"D:\xiangmudaima\docs\testing\测试用例与结果台账.csv")
RUN_ID = "20261218-mainline-r01"
EXECUTED = "2026-12-18"

updates = {
    "FW-01": {
        "status": "PASS",
        "actual_result": "两套工程均用ESP-IDF 5.5.5构建：最终ai_pet_badge 8979552B（SHA-256 feb0fac63b832152e7b5847a8e04e513fbeaafeff04e7f2b4ad450da2d8957a1），zjy13_voice 974496B；最终固件app仅写0x20000后回读SHA-256与构建产物一致，bootloader/分区表哈希同前一致；两套分区表分别核对",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/firmware_identity.json;artifacts/testing/20261218-mainline-r01/flash_verify.json;artifacts/testing/20261218-mainline-r01/flash_verify_final.json;artifacts/testing/20261218-mainline-r01/flash_fix4_rto.log;artifacts/testing/20261218-mainline-r01/build_fix4_rto.log;artifacts/testing/20261218-mainline-r01/image_info_ai_pet_badge.txt;artifacts/testing/20261218-mainline-r01/image_info_zjy13_voice.txt",
        "notes": "最终板上镜像哈希=构建哈希；zjy13_voice未烧录",
    },
    "HW-03": {
        "status": "PASS",
        "actual_result": "COM7 Flash Manufacturer=0x20 Device=0x4018、16MB；最终app 8979552B回读SHA-256与构建产物一致（feb0fac...），bootloader 22288B/分区表3072B此前回读哈希一致且本次未改写；未整片擦除；animations.badge 6898270B已记录",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/flash_id.log;artifacts/testing/20261218-mainline-r01/flash_verify.json;artifacts/testing/20261218-mainline-r01/flash_verify_final.json;artifacts/testing/20261218-mainline-r01/read_flash_app_final.log;artifacts/testing/20261218-mainline-r01/baseline.json",
        "notes": "只校验使用区域，未读取全部16MB",
    },
    "ASR-07": {
        "status": "PASS",
        "actual_result": "空0s/0.1s/1s静音被明确拒绝，损坏WAV报EOFError，440Hz纯音返回空；1s纯噪声原输出“对对对对对/嗯的好的的好的”，新增sanitize_transcript过滤后引擎返回空，live stream_sim噪声轮收到asr_empty错误且turn_done=asr_empty，无LLM/TTS调用",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/asr_edge_cases.json;artifacts/testing/20261218-mainline-r01/asr_edge_cases_final.log;artifacts/testing/20261218-mainline-r01/stream_sim_noise_after_fix2.log;artifacts/testing/20261218-mainline-r01/stream_sim_noise_after_fix2.json;artifacts/testing/20261218-mainline-r01/asr_edge_wavs",
        "notes": "退化重复文本拦截在引擎与服务端进入LLM前各一道",
    },
    "E2E-01": {
        "status": "BLOCKED",
        "actual_result": "根因已修：发送超时200→2500ms跨过lwIP TCP RTO 1500ms、TCP发送缓冲5760→32768、上行降混单声道3200B/100ms单帧、服务端静音兜底900ms→3.0s。20轮真机TALK全部产生end记录（10 playback_done、10 asr_empty，0悬挂/断线）；5轮串口抓取poll_write/send error/上传失败/Wi-Fi掉线均为0；5轮board_soak 5/5 playback_done。PC扬声器耦合偶发听不清，未完成真人说话20/20与外录可听验证",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/board_soak_fix4_20r.jsonl;artifacts/testing/20261218-mainline-r01/board_soak_fix4_20r.log;artifacts/testing/20261218-mainline-r01/board_soak_fix4_5r.jsonl;artifacts/testing/20261218-mainline-r01/board_soak_fix4_5r.log;artifacts/testing/20261218-mainline-r01/serial_soak_capture.json;artifacts/testing/20261218-mainline-r01/serial_soak_capture.log;artifacts/testing/20261218-mainline-r01/serial_soak_capture_fix4.log;artifacts/testing/20261218-mainline-r01/serial_talk_probe.log",
        "notes": "传输缺陷修复已验证；待真人语音+外部声学验证后可按20/20判PASS",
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
    raise SystemExit(f"missing case ids: {missing}")
with LEDGER.open("w", encoding="utf-8-sig", newline="") as dest:
    writer = csv.DictWriter(dest, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)
print("updated", len(seen), dict(Counter(r["status"] for r in rows)))
for row in rows:
    if row["case_id"] in updates:
        print(row["case_id"], row["status"])