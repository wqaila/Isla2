from pathlib import Path

bin_path = Path(r"D:\xiangmudaima\yuanma\AI-Pet-Badge-main\firmware\ai_pet_badge\build\ai_pet_badge.bin")
blob = bin_path.read_bytes()
print("bin_size", len(blob))
markers = [
    "192.168.43.164",
    "8765",
    "v5.5.5",
    "5.5.5",
    "在听你说",
    "语音连接中",
    "RECORDING 状态 5s 无录音任务",
    "连接断开，已复位播放/录音挂起状态",
]
for marker in markers:
    raw = marker.encode("utf-8")
    print(f"{marker!r}: {'FOUND' if raw in blob else 'MISSING'} (count={blob.count(raw)})")
