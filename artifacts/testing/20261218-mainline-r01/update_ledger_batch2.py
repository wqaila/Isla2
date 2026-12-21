from __future__ import annotations

import csv
from pathlib import Path

LEDGER = Path(r"D:\xiangmudaima\docs\testing\测试用例与结果台账.csv")
RUN_ID = "20261218-mainline-r01"
EXECUTED = "2026-12-18"

updates = {
    "ASR-07": {
        "status": "FAIL",
        "actual_result": "空0s/0.1s/1s静音被ASR明确拒绝（过短或几乎静音）；损坏WAV报EOFError；440Hz纯音返回空文本；但1s纯噪声被识别为“对对对对对”（5字幻觉）；本项只测ASR引擎，未接LLM验证是否触发虚假对话",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/asr_edge_cases.json;artifacts/testing/20261218-mainline-r01/asr_edge_cases.log;artifacts/testing/20261218-mainline-r01/asr_edge_wavs",
        "notes": "纯噪声幻觉与LLM门槛未过，判FAIL",
    },
    "ASR-08": {
        "status": "BLOCKED",
        "actual_result": "1/5/15/30/60s连续样例均完整识别（infer 53.9-100.3ms）；5s语音+10s静音+5s语音的长停顿两段均识别；65s引擎未拒绝并完成推理但末句出现轻微错字；未测服务端/固件超上限拒绝路径",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/asr_edge_cases.json;artifacts/testing/20261218-mainline-r01/asr_duration_boundary.json;artifacts/testing/20261218-mainline-r01/asr_edge_wavs",
        "notes": "只测ASR引擎；服务端/固件超限拒绝未做",
    },
    "TTS-12": {
        "status": "BLOCKED",
        "actual_result": "对zjy13 TTS HTTP发1/2/4/8并发短句：全部200（1/2/4/8成功），总墙钟2.35/4.76/8.24/17.71s，中位请求耗时2.35/4.76/5.26/17.70s，呈串行排队；服务无活动槽1/2配置项、无队列计数/拒绝明细，不能证明槽位容量与上限可解释",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/tts_concurrency_cancel.json;artifacts/testing/20261218-mainline-r01/tts_concurrency_cancel.log",
        "notes": "只完成1/2/4/8 HTTP并发观测，active slot=1/2独立批次未做",
    },
    "TTS-13": {
        "status": "PASS",
        "actual_result": "流式合成120字，首块约1812.4ms到达后立即关闭HTTP连接；1.5s后health 200（模型就绪），随后新合成请求200、46124字节、2.34s完成；未见僵尸请求长期占位",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/tts_concurrency_cancel.json;artifacts/testing/20261218-mainline-r01/tts_concurrency_cancel.log",
        "notes": "只测流式中客户端断开分支；排队/显式取消接口未测",
    },
    "MEM-03": {
        "status": "PASS",
        "actual_result": "隔离MemoryStore：写偏好“用户喜欢猫”→同dedupe_key改“用户喜欢狗”（同一id，版本记录old/new）→检索“狗”命中→软删除返回true→检索/列表为空→版本仍可追溯；重开存储后删除状态与版本保留",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/mem_store_flow.json;artifacts/testing/20261218-mainline-r01/mem_store_flow.db",
        "notes": "隔离库验证，未接真实多轮对话",
    },
    "MEM-04": {
        "status": "BLOCKED",
        "actual_result": "隔离MemoryStore重开后删除状态/版本保留；另一device_key写入同dedupe_key得到独立id，原设备检索隔离为空；未覆盖真实WS重连、服务重启、多轮问答和不同角色卡",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/mem_store_flow.json;artifacts/testing/20261218-mainline-r01/mem_store_flow.db",
        "notes": "只验证存储层持久化与设备隔离",
    },
    "PRO-08": {
        "status": "BLOCKED",
        "actual_result": "新服务下：旧协议客户端模拟（4通道、12字节帧）1轮播放完成，下行12.05s音频，turn_done 13293ms；stream8模拟器2轮通过并触发第1轮turn_cancelled(barge_in)；未刷旧固件到真实板卡、未起旧服务端验证反向兼容",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/ws_client_sim.log;artifacts/testing/20261218-mainline-r01/stream_sim_2turns.json;artifacts/testing/20261218-mainline-r01/stream_sim_2turns.log",
        "notes": "模拟器级兼容通过，真实旧固件/旧服务端未测",
    },
    "E2E-01": {
        "status": "FAIL",
        "actual_result": "5次真机TALK（4次有声PC回放、1次静音）均只产生start、0次end；串口在发送2帧后约200ms出现transport_base poll_write select超时→esp_transport_write返回0→websocket_client abort_connection(send error)，约10s后重连；stream-sim同服务通过",
        "evidence_path": "artifacts/testing/20261218-mainline-r01/board_soak.jsonl;artifacts/testing/20261218-mainline-r01/board_soak.log;artifacts/testing/20261218-mainline-r01/board_soak_silence.jsonl;artifacts/testing/20261218-mainline-r01/board_soak_silence.log;artifacts/testing/20261218-mainline-r01/board_soak_retry2.jsonl;artifacts/testing/20261218-mainline-r01/board_soak_retry2.log;artifacts/testing/20261218-mainline-r01/serial_talk_probe.json;artifacts/testing/20261218-mainline-r01/serial_talk_probe.log;zjy13/logs/turns.jsonl;artifacts/testing/20261218-mainline-r01/stream_sim.json",
        "notes": "根因证据：serial_talk_probe.log 第130-136行 poll_write select超时（STREAM_TX_TIMEOUT_MS=200ms）；0/20完整轮",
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
with LEDGER.open("w", encoding="utf-8-sig", newline="") as destination:
    writer = csv.DictWriter(destination, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)

from collections import Counter
print("updated", len(seen), dict(Counter(row["status"] for row in rows)))
for row in rows:
    if row["case_id"] in updates:
        print(row["case_id"], row["status"])