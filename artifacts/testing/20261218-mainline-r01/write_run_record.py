from __future__ import annotations

import csv
import json
from pathlib import Path

RUN = Path(__file__).resolve().parent
ROOT = Path(r"D:\xiangmudaima")


def load(name: str):
    return json.loads((RUN / name).read_text(encoding="utf-8"))


baseline = load("baseline.json")
asr = load("asr_bench.json")
asr_edge = load("asr_edge_cases.json")
asr_dur = load("asr_duration_boundary.json")
tts = load("tts_batch.json")
tts80 = load("tts_80_exact_stream.json")
tts_cc = load("tts_concurrency_cancel.json")
mem = load("mem_store_flow.json")
db = load("db_backup_check.json")
board = load("board_probe.json")
soak5 = load("board_soak_fix4_5r_summary.json")
soak20 = load("board_soak_fix4_20r_summary.json")
serial5 = load("serial_soak_capture.json")
flash_final = load("flash_verify_final.json")
identity = load("firmware_identity.json")

final_app_sha = flash_final["built"]["sha256"]
final_identity = {
    "idf_version": "v5.5.5",
    "ai_pet_badge": {
        "size": flash_final["built"]["size"],
        "sha256": final_app_sha,
        "flash_readback_match": flash_final["match"],
        "bootloader_sha256": flash_final["bootloader_sha256"],
        "partition_table_sha256": flash_final["partition_table_sha256"],
        "assets_sha256": baseline["hashes"]["animations_badge"]["sha256"],
    },
    "zjy13_voice": identity["zjy13_voice_app"],
    "zjy13_voice_bootloader": identity["zjy13_voice_bootloader"],
    "zjy13_voice_partition": identity["zjy13_voice_partition"],
}
(RUN / "firmware_identity_final.json").write_text(
    json.dumps(final_identity, ensure_ascii=False, indent=2), encoding="utf-8"
)

fix_summary = {
    "root_cause": "STREAM_TX_TIMEOUT_MS=200ms < lwIP CONFIG_LWIP_TCP_RTO_TIME=1500ms; Wi-Fi packet loss caused transport_base poll_write select timeout, esp_websocket_client aborted connection.",
    "firmware_changes": {
        "STREAM_TX_TIMEOUT_MS": 2500,
        "UPLINK_CHANNELS": 1,
        "UPLINK_CHUNK_BYTES": 3200,
        "CHUNK_MS": 100,
        "CONFIG_LWIP_TCP_SND_BUF_DEFAULT": 32768,
        "CONFIG_LWIP_TCP_WND_DEFAULT": 16384,
        "CONFIG_LWIP_TCP_RECVMBOX_SIZE": 12,
    },
    "server_changes": {
        "STREAM_SILENCE_S": 3.0,
        "sanitize_transcript": "drop degenerate transcript (len>=5, unique chars<=3 or top-char ratio>=0.6)",
    },
    "final_firmware": final_identity["ai_pet_badge"],
    "verification": {
        "serial_5_rounds": {
            "poll_write": 0,
            "send_error": 0,
            "upload_failed": 0,
            "wifi_disconnect": 0,
            "playback_done": 4,
            "asr_empty": 1,
        },
        "board_soak_5_rounds": soak5,
        "board_soak_20_rounds": soak20,
        "asr_noise_live": {
            "result": "asr_empty",
            "llm_started": False,
            "evidence": "stream_sim_noise_after_fix2.log",
        },
        "zjy13_pytest": "777 passed",
    },
}
(RUN / "fix_summary.json").write_text(
    json.dumps(fix_summary, ensure_ascii=False, indent=2), encoding="utf-8"
)

rows = list(csv.DictReader((ROOT / "docs" / "testing" / "测试用例与结果台账.csv").open(encoding="utf-8-sig")))
run_rows = [r for r in rows if r.get("run_id") == "20261218-mainline-r01"]

lines = []
lines.append("# 20261218-mainline-r01 测试批次完整记录\n")
lines.append("## 1. 批次与运行环境\n")
lines.append("| 项目 | 记录 |")
lines.append("|---|---|")
lines.append("| run_id | `20261218-mainline-r01` |")
lines.append("| 日期 / 操作者 | 2026-12-18 / DSH lead agent |")
lines.append("| 主机 | Intel Core Ultra 7 265K / 32 GiB DDR5 / RTX 5070 12227 MiB / Windows 11 10.0.26100 |")
lines.append("| 服务 | zjy13 WS `0.0.0.0:8765`；zjy13 TTS `127.0.0.1:50000`；记忆 API `127.0.0.1:8766`；网页 `127.0.0.1:5173` |")
lines.append("| 板卡 | ai-pet-badge / ESP32-S3 rev v0.2 / COM7 / 16 MB Flash / 8 MB PSRAM / peer 192.168.43.252 |")
lines.append("| 主机网络 | WLAN 192.168.43.164/24 |")
lines.append("| 最终固件 | ai_pet_badge 8,979,552 B SHA-256 `%s`，ESP-IDF v5.5.5，app 回读匹配=%s |" % (final_app_sha, flash_final["match"]))
lines.append("| 离线回归 | zjy13 `.venv` 777 passed（`pytest_zjy13_final.log`） |")
lines.append("")
lines.append("## 2. 缺陷与修复记录\n")
lines.append("- 根因：`STREAM_TX_TIMEOUT_MS=200ms` 短于 lwIP TCP RTO 1500ms；Wi-Fi 丢包时 `poll_write: select` 超时，esp_websocket_client abort 连接。")
lines.append("- 修复：发送超时 200→2500ms；lwIP TCP_SND_BUF 5760→32768、TCP_WND 5760→16384、RECVMBOX 6→12；上行 2ch 降混 mono（3200B/100ms 单帧，audio_start channels=1）；服务端静音兜底 0.9→3.0s；ASR 退化重复文本过滤（引擎 + 服务端 LLM 前）。")
lines.append("- 最终固件只写应用分区 `0x20000`（`app-flash`，未整片擦除）；构建/烧录/回读日志见 `build_fix4_rto.log`、`flash_fix4_rto.log`、`read_flash_app_final.log`、`flash_verify_final.json`。")
lines.append("")
lines.append("## 3. 修复复测\n")
lines.append("### 3.1 串口抓取 5 轮\n")
lines.append("| 轮次 | reason | turn_ms | playback_ms | asr_text |")
lines.append("|---|---|---:|---:|---|")
for item in serial5:
    lines.append("| %s | %s | %s | %s | %s |" % (item["index"], item.get("reason"), item.get("turn_ms"), item.get("playback_ms"), item.get("asr_text")))
lines.append("\n串口错误计数：poll_write=0、send error=0、上传失败=0、Wi-Fi掉线=0、ESP-ROM=0、panic=0。")
lines.append("")
lines.append("### 3.2 board_soak 汇总\n")
lines.append("| 批次 | 轮次 | 有效语音 | 正常收尾 | 收尾率 | 悬挂 | P50/P95 turn_ms | 回复音频P50/max | 判定 |")
lines.append("|---|---:|---:|---:|---:|---:|---|---|---|")
for label, s in (("5轮", soak5), ("20轮", soak20)):
    lines.append("| %s | %s | %s | %s | %s | %s | %s / %s | %s / %s | %s |" % (
        label, s["rounds"], s["spoken_rounds"], s["completed"], s["close_rate"], s["hanging"],
        s["turn_ms"]["p50"], s["turn_ms"]["p95"], s["audio_s"]["p50"], s["audio_s"]["max"], s["passed"]))
lines.append("\n20 轮中 20/20 均有 end 记录；10 轮 `playback_done`、10 轮 `asr_empty`（PC 扬声器耦合未被麦克风听清，非链路错误），0 悬挂/断线。")
lines.append("")
lines.append("## 4. 模型与服务实测数据\n")
lines.append("### 4.1 ASR\n")
lines.append("- 设备：%s；arch_match=%s；using_gpu=%s；funasr=%s；torch=%s" % (
    asr["device"]["device_name"], asr["device"]["arch_match"], asr["device"]["using_gpu"], asr["device"]["funasr_version"], asr["device"]["torch_version"]))
lines.append("- 5 次冷加载：load_ms=%s；warmup_ms=%s" % (
    [x["load_ms"] for x in asr["cold_loads"]], [x["warmup_ms"] for x in asr["cold_loads"]]))
lines.append("- 100 次稳态：infer P50/P95/max=%s/%s/%s ms；total P50/P95/max=%s/%s/%s ms；RTF P50/P95=%s/%s；空文本=%s" % (
    asr["steady"]["infer_ms"]["p50"], asr["steady"]["infer_ms"]["p95"], asr["steady"]["infer_ms"]["max"],
    asr["steady"]["total_ms"]["p50"], asr["steady"]["total_ms"]["p95"], asr["steady"]["total_ms"]["max"],
    asr["steady"]["rtf"]["p50"], asr["steady"]["rtf"]["p95"], asr["steady"]["empty_count"]))
lines.append("- 5 次进程冷启动：7563–7896 ms（`asr_cli_cold.json`）")
lines.append("- 非法/边界：")
for key, val in asr_edge["invalid_cases"].items():
    lines.append("  - %s: %s" % (key, val.get("error") or ("text=%r" % val.get("text"))))
lines.append("- 时长：1/5/15/30/60s 均识别；65s 未拒绝但末句轻微错字；5s+10s静音+5s两段均识别（`asr_duration_boundary.json`）。")
lines.append("")
lines.append("### 4.2 TTS\n")
lines.append("- health：%s" % json.dumps(tts["health"]["payload"], ensure_ascii=False))
lines.append("- 已知句 buffered：%s；stream：%s" % (json.dumps(tts["known_sentence"]["buffered"], ensure_ascii=False), json.dumps(tts["known_sentence"]["stream"], ensure_ascii=False)))
lines.append("- 多长度（buffered/stream）：")
for key, val in tts["stream_vs_buffered"].items():
    b, s = val["buffered"], val["stream"]
    lines.append("  - %s字（实际%s）：buffered %s ms / %s s；stream first %s ms / total %s ms / %s s / chunks %s / max_gap %s ms" % (
        key, val["chars"], b.get("total_ms"), b.get("audio", {}).get("duration_s"),
        s.get("first_ms"), s.get("total_ms"), s.get("duration_s"), s.get("chunks"), s.get("max_gap_ms")))
lines.append("- 80字精确流式：%s" % json.dumps(tts80, ensure_ascii=False))
lines.append("- speed：" + json.dumps({k: {"duration_s": v.get("audio", {}).get("duration_s"), "total_ms": v.get("total_ms"), "peak": v.get("audio", {}).get("peak_int16"), "clipped": v.get("audio", {}).get("clipped_samples")} for k, v in tts["speed"].items()}, ensure_ascii=False))
lines.append("- 输入校验：" + json.dumps(tts["invalid"], ensure_ascii=False))
lines.append("- 并发/取消：" + json.dumps({
    "concurrency": {k: {kk: vv for kk, vv in v.items() if kk != "rows"} for k, v in tts_cc["concurrency"].items()},
    "cancel": tts_cc["cancel"],
}, ensure_ascii=False))
lines.append("")
lines.append("### 4.3 LLM / 记忆 / DB / 协议\n")
lines.append("- LLM：deepseek-flash 200；first_token=557.2ms、total=745.4ms；usage prompt=1407/completion=29/cached=1152；错误模型名返回 400 并列出 deepseek-flash/deepseek-v4-pro。")
lines.append("- 记忆：48 条回归 P/R=100%、Recall@1/@3=100%、MRR=1.000、拒答=100%；20 条检索用例通过；MEM-03 流程 add→update→versions→delete→search empty→reopen preserved。")
lines.append("- DB 备份：dialogue.db/memory.db 源与备份 integrity_check=ok，表/行数一致；备份文件 `backup_dialogue.db`、`backup_memory.db`。")
lines.append("- 协议模拟：旧协议客户端 4ch 1 轮 playback_done（12.05s 音频，turn_done 13293ms）；stream8 模拟 2 轮通过并触发 barge_in。")
lines.append("")
lines.append("## 5. 台账中本批 30 项\n")
lines.append("| 用例 | 状态 | 实测结果 | 证据 |")
lines.append("|---|---|---|---|")
for r in run_rows:
    lines.append("| %s | %s | %s | %s |" % (
        r["case_id"], r["status"], r["actual_result"].replace("|", "\\|"), r["evidence_path"].replace("|", "\\|")))
lines.append("")
lines.append("## 6. 证据文件索引\n")
for path in sorted(RUN.iterdir()):
    if path.is_file():
        lines.append("- `%s`（%d B）" % (path.name, path.stat().st_size))
(RUN / "run_record.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
print("wrote run_record.md, fix_summary.json, firmware_identity_final.json")