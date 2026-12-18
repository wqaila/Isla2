"""部署离线包的测试：备份 / 恢复演练 / 暴露面 / 探活 / systemd 模板。

这些测试全部在临时目录与假数据上跑：**不碰线上库、不起服务、不打真实端口**。
部署包本身还没在 Linux 服务器上实跑过，所以这里锁的是"脚本逻辑正确"与
"模板里该有的约束没被删掉"，不是"部署已验收"。
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
import time
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEPLOY = PROJECT_ROOT / "deploy"
SCRIPTS = DEPLOY / "scripts"

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import backup_dbs  # noqa: E402
import check_exposure  # noqa: E402
import health_check  # noqa: E402
import restore_drill  # noqa: E402


def _make_db(path: Path, rows: int = 3) -> Path:
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE memories (id INTEGER PRIMARY KEY, text TEXT)")
        conn.executemany(
            "INSERT INTO memories (text) VALUES (?)", [(f"记忆{i}",) for i in range(rows)]
        )
        conn.commit()
    finally:
        conn.close()
    return path


# ----------------------------------------------------------------------
# 备份
# ----------------------------------------------------------------------


def test_backup_then_drill_roundtrip(tmp_path: Path) -> None:
    src = _make_db(tmp_path / "memory.db", rows=5)
    dest = tmp_path / "backup"

    rc = backup_dbs.main(["--db", str(src), "--dest", str(dest)])
    assert rc == 0

    manifest = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
    entry = manifest["entries"][0]
    assert entry["status"] == "ok"
    assert entry["integrity_ok"] is True
    assert entry["tables"]["memories"] == 5
    assert Path(entry["backup"]).is_file()

    assert restore_drill.main(["--backup-dir", str(dest)]) == 0


def test_backup_records_missing_db_without_failing(tmp_path: Path) -> None:
    dest = tmp_path / "backup"
    rc = backup_dbs.main(["--db", str(tmp_path / "不存在.db"), "--dest", str(dest)])
    assert rc == 0
    manifest = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["entries"][0]["status"] == "missing"


def test_backup_failure_returns_nonzero(tmp_path: Path) -> None:
    """源文件存在但不是 SQLite 库：必须记为失败并让退出码非 0。"""
    bad = tmp_path / "not_a_db.db"
    bad.write_bytes("这不是 SQLite 文件".encode("utf-8") * 8)
    rc = backup_dbs.main(["--db", str(bad), "--dest", str(tmp_path / "backup")])
    assert rc == 1
    manifest = json.loads((tmp_path / "backup" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["entries"][0]["status"] == "failed"


def test_backup_does_not_modify_source(tmp_path: Path) -> None:
    src = _make_db(tmp_path / "dialogue.db", rows=2)
    before = backup_dbs.sha256_of(src)
    backup_dbs.main(["--db", str(src), "--dest", str(tmp_path / "backup")])
    assert backup_dbs.sha256_of(src) == before


def test_prune_removes_expired_backups(tmp_path: Path) -> None:
    old = tmp_path / "memory-20200101-000000.db"
    old.write_bytes(b"x")
    import os

    os.utime(old, (time.time() - 30 * 86400, time.time() - 30 * 86400))
    fresh = _make_db(tmp_path / "memory-20990101-000000.db")

    removed = backup_dbs.prune(tmp_path, keep_days=14)
    assert removed == [old.name]
    assert fresh.is_file()


def test_drill_detects_corrupted_backup(tmp_path: Path) -> None:
    src = _make_db(tmp_path / "memory.db", rows=4)
    dest = tmp_path / "backup"
    backup_dbs.main(["--db", str(src), "--dest", str(dest)])

    manifest_path = dest / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    backup_path = Path(manifest["entries"][0]["backup"])
    data = bytearray(backup_path.read_bytes())
    data[-1] ^= 0xFF
    backup_path.write_bytes(bytes(data))

    assert restore_drill.main(["--backup-dir", str(dest)]) == 1


def test_drill_detects_row_count_drift(tmp_path: Path) -> None:
    src = _make_db(tmp_path / "memory.db", rows=4)
    dest = tmp_path / "backup"
    backup_dbs.main(["--db", str(src), "--dest", str(dest)])

    manifest_path = dest / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["entries"][0]["tables"]["memories"] = 99
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    assert restore_drill.main(["--backup-dir", str(dest)]) == 1


def test_drill_without_manifest_returns_two(tmp_path: Path) -> None:
    assert restore_drill.main(["--backup-dir", str(tmp_path)]) == 2


# ----------------------------------------------------------------------
# 暴露面
# ----------------------------------------------------------------------


SS_OK = """
State  Recv-Q Send-Q Local Address:Port  Peer Address:Port Process
LISTEN 0      128    127.0.0.1:8765      0.0.0.0:*
LISTEN 0      128    127.0.0.1:8766      0.0.0.0:*
LISTEN 0      128    127.0.0.1:50000     0.0.0.0:*
LISTEN 0      128    [::1]:50001         [::]:*
LISTEN 0      128    [::]:443            [::]:*
"""

SS_BAD = """
State  Recv-Q Send-Q Local Address:Port  Peer Address:Port Process
LISTEN 0      128    0.0.0.0:8765        0.0.0.0:*
LISTEN 0      128    127.0.0.1:8766      0.0.0.0:*
LISTEN 0      128    [::]:443            [::]:*
LISTEN 0      128    0.0.0.0:9000        0.0.0.0:*
"""


def test_parse_ss_handles_ipv4_ipv6_and_wildcard() -> None:
    listeners = check_exposure.parse_ss(SS_OK)
    got = {(item.host, item.port) for item in listeners}
    assert ("127.0.0.1", 8765) in got
    assert ("::1", 50001) in got
    assert ("::", 443) in got
    assert all(item.raw for item in listeners)


def test_split_addr_variants() -> None:
    assert check_exposure.split_addr("0.0.0.0:8765") == ("0.0.0.0", 8765)
    assert check_exposure.split_addr("[::]:443") == ("::", 443)
    assert check_exposure.split_addr("[::1]:8765") == ("::1", 8765)
    assert check_exposure.split_addr("*:22") == ("*", 22)
    assert check_exposure.split_addr("乱码") is None


def test_evaluate_accepts_loopback_only() -> None:
    listeners = check_exposure.parse_ss(SS_OK)
    assert check_exposure.evaluate(listeners, {8765, 8766, 50000, 50001, 50002}, {443, 80}) == []


def test_evaluate_flags_protected_and_unknown_public_ports() -> None:
    listeners = check_exposure.parse_ss(SS_BAD)
    problems = check_exposure.evaluate(
        listeners, {8765, 8766, 50000, 50001, 50002}, {443, 80}
    )
    joined = "\n".join(problems)
    assert "8765" in joined and "应只绑回环" in joined
    assert "9000" in joined and "不在白名单" in joined


def test_exposure_cli_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ok_file = tmp_path / "ss_ok.txt"
    ok_file.write_text(SS_OK, encoding="utf-8")
    assert check_exposure.main(["--ss-output", str(ok_file)]) == 0

    bad_file = tmp_path / "ss_bad.txt"
    bad_file.write_text(SS_BAD, encoding="utf-8")
    assert check_exposure.main(["--ss-output", str(bad_file)]) == 1
    capsys.readouterr()

    empty = tmp_path / "ss_empty.txt"
    empty.write_text("State Recv-Q Send-Q Local Address:Port\n", encoding="utf-8")
    assert check_exposure.main(["--ss-output", str(empty)]) == 2


# ----------------------------------------------------------------------
# 探活
# ----------------------------------------------------------------------


def _fetcher(ok_urls: set[str]):
    def fetch(url: str, timeout: float) -> tuple[int, bytes]:
        if url in ok_urls:
            return 200, b'{"ok": true}'
        raise OSError(f"connection refused: {url}")

    return fetch


def test_health_check_all_green() -> None:
    code, notes = health_check.check(
        engine_url="http://127.0.0.1:50000",
        ws_url="http://127.0.0.1:8765",
        admin_url="http://127.0.0.1:8766",
        fetcher=_fetcher(
            {
                "http://127.0.0.1:50000/health",
                "http://127.0.0.1:8765/api/devices/health",
                "http://127.0.0.1:8766/health",
            }
        ),
    )
    assert code == 0
    assert any("管理 API" in n for n in notes)


def test_health_check_engine_down_returns_two() -> None:
    code, notes = health_check.check(
        engine_url="http://127.0.0.1:50000",
        ws_url="http://127.0.0.1:8765",
        admin_url="http://127.0.0.1:8766",
        fetcher=_fetcher(set()),
    )
    assert code == 2, "引擎不可用必须返回 2（WS 不该启动）"
    assert any("TTS 引擎" in n for n in notes)


def test_health_check_ws_down_returns_three() -> None:
    code, _ = health_check.check(
        engine_url="http://127.0.0.1:50000",
        ws_url="http://127.0.0.1:8765",
        admin_url="http://127.0.0.1:8766",
        fetcher=_fetcher({"http://127.0.0.1:50000/health"}),
    )
    assert code == 3


def test_health_check_admin_down_returns_four() -> None:
    code, _ = health_check.check(
        engine_url="http://127.0.0.1:50000",
        ws_url="http://127.0.0.1:8765",
        admin_url="http://127.0.0.1:8766",
        fetcher=_fetcher(
            {"http://127.0.0.1:50000/health", "http://127.0.0.1:8765/api/devices/health"}
        ),
    )
    assert code == 4


def test_health_check_engine_only_skips_others() -> None:
    code, _ = health_check.check(
        engine_url="http://127.0.0.1:50000",
        ws_url="http://127.0.0.1:8765",
        admin_url="http://127.0.0.1:8766",
        engine_only=True,
        fetcher=_fetcher({"http://127.0.0.1:50000/health"}),
    )
    assert code == 0


def test_health_check_retries_until_deadline() -> None:
    calls = {"n": 0}

    def flaky(url: str, timeout: float) -> tuple[int, bytes]:
        calls["n"] += 1
        if calls["n"] < 3:
            raise OSError("not ready")
        return 200, b"{}"

    code, _ = health_check.check(
        engine_url="http://127.0.0.1:50000",
        ws_url="http://127.0.0.1:8765",
        admin_url="http://127.0.0.1:8766",
        engine_only=True,
        wait_s=5.0,
        interval_s=0.0,
        fetcher=flaky,
    )
    assert code == 0
    assert calls["n"] == 3


# ----------------------------------------------------------------------
# systemd 模板与文档
# ----------------------------------------------------------------------


def _unit(name: str) -> str:
    return (DEPLOY / "systemd" / name).read_text(encoding="utf-8")


def test_ws_unit_requires_engine_and_waits() -> None:
    text = _unit("zjy13-ws.service")
    assert "Requires=zjy13-tts.service" in text
    assert "After=network-online.target zjy13-tts.service" in text
    assert "health_check.py --engine-only" in text
    assert "Restart=always" in text
    assert "server.ws.server" in text


def test_tts_unit_tolerates_slow_start() -> None:
    text = _unit("zjy13-tts.service")
    assert "Restart=always" in text
    assert "TimeoutStartSec=300" in text, "引擎加载模型要十几秒，不能被当成崩溃"
    assert "tts_server_wsl.py" in text, "引擎入口必须是真实存在的脚本"


def test_backup_unit_runs_drill_after_backup() -> None:
    text = _unit("zjy13-backup.service")
    assert "backup_dbs.py" in text
    assert "ExecStartPost=" in text and "restore_drill.py" in text


def test_timer_is_daily_and_persistent() -> None:
    text = _unit("zjy13-backup.timer")
    assert "OnCalendar=" in text
    assert "Persistent=true" in text


def test_units_have_no_hardcoded_secrets() -> None:
    for path in (DEPLOY / "systemd").glob("*"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"sk-[A-Za-z0-9]{16,}", text), f"{path.name} 里有疑似密钥"
        assert "--token " not in text, f"{path.name} 不应写死令牌"


def test_deploy_readme_states_in_process_admin_api() -> None:
    text = (DEPLOY / "README.md").read_text(encoding="utf-8")
    assert "管理 API 不是独立进程" in text
    assert "未验证项" in text, "必须如实写出未验证项"
    assert "sm_120" in text


def test_release_doc_keeps_three_hard_rules() -> None:
    text = (DEPLOY / "RELEASE.md").read_text(encoding="utf-8")
    assert "pytest tests -q" in text
    assert "docs/protocol.md" in text
    assert "turns.jsonl" in text and "board_rounds.jsonl" in text


def test_protocol_doc_has_version_mapping() -> None:
    text = (PROJECT_ROOT / "docs" / "protocol.md").read_text(encoding="utf-8")
    assert "版本对应表" in text
    assert "PROTOCOL_VERSION" in text and "STREAM_PROTOCOL_VERSION" in text
    assert "0x20000" in text and "0x10000" in text
    assert '硬编码 `"1.0"`' in text


def test_env_example_has_no_real_secrets() -> None:
    text = (DEPLOY / "env.example").read_text(encoding="utf-8")
    assert not re.search(r"sk-[A-Za-z0-9]{16,}", text)
    # 令牌类变量必须保持注释/空值
    for line in text.splitlines():
        if "TOKEN" in line or "PASSWORD" in line or "SECRET" in line:
            assert line.lstrip().startswith("#") or line.rstrip().endswith("="), (
                f"env.example 里不该有填好的值: {line}"
            )
