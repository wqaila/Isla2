from __future__ import annotations

import json
import sys
import time
from pathlib import Path

Z13 = Path(r"D:\xiangmudaima\zjy13")
RUN = Path(__file__).resolve().parent
sys.path.insert(0, str(Z13))

from server.dialogue.memory_store import MemoryCandidate, MemoryStore  # noqa: E402

db = RUN / "mem_store_flow.db"
for suffix in ("", "-wal", "-shm"):
    Path(str(db) + suffix).unlink(missing_ok=True)
store = MemoryStore(db)
device = "mem03-test-device"
out = {"started_at_local": time.strftime("%Y-%m-%d %H:%M:%S")}
cat = store.add(device, MemoryCandidate(layer="preference", content="用户喜欢猫", dedupe_key="preference:cat", source="mem03"))
out["add"] = cat.to_dict() if cat else None
dog = store.add(device, MemoryCandidate(layer="preference", content="用户喜欢狗", dedupe_key="preference:cat", source="mem03"))
out["update"] = dog.to_dict() if dog else None
out["versions_after_update"] = [
    {"old": v["old_content"], "new": v["new_content"], "reason": v["reason"]}
    for v in store.versions(cat.id)
]
out["search_dog_after_update"] = [r.to_dict() for r in store.search(device, "狗", limit=3)]
out["delete"] = store.delete(device, cat.id)
out["search_after_delete"] = [r.to_dict() for r in store.search(device, "狗", limit=3)]
out["list_after_delete"] = [r.to_dict() for r in store.list(device, limit=10)]
out["stats_after_delete"] = store.stats(device).to_dict()
out["versions_after_delete"] = [
    {"old": v["old_content"], "new": v["new_content"], "reason": v["reason"]}
    for v in store.versions(cat.id)
]
other = store.add("mem03-other-device", MemoryCandidate(layer="preference", content="用户喜欢狗", dedupe_key="preference:cat", source="mem03"))
out["other_device_id"] = other.id if other else None
out["other_device_search"] = [r.to_dict() for r in store.search("mem03-other-device", "狗", limit=3)]
out["device_search_isolated"] = [r.to_dict() for r in store.search(device, "狗", limit=3)]

# Reopen to verify persistence and version history survive process/store restart.
reopened = MemoryStore(db)
out["reopen_stats"] = reopened.stats(device).to_dict()
out["reopen_versions"] = [
    {"old": v["old_content"], "new": v["new_content"]}
    for v in reopened.versions(cat.id)
]
out["reopen_other_search"] = [r.to_dict() for r in reopened.search("mem03-other-device", "狗", limit=3)]
out["finished_at_local"] = time.strftime("%Y-%m-%d %H:%M:%S")
(RUN / "mem_store_flow.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(out, ensure_ascii=False, indent=2))